"""Which brackets are skipped, and how page shorthand is said."""

import pytest

from readout.references import references, spell_out


def left(text):
    for a, b in reversed(references(text)):
        text = text[:a] + text[b:]
    return text


@pytest.mark.parametrize("bracket", [
    "[Cf. pp. 494 and 520.]", "[pp. 193 ff.]", "[54]", "[54.]", "[See p. 87 n.]",
    "[Cf. p. 12 n. 3.]", "[Ibid., 57.]", "(1868)", "(1900a, 57)", "(1885, 85)",
    "(Freud, 1950a, Letter 50)", "(Breuer and Freud, 1895)", "(ibid., 8)",
    "(see above, pp. 353 f.)", "(cf. Wundt, 1874, 656 f.)",
    "(Burdach, 1838, 499 [p. 83])", "[See below, Chapter VII, Section E, pp. 533 ff.]",
    "(Fig. 1)", "(157)", "(Kristeva et al., 2004)", "(1916–17)",
])
def test_references_are_skipped(bracket):
    assert left(f"It was so {bracket}. Then more.") == "It was so. Then more."
    assert left(f"It was so. {bracket} Then more.") == "It was so. Then more."


@pytest.mark.parametrize("bracket", [
    "[in English]", "[Haifische]", "[Fleischl]", "[German]", "(1)", "(a)", "(A)",
    "(see p. 5; my italics)", "(1856–1939)", "(May 1914)", "(in 1914)", "(3,000)",
    "(Act I, Scene 2)", "(I lost my father in 1896.)", "(note this)", "(…)", "()",
    "(which I read on p. 5)",
])
def test_brackets_that_say_something_are_kept(bracket):
    text = f"It was so {bracket} and then."
    assert left(text) == text


def test_unbalanced_brackets_are_left_alone():
    for text in ("So [p. 5) and on.", "So p. 5] and on.", "So [p. 5 and on."):
        assert left(text) == text


def test_a_reference_inside_a_remark():
    assert left("So (as he says [p. 5] himself) it is.") == "So (as he says himself) it is."


def test_page_shorthand_is_spelled_out():
    assert spell_out("I recorded it on pp. 193 ff.") == "I recorded it on pages 193 and following."
    assert spell_out("See p. 32 f. and cf. p. 9.") == "See page 32 and following and compare page 9."
    assert spell_out("At 3 p.m. it stopped.") == "At 3 p.m. it stopped."
