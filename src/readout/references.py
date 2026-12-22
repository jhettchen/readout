"""What a voice should skip, and how it should say the shorthand that is left.

Scholarly prose is full of brackets the eye slides over: "[Cf. pp. 494 and
520.]", "(1900a, 57)", "(Freud, 1950a, Letter 50)". Read aloud they break the
sentence they sit in. A bracket is skipped only when everything inside it is
such a reference. "[in English]", "(1) the first" and "(see p. 5; my italics)"
say something, or number something, and are kept.
"""

from __future__ import annotations

import re

_OPEN = {"[": "]", "(": ")"}

# Points at a place, whatever is around it. Page and section references need
# their number, so that "(note this)" is left alone.
_LOCATOR = re.compile(
    r"""\b(?i:pp?|pages?|vols?|volumes?|notes?|footnotes?|nn?|letters?)\.?\s*\d+[a-z]?\b
      | §§?\s*\d+
      | \b(?i:chapters?|chaps?|ch|sections?|sect?|figures?|figs?|appendix|vols?|volume)
        (?:\.\s*|\s+)(?:\d+[a-z]?|[IVXLC]+|[A-Z])\b
      | \b(?i:ibid|op\.\ ?cit|loc\.\ ?cit|passim)\b""",
    re.VERBOSE)
_YEAR = re.compile(r"\b1[0-9]\d\d(?:\s?[a-z]\b|\b)|\b20\d\d(?:[a-z]\b|\b)")
# Somebody's dates, or a sum: these are the author talking.
_CONTENT = re.compile(r"\b1\d{3}\s*[–-]\s*(?:1\d|20)\d\d\b|\b\d{1,3}(?:,\d{3})+\b")
_NUMBER = re.compile(r"\d+(?:st|nd|rd|th|[a-z])?\b")
_JOINING = re.compile(
    r"""\b(?:see|also|cf|compare|and|or|above|below|e\.g|i\.e|esp|especially|
         trans|transl|eds?|edn|edition|footnotes?|ff?|nn?)\b""",
    re.VERBOSE | re.IGNORECASE)
_NAME = re.compile(r"\b(?:et al\b|v[oa]n\b|der\b|de\b|du\b|la\b|[A-Z][\w’'-]*(?:\.[A-Z])*)")
_NOT_NAMES = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|"
    r"November|December|Spring|Summer|Autumn|Winter|Act|Scene|In|On|The|A|An|"
    r"This|These|From|Since|Until|Before|After|About|Born|Died)\b")
_FILLER = re.compile(r"[\s.,;:&*–—-]+")


def is_reference(inside: str, square: bool) -> bool:
    """Whether a bracket holding this text only points somewhere else."""
    if not any(c.isalnum() for c in inside) or _CONTENT.search(inside):
        return False
    rest, places = _LOCATOR.subn(" ", inside)
    rest, years = _YEAR.subn(" ", rest)
    # "(2)" numbers a point being made; "[2]" and "(157)" give a page.
    pages = re.search(r"\d" if square else r"\b\d{3,}\b", rest)
    if not (places or years or pages):
        return False
    rest = _JOINING.sub(" ", _NUMBER.sub(" ", rest))
    if (places or years) and not _NOT_NAMES.search(rest):
        rest = _NAME.sub(" ", rest)
    return not _FILLER.sub("", rest)


def references(text: str) -> list[tuple[int, int]]:
    """The stretches of text that are only references, as (start, end).

    Each takes the space before it along, so "so (1908)." closes up to "so.".
    """
    silent = [False] * len(text)
    found: list[tuple[int, int]] = []
    opened: list[int] = []
    for i, c in enumerate(text):
        if c in _OPEN:
            opened.append(i)
        elif c in "])" and opened:
            if _OPEN[text[opened[-1]]] != c:
                opened.clear()  # unbalanced: no telling what encloses what
                continue
            start = opened.pop()
            inside = "".join(text[j] for j in range(start + 1, i) if not silent[j])
            # Nothing left once the references inside it have gone.
            emptied = not any(x.isalnum() for x in inside) and any(silent[start:i])
            if emptied or is_reference(inside, square=c == "]"):
                end = i + 1
                if end == len(text) or not text[end].isalnum():
                    while start and text[start - 1].isspace():
                        start -= 1
                silent[start:end] = [True] * (end - start)
                found = [f for f in found if f[0] < start] + [(start, end)]
    return found


_SHORTHAND = [(re.compile(pattern), said) for pattern, said in (
    (r"\bpp\.\s*(?=\d)", "pages "),
    (r"\bPp\.\s*(?=\d)", "Pages "),
    (r"\bp\.\s*(?=\d)", "page "),
    (r"\bP\.\s*(?=\d)", "Page "),
    (r"(?<=\d)\s*ff?\.(?=$|\s+[A-Z])", " and following."),
    (r"(?<=\d)\s*ff?\.", " and following"),
    (r"(?<=\d)\s*n\.(?=\s*\d)", " note"),
    (r"\bcf\.(?=\s)", "compare"),
    (r"\bCf\.(?=\s)", "Compare"),
)]


def spell_out(text: str) -> str:
    """Page shorthand in full: a voice reads "pp. 193 ff." letter by letter."""
    for pattern, said in _SHORTHAND:
        text = pattern.sub(said, text)
    return text
