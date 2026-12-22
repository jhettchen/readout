"""Styled runs to blocks: the part the EPUB and Word readers share."""

from __future__ import annotations

import struct

import pytest

from readout.article import CODE, NOTE, PARAGRAPH, LIST_ITEM, Block
from readout.richtext import (EM, NOTEREF, STRONG, SUP, RichText, image_size,
                              make_block, make_table, promote_bold_lines)


def rich(*runs):
    r = RichText()
    for run in runs:
        r.newline() if run is None else r.add(run) if isinstance(run, str) else r.add(
            run[0], frozenset(run[1:]))
    return r


def said(block):
    return [s.text for s in block.spans]


def test_whitespace_collapses_across_runs():
    b = make_block(PARAGRAPH, rich("  One \n", ("  two ", EM), " three.  "))
    assert b.text == "One two three."
    assert [b.text[a:z] for a, z, _ in b.marks] == ["two"]


def test_adjacent_runs_of_one_style_are_one_mark():
    b = make_block(PARAGRAPH, rich(("bo", STRONG), ("ld", STRONG), " word."))
    assert b.marks == [[0, 4, STRONG]]


def test_soft_hyphens_and_zero_width_characters_go():
    assert make_block(PARAGRAPH, rich("exam\u00adple\u200b here.")).text == "example here."


def test_note_reference_is_shown_but_not_spoken():
    b = make_block(PARAGRAPH, rich("It was so.", ("4", SUP, NOTEREF), " Then more."))
    assert b.text == "It was so.4 Then more."
    assert said(b) == ["It was so.", "Then more."]
    assert [b.text[s.start:s.end] for s in b.spans] == ["It was so.", "Then more."]


def test_line_breaks_are_kept_on_the_page_and_paused_in_speech():
    b = make_block(PARAGRAPH, rich("Chapter 1", None, "The Start"))
    assert b.text == "Chapter 1\nThe Start"
    assert said(b) == ["Chapter 1, The Start"]


def test_scene_break_is_not_spoken():
    b = make_block(PARAGRAPH, rich("* * *"))
    assert b.text == "* * *" and b.spans == []


def test_footnote_is_shown_but_not_spoken():
    assert make_block(NOTE, rich("1. A note.")).spans == []


def test_code_keeps_its_layout():
    r = RichText(preserve=True)
    r.add("\nif x:\n    go()\n")
    assert make_block(CODE, r).text.strip("\n") == "if x:\n    go()"


@pytest.mark.parametrize("marker, first", [
    ("3.", "3. Go."), ("\u2022", "Go."), ("iv.", "Go."), ("", "Go.")])
def test_only_numbers_are_read_out(marker, first):
    assert said(make_block(LIST_ITEM, rich("Go. Now."), marker=marker))[0] == first


def test_table_row_is_one_sentence_over_its_cells():
    t = make_table([(True, [(rich("Item"), 1), (rich("Count"), 1)]),
                    (False, [(rich("Rope"), 1), (rich("12"), 1)]),
                    (False, [(rich(), 1), (rich("3"), 1)])])
    assert said(t) == ["Item, Count", "Rope, 12", "3"]
    assert [[t.text[a:b] for a, b, _ in r["cells"]] for r in t.rows] == [
        ["Item", "Count"], ["Rope", "12"], ["", "3"]]
    for s in t.spans:
        assert t.text[s.start:s.end] == s.text


def test_table_cells_of_prose_are_read_separately():
    t = make_table([(False, [(rich("One thing. Another thing."), 1), (rich("Yes."), 1)])])
    assert said(t) == ["One thing.", "Another thing.", "Yes."]


def test_bold_first_row_is_a_header():
    t = make_table([(False, [(rich(("Item", STRONG)), 1), (rich(("No.", STRONG)), 1)]),
                    (False, [(rich("Rope"), 1), (rich("12"), 1)])])
    assert [r["header"] for r in t.rows] == [True, False]


def test_bold_line_becomes_a_heading_but_bold_sentence_does_not():
    blocks = [make_block(PARAGRAPH, rich((t, STRONG))) for t in ("Scope of work", "Stop here.")]
    promote_bold_lines(blocks)
    assert [b.kind for b in blocks] == ["heading", "paragraph"]


def test_image_sizes_come_from_headers():
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 40, 30)
    jpeg = (b"\xff\xd8\xff\xe0\x00\x04ab"
            b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 30, 40) + b"\0" * 9)
    assert image_size(png) == image_size(jpeg) == (40, 30)
    assert image_size(b"GIF89a" + struct.pack("<HH", 40, 30)) == (40, 30)
    assert image_size(b"nonsense") == image_size(b"\x89PNG\r\n\x1a\n") == (0, 0)
