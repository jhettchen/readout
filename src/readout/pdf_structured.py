"""A PDF as an article whose sentences know where they sit on the page.

The page view shows the PDF itself and draws the highlight over it, so every
sentence needs rectangles as well as text. PyMuPDF gives each word a box; the
work here is getting from words to sentences without losing track of them.

A PDF has no paragraphs, only lines at positions. The rules below rebuild
paragraphs from geometry (line spacing, indents, font size), because a
sentence that wraps over a column or a page is still one sentence, and
reading it as two is the most audible way to get a PDF wrong.

Running headers, footers and page numbers stay visible on the page but are
left out of the text, so they are never read aloud.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from .article import (HEADING, LIST_ITEM, PARAGRAPH, Article, Block, OutlineEntry, Span,
                      _number)
from .sentences import split_sentences
from .sources import NoTextError
from .sources.pdf import open_pdf

log = logging.getLogger(__name__)

# MuPDF is not thread-safe, and the sidecar serves each request on its own
# thread. Everything that touches a pymupdf object holds this.
PDF_LOCK = threading.RLock()

# Without this, "fi" can arrive as a single ligature character, which some
# voices skip.
_FLAGS = pymupdf.TEXTFLAGS_WORDS & ~pymupdf.TEXT_PRESERVE_LIGATURES

_BULLETS = frozenset("•‣◦▪▸●○■□–—*·\uf0b7")
_ENUMERATOR = re.compile(r"^(?:\(?\d{1,3}[.)]|\[\d{1,3}\]|\(?[a-zA-Z][.)])$")
_NUMBERING = re.compile(r"^[(\[]?(?:\d{1,3}|[a-zA-Z])(?:\.\d{1,3})*[.)\]]{1,2}$")
_LEADER = re.compile(r"^[.·…_]{3,}$")
_ENDS = re.compile(r"[.!?:;…][\"'”’)\]]*$")
_NOT_HEADING = re.compile(r"[.,:;…]$")
_PAGE_NUMBER = re.compile(
    r"^(?:page\s+)?[-–—\s]*(?:\d{1,4}|[ivxlc]{1,7})[-–—\s]*(?:(?:of|/)\s*\d{1,4})?$",
    re.IGNORECASE)

_MARGIN = 0.12  # how far into the page, top and bottom, furniture can sit


@dataclass
class _Word:
    text: str
    rect: tuple[float, float, float, float]


@dataclass
class _Line:
    page: int
    words: list[_Word]
    size: float
    bold: bool

    def __post_init__(self) -> None:
        self.refit()

    def refit(self) -> None:
        self.x0 = min(w.rect[0] for w in self.words)
        self.y0 = min(w.rect[1] for w in self.words)
        self.x1 = max(w.rect[2] for w in self.words)
        self.y1 = max(w.rect[3] for w in self.words)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class _Para:
    lines: list[_Line]
    kind: str = PARAGRAPH
    level: int = 0

    @property
    def first(self) -> _Line:
        return self.lines[0]

    @property
    def last(self) -> _Line:
        return self.lines[-1]

    @property
    def text(self) -> str:
        return " ".join(ln.text for ln in self.lines)


# -- reading lines off the page ----------------------------------------------


def _page_lines(page: pymupdf.Page, number: int) -> list[_Line]:
    tp = page.get_textpage(flags=_FLAGS)
    turn = page.rotation_matrix

    # Font details live in the "dict" output and word boxes in "words"; both
    # come from one text page, so block and line numbers agree.
    fonts: dict[tuple[int, int], tuple[float, bool]] = {}
    for block in page.get_text("dict", textpage=tp)["blocks"]:
        for i, line in enumerate(block.get("lines", [])):
            weight: Counter = Counter()
            bold = True  # only if every word is; prose has bold words in it
            for span in line["spans"]:
                chars = len(span["text"].strip())
                if not chars:
                    continue
                weight[round(span["size"] * 2) / 2] += chars
                bold = bold and bool(span["flags"] & pymupdf.TEXT_FONT_BOLD)
            dx, dy = line["dir"]
            # Direction as seen on the rendered page, which may be turned.
            seen_x = dx * turn.a + dy * turn.c
            if not weight or seen_x < 0.95:
                continue  # sideways text: margin stamps, chart axes
            fonts[(block["number"], i)] = (weight.most_common(1)[0][0], bold)

    grouped: dict[tuple[int, int], list[_Word]] = {}
    for x0, y0, x1, y1, text, block_no, line_no, _ in page.get_text("words", textpage=tp):
        if (block_no, line_no) not in fonts:
            continue
        r = pymupdf.Rect(x0, y0, x1, y1) * turn
        grouped.setdefault((block_no, line_no), []).append(_Word(text, tuple(r)))

    lines = [_Line(number, words, *fonts[key]) for key, words in grouped.items()]
    return _join_rows(lines)


def _join_rows(lines: list[_Line]) -> list[_Line]:
    """Rejoin rows that MuPDF split, such as a bullet and its text."""
    out: list[_Line] = []
    for ln in lines:
        prev = out[-1] if out else None
        if prev is not None:
            level = abs((prev.y0 + prev.y1) - (ln.y0 + ln.y1)) / 2 < 0.4 * ln.size
            gap = ln.x0 - prev.x1
            marker = len(prev.words) == 1 and _is_marker(prev.words[0].text)
            if level and -1 <= gap < ln.size * (4 if marker else 1.5):
                if len(ln.text) > len(prev.text):
                    prev.size, prev.bold = ln.size, ln.bold
                prev.words += ln.words
                prev.refit()
                continue
        out.append(ln)
    return out


def _is_marker(text: str) -> bool:
    return text in _BULLETS or bool(_ENUMERATOR.match(text))


# -- page furniture ----------------------------------------------------------


def _drop_furniture(pages: list[list[_Line]], heights: list[float],
                    body: float) -> list[list[_Line]]:
    """Remove running headers, footers and page numbers.

    A header is text that turns up at the same height in the margin of
    several pages. Digits are ignored when comparing, since they change from
    page to page, and anything set larger than body text is spared: a chapter
    title often opens a page at the same height as the last one did.
    """

    def in_margin(ln: _Line, height: float) -> bool:
        return ln.y1 < height * _MARGIN or ln.y0 > height * (1 - _MARGIN)

    def key(ln: _Line) -> tuple[str, int]:
        return re.sub(r"\d+", "#", ln.text.lower()), round(ln.y0 / 4)

    seen: Counter = Counter()
    for lines, height in zip(pages, heights):
        seen.update({key(ln) for ln in lines
                     if in_margin(ln, height) and ln.size <= body * 1.15})
    needed = 2 if len(pages) <= 5 else 3

    kept = []
    for lines, height in zip(pages, heights):
        top = min((ln.y0 for ln in lines), default=0)
        bottom = max((ln.y1 for ln in lines), default=0)

        def furniture(ln: _Line) -> bool:
            if not in_margin(ln, height) or ln.size > body * 1.15:
                return False
            if seen[key(ln)] >= needed:
                return True
            outermost = ln.y0 <= top + 2 or ln.y1 >= bottom - 2
            return outermost and bool(_PAGE_NUMBER.match(ln.text))

        kept.append([ln for ln in lines if not furniture(ln)])
    return kept


# -- lines to paragraphs -----------------------------------------------------


def _has_leader(ln: _Line) -> bool:
    """A contents entry: a title, a run of dots, a page number."""
    return (any(_LEADER.match(w.text) for w in ln.words)
            or sum(w.text == "." for w in ln.words) >= 3)


def _same_style(a: _Line, b: _Line) -> bool:
    return (abs(a.size - b.size) <= 0.12 * max(a.size, b.size)
            and a.bold == b.bold)


def _jumped(a: _Line, b: _Line) -> bool:
    """Whether the text moved to a new column or page between two lines."""
    return b.page != a.page or b.y0 < a.y0 - 3 * a.size


def _breaks(para: _Para, b: _Line, pitch: float, body: float) -> bool:
    """Whether line b starts a new paragraph rather than continuing para."""
    a = para.last
    if _jumped(a, b) or not _same_style(a, b):
        return True
    if b.x0 > a.x1 or b.x1 < a.x0 or b.y0 < a.y0 - 1:
        return True  # beside it, not below it: a table cell or a label
    if _has_leader(a) or _has_leader(b) or _is_marker(b.words[0].text):
        return True

    step = b.y1 - a.y1
    limit = 1.3 * pitch if abs(a.size - body) <= 0.12 * body else 1.7 * a.size
    if step > max(limit, 1.25 * a.size):
        return True

    if not _ENDS.search(a.text):
        return False
    nudge = 0.8 * a.size
    marked = _is_marker(para.first.words[0].text)
    if b.x0 > a.x0 + nudge and not (marked and len(para.lines) == 1):
        return True  # first-line indent
    if len(para.lines) > 1 and a.x0 > para.first.x0 + nudge and b.x0 < a.x0 - nudge:
        return True  # back out of a hanging indent: the next list entry
    right = max(max(ln.x1 for ln in para.lines), b.x1)
    left = min(a.x0, b.x0)
    return a.x1 < right - 0.25 * (right - left) and b.text[:1].isupper()


def _continues(para: _Para, b: _Line) -> bool:
    """Whether para was cut off by a column or page break and resumes at b."""
    a = para.last
    return (para.kind != HEADING
            and _jumped(a, b)
            and b.page - a.page <= 1
            and _same_style(a, b)
            and (len(para.lines) > 1 or len(a.words) >= 6)
            and not _ENDS.search(a.text)
            and not _has_leader(a)
            and not _is_marker(b.words[0].text))


def _paragraphs(lines: list[_Line], body: float) -> list[_Para]:
    steps = Counter(
        round((b.y1 - a.y1) * 2) / 2
        for a, b in zip(lines, lines[1:])
        if a.page == b.page and a.size == b.size == body and 0 < b.y1 - a.y1 < 4 * body)
    pitch = steps.most_common(1)[0][0] if steps else 1.2 * body

    paras: list[_Para] = []
    current: _Para | None = None
    for ln in lines:
        if current is not None and not _breaks(current, ln, pitch, body):
            current.lines.append(ln)
            continue
        if paras and _continues(paras[-1], ln):
            current = paras[-1]
            current.lines.append(ln)
            continue
        # A footnote or a caption can sit between the two halves. Reaching
        # back past one takes evidence: either it is set smaller than body
        # text, as footnotes are, or the line starts in lowercase.
        if paras:
            cut = None
            for i, p in enumerate(reversed(paras[-6:])):
                if i and _continues(p, ln):
                    cut = p
                    break
                if p.first.size > 0.95 * body and not ln.text[:1].islower():
                    break
            if cut is not None:
                cut.lines.append(ln)
                current = cut
                continue
        current = _Para([ln])
        paras.append(current)
    return paras


def _attach_drop_caps(lines: list[_Line], body: float) -> list[_Line]:
    out: list[_Line] = []
    cap: _Line | None = None
    for ln in lines:
        if cap is not None:
            if ln.page == cap.page and ln.text[:1].isalpha():
                ln.words[0] = _Word(cap.text + ln.words[0].text, ln.words[0].rect)
            else:
                out.append(cap)
            cap = None
        if len(ln.text) == 1 and ln.text.isupper() and ln.size >= 1.8 * body:
            cap = ln
            continue
        out.append(ln)
    if cap is not None:
        out.append(cap)
    return out


def _classify(paras: list[_Para], body: float) -> None:
    def large(p: _Para) -> bool:
        return (p.first.size >= 1.15 * body and len(p.lines) <= 4
                and any(c.isalpha() for c in p.text))

    sizes = sorted({p.first.size for p in paras if large(p)}, reverse=True)
    for p in paras:
        if large(p):
            p.kind, p.level = HEADING, min(sizes.index(p.first.size) + 1, 3)
        elif p.first.words[0].text in _BULLETS and len(p.text) > 2:
            p.kind = LIST_ITEM
        elif (all(ln.bold for ln in p.lines) and len(p.lines) <= 2
              and len(p.text) <= 120 and not _NOT_HEADING.search(p.text)
              and any(c.isalpha() for c in p.text)):
            p.kind, p.level = HEADING, 3


# -- paragraphs to sentences with rectangles ---------------------------------


def _block(para: _Para, compounds: set[str]) -> Block | None:
    text = ""
    # (start, end, page, line number, rect) for every word, by text offset.
    placed: list[tuple[int, int, int, int, tuple]] = []
    glue = False  # the previous word was hyphenated over a line end
    for n, ln in enumerate(para.lines):
        words = ln.words
        if n == 0 and para.kind == LIST_ITEM:
            words = words[1:]
        if _has_leader(ln):
            words = [w for w in words if w.text != "." and not _LEADER.match(w.text)]
        for i, w in enumerate(words):
            if text and not glue:
                text += " "
            elif glue:
                stem = text.rsplit(" ", 1)[-1]
                if (stem + w.text).strip(".,;:!?)\"'”’").lower() not in compounds:
                    text = text[:-1]
            start = len(text)
            text += w.text
            placed.append((start, len(text), ln.page, n, w.rect))
            follows = para.lines[n + 1].words[0].text if n + 1 < len(para.lines) else ""
            glue = (i == len(words) - 1 and len(w.text) > 1
                    and w.text[-1] in "-\u00ad\u2010" and follows[:1].islower())
    if not text.strip():
        return None

    # "2.1." opening a heading or a list entry is not a sentence of its own.
    found = [(s.start, s.end) for s in split_sentences(text)]
    if len(found) > 1 and _NUMBERING.match(text[slice(*found[0])]):
        found[:2] = [(found[0][0], found[1][1])]

    spans = []
    for s_start, s_end in found:
        boxes: dict[tuple[int, int], list[float]] = {}
        for start, end, page, line, (x0, y0, x1, y1) in placed:
            if start >= s_end or end <= s_start:
                continue
            box = boxes.setdefault((page, line), [x0, y0, x1, y1])
            box[0], box[1] = min(box[0], x0), min(box[1], y0)
            box[2], box[3] = max(box[2], x1), max(box[3], y1)
        rects = [[page, *(round(v, 1) for v in box)]
                 for (page, _), box in boxes.items()]
        spans.append(Span(0, text[s_start:s_end], s_start, s_end, rects))
    if not spans:
        return None
    return Block(kind=para.kind, text=text, spans=spans, level=para.level)


def _outline(doc: pymupdf.Document, dims: list[tuple[float, float]]) -> list[OutlineEntry]:
    """The document's bookmarks. Call with PDF_LOCK held."""
    try:
        toc = doc.get_toc(simple=False)
    except Exception as e:  # noqa: BLE001 - a broken outline is not a broken PDF
        log.info("Unreadable outline: %s", e)
        return []
    out = []
    for level, title, page, dest in toc:
        title = " ".join(str(title).replace("\x00", "").split())
        if not title or not 1 <= page <= len(dims):
            continue  # a separator, or a link to a web page or another file
        to = dest.get("to") if isinstance(dest, dict) else None
        y = float(getattr(to, "y", 0) or 0)
        if not 0 < y < dims[page - 1][1]:
            y = 0.0
        out.append(OutlineEntry(title, max(level - 1, 0), page - 1, round(y, 1)))
    return out


def article_from_pdf(doc: pymupdf.Document, source: str, title: str) -> Article:
    with PDF_LOCK:
        pages = [_page_lines(page, i) for i, page in enumerate(doc)]
        dims = [(page.rect.width, page.rect.height) for page in doc]
        outline = _outline(doc, dims)

    weight: Counter = Counter()
    for ln in (ln for lines in pages for ln in lines):
        weight[ln.size] += len(ln.text)
    if not weight:
        raise NoTextError(
            "This PDF contains no selectable text (it may be a scanned image).")
    body = weight.most_common(1)[0][0]

    pages = _drop_furniture(pages, [h for _, h in dims], body)
    lines = _attach_drop_caps([ln for page in pages for ln in page], body)
    paras = _paragraphs(lines, body)
    _classify(paras, body)

    # "well-" at a line end is a real hyphen if the document writes
    # "well-known" elsewhere, and a typesetter's one otherwise.
    compounds = {w.text.strip(".,;:!?()\"'“”‘’").lower()
                 for ln in lines for w in ln.words if "-" in w.text[1:-1]}
    blocks = [b for b in (_block(p, compounds) for p in paras) if b is not None]
    return Article(title=title, source=source, kind="pdf", blocks=_number(blocks),
                   outline=outline,
                   pages=[[round(w, 1), round(h, 1)] for w, h in dims])


class PdfFile:
    """An open PDF that can be read once and rendered page by page."""

    MAX_WIDTH = 4000  # pixels; past this a page costs a lot and shows nothing new

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        with PDF_LOCK:
            self.doc = open_pdf(self.path)

    def article(self) -> Article:
        return article_from_pdf(self.doc, self.path.name, self.path.stem)

    def render(self, number: int, width: int) -> tuple[bytes, str]:
        """One page as an image: (bytes, content type)."""
        width = max(50, min(int(width), self.MAX_WIDTH))
        with PDF_LOCK:
            if not 0 <= number < self.doc.page_count:
                raise ValueError(f"No page {number + 1} in this document")
            page = self.doc[number]
            zoom = width / page.rect.width
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            # PNG is smaller and sharper for type; photographs need JPEG.
            if page.get_images():
                return pix.tobytes("jpeg", jpg_quality=90), "image/jpeg"
            return pix.tobytes("png"), "image/png"

    def cover(self) -> tuple[bytes, str] | None:
        """The first page, for the library."""
        with PDF_LOCK:
            if not self.doc.page_count:
                return None
            page = self.doc[0]
            zoom = 640 / page.rect.width
            return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom),
                                   alpha=False).tobytes("png"), "cover.png"

    def close(self) -> None:
        with PDF_LOCK:
            self.doc.close()
