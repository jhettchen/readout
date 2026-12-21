"""The Document wrapper, text normalization, and from_file dispatch."""

from __future__ import annotations

import pytest

from readout.sources import (
    Document,
    NoTextError,
    SourceError,
    _normalize,
    from_file,
    from_text,
)


class TestNormalize:
    def test_crlf_and_cr_become_lf(self):
        assert _normalize("a\r\nb\rc") == "a\nb\nc"

    def test_trailing_whitespace_stripped_per_line(self):
        assert _normalize("a   \nb\t\n") == "a\nb"

    def test_runs_of_blank_lines_capped_at_two(self):
        assert _normalize("a\n\n\n\n\n\nb") == "a\n\n\nb"

    def test_leading_and_trailing_blanks_removed(self):
        assert _normalize("\n\n  \na\n\n  \n") == "a"

    def test_single_blank_line_preserved(self):
        assert _normalize("para one\n\npara two") == "para one\n\npara two"


class TestDocument:
    def test_text_is_normalized_on_construction(self):
        doc = Document(text="a\r\n\n\n\n\nb\n\n", source="s.txt", kind="text")
        assert doc.text == "a\n\n\nb"

    def test_title_defaults_to_source(self):
        doc = Document(text="hi", source="s.txt", kind="text")
        assert doc.title == "s.txt"

    def test_explicit_title_kept(self):
        doc = Document(text="hi", source="s.txt", kind="text", title="Real Title")
        assert doc.title == "Real Title"

    def test_word_count(self):
        doc = Document(text="one two three\nfour", source="s", kind="text")
        assert doc.word_count == 4

    @pytest.mark.parametrize("blank", ["", "   ", "\n\n", "\t\n  \n"])
    def test_blank_text_rejected(self, blank):
        with pytest.raises(NoTextError):
            Document(text=blank, source="empty.txt", kind="text")

    def test_notexterror_is_a_sourceerror(self):
        """The UI catches SourceError; NoTextError must be caught by it too."""
        assert issubclass(NoTextError, SourceError)


class TestFromText:
    def test_labels_pasted_text(self):
        doc = from_text("some words here")
        assert doc.kind == "text"
        assert doc.source == "Pasted text"
        assert doc.word_count == 3


class TestFromFile:
    def test_missing_file_raises_sourceerror(self, tmp_path):
        with pytest.raises(SourceError, match="File not found"):
            from_file(tmp_path / "nope.txt")

    @pytest.mark.parametrize("name", ["a.txt", "a.md", "a.rst", "a.text", "a.markdown"])
    def test_known_text_extensions(self, tmp_path, name):
        p = tmp_path / name
        p.write_text("plain content", encoding="utf-8")
        doc = from_file(p)
        assert doc.kind == "text"
        assert doc.text == "plain content"

    def test_unknown_extension_treated_as_text(self, tmp_path):
        """Anything unrecognized falls through to the text extractor."""
        p = tmp_path / "notes.whatever"
        p.write_text("still readable", encoding="utf-8")
        doc = from_file(p)
        assert doc.kind == "text"
        assert doc.text == "still readable"

    def test_extensionless_file_treated_as_text(self, tmp_path):
        p = tmp_path / "README"
        p.write_text("no extension", encoding="utf-8")
        assert from_file(p).text == "no extension"

    def test_extension_matching_is_case_insensitive(self, tmp_path):
        p = tmp_path / "SHOUTING.TXT"
        p.write_text("upper case name", encoding="utf-8")
        assert from_file(p).kind == "text"

    def test_title_comes_from_stem_source_from_name(self, tmp_path):
        p = tmp_path / "my-notes.txt"
        p.write_text("content", encoding="utf-8")
        doc = from_file(p)
        assert doc.source == "my-notes.txt"
        assert doc.title == "my-notes"

    def test_empty_text_file_raises_notexterror(self, tmp_path):
        p = tmp_path / "blank.txt"
        p.write_text("   \n\n", encoding="utf-8")
        with pytest.raises(NoTextError):
            from_file(p)

    def test_accepts_a_string_path(self, tmp_path):
        p = tmp_path / "str.txt"
        p.write_text("by string", encoding="utf-8")
        assert from_file(str(p)).text == "by string"
