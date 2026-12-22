"""Sentence splitting — the foundation of per-sentence synthesis and highlighting."""

from __future__ import annotations

import pytest

from readout.sentences import Sentence, split_sentences


def texts(s: str) -> list[str]:
    return [x.text for x in split_sentences(s)]


class TestBasics:
    def test_simple_run(self):
        assert texts("One. Two! Three?") == ["One.", "Two!", "Three?"]

    def test_single_sentence_without_terminator(self):
        assert texts("no full stop here") == ["no full stop here"]

    @pytest.mark.parametrize("blank", ["", "   ", "\n\n", "\t "])
    def test_blank_input(self, blank):
        assert split_sentences(blank) == []

    def test_trailing_whitespace_ignored(self):
        assert texts("Alpha. Beta.   ") == ["Alpha.", "Beta."]

    def test_doubled_terminators_stay_together(self):
        assert texts("Really?! Yes.") == ["Really?!", "Yes."]


class TestOffsets:
    def test_offsets_index_back_into_the_source(self):
        src = "First one. Second one."
        for s in split_sentences(src):
            assert src[s.start:s.end] == s.text

    def test_offsets_are_monotonic(self):
        spans = split_sentences("A one. B two. C three.")
        assert [s.start for s in spans] == sorted(s.start for s in spans)


class TestAbbreviations:
    def test_titles_do_not_end_a_sentence(self):
        assert texts("Dr. Smith met Mr. Jones.") == ["Dr. Smith met Mr. Jones."]

    def test_initials_do_not_end_a_sentence(self):
        assert texts("J. P. Rossi wrote it.") == ["J. P. Rossi wrote it."]

    def test_dotted_acronym_keeps_following_capital(self):
        """'The U.S. Senate' must not split: the capital is part of the name."""
        assert texts("The U.S. Senate voted.") == ["The U.S. Senate voted."]

    def test_etc_can_end_a_sentence(self):
        assert texts("Milk, eggs, etc. Then home.") == ["Milk, eggs, etc.", "Then home."]

    def test_pm_can_end_a_sentence(self):
        assert texts("He left at 3 p.m. They stayed.") == [
            "He left at 3 p.m.", "They stayed."]

    def test_decimals_never_split(self):
        assert texts("Pi is 3.14 roughly.") == ["Pi is 3.14 roughly."]


class TestDialogueAndQuotes:
    def test_lowercase_after_quote_continues_the_sentence(self):
        assert texts('"Is that so?" she asked. He nodded.') == [
            '"Is that so?" she asked.', "He nodded."]

    def test_closing_quote_stays_with_its_sentence(self):
        assert texts('He said "stop." Then left.') == ['He said "stop."', "Then left."]

    def test_capital_after_quote_does_split(self):
        assert texts('"Stop!" The room fell silent.') == [
            '"Stop!"', "The room fell silent."]


class TestEllipsis:
    def test_ellipsis_mid_sentence_does_not_split(self):
        assert texts("He paused... then went on.") == ["He paused... then went on."]

    def test_ellipsis_before_a_capital_does_split(self):
        assert texts("He paused... Then he left.") == ["He paused...", "Then he left."]


class TestLongSentences:
    def test_long_sentence_is_broken_at_a_clause(self):
        long = ("this clause runs on and on, " * 30).strip().rstrip(",")
        spans = split_sentences(long, max_chars=200)
        assert len(spans) > 1
        assert all(len(s.text) <= 260 for s in spans), "no piece wildly over the limit"

    def test_long_sentence_without_clauses_is_left_alone(self):
        """Better one long highlight than a cut in the middle of a word."""
        long = "word " * 200
        spans = split_sentences(long.strip(), max_chars=100)
        assert len(spans) == 1

    def test_short_sentences_are_untouched_by_the_limit(self):
        assert texts("Short one. Short two.") == ["Short one.", "Short two."]


class TestRealProse:
    def test_churchill_paragraph(self):
        src = (
            "During his long life, Winston Churchill wrote forty-three books. "
            "As a young man, he was short of cash and lacked inherited income, "
            "and he knew of only one way to deal with it: journalism. "
            "He liked to say that most people live from hand to mouth."
        )
        spans = split_sentences(src)
        assert len(spans) == 3
        assert spans[0].text.endswith("books.")
        assert spans[-1].text.endswith("mouth.")
        for s in spans:
            assert src[s.start:s.end] == s.text
