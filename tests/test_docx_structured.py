"""Word structure, from real .docx files built with python-docx."""

from __future__ import annotations

import io
import struct
import zlib

import docx
import pytest
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches

from readout.sources.docx import DocxFile


def png():
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return io.BytesIO(b"\x89PNG\r\n\x1a\n"
                      + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 2, 8, 2, 0, 0, 0))
                      + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff" * 12) * 2))
                      + chunk(b"IEND", b""))


def read(tmp_path, d):
    d.save(str(tmp_path / "d.docx"))
    return DocxFile(tmp_path / "d.docx").article()


def shape(a):
    return [(b.kind, b.text) for b in a.blocks]


def test_headings_styles_and_chapters(tmp_path):
    d = docx.Document()
    d.add_heading("Report", 0)
    d.add_paragraph("For the board.", style="Subtitle")
    d.add_heading("Scope", 1)
    p = d.add_paragraph("Some ")
    p.add_run("bold").bold = True
    p.add_run(" and ")
    p.add_run("strong", style="Strong")
    d.add_paragraph("Said so.", style="Quote")
    a = read(tmp_path, d)
    assert [b.kind for b in a.blocks] == ["heading", "caption", "heading", "paragraph", "quote"]
    assert [b.text[x:y] for b in a.blocks[3:4] for x, y, m in b.marks if m == "strong"] == [
        "bold", "strong"]
    assert [c.title for c in a.chapters] == ["Report", "Scope"]


def test_tables_and_pictures_stay_where_they_were(tmp_path):
    """The old reader moved every table to the end."""
    d = docx.Document()
    d.add_paragraph("Before.")
    t = d.add_table(rows=2, cols=2)
    for r, row in enumerate([("Item", "Count"), ("Rope", "12")]):
        for c, text in enumerate(row):
            t.cell(r, c).text = text
    d.add_paragraph("Between.")
    d.add_picture(png(), width=Inches(1))
    d.add_paragraph("After.")
    d.save(str(tmp_path / "d.docx"))
    opened = DocxFile(tmp_path / "d.docx")
    a = opened.article()
    assert [b.kind for b in a.blocks] == ["paragraph", "table", "paragraph", "image", "paragraph"]
    image = a.blocks[3]
    assert (image.width, image.height) == (96, 48)  # as placed, not as stored
    assert opened.asset(image.image)[1] == "image/png"
    with pytest.raises(ValueError):
        opened.asset("word/document.xml")


def test_list_labels_are_worked_out(tmp_path):
    d = docx.Document()
    for t in ("One", "Two"):
        d.add_paragraph(t, style="List Number")
    d.add_paragraph("Dot", style="List Bullet")
    a = read(tmp_path, d)
    assert [(b.kind, b.marker) for b in a.blocks] == [
        ("list_item", "1."), ("list_item", "2."), ("list_item", "\u2022")]


def test_multilevel_numbering_reaches_headings(tmp_path):
    """Contracts number their clauses 1, 1.1, 1.2, and people refer to them."""
    d = docx.Document()
    root = d.part.numbering_part.element
    root.insert(0, parse_xml(
        f'<w:abstractNum {nsdecls("w")} w:abstractNumId="77">'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerRoman"/><w:lvlText w:val="%1.(%2)"/></w:lvl>'
        '</w:abstractNum>'))
    root.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="77"><w:abstractNumId w:val="77"/></w:num>'))

    def add(text, level, style=None):
        p = d.add_paragraph(text, style=style)
        num = p._p.get_or_add_pPr().get_or_add_numPr()
        num.get_or_add_ilvl().val, num.get_or_add_numId().val = level, 77

    add("Terms", 0, "Heading 1")
    add("First", 1)
    add("Second", 1)
    add("Payment", 0, "Heading 1")
    add("Third", 1)
    a = read(tmp_path, d)
    assert [(b.marker or "", b.text) for b in a.blocks] == [
        ("", "1. Terms"), ("1.(i)", "First"), ("1.(ii)", "Second"),
        ("", "2. Payment"), ("2.(i)", "Third")]


def test_tracked_changes_read_as_accepted(tmp_path):
    d = docx.Document()
    p = d.add_paragraph("The fee is ")
    for tag, text_tag, text in (("w:del", "w:delText", "ten"), ("w:ins", "w:t", "twelve")):
        change, run, t = OxmlElement(tag), OxmlElement("w:r"), OxmlElement(text_tag)
        t.text = text
        run.append(t)
        change.append(run)
        p._p.append(change)
    assert shape(read(tmp_path, d)) == [("paragraph", "The fee is twelve")]


def test_content_controls_are_read_but_the_contents_page_is_not(tmp_path):
    d = docx.Document()
    d.add_paragraph("Start.")
    for gallery, text in (("Table of Contents", "Scope....3"), ("Cover Pages", "Acme Ltd")):
        d.element.body.insert(1, parse_xml(
            f'<w:sdt {nsdecls("w")}><w:sdtPr><w:docPartObj><w:docPartGallery w:val="{gallery}"/>'
            f'</w:docPartObj></w:sdtPr><w:sdtContent><w:p><w:r><w:t>{text}</w:t></w:r></w:p>'
            '</w:sdtContent></w:sdt>'))
    assert [t for _, t in shape(read(tmp_path, d))] == ["Start.", "Acme Ltd"]


def test_merged_cells_are_read_once(tmp_path):
    d = docx.Document()
    t = d.add_table(rows=2, cols=3)
    t.cell(0, 0).merge(t.cell(0, 1)).text = "Wide"
    t.cell(0, 2).text = "End"
    t.cell(1, 0).text = "x"
    b = read(tmp_path, d).blocks[0]
    assert [s.text for s in b.spans] == ["Wide, End", "x"]
    assert b.rows[0]["cells"][0][2] == 2


def test_hidden_text_and_page_breaks_are_left_out(tmp_path):
    d = docx.Document()
    p = d.add_paragraph("Seen")
    p.add_run(" unseen").font.hidden = True
    d.add_page_break()
    assert shape(read(tmp_path, d)) == [("paragraph", "Seen")]
