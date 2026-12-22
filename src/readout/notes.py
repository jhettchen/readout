"""Footnotes in books that only look right.

A well-made EPUB says which paragraphs are footnotes and which little numbers
point at them. Many books, converted from scans above all, do neither: the
notes sit where the printed page ended, often in the middle of a sentence, and
"interpreted.1" is a word with a digit stuck to it.

Once the notes themselves are known, the rest can be worked out. A note
numbered 1 has a 1 somewhere in the text above it, and a paragraph that stops
short above a note carries on below it.
"""

from __future__ import annotations

import re
from collections import Counter

from .article import NOTE, PARAGRAPH, QUOTE, TABLE, CODE, Block
from .richtext import NOTEREF, audible, voice

_LABEL = re.compile(r"\s*(\d{1,3}|[*†‡§]{1,3})(?!\d)")
_ENDS = re.compile(r"[.!?:;…][\"'”’)\]]*$")
_HYPHEN = re.compile(r"(\w+)[-\u2010]$")
# Without a note in between, only a paragraph this long is taken to have been
# cut by a page end. Shorter ones may be lines of verse, or an index.
_PROSE = 200
# In a book with this many numbers found, one more stuck to the end of a
# sentence is a number too, even if its note is missing or misnumbered.
_ESTABLISHED = 10
_STRAY = re.compile(r"(?<=[^\W\d_])[.!?,’”]+(\d{1,2})(?=\s+[A-Z‘“(\[]|\s*$)")
_SENTENCE = 40  # with one, long enough not to be a heading or a label


def link_notes(blocks: list[Block]) -> None:
    """Find the number each footnote answers to, and mark it as a reference."""
    body: list[Block] = []  # since the notes before these
    notes: list[str] = []
    linked = 0
    for b in [*blocks, None]:
        if b is not None and b.kind == NOTE:
            m = _LABEL.match(b.text)
            if m:
                notes.append(m[1])
            continue
        if notes:
            linked += _match(body, notes)
            body, notes = [], []
        if b is not None and b.text and b.kind not in (TABLE, CODE):
            body.append(b)

    if linked < _ESTABLISHED:
        return
    for b in blocks:
        if b.spans and b.kind not in (TABLE, CODE):
            found = [_mark(b, *m.span(1)) for m in _STRAY.finditer(b.text)]
            if any(found):
                voice([b])


def _mark(block: Block, start: int, stop: int) -> bool:
    """Mark a footnote number. False if it already was."""
    if any(m[2] == NOTEREF and m[0] < stop and m[1] > start for m in block.marks):
        return False
    block.marks.append([start, stop, NOTEREF])
    block.marks.sort()
    return True


def _match(body: list[Block], labels: list[str]) -> int:
    """Backwards from the last note, so that each is the nearest in order.
    Returns how many were found."""
    at, limit, count = len(body) - 1, None, 0
    for label in reversed(labels):
        # Stuck to the end of a word, or a space after a quotation closes.
        # Never part of a number, as in "3.5" or "12,5", but after a year.
        ref = re.compile(r"(?<=[^\W\d_]|[.,;:!?…'\"’”)\]—])"
                         r"(?:(?<!\d[.,:])|(?<=\b1\d{3}[.,]))"
                         rf"(?:(?<=[.!?…'\"’”)\]]) )?({re.escape(label)})(?![\w*†‡§])")
        for n in range(at, -1, -1):
            end = limit if n == at and limit is not None else len(body[n].text)
            found = [m for m in ref.finditer(body[n].text) if m.end() <= end]
            if found:
                start, stop = found[-1].span(1)
                count += 1
                if _mark(body[n], start, stop):
                    voice([body[n]])
                at, limit = n, start
                break
    return count


def rejoin(blocks: list[Block]) -> None:
    """Read a paragraph cut in two as one, leaving both halves where they are."""
    compounds = Counter(
        w.lower() for b in blocks for w in re.findall(r"\b[^\W\d_]+-[^\W\d_]+\b", b.text))
    chain: list[Block] = []
    joins: list[str] = []
    noted = False

    def close() -> None:
        if len(chain) > 1:
            voice(chain, joins)

    for b in blocks:
        if b.kind == NOTE:
            noted = True
            continue
        join = _join(chain[-1], b, noted, compounds) if chain else None
        if join is None:
            close()
            chain, joins = [], []
        else:
            joins.append(join)
        chain.append(b)
        noted = False
    close()


def _join(a: Block, b: Block, noted: bool, compounds: Counter) -> str | None:
    """What goes between two halves of one paragraph, or None if they are not."""
    if a.kind != b.kind or a.kind not in (PARAGRAPH, QUOTE) or not a.spans or not b.spans:
        return None
    before, after = audible(a).rstrip(), audible(b).lstrip()
    if not before or not after:
        return None
    # "[Cf. pp." is not the end of anything, whatever it looks like.
    unclosed = (before.rfind("[") > before.rfind("]")
                and 0 <= after.find("]") < (after.find("[") % (len(after) + 1)))
    if _ENDS.search(before) and not unclosed:
        return None
    goes_on = after[0].islower() or unclosed
    if noted:
        # Under a note, a capital can still be the same sentence: "the city
        # of", note, "Vienna". A heading or a label above one is short.
        if not goes_on and (len(before) < _SENTENCE or _HYPHEN.search(before)
                            or before[-1] in "—–" or after[0].isdigit()):
            return None
    elif not goes_on or len(before) < _PROSE:
        return None

    cut = _HYPHEN.search(before)
    if not cut:
        return " "
    word = f"{cut[1]}-{re.match(r'[^\W\d_]*', after)[0]}".lower()
    return "-" if compounds[word] else ""
