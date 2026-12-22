"""Split text into sentences, with offsets back into the source string.

A sentence is what the highlight marks and what skipping moves by. Several are
spoken together, but each has to be known apart from its neighbours for the
engine to say when it starts.

Offsets are returned so the frontend can map a sentence back to its span in
the rendered block without re-deriving the split.

Deliberately rule-based rather than an NLP dependency: the sidecar gets frozen
with PyInstaller, and a model download or a C-extension parser would be weight
and fragility for a job that abbreviation handling covers well.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Sentence-ending punctuation, including the doubled forms ("?!").
_TERMINATORS = ".!?\u2026"
# Closing punctuation that belongs to the sentence it follows: quotes,
# brackets, and their typographic variants.
_CLOSERS = "\"')]}\u00bb\u201d\u2019"

# Abbreviations that essentially never end a sentence: a title is followed by
# the name it introduces, so the capital after it proves nothing.
_NEVER_END = frozenset(
    """
    mr mrs ms dr prof sr jr st mt rev hon gen col capt lt sgt supt
    vs cf viz approx ca pp
    no nos vol vols fig figs eq ch chap ed eds trans
    inc ltd co corp dept univ assn bros
    jan feb mar apr jun jul aug sep sept oct nov dec
    mon tue tues wed thu thur thurs fri sat sun
    """.split()
)

# Abbreviations that often do end a sentence. These are a boundary only when
# what follows looks like a new sentence.
_MAY_END = frozenset("e.g i.e etc al a.m p.m ph.d m.d b.a m.a b.s m.s".split())

# Longest sentence we will hand to an engine before looking for a clause
# break. A 400-character sentence is one highlight that sits still for half a
# minute, which reads as a stall.
_MAX_CHARS = 400
_CLAUSE_BREAK = re.compile(r"[;:,\u2014]\s")

_WORD_BEFORE = re.compile(r"([A-Za-z][A-Za-z.]*)\.?$")


@dataclass(frozen=True)
class Sentence:
    text: str
    start: int  # offset into the source string
    end: int

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


def _starts_a_sentence(rest: str) -> bool:
    """Does what follows a terminator look like the start of a new sentence?

    Requiring this is what keeps dialogue together: in `"Is that so?" she
    asked.` the lowercase "she" shows the sentence is still running.
    """
    nxt = rest.lstrip()
    if not nxt:
        return True  # end of text
    return nxt[0].isupper() or nxt[0].isdigit() or nxt[0] in "\"'\u201c\u2018"


def _blocks_boundary(text: str, dot: int, rest: str) -> bool:
    """Is the period at ``dot`` an abbreviation rather than a sentence end?"""
    m = _WORD_BEFORE.search(text[:dot + 1])
    if not m:
        return False
    raw = m.group(1).rstrip(".")
    token = raw.lower()

    if token in _NEVER_END:
        return True
    # "p. 32 f. The next": following pages, not somebody's initial.
    if token == "f" and text[:m.start()].rstrip()[-1:].isdigit():
        return not _starts_a_sentence(rest)
    # A single letter is an initial: "J. P. Rossi", "H. G. Wells".
    if len(token) == 1 and token.isalpha():
        return True
    if token in _MAY_END:
        # Ends the sentence only if a new one appears to begin.
        return not _starts_a_sentence(rest)
    # A dotted acronym — U.S., C.P.R. — is nearly always followed by the noun
    # it modifies, so treat the capital after it as part of the same sentence.
    if "." in raw and len(token.replace(".", "")) <= 4:
        return True
    return False


def _boundaries(text: str) -> list[int]:
    """Indices just past each sentence-ending punctuation run."""
    out: list[int] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] not in _TERMINATORS:
            i += 1
            continue

        # Consume a run of terminators ("?!", "...", "…").
        j = i
        while j < n and text[j] in _TERMINATORS:
            j += 1
        run = text[i:j]

        # Then any closing quotes or brackets that belong to this sentence.
        k = j
        while k < n and text[k] in _CLOSERS:
            k += 1

        rest = text[k:]
        at_end = not rest.strip()
        followed_by_space = bool(rest) and rest[0].isspace()

        if not (at_end or followed_by_space):
            i = k or i + 1
            continue

        if run == "." and _blocks_boundary(text, i, rest):
            i = k or i + 1
            continue

        # Whatever the punctuation, the next thing must look like a sentence.
        if not _starts_a_sentence(rest):
            i = k or i + 1
            continue

        out.append(k)
        i = k or i + 1
    return out


def _split_long(text: str, start: int, limit: int) -> list[Sentence]:
    """Break an over-long sentence at clause punctuation, if we can."""
    if len(text) <= limit:
        return [Sentence(text, start, start + len(text))]

    pieces: list[Sentence] = []
    offset = 0
    while len(text) - offset > limit:
        window = text[offset:offset + limit]
        cuts = list(_CLAUSE_BREAK.finditer(window))
        if not cuts:
            break
        cut = cuts[-1].end()
        chunk = text[offset:offset + cut]
        if chunk.strip():
            pieces.append(Sentence(chunk.strip(), start + offset, start + offset + len(chunk)))
        offset += cut
    tail = text[offset:]
    if tail.strip():
        pieces.append(Sentence(tail.strip(), start + offset, start + len(text)))
    return pieces or [Sentence(text, start, start + len(text))]


def split_sentences(text: str, max_chars: int = _MAX_CHARS) -> list[Sentence]:
    """Split ``text`` into sentences, preserving offsets into ``text``."""
    if not text or not text.strip():
        return []

    out: list[Sentence] = []
    prev = 0
    for end in _boundaries(text) + [len(text)]:
        if end <= prev:
            continue
        raw = text[prev:end]
        stripped = raw.strip()
        if stripped:
            lead = len(raw) - len(raw.lstrip())
            out.extend(_split_long(stripped, prev + lead, max_chars))
        prev = end
    return out
