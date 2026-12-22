"""Structured extraction for URLs and HTML files.

The plain-text path in sources/web.py is kept for callers that just want
prose; this one preserves headings, quotes and lists so a fetched article can
be rendered as an article rather than a wall of text.
"""

from __future__ import annotations

from pathlib import Path

import trafilatura

from .sources import SourceError


def _to_xml(html) -> str:
    try:
        xml = trafilatura.extract(
            html,
            output_format="xml",
            include_formatting=True,
            include_comments=False,
            include_links=False,
        )
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not parse page: {e}") from e
    if not xml or not xml.strip():
        raise SourceError("No readable article text found on this page.")
    return xml


def _title(html) -> str:
    try:
        meta = trafilatura.extract_metadata(html)
        if meta and meta.title:
            return str(meta.title).strip()
    except Exception:  # noqa: BLE001 - title is best-effort only
        pass
    return ""


def structured_from_url(url: str) -> tuple[str, str]:
    """Fetch ``url``; return (trafilatura XML, title)."""
    try:
        html = trafilatura.fetch_url(url)
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not download URL: {e}") from e
    if not html:
        raise SourceError("Could not download URL (empty response).")
    return _to_xml(html), _title(html)


def structured_from_html_file(path: Path) -> tuple[str, str]:
    """Read an HTML file; return (trafilatura XML, title)."""
    html = Path(path).read_bytes()
    return _to_xml(html), _title(html)
