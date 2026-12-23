"""Styled text to blocks, shared by the EPUB and Word readers.

Both formats come down to the same thing: runs of text, each with some
styling, inside paragraphs, list items and table cells. This turns those runs
into a Block whose text is clean, whose marks say what is bold or italic, and
whose sentences know which stretch of the text they cover.
"""

from __future__ import annotations

import re
import struct

from .article import (CAPTION, CODE, HEADING, LIST_ITEM, NOTE, PARAGRAPH, QUOTE,
                      TABLE, Block, Chapter, Span)
from .references import references, spell_out
from .sentences import split_sentences

STRONG, EM, CODE_MARK, SUP, SUB, STRIKE = "strong", "em", "code", "sup", "sub", "strike"
# A footnote reference: shown as a superscript, never spoken. "It was so.4"
# would otherwise be read as "it was so four".
NOTEREF = "noteref"
MARKS = (STRONG, EM, CODE_MARK, SUP, SUB, STRIKE, NOTEREF)

_SPACE = re.compile(r"\s+")
# Soft hyphens and zero-width characters: invisible on the page, and enough
# to make a voice stumble in the middle of a word.
_INVISIBLE = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")

_MAX_ROW = 300  # characters; a longer table row is read cell by cell


class RichText:
    """Accumulates styled runs, collapsing whitespace the way HTML does."""

    def __init__(self, preserve: bool = False) -> None:
        self.preserve = preserve  # keep whitespace: preformatted text
        self.text = ""
        self.marks: list[list] = []
        self._space: frozenset | None = None  # a pending space, and its styling

    def __bool__(self) -> bool:
        return bool(self.text.strip())

    def add(self, text: str, marks: frozenset = frozenset()) -> None:
        text = _INVISIBLE.sub("", text)
        if not text:
            return
        if self.preserve:
            self._put(text, marks)
            return
        text = _SPACE.sub(" ", text)
        if text[0] == " " and self._space is None:
            self._space = marks
        body = text.strip(" ")
        if not body:
            return
        if self._space is not None:
            if self.text and not self.text.endswith("\n"):
                self._put(" ", self._space & marks)
            self._space = None
        self._put(body, marks)
        if text[-1] == " ":
            self._space = marks

    def newline(self) -> None:
        """A line break the author asked for, as in verse or an address."""
        self._space = None
        if self.text or self.preserve:
            self._put("\n", frozenset())

    def _put(self, text: str, marks: frozenset) -> None:
        start, end = len(self.text), len(self.text) + len(text)
        self.text += text
        for name in marks:
            last = next((m for m in reversed(self.marks) if m[2] == name), None)
            if last and last[1] == start:
                last[1] = end
            else:
                self.marks.append([start, end, name])

    def finish(self) -> tuple[str, list[list]]:
        text = self.text.rstrip()
        if self.preserve:
            text = text.strip("\n") if not text.startswith("\n") else text
        marks = [[a, min(b, len(text)), name] for a, b, name in self.marks
                 if a < len(text)]
        return text, sorted(marks)


# Where references in brackets are skipped. In a table "(250)" is a figure, and
# in a heading a date is part of the title.
_PROSE = (PARAGRAPH, QUOTE, LIST_ITEM, CAPTION)


def _spoken(text: str) -> str:
    """Displayed text as it should be said: line breaks become short pauses."""
    text = re.sub(r"(?<=[^\s.,;:!?…—-])\s*\n\s*", ", ", text.strip())
    return spell_out(" ".join(text.split()))


def _without_refs(text: str, marks: list[list]) -> list[int]:
    """The offsets of the characters left once footnote numbers are out."""
    keep = [True] * len(text)
    for start, end, name in marks:
        if name == NOTEREF:
            keep[start:end] = [False] * (end - start)
    return [i for i, k in enumerate(keep) if k]


def audible(block: Block) -> str:
    """A block's text without its footnote numbers."""
    return "".join(block.text[i] for i in _without_refs(block.text, block.marks))


def _split(parts: list[tuple[str, list[list]]], joins: list[str],
           prose: bool) -> list[tuple[str, dict[int, list[int]]]]:
    """Sentences running through several texts, as (what is said, where).

    The place is {number of the text: [start, end]}: more than one for a
    sentence that starts in one text and finishes in another.
    """
    said: list[str] = []
    where: list[tuple[int, int]] = []  # (text, offset) of every character
    for n, (text, marks) in enumerate(parts):
        kept = _without_refs(text, marks)
        if n:
            while said and said[-1].isspace():
                said.pop(), where.pop()
            if joins[n - 1] == " ":
                said.append(" ")
                where.append(where[-1])
            elif joins[n - 1] == "":  # a word hyphenated over a page end
                said.pop(), where.pop()
            while kept and text[kept[0]].isspace():
                kept.pop(0)
        said += [text[i] for i in kept]
        where += [(n, i) for i in kept]

    whole = "".join(said)
    if prose:
        for start, end in reversed(references(whole)):
            whole = whole[:start] + whole[end:]
            del where[start:end]

    out = []
    for s in split_sentences(whole):
        # Trim to what is really there; a long sentence cut at a comma
        # carries the space after it.
        start, end = s.start, s.end
        while start < end and whole[start].isspace():
            start += 1
        while end > start and whole[end - 1].isspace():
            end -= 1
        # A row of asterisks between scenes is not something to say.
        if not any(c.isalnum() for c in whole[start:end]):
            continue
        place: dict[int, list[int]] = {}
        for n, i in where[start:end]:
            place.setdefault(n, [i, i + 1])[1] = i + 1
        for n in list(place)[:-1]:
            place[n][1] = len(parts[n][0])  # up to the hyphen it was cut at
        out.append((_spoken(whole[start:end]), place))
    return out


def sentences(text: str, marks: list[list]) -> list[Span]:
    """Split a text into sentences, leaving out its footnote numbers."""
    return [Span(0, said, *place[0])
            for said, place in _split([(text, marks)], [], prose=False)]


def spoken_sentences(text: str, marks: list[list],
                     kind: str = PARAGRAPH) -> list[tuple[str, int, int]]:
    """A block's sentences as (what is said, start, end), for a reader that
    makes its own spans."""
    return [(said, *place[0])
            for said, place in _split([(text, marks)], [], prose=kind in _PROSE)]


def voice(blocks: list[Block], joins: list[str] | None = None) -> None:
    """Work out what is said for a paragraph, which may be in several pieces.

    Each sentence belongs to the block it starts in. One that runs on leaves
    the rest of its place in the `carry` of the blocks after.
    """
    for b in blocks:
        b.spans, b.carry = [], []
    prose = blocks[0].kind in _PROSE
    for said, place in _split([(b.text, b.marks) for b in blocks], joins or [], prose):
        first, *rest = place
        blocks[first].spans.append(Span(0, said, *place[first]))
        for n in rest:
            blocks[n].carry = [*place[n], 0]
    # A numbered step is easier to follow by ear with its number.
    marker = blocks[0].marker
    if blocks[0].spans and marker and marker[0].isdigit():
        blocks[0].spans[0].text = f"{marker} {blocks[0].spans[0].text}"


def make_block(kind: str, rich: RichText, *, level: int = 0, align: str = "",
               marker: str | None = None) -> Block | None:
    text, marks = rich.finish()
    if not text.strip():
        return None
    if kind == HEADING:
        # Headings are bold already; marking them so says nothing.
        marks = [m for m in marks if m[2] != STRONG]
    if kind == CODE:
        marks = []
    block = Block(kind=kind, text=text, level=level, marks=marks, align=align,
                  marker=marker)
    if kind != NOTE:
        voice([block])
    return block


def make_table(rows: list[tuple[bool, list[tuple[RichText, int]]]]) -> Block | None:
    """A table from rows of (is header, [(cell, colspan), ...]).

    A row of short cells is read as one sentence, "Revenue, 12, 14", and
    highlighted whole. Cells holding real prose are read on their own.
    """
    text, marks, spans, out = "", [], [], []
    for header, cells in rows:
        done = [(*cell.finish(), colspan) for cell, colspan in cells]
        if not any(t for t, _, _ in done):
            continue
        if not out and all(_all_bold(t, m) for t, m, _ in done if t):
            header = True
        if header:
            done = [(t, [x for x in m if x[2] != STRONG], c) for t, m, c in done]
        if text:
            text += "\n"
        row_start = len(text)
        placed = []
        prose = False
        for cell_text, cell_marks, colspan in done:
            if cell_text and len(text) > row_start:
                text += ", "
            start = len(text)
            text += cell_text
            placed.append([start, len(text), colspan])
            marks += [[a + start, b + start, name] for a, b, name in cell_marks]
            prose = prose or len(split_sentences(cell_text)) > 1
        out.append({"header": header, "cells": placed})

        if prose or len(text) - row_start > _MAX_ROW:
            regions = [(a, b) for a, b, _ in placed]
        else:
            regions = [(row_start, len(text))]
        for a, b in regions:
            inner = [[max(m[0], a) - a, min(m[1], b) - a, m[2]]
                     for m in marks if m[0] < b and m[1] > a]
            found = sentences(text[a:b], inner)
            if len(regions) == 1 and found:
                # One highlight for the row even if a cell reads "approx."
                found = [Span(0, " ".join(s.text for s in found),
                              found[0].start, found[-1].end)]
            for s in found:
                s.start += a
                s.end += a
                spans.append(s)
    if not out:
        return None
    return Block(kind=TABLE, text=text, spans=spans, marks=sorted(marks), rows=out)


def _all_bold(text: str, marks: list[list]) -> bool:
    bold = [m for m in marks if m[2] == STRONG]
    covered = sum(b - a for a, b, _ in bold)
    # Line breaks carry no styling of their own.
    return bool(text) and covered >= len(text) - text.count("\n")


def promote_bold_lines(blocks: list[Block]) -> None:
    """Short lines set entirely in bold are headings whose author never
    used a heading style. Very common in Word, and in converted books."""
    for b in blocks:
        if (b.kind == PARAGRAPH and b.spans and len(b.text) <= 120
                and _all_bold(b.text, b.marks) and b.text[-1] not in ".,:;\u2026"):
            b.kind, b.level = HEADING, 3
            b.marks = [m for m in b.marks if m[2] != STRONG]


def chapters_from_headings(blocks: list[Block]) -> list[Chapter]:
    """A table of contents from the headings, if there are enough to need one."""
    heads = [(i, b) for i, b in enumerate(blocks) if b.kind == HEADING and b.level <= 3]
    if len(heads) < 2:
        return []
    levels = sorted({b.level for _, b in heads})
    return [Chapter(" ".join(b.text.split()), levels.index(b.level), i)
            for i, b in heads]


# -- images ------------------------------------------------------------------

_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "jpe": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
    "svg": "image/svg+xml", "bmp": "image/bmp", "avif": "image/avif",
    "tif": "image/tiff", "tiff": "image/tiff",
}


def image_type(name: str) -> str | None:
    """The media type for a file name, or None if the WebView cannot show it."""
    return _TYPES.get(name.rsplit(".", 1)[-1].lower())


def image_size(data: bytes) -> tuple[int, int]:
    """Pixel size from an image's header, or (0, 0).

    Known up front, a page reserves the right space for each picture and does
    not jump about as they load.
    """
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:4] == b"GIF8":
            return struct.unpack("<HH", data[6:10])
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            form = data[12:16]
            if form == b"VP8X":
                return (int.from_bytes(data[24:27], "little") + 1,
                        int.from_bytes(data[27:30], "little") + 1)
            if form == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if form == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                code = data[i + 1]
                if code == 0xFF:
                    i += 1
                elif code == 0x01 or 0xD0 <= code <= 0xD9:
                    i += 2
                elif 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                else:
                    i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    except struct.error:
        pass
    return 0, 0
