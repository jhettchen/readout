"""HTML file and URL extraction via trafilatura."""

from __future__ import annotations

from pathlib import Path

import trafilatura

from . import SourceError


def _extract(html) -> tuple[str, str]:
    try:
        text = trafilatura.extract(html, include_comments=False, include_tables=False)
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not parse page: {e}") from e

    if not text or not text.strip():
        raise SourceError("No readable article text found on this page.")

    title = ""
    try:
        meta = trafilatura.extract_metadata(html)
        if meta and meta.title:
            title = str(meta.title).strip()
    except Exception:  # noqa: BLE001 - title is best-effort only
        title = ""
    return text, title


def extract_html(path: Path) -> str:
    text, _ = _extract(path.read_bytes())
    return text


def extract_url(url: str) -> tuple[str, str]:
    try:
        html = trafilatura.fetch_url(url)
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not download URL: {e}") from e
    if not html:
        raise SourceError("Could not download URL (empty response).")
    return _extract(html)
