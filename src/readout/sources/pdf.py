"""PDF extraction via PyMuPDF."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from . import NoTextError, SourceError


def extract_pdf(path: Path) -> str:
    try:
        doc = pymupdf.open(str(path))
    except Exception as e:  # noqa: BLE001 - surface a clean message to the UI
        raise SourceError(f"Could not open PDF: {e}") from e

    try:
        if doc.needs_pass:
            raise SourceError("This PDF is password-protected.")
        parts = [page.get_text("text") for page in doc]
    finally:
        doc.close()

    text = "\n\n".join(parts)
    if not text.strip():
        raise NoTextError(
            "This PDF contains no selectable text (it may be a scanned image)."
        )
    return text
