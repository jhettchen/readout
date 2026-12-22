"""The structured article model the frontend renders from."""

from __future__ import annotations

import trafilatura

from readout.article import (
    HEADING, LIST_ITEM, PARAGRAPH, QUOTE,
    from_text, from_trafilatura_xml,
)

PAGE = """<html><head><title>On Reading</title></head><body>
<nav>menu</nav>
<article>
<h1>On Reading</h1>
<p>The first paragraph is long enough that the extractor keeps it as real
article content. It carries two sentences.</p>
<h2>A subheading</h2>
<blockquote>A quoted line with enough substance to survive extraction.</blockquote>
<ul><li>First item of the list</li><li>Second item of the list</li></ul>
</article>
<footer>copyright notice</footer></body></html>"""


class TestFromText:
    def test_blank_lines_become_blocks(self):
        a = from_text("One here.\n\nTwo here.", "x.txt", "text")
        assert len(a.blocks) == 2
        assert all(b.kind == PARAGRAPH for b in a.blocks)

    def test_sentences_numbered_in_reading_order(self):
        a = from_text("A one. A two.\n\nB one.", "x.txt", "text")
        assert [s.index for s in a.sentences] == [0, 1, 2]
        assert a.sentences[2].text == "B one."

    def test_offsets_are_within_their_block(self):
        a = from_text("First one. Second one.", "x.txt", "text")
        block = a.blocks[0]
        for s in block.spans:
            assert block.text[s.start:s.end] == s.text

    def test_word_count(self):
        assert from_text("one two three", "x", "text").word_count == 3

    def test_internal_newlines_are_folded(self):
        """A wrapped paragraph is one block, not one block per line."""
        a = from_text("a line\nwrapped here\nand here", "x", "text")
        assert len(a.blocks) == 1
        assert "\n" not in a.blocks[0].text

    def test_runs_of_blank_lines_do_not_make_empty_blocks(self):
        a = from_text("One.\n\n\n\nTwo.", "x", "text")
        assert len(a.blocks) == 2

    def test_empty_text_gives_no_blocks(self):
        assert from_text("   \n\n  ", "x", "text").blocks == []

    def test_title_defaults_to_source(self):
        assert from_text("hi there", "doc.pdf", "pdf").title == "doc.pdf"

    def test_lookup_by_index(self):
        a = from_text("One. Two. Three.", "x", "text")
        assert a.sentence(1).text == "Two."
        assert a.sentence(99) is None


class TestFromXml:
    def _article(self):
        xml = trafilatura.extract(PAGE, output_format="xml", include_formatting=True)
        return from_trafilatura_xml(xml, source="http://example.com", title="On Reading")

    def test_headings_keep_their_level(self):
        heads = [b for b in self._article().blocks if b.kind == HEADING]
        assert [b.level for b in heads] == [1, 2]
        assert heads[0].text == "On Reading"

    def test_block_kinds_are_recognised(self):
        kinds = {b.kind for b in self._article().blocks}
        assert PARAGRAPH in kinds and HEADING in kinds
        assert QUOTE in kinds or LIST_ITEM in kinds

    def test_boilerplate_is_dropped(self):
        text = " ".join(b.text for b in self._article().blocks)
        assert "copyright notice" not in text
        assert "menu" not in text

    def test_paragraph_is_split_into_sentences(self):
        paras = [b for b in self._article().blocks if b.kind == PARAGRAPH]
        assert any(len(b.spans) == 2 for b in paras)

    def test_indices_run_across_all_blocks(self):
        a = self._article()
        assert [s.index for s in a.sentences] == list(range(len(a.sentences)))

    def test_malformed_xml_falls_back_to_prose(self):
        """A parse failure must not lose the document."""
        a = from_trafilatura_xml("<not valid xml", source="x")
        assert a.blocks and a.blocks[0].kind == PARAGRAPH

    def test_to_dict_is_json_shaped(self):
        d = self._article().to_dict()
        assert set(d) >= {"title", "source", "kind", "blocks", "word_count",
                          "sentence_count"}
        assert d["sentence_count"] == len(self._article().sentences)
        assert isinstance(d["blocks"][0]["spans"], list)


class TestWebTextCleanup:
    def _blocks(self, html):
        xml = trafilatura.extract(html, output_format="xml", include_formatting=True)
        return from_trafilatura_xml(xml, source="http://example.com").blocks

    def test_inline_links_do_not_gain_spaces(self):
        """Joining itertext with a space turns "<a>x</a>," into "x ,"."""
        html = ("<html><body><article><p>A computer system is called a "
                "<a href='/s'>speech synthesizer</a>, and it can be built in "
                "software or in hardware products of several kinds.</p>"
                "</article></body></html>")
        text = " ".join(b.text for b in self._blocks(html))
        assert "synthesizer," in text
        assert "synthesizer ," not in text

    def test_citation_markers_are_stripped(self):
        html = ("<html><body><article><p>Speech synthesis is the artificial "
                "production of human speech by a computer.[1] The reverse "
                "process is speech recognition.[12]</p></article></body></html>")
        text = " ".join(b.text for b in self._blocks(html))
        assert "[1]" not in text and "[12]" not in text
        assert "computer. The reverse" in text

    def test_citation_needed_is_stripped(self):
        html = ("<html><body><article><p>Systems differ in the size of the "
                "stored speech units that they keep on hand.[citation needed] "
                "For specific usage domains, whole words are stored.</p>"
                "</article></body></html>")
        text = " ".join(b.text for b in self._blocks(html))
        assert "citation needed" not in text

    def test_stripping_does_not_leave_a_space_before_punctuation(self):
        html = ("<html><body><article><p>The system converts normal language "
                "text into audible speech[3], and it does so reliably in a "
                "wide range of real deployments.</p></article></body></html>")
        text = " ".join(b.text for b in self._blocks(html))
        assert "speech," in text and "speech ," not in text

    def test_pasted_text_keeps_its_brackets(self):
        """Only fetched articles are cleaned; [1] may be meant in pasted text."""
        a = from_text("See footnote [1] for the derivation.", "x", "text")
        assert "[1]" in a.blocks[0].text
