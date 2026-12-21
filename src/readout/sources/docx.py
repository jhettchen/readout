"""Word (.docx) extraction via python-docx."""

from __future__ import annotations

from pathlib import Path

import docx

from . import SourceError


def extract_docx(path: Path) -> str:
    try:
        d = docx.Document(str(path))
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not open DOCX: {e}") from e

    parts = [p.text for p in d.paragraphs if p.text.strip()]

    # Include table cells (common in reports, contracts, and research papers).
    for table in d.tables:
        for row in table.rows:
            row_text = "\t".join(c.text.strip() for c in row.cells).strip()
            if row_text:
                parts.append(row_text)

    return "\n".join(parts)
