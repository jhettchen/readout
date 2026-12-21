"""PDF extraction. Fixtures are real PDFs built with PyMuPDF."""

from __future__ import annotations

import pymupdf
import pytest

from readout.sources import NoTextError, SourceError, from_file
from readout.sources.pdf import extract_pdf


def _make_pdf(path, pages: list[str], **save_kwargs):
    doc = pymupdf.open()
    for body in pages:
        page = doc.new_page()
        if body:
            page.insert_text((72, 72), body, fontsize=12)
    doc.save(str(path), **save_kwargs)
    doc.close()
    return path


def test_extracts_text(tmp_path):
    p = _make_pdf(tmp_path / "one.pdf", ["Hello from page one"])
    assert "Hello from page one" in extract_pdf(p)


def test_reads_every_page_in_order(tmp_path):
    p = _make_pdf(tmp_path / "three.pdf", ["Alpha page", "Beta page", "Gamma page"])
    text = extract_pdf(p)
    assert text.index("Alpha") < text.index("Beta") < text.index("Gamma")


def test_pdf_with_no_text_layer_raises_notexterror(tmp_path):
    """An image-only/scanned PDF must be reported, not read as silence."""
    p = _make_pdf(tmp_path / "blank.pdf", ["", ""])
    with pytest.raises(NoTextError, match="no selectable text"):
        extract_pdf(p)


def test_password_protected_pdf_raises_sourceerror(tmp_path):
    p = _make_pdf(
        tmp_path / "locked.pdf",
        ["secret contents"],
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner",
        user_pw="user",
    )
    with pytest.raises(SourceError, match="password-protected"):
        extract_pdf(p)


def test_corrupt_file_raises_sourceerror(tmp_path):
    p = tmp_path / "broken.pdf"
    p.write_bytes(b"this is definitely not a PDF")
    with pytest.raises(SourceError, match="Could not open PDF"):
        extract_pdf(p)


def test_from_file_routes_pdf_and_sets_metadata(tmp_path):
    p = _make_pdf(tmp_path / "paper.pdf", ["Body text here"])
    doc = from_file(p)
    assert doc.kind == "pdf"
    assert doc.source == "paper.pdf"
    assert doc.title == "paper"
