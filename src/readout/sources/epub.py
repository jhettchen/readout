"""EPUB extraction via ebooklib + BeautifulSoup."""

from __future__ import annotations

from pathlib import Path

import ebooklib
from bs4 import BeautifulSoup
from ebooklib import epub

from . import SourceError


def _chapter_text(item) -> str:
    soup = BeautifulSoup(item.get_content(), "html.parser")
    return soup.get_text("\n")


def extract_epub(path: Path) -> str:
    try:
        book = epub.read_epub(str(path))
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"Could not open EPUB: {e}") from e

    parts: list[str] = []
    seen: set[str] = set()

    # Prefer spine order for correct reading order.
    try:
        for item_id, _ in book.spine:
            item = book.get_item_with_id(item_id)
            if item is not None and item.get_type() == ebooklib.ITEM_DOCUMENT:
                seen.add(item_id)
                txt = _chapter_text(item).strip()
                if txt:
                    parts.append(txt)
    except Exception:  # noqa: BLE001 - fall back to unordered documents below
        parts = []

    # Fallback: any document items not already visited.
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        if item.id not in seen:
            txt = _chapter_text(item).strip()
            if txt:
                parts.append(txt)

    return "\n\n".join(parts)
