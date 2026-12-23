"""A document as structured blocks of sentences — the sidecar's wire format.

The frontend renders from this and never sees third-party HTML: a fetched page
is parsed into a fixed, tiny vocabulary of block kinds here, so nothing from a
remote site can reach the WebView as markup.

Every sentence carries a stable index. That index is the handle for the whole
player: request audio for sentence 12, highlight sentence 12, click sentence 12
to start reading there.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from typing import Iterator

from .sentences import split_sentences

# Block kinds the frontend knows how to style. Anything unrecognized in a
# source document is rendered as a paragraph rather than passed through.
HEADING = "heading"
PARAGRAPH = "paragraph"
QUOTE = "quote"
LIST_ITEM = "list_item"
CAPTION = "caption"
CODE = "code"
NOTE = "note"  # a footnote: shown where it falls, never read aloud
TABLE = "table"
IMAGE = "image"
RULE = "rule"
KINDS = (HEADING, PARAGRAPH, QUOTE, LIST_ITEM, CAPTION, CODE, NOTE, TABLE,
         IMAGE, RULE)


@dataclass
class Span:
    """One sentence, addressed by index and locatable within its block."""

    index: int  # position in the article's reading order
    text: str  # what is spoken; may leave out parts of the block's text
    start: int  # offset within the block's text
    end: int
    # Where the sentence sits on a paginated source, one box per printed line:
    # [page, x0, y0, x1, y1] in points. Empty for sources without pages.
    rects: list[list[float]] = field(default_factory=list)


@dataclass
class Block:
    kind: str
    text: str
    spans: list[Span] = field(default_factory=list)
    # The end of a sentence that began in an earlier block, with a footnote or
    # a page end in between: [start, end, index of that sentence], or empty.
    carry: list[int] = field(default_factory=list)
    level: int = 0  # heading level, 1-6; for a list item, how deep it nests
    # Inline styling as [start, end, name] over the block's text. The names
    # are richtext.MARKS; the frontend maps each to a tag of its own.
    marks: list[list] = field(default_factory=list)
    align: str = ""  # "center" or ""
    # A list item's own label: "3.", "b)", "\u2022". Empty for a further
    # paragraph of the same item, None when the source does not say.
    marker: str | None = None
    # Tables: one {"header": bool, "cells": [[start, end, colspan], ...]} per
    # row, where the offsets locate each cell in the block's text.
    rows: list[dict] = field(default_factory=list)
    # Images: the id to ask the sidecar for, a description, and the size in
    # CSS pixels (0 when unknown).
    image: str = ""
    alt: str = ""
    width: int = 0
    height: int = 0


@dataclass
class Chapter:
    title: str
    level: int  # nesting in the table of contents, from 0
    block: int  # index of the block it starts at


@dataclass
class OutlineEntry:
    """An entry in a PDF's own outline."""

    title: str
    level: int  # nesting, from 0
    page: int  # from 0
    y: float  # points down that page; 0 for the top


@dataclass
class Article:
    title: str
    source: str
    kind: str  # the source kind: pdf, epub, url, text, ...
    blocks: list[Block] = field(default_factory=list)
    # [width, height] of each page in points, and the handle for fetching page
    # images from the sidecar. Both are empty for sources without pages.
    pages: list[list[float]] = field(default_factory=list)
    doc_id: str = ""  # also the handle for a book's images
    author: str = ""
    chapters: list[Chapter] = field(default_factory=list)
    outline: list[OutlineEntry] = field(default_factory=list)  # PDFs only
    # Its entry in the library and the sentence to resume at. Empty and 0 for
    # pasted text, which is not remembered.
    library_id: str = ""
    resume: int = 0
    heard: bool = False
    finished: bool = False
    bookmarks: list[int] = field(default_factory=list)  # sentence indices

    @property
    def sentences(self) -> list[Span]:
        return [s for b in self.blocks for s in b.spans]

    @property
    def word_count(self) -> int:
        """How many words are read, which leaves out footnotes: the time a
        document takes is worked out from this."""
        return sum(len(s.text.split()) for s in self.sentences)

    def sentence(self, index: int) -> Span | None:
        for b in self.blocks:
            for s in b.spans:
                if s.index == index:
                    return s
        return None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["word_count"] = self.word_count
        d["sentence_count"] = len(self.sentences)
        return d


def _number(blocks: list[Block]) -> list[Block]:
    """Assign reading-order indices across the whole article."""
    n = 0
    for b in blocks:
        if b.carry:
            b.carry[2] = n - 1  # the last sentence of the block it began in
        for s in b.spans:
            s.index = n
            n += 1
    return blocks


def _make_block(kind: str, text: str, level: int = 0, clean: bool = False) -> Block | None:
    if clean:
        text = _REF_MARKER.sub("", text)
    text = " ".join(text.split())
    # Stripping a marker can leave a space before punctuation.
    if clean:
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    if not text:
        return None
    spans = [Span(0, s.text, s.start, s.end) for s in split_sentences(text)]
    if not spans:
        return None
    return Block(kind=kind, text=text, spans=spans, level=level)


def from_text(text: str, source: str, kind: str, title: str = "") -> Article:
    """Build an article from plain text, treating blank lines as breaks.

    Plain-text sources (PDF, DOCX, .txt) carry no structure, so everything
    becomes a paragraph. Inventing headings from short lines was tempting and
    rejected: it mis-fires on line-wrapped prose and poetry.
    """
    blocks: list[Block] = []
    for chunk in text.replace("\r\n", "\n").split("\n\n"):
        b = _make_block(PARAGRAPH, chunk)
        if b:
            blocks.append(b)
    return Article(title=title or source, source=source, kind=kind,
                   blocks=_number(blocks))


_XML_HEADS = {"head": HEADING, "p": PARAGRAPH, "quote": QUOTE, "item": LIST_ITEM}

# Reference markers a reader's eye skips but a voice would read out: "[1]",
# "[12]", "[citation needed]". Stripped from fetched articles only -- in
# pasted text a bracketed number may well be meant.
_REF_MARKER = re.compile(r"\[\s*(?:\d{1,3}|citation needed|note \d+)\s*\]",
                         re.IGNORECASE)


def _all_text(el: ET.Element) -> str:
    """Concatenate an element's text without inserting anything.

    Joining itertext with a space puts one around every inline element, so
    "<a>speech synthesizer</a>," comes out as "speech synthesizer ,". The
    source's own whitespace is already in the text nodes.
    """
    return "".join(t for t in el.itertext() if t)


def from_trafilatura_xml(xml: str, source: str, title: str = "") -> Article:
    """Build an article from trafilatura's XML output.

    Its vocabulary is small and semantic — <head rend="h2">, <p>, <quote>,
    <list><item> — which maps onto our block kinds without having to sanitize
    arbitrary markup.
    """
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        # Fall back to treating it as prose rather than losing the document.
        return from_text(xml, source, "url", title)

    blocks: list[Block] = []
    for el in root.iter():
        kind = _XML_HEADS.get(el.tag)
        if kind is None:
            continue
        level = 0
        if kind is HEADING:
            rend = (el.get("rend") or "h2").lstrip("h")
            level = int(rend) if rend.isdigit() else 2
        b = _make_block(kind, _all_text(el), level, clean=True)
        if b:
            blocks.append(b)

    if not blocks:
        return from_text(_all_text(root), source, "url", title)
    return Article(title=title or source, source=source, kind="url",
                   blocks=_number(blocks))


def from_document(doc) -> Article:
    """Build an article from a sources.Document (plain text)."""
    return from_text(doc.text, source=doc.source, kind=doc.kind, title=doc.title)


def iter_sentences(article: Article) -> Iterator[Span]:
    yield from article.sentences
