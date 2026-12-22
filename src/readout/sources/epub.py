"""EPUB: a zip of web pages with a reading order and a table of contents.

Read directly rather than through a library, because the books people have
are often slightly broken -- a manifest naming a file that is not there, a
table of contents pointing nowhere -- and one bad entry should cost that
entry, not the book.

No markup from the book reaches the window. Its pages are walked into the
same blocks everything else uses, and only text, styling names and image ids
come out.
"""

from __future__ import annotations

import posixpath
import re
import threading
import zipfile
import zlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PreformattedString, Tag
from lxml import etree

from . import NoTextError, SourceError
from ..article import (CAPTION, CODE, HEADING, IMAGE, LIST_ITEM, NOTE,
                       PARAGRAPH, QUOTE, RULE, Article, Block, Chapter,
                       _number)
from ..notes import link_notes, rejoin
from ..richtext import (CODE_MARK, EM, NOTEREF, STRIKE, STRONG, SUB, SUP,
                        RichText, chapters_from_headings, image_size,
                        image_type, make_block, make_table,
                        promote_bold_lines)

_SKIP = frozenset("""script style head title template audio video iframe object
    embed canvas noscript rp rt input select textarea button""".split())
_BLOCKS = frozenset("""html body div section article main header footer aside nav
    p h1 h2 h3 h4 h5 h6 blockquote ul ol li dl dt dd pre table figure figcaption
    hr address details summary center form fieldset hgroup""".split())
# Class names for footnotes, in books that do not label them properly.
_NOTE_CLASS = re.compile(r"(?:foot|end|rear)-?_?notes?(?:-?_?(?:text|body|para))?\d*|fn\d*|ftn\d*",
                         re.IGNORECASE)
_INLINE = {
    "b": STRONG, "strong": STRONG, "i": EM, "em": EM, "cite": EM, "dfn": EM,
    "var": EM, "code": CODE_MARK, "kbd": CODE_MARK, "samp": CODE_MARK,
    "tt": CODE_MARK, "sup": SUP, "sub": SUB, "s": STRIKE, "del": STRIKE,
    "strike": STRIKE,
}


# -- the package -------------------------------------------------------------


def _xml(data: bytes):
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(data, parser)
    if root is None:
        raise SourceError("Could not open EPUB: its index is unreadable")
    return root


def _local(el) -> str:
    return etree.QName(el).localname.lower() if isinstance(el.tag, str) else ""


def _find(root, name: str):
    return [el for el in root.iter() if _local(el) == name]


def _attr(el: Tag, name: str) -> str:
    value = el.get(name) or ""
    return " ".join(value) if isinstance(value, list) else str(value)


def _resolve(base: str, href: str) -> tuple[str, str]:
    """A link as (path inside the zip, fragment)."""
    parts = urlsplit(href)
    if parts.scheme or parts.netloc:
        return "", ""
    path = unquote(parts.path)
    full = posixpath.normpath(posixpath.join(posixpath.dirname(base), path)) if path else base
    return full, unquote(parts.fragment)


class _Package:
    """The zip, its reading order, and its table of contents."""

    def __init__(self, path: Path) -> None:
        if not path.exists():
            raise SourceError(f"File not found: {path}")
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as e:
            raise SourceError(f"Could not open EPUB: {e}") from e
        # Paths are sometimes written in a different case than the zip holds.
        self._names = {n.lower(): n for n in self.zip.namelist()}
        self._lock = threading.Lock()  # a ZipFile is one shared file handle
        try:
            self._load()
        except SourceError:
            self.zip.close()
            raise

    def read(self, name: str) -> bytes | None:
        real = self._names.get(name.lower())
        if real is None:
            return None
        try:
            with self._lock:
                return self.zip.read(real)
        except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError,
                zlib.error):
            return None

    def _load(self) -> None:
        container = self.read("META-INF/container.xml")
        roots = _find(_xml(container), "rootfile") if container else []
        opf_name = (roots[0].get("full-path") if roots else None) or next(
            (n for n in self._names.values() if n.lower().endswith(".opf")), None)
        opf_data = self.read(opf_name) if opf_name else None
        if opf_data is None:
            raise SourceError("Could not open EPUB: it has no index")
        opf = _xml(opf_data)

        def meta(name: str) -> list[str]:
            return [t for el in _find(opf, name)
                    if (t := " ".join("".join(el.itertext()).split()))]

        self.title = next(iter(meta("title")), "")
        self.author = ", ".join(dict.fromkeys(
            c for c in meta("creator") if not c.lower().startswith("unknown")))

        # Older books name their cover in a <meta>, newer ones in the manifest.
        named = {el.get("content") for el in _find(opf, "meta")
                 if el.get("name") == "cover"}
        self.cover = ""

        items: dict[str, tuple[str, str]] = {}
        nav = ncx = None
        for el in _find(opf, "item"):
            name, _ = _resolve(opf_name, el.get("href") or "")
            kind = (el.get("media-type") or "").lower()
            items[el.get("id") or name] = (name, kind)
            properties = (el.get("properties") or "").split()
            if kind.startswith("image/") and (
                    "cover-image" in properties
                    or not self.cover and el.get("id") in named):
                self.cover = name
            if "nav" in properties:
                nav = name
            elif kind == "application/x-dtbncx+xml":
                ncx = name

        self.spine = []
        for el in _find(opf, "itemref"):
            name, kind = items.get(el.get("idref") or "", ("", ""))
            if name and name not in self.spine and (
                    "html" in kind or name.lower().endswith((".xhtml", ".html", ".htm"))):
                self.spine.append(name)
        if not self.spine:
            self.spine = [n for n, kind in items.values() if "html" in kind]
        self.nav = nav
        self._refuse_drm()

        self.toc = self._nav_toc(nav) if nav else []
        if not self.toc and ncx:
            self.toc = self._ncx_toc(ncx)

    def _refuse_drm(self) -> None:
        data = self.read("META-INF/encryption.xml")
        if not data:
            return
        # Obfuscated fonts are listed here too, and do no harm.
        locked = {unquote(el.get("URI") or "").lower()
                  for el in _find(_xml(data), "cipherreference")}
        if any(n.lower() in locked for n in self.spine):
            raise SourceError("This book is copy-protected, so Readout cannot open it.")

    def _nav_toc(self, name: str) -> list[tuple[str, int, str, str]]:
        data = self.read(name)
        if data is None:
            return []
        soup = BeautifulSoup(data, "html.parser")
        navs = soup.find_all("nav")
        toc = next((n for n in navs if "toc" in _attr(n, "epub:type").split()
                    or "doc-toc" in _attr(n, "role")), navs[0] if navs else None)
        out = []
        for a in toc.find_all("a") if toc else []:
            title = " ".join(a.get_text().split())
            if title and a.get("href"):
                depth = sum(p.name in ("ol", "ul") for p in a.parents) - 1
                out.append((title, max(depth, 0), *_resolve(name, _attr(a, "href"))))
        return out

    def _ncx_toc(self, name: str) -> list[tuple[str, int, str, str]]:
        data = self.read(name)
        out = []
        for point in _find(_xml(data), "navpoint") if data else []:
            label = next((c for c in point if _local(c) == "navlabel"), None)
            content = next((c for c in point if _local(c) == "content"), None)
            title = " ".join("".join(label.itertext()).split()) if label is not None else ""
            if title and content is not None and content.get("src"):
                depth = sum(_local(p) == "navpoint" for p in point.iterancestors())
                out.append((title, depth, *_resolve(name, content.get("src"))))
        return out


# -- styling by class --------------------------------------------------------

_RULESET = re.compile(r"([^{}]+)\{([^{}]*)\}")
_SELECTOR = re.compile(r"^([a-z][a-z0-9]*)?(?:\.([\w-]+))?$", re.IGNORECASE)


def _declarations(css: str) -> dict[str, str]:
    out = {}
    for part in css.split(";"):
        name, _, value = part.partition(":")
        out[name.strip().lower()] = value.replace("!important", "").strip().lower()
    return out


class _Styles:
    """Just enough CSS to know what is italic, bold, centred or hidden.

    Many books, anything made by Calibre above all, never use <em> or <b>:
    the styling is all in classes. Only plain selectors are understood, which
    is what those books use.
    """

    def __init__(self) -> None:
        self._rules: dict[tuple[str, str], dict[str, str]] = {}

    def add(self, css: str) -> None:
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        for selectors, body in _RULESET.findall(css):
            wanted = {k: v for k, v in _declarations(body).items()
                      if k in ("font-style", "font-weight", "text-align", "display",
                               "vertical-align")}
            for selector in selectors.split(",") if wanted else ():
                m = _SELECTOR.match(selector.strip())
                if m and (m[1] or m[2]):
                    key = ((m[1] or "").lower(), m[2] or "")
                    self._rules.setdefault(key, {}).update(wanted)

    def of(self, el: Tag) -> dict[str, str]:
        found = dict(self._rules.get((el.name, ""), {}))
        classes = _attr(el, "class").split()
        for c in classes:
            found.update(self._rules.get(("", c), {}))
        for c in classes:
            found.update(self._rules.get((el.name, c), {}))
        if el.get("style"):
            found.update(_declarations(_attr(el, "style")))
        return found


# -- a page to blocks --------------------------------------------------------


def _types(el: Tag) -> set[str]:
    """EPUB's semantic labels, whichever of the two ways they are written."""
    return {t.removeprefix("doc-") for t in
            (_attr(el, "epub:type") + " " + _attr(el, "role")).split()}


def _marker(style: str, n: int) -> str:
    if style == "a":
        return f"{chr(96 + (n - 1) % 26 + 1)}."
    if style == "A":
        return f"{chr(64 + (n - 1) % 26 + 1)}."
    if style in ("i", "I"):
        return f"{roman(n) if style == 'I' else roman(n).lower()}."
    return f"{n}."


def roman(n: int) -> str:
    out = ""
    for value, digits in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
                          (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
                          (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= value:
            out, n = out + digits, n - value
    return out


class _Reader:
    """Walks pages, appending to one list of blocks for the whole book."""

    def __init__(self, package: _Package) -> None:
        self.package = package
        self.blocks: list[Block] = []
        self.anchors: dict[tuple[str, str], int] = {}
        self._css: dict[str, str] = {}
        self._sizes: dict[str, tuple[int, int]] = {}

    def page(self, name: str) -> None:
        data = self.package.read(name)
        if data is None:
            return
        soup = BeautifulSoup(data, "html.parser")
        self.name = name
        self.styles = _Styles()
        for link in soup.find_all("link"):
            if "stylesheet" in _attr(link, "rel").lower():
                href, _ = _resolve(name, _attr(link, "href"))
                if href not in self._css:
                    self._css[href] = (self.package.read(href) or b"").decode("utf-8", "replace")
                self.styles.add(self._css[href])
        for style in soup.find_all("style"):
            self.styles.add(style.get_text())

        self.buf = RichText()
        self.late: list[Block] = []  # pictures met in the middle of a line
        self.marker: str | None = None
        self.anchors[(name, "")] = len(self.blocks)
        self.walk(soup.body or soup, {"kind": PARAGRAPH, "level": 0, "align": ""},
                  frozenset())
        self.flush({"kind": PARAGRAPH, "level": 0, "align": ""})

    def flush(self, ctx: dict) -> None:
        kind = ctx["kind"]
        block = make_block(kind, self.buf, level=ctx["level"], align=ctx["align"],
                           marker=self.marker if kind == LIST_ITEM else None)
        if block:
            self.blocks.append(block)
            self.marker = ""  # anything more in this item is a continuation
        self.blocks += self.late
        self.late = []
        self.buf = RichText(preserve=kind == CODE)

    def walk(self, el: Tag, ctx: dict, marks: frozenset) -> None:
        for child in el.children:
            if isinstance(child, PreformattedString):
                continue  # comments, doctypes, processing instructions
            if isinstance(child, NavigableString):
                self.buf.add(str(child), marks)
            elif isinstance(child, Tag):
                self.element(child, ctx, marks)

    def element(self, el: Tag, ctx: dict, marks: frozenset) -> None:
        name = el.name.rsplit(":", 1)[-1]
        types = _types(el)
        style = self.styles.of(el)
        if (name in _SKIP or el.has_attr("hidden") or style.get("display") == "none"
                or "pagebreak" in types):
            self.anchor(el)
            return

        block = name in _BLOCKS or style.get("display") == "block"
        if block:
            self.flush(ctx)
        self.anchor(el)

        if name == "br":
            return self.buf.newline()
        if name == "hr":
            self.blocks.append(Block(kind=RULE, text=""))
            return None
        if name in ("img", "image"):
            return self.picture(el)
        if name == "math":
            return self.buf.add(_attr(el, "alttext") or el.get_text(" "), marks)
        if name == "table":
            return self.table(el, ctx)

        if not block:
            return self.walk(el, ctx, self.styled(el, name, style, types, marks))

        ctx = dict(ctx)
        if style.get("text-align") in ("center", "left", "right", "justify"):
            ctx["align"] = "center" if style["text-align"] == "center" else ""
        elif name == "center" or _attr(el, "align").lower() == "center":
            ctx["align"] = "center"

        if types & {"footnote", "rearnote"} or any(
                _NOTE_CLASS.fullmatch(c) for c in _attr(el, "class").split()):
            ctx["kind"] = NOTE
        elif ctx["kind"] == NOTE:
            pass  # everything in a note is part of the note
        elif re.fullmatch("h[1-6]", name):
            ctx.update(kind=HEADING, level=int(name[1]))
        elif name == "blockquote" and ctx["kind"] == PARAGRAPH:
            ctx["kind"] = QUOTE
        elif name == "figcaption":
            ctx.update(kind=CAPTION, level=0)
        elif name == "pre":
            ctx.update(kind=CODE, level=0)
            self.buf = RichText(preserve=True)
        elif name in ("ul", "ol"):
            return self.list(el, name, ctx, style, marks)

        inner = self.styled(el, name, style, types, marks)
        if name == "dt":
            inner |= {STRONG}
        self.walk(el, ctx, inner)
        self.flush(ctx)
        self.buf = RichText()
        return None

    def list(self, el: Tag, name: str, ctx: dict, style: dict, marks: frozenset) -> None:
        depth = ctx["level"] + 1 if ctx["kind"] == LIST_ITEM else 1
        n = int(el.get("start")) if _attr(el, "start").isdigit() else 1
        outer = self.marker
        for li in el.children:
            if not isinstance(li, Tag):
                continue
            if li.name != "li":  # a list placed directly inside a list
                self.element(li, {**ctx, "kind": LIST_ITEM, "level": depth}, marks)
                continue
            self.anchor(li)
            if _attr(li, "value").isdigit():
                n = int(_attr(li, "value"))
            self.marker = _marker(_attr(el, "type"), n) if name == "ol" else "\u2022"
            n += 1
            kind = ctx["kind"] if ctx["kind"] == NOTE else LIST_ITEM
            item = {**ctx, "kind": kind, "level": depth}
            self.walk(li, item, marks)
            self.flush(item)
        self.marker = outer

    def styled(self, el: Tag, name: str, style: dict, types: set[str],
               marks: frozenset) -> frozenset:
        add, drop = set(), set()
        if name in _INLINE:
            add.add(_INLINE[name])
        slant = style.get("font-style", "")
        if slant in ("italic", "oblique"):
            add.add(EM)
        elif slant == "normal":
            drop.add(EM)
        weight = style.get("font-weight", "")
        if weight in ("bold", "bolder", "600", "700", "800", "900"):
            add.add(STRONG)
        elif weight in ("normal", "400"):
            drop.add(STRONG)
        if name not in _BLOCKS and style.get("vertical-align") in ("super", "sub"):
            add.add(SUP if style["vertical-align"] == "super" else SUB)
        if "noteref" in types or self.is_noteref(el, name):
            add.add(NOTEREF)
        return frozenset((marks | add) - drop)

    @staticmethod
    def is_noteref(el: Tag, name: str) -> bool:
        """A raised link reading "3", "[3]" or "*", unlabelled as older books are."""
        if name == "a" and el.get("href"):
            raised = el.find_parent("sup") or el.find("sup")
        elif name == "sup":
            raised = el.find("a", href=True)
        else:
            return False
        text = el.get_text().strip()
        return bool(raised) and bool(re.fullmatch(r"[\[(]?(?:\d{1,4}|[a-z]|[*†‡§]+)[\])]?", text))

    def anchor(self, el: Tag) -> None:
        for key in (_attr(el, "id"), _attr(el, "name") if el.name == "a" else ""):
            if key:
                self.anchors.setdefault((self.name, key), len(self.blocks))

    def picture(self, el: Tag) -> None:
        href = _attr(el, "src") or _attr(el, "xlink:href") or _attr(el, "href")
        name, _ = _resolve(self.name, href)
        alt = " ".join(_attr(el, "alt").split())
        if len(alt) == 1 and alt.isalnum() and not self.buf:
            # An illuminated first letter: it belongs to the word after it.
            self.buf.add(alt)
            return
        if not name or image_type(name) is None:
            return
        if name not in self._sizes:
            data = self.package.read(name)
            self._sizes[name] = image_size(data) if data else (-1, -1)
        w, h = self._sizes[name]
        if w < 0 or 0 < w <= 2 or 0 < h <= 2:
            return  # missing, or a spacer
        block = Block(kind=IMAGE, text="", image=name, alt=alt, width=w, height=h)
        (self.late if self.buf else self.blocks).append(block)

    def table(self, el: Tag, ctx: dict) -> None:
        rows = [r for r in el.find_all("tr") if r.find_parent("table") is el]
        cells = [[c for c in r.find_all(["td", "th"], recursive=False)] for r in rows]
        # Older books lay out pictures and verse with tables. One column is
        # not a table to anybody reading it.
        if max(map(len, cells), default=0) < 2 or el.find("table"):
            for row in cells:
                for cell in row:
                    self.walk(cell, ctx, frozenset())
                    self.flush(ctx)
            return
        caption = el.find("caption")
        if caption:
            self.walk(caption, {**ctx, "kind": CAPTION}, frozenset())
            self.flush({**ctx, "kind": CAPTION})

        out = []
        for row, row_cells in zip(rows, cells):
            header = (row.parent.name == "thead"
                      or bool(row_cells) and all(c.name == "th" for c in row_cells))
            made = []
            for cell in row_cells:
                self.anchor(cell)
                rich = RichText()
                self.cell(cell, rich, frozenset({STRONG})
                          if cell.name == "th" and not header else frozenset())
                span = _attr(cell, "colspan")
                made.append((rich, min(int(span), 50) if span.isdigit() and int(span) else 1))
            out.append((header, made))
        block = make_table(out)
        if block:
            self.blocks.append(block)
        self.blocks += self.late
        self.late = []

    def cell(self, el: Tag, rich: RichText, marks: frozenset) -> None:
        for child in el.children:
            if isinstance(child, PreformattedString):
                continue
            if isinstance(child, NavigableString):
                rich.add(str(child), marks)
                continue
            if not isinstance(child, Tag) or child.name in _SKIP:
                continue
            style = self.styles.of(child)
            if style.get("display") == "none":
                continue
            if child.name in ("img", "image"):
                self.buf.add("x")  # so the picture waits until after the table
                self.picture(child)
                self.buf = RichText()
                continue
            if child.name == "br" or (child.name in _BLOCKS and rich):
                rich.newline()
            self.cell(child, rich, self.styled(child, child.name, style,
                                               _types(child), marks))


# -- the book ----------------------------------------------------------------


def _words(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text).strip().casefold()


def _chapters(reader: _Reader, toc: list[tuple[str, int, str, str]]) -> list[Chapter]:
    blocks = reader.blocks
    out: list[Chapter] = []
    for title, level, name, fragment in toc:
        at = reader.anchors.get((name, fragment), reader.anchors.get((name, "")))
        if at is None or at >= len(blocks):
            continue
        # Entries often point at a wrapper just above the heading they name.
        # Many books also style headings as plain paragraphs; the table of
        # contents is what gives them away.
        for b in blocks[at:at + 4]:
            if b.kind in (PARAGRAPH, QUOTE) and _words(b.text) and (
                    _words(b.text) == _words(title)):
                b.kind, b.level = HEADING, min(level + 1, 3)
                b.marks = [m for m in b.marks if m[2] != STRONG]
                break
        if out and out[-1].block == at and out[-1].title == title:
            continue
        out.append(Chapter(title, level, at))
    out.sort(key=lambda c: c.block)
    return out


class EpubFile:
    """An open book: read it once, then fetch its pictures as they are shown."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._package = _Package(self.path)
        self._opening_picture = ""

    def article(self) -> Article:
        book = self._package
        reader = _Reader(book)
        for name in book.spine:
            # The contents page itself is what the chapter menu is for.
            if name != book.nav:
                reader.page(name)
        blocks = reader.blocks
        self._opening_picture = blocks[0].image if blocks else ""
        if not any(b.spans for b in blocks):
            raise NoTextError(f"No extractable text in {self.path.name}")
        chapters = _chapters(reader, book.toc)
        promote_bold_lines(blocks)
        link_notes(blocks)
        rejoin(blocks)
        if len(chapters) < 2:
            chapters = chapters_from_headings(blocks)
        return Article(title=book.title or self.path.stem, source=self.path.name,
                       kind="epub", blocks=_number(blocks), author=book.author,
                       chapters=chapters)

    def cover(self) -> tuple[bytes, str] | None:
        """The cover as (image, file name): the one the book names, or a
        picture on its opening page."""
        name = self._package.cover or self._opening_picture
        data = self._package.read(name) if name else None
        return (data, name) if data else None

    def asset(self, name: str) -> tuple[bytes, str]:
        kind = image_type(name)
        data = self._package.read(name) if kind else None
        if data is None:
            raise ValueError("No such image in this document")
        return data, kind

    def close(self) -> None:
        self._package.zip.close()


def extract_epub(path: Path) -> str:
    """The book as plain text."""
    book = EpubFile(path)
    try:
        return "\n\n".join(b.text for b in book.article().blocks if b.text)
    finally:
        book.close()
