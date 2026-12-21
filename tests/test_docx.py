"""Word extraction. Fixtures are real .docx files built with python-docx."""

from __future__ import annotations

import docx
import pytest

from readout.sources import from_file
from readout.sources.docx import extract_docx


def test_extracts_paragraphs(tmp_path):
    d = docx.Document()
    d.add_paragraph("First paragraph")
    d.add_paragraph("Second paragraph")
    p = tmp_path / "doc.docx"
    d.save(str(p))

    text = extract_docx(p)
    assert "First paragraph" in text
    assert "Second paragraph" in text


def test_skips_empty_paragraphs(tmp_path):
    d = docx.Document()
    d.add_paragraph("Real content")
    d.add_paragraph("")
    d.add_paragraph("   ")
    p = tmp_path / "gappy.docx"
    d.save(str(p))

    assert extract_docx(p).splitlines() == ["Real content"]


def test_includes_table_cells(tmp_path):
    """Reports and papers put substance in tables; it must not be dropped."""
    d = docx.Document()
    d.add_paragraph("Intro line")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Revenue"
    table.cell(1, 1).text = "42"
    p = tmp_path / "report.docx"
    d.save(str(p))

    text = extract_docx(p)
    assert "Intro line" in text
    assert "Metric\tValue" in text
    assert "Revenue\t42" in text


def test_corrupt_file_raises_sourceerror(tmp_path):
    from readout.sources import SourceError

    p = tmp_path / "broken.docx"
    p.write_bytes(b"not a docx at all")
    with pytest.raises(SourceError, match="Could not open DOCX"):
        extract_docx(p)


def test_from_file_routes_docx(tmp_path):
    d = docx.Document()
    d.add_paragraph("Routed correctly")
    p = tmp_path / "memo.docx"
    d.save(str(p))

    doc = from_file(p)
    assert doc.kind == "docx"
    assert doc.title == "memo"
