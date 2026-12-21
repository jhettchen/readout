"""Plain-text extraction with encoding detection."""

from __future__ import annotations

from pathlib import Path


def extract_text(path: Path) -> str:
    data = path.read_bytes()

    # Byte-order marks, longest first. The UTF-32 LE BOM (ff fe 00 00) begins
    # with the UTF-16 LE BOM (ff fe), so checking UTF-16 first would decode a
    # UTF-32 LE file as UTF-16 and return NUL-interleaved mojibake.
    for bom, enc in (
        (b"\xff\xfe\x00\x00", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                break  # BOM present but the body is malformed; try UTF-8 below

    for enc in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")
