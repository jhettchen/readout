"""Plain-text extraction with encoding detection."""

from __future__ import annotations

from pathlib import Path


def extract_text(path: Path) -> str:
    data = path.read_bytes()

    # UTF-16 / UTF-32 byte-order marks.
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return data.decode("utf-32")

    for enc in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")
