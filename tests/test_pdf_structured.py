"""PDF structure: paragraphs, page furniture, and where sentences sit."""

from __future__ import annotations

import pymupdf
import pytest

from readout.pdf_structured import PdfFile, _split_raised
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


# -- footnotes and references ------------------------------------------------


def note_page(p, body, notes):
    """Body lines at 11 points, and notes at 8 at the foot."""
    lines(p, 72, 100, body)
    lines(p, 72, 700, notes, size=8, step=10)


def notes_of(article):
    return [b.text for b in article.blocks if b.kind == "note"]


def test_a_footnote_is_shown_and_not_read(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: note_page(
        p, ["It is never interpreted.1 Even if", "it seems to be, there is more.",
            "The page goes on for a while after that."],
        ["1 A note in small type, which runs", "on to a second line.", "2 Another."])).article()
    assert texts(a) == ["It is never interpreted.", "Even if it seems to be, there is more.",
                        "The page goes on for a while after that."]
    assert notes_of(a) == ["1 A note in small type, which runs on to a second line.",
                           "2 Another."]
    first = a.blocks[0]
    assert [first.text[x:y] for x, y, name in first.marks if name == "noteref"] == ["1"]


def test_small_type_with_no_number_in_the_text_is_read(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: note_page(
        p, ["Body text that has no numbers in it."], ["1 Not a note, for all we know."])).article()
    assert notes_of(a) == []
    assert "Not a note, for all we know." in " ".join(texts(a))


def test_small_type_above_the_text_is_not_a_footnote(tmp_path):
    def draw(p, n):
        lines(p, 72, 100, ["Something was said.1"])
        lines(p, 72, 130, ["1 A row in small type"], size=8)
        lines(p, 72, 160, ["The text goes on below it for a while longer,",
                           "over more than one line, as text will do."])
    assert notes_of(build(tmp_path / "a.pdf", draw).article()) == []


def test_a_long_footnote_ends_on_the_next_page(tmp_path):
    def draw(p, n):
        if n == 0:
            note_page(p, ["The text says so.* It then goes on to the"],
                      ["* This note is too long for its page and"])
        else:
            note_page(p, ["next page and stops there."], ["finishes on the next."])
    a = build(tmp_path / "a.pdf", draw, pages=2).article()
    assert texts(a) == ["The text says so.", "It then goes on to the next page and stops there."]
    assert notes_of(a) == ["* This note is too long for its page and", "finishes on the next."]


def test_the_next_page_joins_on_after_a_numbered_end(tmp_path):
    """"done.1" ends its paragraph, though the line ends in a digit."""
    def draw(p, n):
        if n == 0:
            note_page(p, ["A first paragraph here, which is now done.1"], ["1 A note."])
        else:
            lines(p, 72, 100, ["Another begins on the next page."])
    a = build(tmp_path / "a.pdf", draw, pages=2).article()
    assert texts(a) == ["A first paragraph here, which is now done.",
                        "Another begins on the next page."]


def word(text, *raised):
    box = pymupdf.Rect(0, 0, 10 * len(text), 10)
    return [(t, ref) for t, _, ref in _split_raised(
        text, box, [(n, pymupdf.Rect(10 * at, 0, 10 * (at + len(n)), 5)) for n, at in raised])]


def test_raised_numbers_are_found_in_words():
    assert word("so.1", ("1", 3)) == [("so.1", (3, 4))]
    assert word('so."12,', ("12", 4)) == [('so."12,', (4, 6))]
    assert word("17", ("17", 0)) == [("17", (0, 2))]
    assert word("it.1The", ("1", 3)) == [("it.1", (3, 4)), ("The", None)]


@pytest.mark.parametrize("text", ["km2", "m2", "x2", "102", "E=mc2"])
def test_powers_are_not_footnote_numbers(text):
    assert word(text, ("2", len(text) - 1)) == [(text, None)]


def test_references_are_skipped_and_the_boxes_stay_right(tmp_path):
    pdf = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [
        "The origin I shall discuss later. [Cf. pp.", "494 and 520.] Moreover this (1908) is so."]))
    a = pdf.article()
    assert texts(a) == ["The origin I shall discuss later.", "Moreover this is so."]
    x0, y0, x1, y1 = a.sentences[1].rects[0][1:]
    # A little in from the edges, or it catches the line above as well.
    inside = pymupdf.Rect(x0, y0 + 4, x1, y1 - 4)
    assert pdf.doc[0].get_textbox(inside).strip() == "Moreover this (1908) is so."


def test_a_spaced_ellipsis_does_not_end_a_paragraph(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [
        "The first line runs on . . . and then it is", "followed by another ... which ends."])).article()
    assert len(a.blocks) == 1


def test_contents_entries_stay_apart(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [
        "The First Part . . . . . . . 12", "The Second Part ........ 30", "The Third Part ... 41"])).article()
    assert len(a.blocks) == 3


def test_a_header_seen_once_is_known_by_its_place(tmp_path):
    def draw(p, n):
        lines(p, 72, 40, ["The Book" if n != 9 else "A Short Section"], size=10)
        lines(p, 72, 200, [f"Body of page {'abcdefghijkl'[n]} goes here."])
    a = build(tmp_path / "a.pdf", draw, pages=12).article()
    assert texts(a) == [f"Body of page {c} goes here." for c in "abcdefghijkl"]


def test_a_table_where_a_header_would_be_is_read(tmp_path):
    """Rows at the top of a page, under column titles that repeat."""
    def draw(p, n):
        cells = ("Morning", "Midday", "Night") if n % 2 else (
            f"drug {'abcdefghijklmnopqrst'[n]} 2mg", "none", "half")
        for i, cell in enumerate(cells):
            p.insert_text((72 + 150 * i, 60), cell, fontsize=9)
        lines(p, 72, 200, [f"Body of page {'abcdefghijklmnopqrst'[n]} goes here."])
    said = " ".join(texts(build(tmp_path / "a.pdf", draw, pages=20).article()))
    assert all(f"drug {c} 2mg" in said for c in "acegikmoqs")


@pytest.mark.parametrize("first, second", [
    ("That goes for the passage quoted by Artigues (1884,", "43) as well as for others."),
    ("Speeches are made up in just the same way [see above, pp. 206", "f. and 321.] all along."),
    ("I was prepared to deny that I considered that", "R. was a fool, through and through."),
])
def test_a_line_of_prose_that_looks_like_a_list_entry(tmp_path, first, second):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [first, second])).article()
    assert len(a.blocks) == 1


def test_list_entries_stay_apart_without_punctuation(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: lines(p, 72, 100, [
        "These are the things that you will need", "A. some flour from the shop round the corner",
        "B. some butter out of the big fridge", "C. sugar"])).article()
    assert [b.text[:2] for b in a.blocks] == ["Th", "A.", "B.", "C."]


def test_the_word_count_is_of_what_is_read(tmp_path):
    a = build(tmp_path / "a.pdf", lambda p, n: note_page(
        p, ["Four words are here.1", "And here are five more."], ["1 A note."])).article()
    assert a.word_count == 9
