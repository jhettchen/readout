"""Word (.docx): paragraphs, lists, tables and pictures in document order.

python-docx opens the file and resolves styles, but its own view of a
document skips too much to read from: text inside content controls, tracked
insertions and text boxes is simply absent from ``paragraph.text``. So the
body is walked as XML, with the library used for what it does well.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from . import NoTextError, SourceError
from .epub import roman
from ..article import (CAPTION, CODE, HEADING, IMAGE, LIST_ITEM, PARAGRAPH,
                       QUOTE, TABLE, Article, Block, _number)
from ..richtext import (EM, STRIKE, STRONG, SUB, SUP, RichText,
                        chapters_from_headings, image_size, image_type,
                        make_block, make_table, promote_bold_lines)

_EMU_PER_PIXEL = 9525
_VML_IMAGE = "{urn:schemas-microsoft-com:vml}imagedata"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_TXBX = qn("w:txbxContent")
# Containers whose text belongs to the paragraph around them.
_INLINE = {qn(t) for t in ("w:hyperlink", "w:ins", "w:moveTo", "w:smartTag",
                           "w:sdt", "w:sdtContent", "w:fldSimple", "w:customXml")}


def _on(parent, tag: str) -> bool:
    """A Word on/off property: present means on unless it says otherwise."""
    el = parent.find(qn(tag)) if parent is not None else None
    return el is not None and el.get(qn("w:val")) not in ("0", "false", "off", "none")


def _val(parent, path: str) -> str | None:
    for step in path.split("/"):
        parent = parent.find(qn(step)) if parent is not None else None
    return parent.get(qn("w:val")) if parent is not None else None


def _alpha(n: int) -> str:
    # Word runs a..z, then aa, bb, cc.
    return chr(97 + (n - 1) % 26) * ((n - 1) // 26 + 1)


_FORMATS = {
    "decimal": str,
    "decimalZero": lambda n: f"{n:02d}",
    "lowerLetter": _alpha,
    "upperLetter": lambda n: _alpha(n).upper(),
    "lowerRoman": lambda n: roman(n).lower(),
    "upperRoman": roman,
}


class _Numbering:
    """List labels, which Word computes when it draws and never stores."""

    def __init__(self, document) -> None:
        self._levels: dict[str, dict[int, tuple[str, str, int]]] = {}
        self._abstract: dict[str, str] = {}
        self._counts: dict[str, dict[int, int]] = defaultdict(dict)
        try:
            root = document.part.numbering_part.element
        except (KeyError, NotImplementedError):
            return  # no lists in this document
        abstract = {}
        for a in root.findall(qn("w:abstractNum")):
            abstract[a.get(qn("w:abstractNumId"))] = {
                int(lvl.get(qn("w:ilvl"))): self._level(lvl)
                for lvl in a.findall(qn("w:lvl"))}
        for num in root.findall(qn("w:num")):
            num_id = num.get(qn("w:numId"))
            base = _val(num, "w:abstractNumId") or ""
            levels = dict(abstract.get(base, {}))
            restarts = False
            for over in num.findall(qn("w:lvlOverride")):
                i = int(over.get(qn("w:ilvl")))
                lvl = over.find(qn("w:lvl"))
                if lvl is not None:
                    levels[i] = self._level(lvl)
                start = _val(over, "w:startOverride")
                if start is not None and i in levels:
                    levels[i] = (*levels[i][:2], int(start))
                    restarts = True
            self._levels[num_id] = levels
            # Lists cut from one definition share a count unless told to restart.
            self._abstract[num_id] = num_id if restarts else f"abstract {base}"

    @staticmethod
    def _level(lvl) -> tuple[str, str, int]:
        return (_val(lvl, "w:numFmt") or "decimal", _val(lvl, "w:lvlText") or "",
                int(_val(lvl, "w:start") or 1))

    def next(self, num_id: str, level: int) -> str | None:
        """The label for the next item, or None if this is not a list."""
        levels = self._levels.get(num_id, {})
        if level not in levels:
            return None
        fmt, pattern, start = levels[level]
        if fmt == "bullet":
            return "\u2022"
        if fmt == "none":
            return ""
        counts = self._counts[self._abstract[num_id]]
        counts[level] = counts.get(level, start - 1) + 1
        for deeper in [k for k in counts if k > level]:
            del counts[deeper]

        def number(m: re.Match) -> str:
            i = int(m[1]) - 1
            f, _, first = levels.get(i, ("decimal", "", 1))
            return _FORMATS.get(f, str)(max(counts.get(i, first), 1))

        return re.sub(r"%(\d)", number, pattern).strip()


class _Reader:
    def __init__(self, document) -> None:
        self.document = document
        self.numbering = _Numbering(document)
        self.blocks: list[Block] = []
        self.assets: dict[str, tuple[bytes, str]] = {}

    # -- structure -----------------------------------------------------

    def body(self, parent) -> None:
        for el in parent:
            if el.tag == qn("w:p"):
                self.paragraph(el)
            elif el.tag == qn("w:tbl"):
                self.table(el)
            elif el.tag == qn("w:sdt"):
                gallery = el.find(f"{qn('w:sdtPr')}/{qn('w:docPartObj')}/{qn('w:docPartGallery')}")
                if gallery is not None and gallery.get(qn("w:val")) == "Table of Contents":
                    continue  # the chapter menu does this job
                content = el.find(qn("w:sdtContent"))
                if content is not None:
                    self.body(content)
            elif el.tag in (qn("w:ins"), qn("w:moveTo"), qn("w:customXml")):
                self.body(el)

    def styles_of(self, p: Paragraph):
        style = p.style
        while style is not None:
            yield style
            style = style.base_style

    def paragraph(self, el) -> None:
        p = Paragraph(el, self.document._body)
        styles = list(self.styles_of(p))
        names = [(s.name or "").lower() for s in styles]
        if any(re.match(r"toc \d|table of figures", n) for n in names):
            return

        rich, extra = RichText(), []
        self.inline(el, rich, extra, p)

        kind, level = PARAGRAPH, 0
        heading = self.heading_level(el, styles, names)
        if heading:
            kind, level = HEADING, heading
        elif "caption" in names or "subtitle" in names:
            kind = CAPTION
        elif any(n in ("quote", "intense quote", "block text") for n in names):
            kind = QUOTE
        elif any(n in ("html preformatted", "macro text", "plain text code") for n in names):
            kind = CODE

        marker = None
        num_id, depth = self.numbered(el, styles)
        if num_id and rich:
            marker = self.numbering.next(num_id, depth)
            if marker is not None:
                if kind == HEADING:
                    if marker and marker != "\u2022":
                        rich = self.prefixed(marker, el, p)
                    marker = None
                else:
                    kind, level = LIST_ITEM, depth + 1
        if marker is None and kind == PARAGRAPH and any(n.startswith("list bullet") for n in names):
            kind, level, marker = LIST_ITEM, 1, "\u2022"

        jc = _val(el, "w:pPr/w:jc") or next(
            (v for s in styles if (v := _val(s.element, "w:pPr/w:jc"))), None)
        block = make_block(kind, rich, level=level, marker=marker,
                           align="center" if jc == "center" else "")
        if block:
            # Items without a label sit in the list but show none.
            self.blocks.append(block)
        for thing in extra:
            if isinstance(thing, Block):
                self.blocks.append(thing)
            else:
                self.body(thing)  # a text box anchored to this paragraph

    def prefixed(self, marker: str, el, p: Paragraph) -> RichText:
        """A numbered heading, with its number as part of the text: "2.1 Scope"."""
        rich = RichText()
        rich.add(marker + " ")
        self.inline(el, rich, [], p)
        return rich

    @staticmethod
    def heading_level(el, styles, names) -> int:
        # The outline level is what Word's own navigation pane goes by, and
        # unlike the style's name it does not change with the language.
        own = _val(el, "w:pPr/w:outlineLvl")
        for value in (own, *(_val(s.element, "w:pPr/w:outlineLvl") for s in styles)):
            if value is not None:
                return int(value) + 1 if int(value) < 9 else 0
        for n in names:
            if m := re.match(r"heading (\d)", n):
                return int(m[1])
            if n == "title":
                return 1
        return 0

    @staticmethod
    def numbered(el, styles) -> tuple[str, int]:
        num_id = level = None
        for source in (el, *(s.element for s in styles)):
            if num_id is None:
                num_id = _val(source, "w:pPr/w:numPr/w:numId")
            if level is None:
                level = _val(source, "w:pPr/w:numPr/w:ilvl")
        # Zero is how a paragraph opts out of its style's numbering.
        return ("" if num_id in (None, "0") else num_id), int(level or 0)

    # -- text ----------------------------------------------------------

    def bold_style(self, p: Paragraph) -> bool:
        """Whether a cell's paragraph style is bold, as "Table Heading" is."""
        for style in self.styles_of(p):
            rpr = style.element.find(qn("w:rPr"))
            if rpr is not None and rpr.find(qn("w:b")) is not None:
                return _on(rpr, "w:b")
        return False

    def inline(self, parent, rich: RichText, extra: list, p, bold: bool = False) -> None:
        """Text of a paragraph into rich; pictures and text boxes into extra."""
        for el in parent:
            if el.tag == qn("w:r"):
                self.run(el, rich, extra, p, bold)
            elif el.tag in _INLINE:
                self.inline(el, rich, extra, p, bold)

    def run(self, el, rich: RichText, extra: list, p, bold: bool = False) -> None:
        props = el.find(qn("w:rPr"))
        if _on(props, "w:vanish"):
            return
        marks = self.marks(el, props, p)
        if bold and (props is None or props.find(qn("w:b")) is None):
            marks |= {STRONG}
        for child in el:
            tag = child.tag
            if tag == qn("w:t"):
                rich.add(child.text or "", marks)
            elif tag == qn("w:tab"):
                rich.add(" ", marks)
            elif tag == qn("w:noBreakHyphen"):
                rich.add("-", marks)
            elif tag == qn("w:cr") or (tag == qn("w:br")
                                       and child.get(qn("w:type")) in (None, "textWrapping")):
                rich.newline()
            elif tag in (qn("w:drawing"), qn("w:pict"), qn("w:object")):
                self.drawing(child, extra)
            elif tag == _MC + "AlternateContent":
                # The same picture twice, for new and old versions of Word.
                choice = child.find(_MC + "Choice")
                if choice is not None:
                    self.drawing(choice, extra)

    def marks(self, el, props, p) -> frozenset:
        style = None
        if props is not None and props.find(qn("w:rStyle")) is not None:
            style = Run(el, p).style

        def on(tag: str) -> bool:
            if props is not None and props.find(qn(tag)) is not None:
                return _on(props, tag)
            s = style
            while s is not None:
                rpr = s.element.find(qn("w:rPr"))
                if rpr is not None and rpr.find(qn(tag)) is not None:
                    return _on(rpr, tag)
                s = s.base_style
            return False

        out = {name for tag, name in (("w:b", STRONG), ("w:i", EM), ("w:strike", STRIKE))
               if on(tag)}
        raised = _val(props, "w:vertAlign")
        if raised in ("superscript", "subscript"):
            out.add(SUP if raised == "superscript" else SUB)
        elif (shift := _val(props, "w:position")) and shift.lstrip("-").isdigit() and int(shift):
            out.add(SUP if int(shift) > 0 else SUB)  # how LibreOffice writes it
        return frozenset(out)

    # -- pictures and tables -------------------------------------------

    def drawing(self, el, extra: list) -> None:
        boxes = [b for b in el.iter(_TXBX)
                 if not any(a.tag == _TXBX for a in b.iterancestors() if a is not el)]
        extra += boxes
        inside = {id(x) for b in boxes for x in b.iter()}
        described = next(iter(el.iter(qn("wp:docPr"))), None)
        alt = (described.get("descr") or "") if described is not None else ""
        extent = next(iter(el.iter(qn("wp:extent"))), None)
        pictures = [x for x in el.iter(qn("a:blip"), _VML_IMAGE) if id(x) not in inside]
        for blip in pictures:
            rel = blip.get(qn("r:embed")) or blip.get(qn("r:id"))
            part = self.document.part.related_parts.get(rel) if rel else None
            if part is None:
                continue
            name = str(part.partname).lstrip("/")
            kind = image_type(name)
            if kind is None:
                continue  # EMF and WMF: Windows drawing formats
            self.assets[name] = (part.blob, kind)
            # Word stores a photograph whole and shows it small.
            if extent is not None and len(pictures) == 1:
                w, h = (round(int(extent.get(k) or 0) / _EMU_PER_PIXEL) for k in ("cx", "cy"))
            else:
                w, h = image_size(part.blob)
            extra.append(Block(kind=IMAGE, text="", image=name, alt=" ".join(alt.split()),
                               width=w, height=h))

    def table(self, el) -> None:
        rows = [r for r in el.iter(qn("w:tr"))
                if next(a for a in r.iterancestors() if a.tag == qn("w:tbl")) is el]
        cells = [[c for c in r.iter(qn("w:tc"))
                  if next(a for a in c.iterancestors() if a.tag == qn("w:tr")) is r]
                 for r in rows]
        # A one-column table is a box drawn around text.
        if max(map(len, cells), default=0) < 2:
            for row in cells:
                for cell in row:
                    self.body(cell)
            return

        extra: list = []
        out = []
        for row, row_cells in zip(rows, cells):
            made = []
            for cell in row_cells:
                rich = RichText()
                merged = cell.find(f"{qn('w:tcPr')}/{qn('w:vMerge')}")
                # The lower part of a merged cell repeats nothing.
                if merged is None or merged.get(qn("w:val")) == "restart":
                    for p in cell.iter(qn("w:p")):
                        if any(a.tag == _TXBX for a in p.iterancestors()):
                            continue
                        if rich:
                            rich.newline()
                        para = Paragraph(p, self.document._body)
                        self.inline(p, rich, extra, para, self.bold_style(para))
                span = _val(cell, "w:tcPr/w:gridSpan")
                made.append((rich, int(span or 1)))
            out.append((_on(row.find(qn("w:trPr")), "w:tblHeader"), made))
        block = make_table(out)
        if block:
            self.blocks.append(block)
        for thing in extra:
            if isinstance(thing, Block):
                self.blocks.append(thing)
            else:
                self.body(thing)


class DocxFile:
    """A Word document, read once, holding its pictures for the page."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        if not self.path.exists():
            raise SourceError(f"File not found: {self.path}")
        try:
            self._document = docx.Document(str(self.path))
        except Exception as e:  # noqa: BLE001 - surface a clean message to the UI
            raise SourceError(f"Could not open DOCX: {e}") from e
        self._assets: dict[str, tuple[bytes, str]] = {}

    def article(self) -> Article:
        reader = _Reader(self._document)
        reader.body(self._document.element.body)
        self._assets = reader.assets
        blocks = reader.blocks
        promote_bold_lines(blocks)
        if not any(b.spans for b in blocks):
            raise NoTextError(f"No extractable text in {self.path.name}")
        return Article(title=self.path.stem, source=self.path.name, kind="docx",
                       blocks=_number(blocks), chapters=chapters_from_headings(blocks))

    def asset(self, name: str) -> tuple[bytes, str]:
        if name not in self._assets:
            raise ValueError("No such image in this document")
        return self._assets[name]

    def cover(self) -> None:
        """Word documents have no cover; the library draws one from the title."""
        return None

    def close(self) -> None:
        self._assets = {}


def extract_docx(path: Path) -> str:
    """The document as plain text, with table cells separated by tabs."""
    parts = []
    try:
        blocks = DocxFile(path).article().blocks
    except NoTextError:
        return ""
    for b in blocks:
        if b.kind == TABLE:
            parts += ["\t".join(b.text[x:y] for x, y, _ in row["cells"]) for row in b.rows]
        elif b.text:
            parts.append(b.text)
    return "\n".join(parts)
