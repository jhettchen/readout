"""PDF structure: paragraphs, page furniture, and where sentences sit."""

from __future__ import annotations

import pymupdf
import pytest

from readout.pdf_structured import PdfFile
from readout.sources import NoTextError, SourceError

PROSE = ("The first sentence is long enough to wrap over more than one line of "
         "the column. The second one follows it directly. ")


def build(path, draw, pages=1, rotate=0):
    """draw(page, n) puts content on each page."""
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        draw(page, n)
        if rotate:
            page.set_rotation(rotate)
    doc.save(str(path))
    doc.close()
    return PdfFile(path)


def lines(page, x, y, rows, size=11, step=14, font="helv"):
    for i, row in enumerate(rows):
        page.insert_text((x, y + i * step), row, fontsize=size, fontname=font)


def texts(article):
    return [s.text for s in article.sentences]


def test_wrapped_lines_form_one_paragraph(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: p.insert_textbox(
        (72, 100, 300, 400), PROSE, fontsize=11)).article()
    assert len(a.blocks) == 1
    assert texts(a) == [s.strip() + "." for s in PROSE.strip().split(".")[:2]]


def test_rects_cover_the_words_of_the_sentence(tmp_path):
    pdf = build(tmp_path / "a.pdf", lambda p, n: p.insert_textbox(
        (72, 100, 300, 400), PROSE, fontsize=11))
    first = pdf.article().sentences[0]
    assert len(first.rects) > 1  # one box per printed line
    found = " ".join(pdf.doc[0].get_textbox(pymupdf.Rect(r[1:])).strip()
                     for r in first.rects)
    assert found.startswith("The first sentence is long")
    assert "wrap over" in " ".join(found.split())


def test_first_line_indent_starts_a_paragraph(tmp_path):
    def draw(p, n):
        lines(p, 72, 100, ["Opening line of the first paragraph here,",
                           "which then comes to its end on this line."])
        lines(p, 92, 128, ["An indented line begins the second one,"])
        lines(p, 72, 142, ["and it carries on back at the margin."])
    a = build(tmp_path / "a.pdf", draw).article()
    assert [b.text.split()[0] for b in a.blocks] == ["Opening", "An"]


def test_sentence_continues_across_columns_and_pages(tmp_path):
    def draw(p, n):
        if n == 0:
            lines(p, 72, 300, ["A sentence starts in the left column of",
                               "this page and it carries on into the"])
            lines(p, 320, 100, ["right column, where it then runs off the",
                                "bottom of the page and lands on the"])
        else:
            lines(p, 72, 100, ["next one before it stops."])
    a = build(tmp_path / "a.pdf", draw, pages=2).article()
    assert len(a.sentences) == 1
    assert a.sentences[0].text.endswith("lands on the next one before it stops.")
    assert {r[0] for r in a.sentences[0].rects} == {0, 1}


def test_footnote_does_not_split_a_sentence(tmp_path):
    def draw(p, n):
        if n == 0:
            lines(p, 72, 100, ["Body text runs to the bottom of the page and",
                               "is then cut off in the middle by the"])
            lines(p, 72, 740, ["1 A note in small type at the foot."], size=8)
        else:
            lines(p, 72, 100, ["American edition of the book."])
    a = build(tmp_path / "a.pdf", draw, pages=2).article()
    assert any(t.endswith("cut off in the middle by the American edition of the book.")
               for t in texts(a))


def test_line_end_hyphens_are_rejoined(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [
        "The typesetter broke this exam-",
        "ple across lines, but a well-known word",
        "keeps its hyphen, so it is still well-",
        "known here."])).article()
    assert "this example across" in a.blocks[0].text
    assert "still well-known here" in a.blocks[0].text


def test_headers_footers_and_page_numbers_are_not_read(tmp_path):
    def draw(p, n):
        lines(p, 72, 40, [f"Journal of Tests, page {n + 7}"], size=9)
        lines(p, 72, 200, [f"Body of page {'abcd'[n]} goes here."])
        lines(p, 300, 810, [str(n + 7)], size=9)
    a = build(tmp_path / "a.pdf", draw, pages=4).article()
    assert texts(a) == [f"Body of page {c} goes here." for c in "abcd"]


def test_large_headings_in_the_margin_are_kept(tmp_path):
    """Chapter titles open pages at a fixed height too; they are not headers."""
    def draw(p, n):
        lines(p, 72, 70, [f"Section {n + 1}"], size=22)
        lines(p, 72, 200, ["Some body text for this section, and a bit more."])
    a = build(tmp_path / "a.pdf", draw, pages=4).article()
    assert [b.text for b in a.blocks if b.kind == "heading"] == [
        f"Section {n}" for n in range(1, 5)]


def test_bullets_become_list_items_without_the_bullet(tmp_path):
    def draw(p, n):
        lines(p, 72, 100, ["A few points follow in this list, set as bullets:"])
        for i, t in enumerate(["first point", "second point"]):
            p.insert_text((80, 130 + 16 * i), "\u2022", fontsize=11, fontname="helv")
            p.insert_text((96, 130 + 16 * i), t, fontsize=11)
    a = build(tmp_path / "a.pdf", draw).article()
    assert [b.text for b in a.blocks if b.kind == "list_item"] == [
        "first point", "second point"]


def test_list_number_is_read_with_its_entry(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(
        p, 72, 100, ["1. Reads its input from a file."])).article()
    assert texts(a) == ["1. Reads its input from a file."]


def test_sideways_text_is_skipped(tmp_path):
    def draw(p, n):
        p.insert_text((30, 500), "arXiv stamp in the margin", fontsize=11, rotate=90)
        lines(p, 72, 100, ["Upright text is what gets read."])
    assert texts(build(tmp_path / "a.pdf", draw).article()) == [
        "Upright text is what gets read."]


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_rects_follow_a_rotated_page(tmp_path, turn):
    """Boxes are placed on the page as displayed, not as stored."""
    # Counter-rotate the text so it reads upright once the page is turned.
    spots = {90: (300, 700), 180: (400, 700), 270: (300, 100)}
    pdf = build(tmp_path / "a.pdf", lambda p, n: p.insert_text(
        spots[turn], "Turned upright.", fontsize=14, rotate=turn), rotate=turn)
    a = pdf.article()
    w, h = a.pages[0]
    n, x0, y0, x1, y1 = a.sentences[0].rects[0]
    assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h
    assert x1 - x0 > 3 * (y1 - y0)
    # The ink on the rendered page is inside the box.
    pix = pdf.doc[0].get_pixmap()
    dark = [(x, y) for x in range(pix.width) for y in range(pix.height)
            if pix.pixel(x, y)[0] < 100]
    assert dark and all(x0 - 2 <= x <= x1 + 2 and y0 - 2 <= y <= y1 + 2 for x, y in dark)


def test_scanned_pdf_is_reported(tmp_path):
    with pytest.raises(NoTextError, match="no selectable text"):
        build(tmp_path / "a.pdf", lambda p, n: None).article()


def test_missing_file_is_reported(tmp_path):
    with pytest.raises(SourceError, match="File not found"):
        PdfFile(tmp_path / "nope.pdf")


def test_render_honours_width_and_caps_it(tmp_path):
    pdf = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, ["Hi there."]))
    image, kind = pdf.render(0, 900)
    assert kind == "image/png" and pymupdf.Pixmap(image).width == 900
    assert pymupdf.Pixmap(pdf.render(0, 99999)[0]).width == PdfFile.MAX_WIDTH
    with pytest.raises(ValueError, match="No page"):
        pdf.render(5, 900)


def test_outline_gives_titles_levels_and_places(tmp_path):
    doc = pymupdf.open()
    for n in range(3):
        doc.new_page().insert_text((72, 300), f"Heading {n}. Some text here.")
    at = pymupdf.Point(72, 288)
    doc.set_toc([
        [1, "One", 1],
        [2, "Two\r\n  and more", 2, {"kind": pymupdf.LINK_GOTO, "to": at}],
        [1, "Elsewhere", -1, {"kind": pymupdf.LINK_URI, "uri": "https://example.com"}],
        [1, "  ", 2],
        [1, "Three", 3],
    ], collapse=0)
    doc.save(str(tmp_path / "o.pdf"))
    marks = PdfFile(tmp_path / "o.pdf").article().outline
    assert [(m.title, m.level, m.page) for m in marks] == [
        ("One", 0, 0), ("Two and more", 1, 1), ("Three", 0, 2)]
    assert marks[1].y == pytest.approx(288, abs=1)


def test_no_outline_is_an_empty_one(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, ["Hello there."])).article()
    assert a.outline == []
