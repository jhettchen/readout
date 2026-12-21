"""Encoding detection in sources.text.

The BOM ordering here is the regression guard for a real bug: the UTF-32 LE
BOM (ff fe 00 00) begins with the UTF-16 LE BOM (ff fe), so testing the
shorter BOMs first silently decoded UTF-32 LE as UTF-16.
"""

from __future__ import annotations

import pytest

from readout.sources.text import extract_text

SAMPLE = "hello — world\nsecond line"


@pytest.mark.parametrize(
    "label, data",
    [
        ("utf-32-le", SAMPLE.encode("utf-32")),  # codec emits the LE BOM
        ("utf-32-be", b"\x00\x00\xfe\xff" + SAMPLE.encode("utf-32-be")),
        ("utf-16-le", SAMPLE.encode("utf-16")),  # codec emits the LE BOM
        ("utf-16-be", b"\xfe\xff" + SAMPLE.encode("utf-16-be")),
        ("utf-8-sig", SAMPLE.encode("utf-8-sig")),
        ("utf-8", SAMPLE.encode("utf-8")),
    ],
)
def test_decodes_each_bom(tmp_path, label, data):
    p = tmp_path / f"{label}.txt"
    p.write_bytes(data)
    assert extract_text(p) == SAMPLE


def test_utf32_le_is_not_mistaken_for_utf16(tmp_path):
    """The specific regression: UTF-32 LE must not decode via UTF-16."""
    p = tmp_path / "u32.txt"
    p.write_bytes("hello".encode("utf-32"))
    result = extract_text(p)
    assert result == "hello"
    assert "\x00" not in result, "NUL bytes mean it was decoded as UTF-16"


def test_latin1_fallback(tmp_path):
    """Undecodable-as-UTF-8 bytes fall back rather than raising."""
    p = tmp_path / "latin1.txt"
    p.write_bytes("café crème".encode("latin-1"))
    assert extract_text(p) == "café crème"


def test_truncated_utf32_does_not_raise(tmp_path):
    """A valid BOM with a malformed body falls through instead of raising."""
    p = tmp_path / "truncated.txt"
    p.write_bytes("hello".encode("utf-32")[:-2])
    assert isinstance(extract_text(p), str)  # some text, no exception


def test_empty_file(tmp_path):
    p = tmp_path / "empty.txt"
    p.write_bytes(b"")
    assert extract_text(p) == ""
