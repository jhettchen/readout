"""EPUB extraction, including the spine-order guarantee."""

from __future__ import annotations

import pytest
from ebooklib import epub

from readout.sources import SourceError, from_file
from readout.sources.epub import extract_epub


def _chapter(file_name: str, title: str, body: str):
    c = epub.EpubHtml(title=title, file_name=file_name, lang="en")
    c.content = f"<html><body><h1>{title}</h1><p>{body}</p></body></html>"
    return c


def _make_epub(path, chapters, spine_order=None):
    book = epub.EpubBook()
    book.set_identifier("test-id")
    book.set_title("Test Book")
    book.set_language("en")
    for c in chapters:
        book.add_item(c)
    book.spine = list(spine_order if spine_order is not None else chapters)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(path), book)
    return path


def test_extracts_chapter_text(tmp_path):
    ch = _chapter("c1.xhtml", "Chapter One", "The opening paragraph.")
    p = _make_epub(tmp_path / "book.epub", [ch])
    text = extract_epub(p)
    assert "Chapter One" in text
    assert "The opening paragraph." in text


def test_reads_chapters_in_spine_order(tmp_path):
    """Spine order is reading order, which need not match insertion order."""
    first = _chapter("a.xhtml", "Alpha", "alpha body")
    second = _chapter("b.xhtml", "Beta", "beta body")
    third = _chapter("c.xhtml", "Gamma", "gamma body")
    # Inserted alphabetically, but the spine says gamma, alpha, beta.
    p = _make_epub(
        tmp_path / "ordered.epub",
        [first, second, third],
        spine_order=[third, first, second],
    )
    text = extract_epub(p)
    assert text.index("gamma body") < text.index("alpha body") < text.index("beta body")


def test_html_tags_are_stripped(tmp_path):
    ch = _chapter("c1.xhtml", "Title", "body text")
    p = _make_epub(tmp_path / "tags.epub", [ch])
    text = extract_epub(p)
    assert "<p>" not in text and "<html>" not in text


def test_corrupt_file_raises_sourceerror(tmp_path):
    p = tmp_path / "broken.epub"
    p.write_bytes(b"not an epub")
    with pytest.raises(SourceError, match="Could not open EPUB"):
        extract_epub(p)


def test_from_file_routes_epub(tmp_path):
    ch = _chapter("c1.xhtml", "Chapter", "content here")
    p = _make_epub(tmp_path / "novel.epub", [ch])
    doc = from_file(p)
    assert doc.kind == "epub"
    assert doc.title == "novel"
