"""Footnotes that are not labelled, and the sentences they cut in half."""

from readout.article import NOTE

from test_epub_structured import one


def said(article):
    return [s.text for s in article.sentences]


def noterefs(article):
    return [b.text[a:z] for b in article.blocks for a, z, n in b.marks if n == "noteref"]


FN = '<p class="footnote">'


def test_a_paragraph_classed_as_a_footnote_is_a_note(tmp_path):
    a = one(tmp_path, f"<p>Text here.</p>{FN}1 A note.</p><p class='fn'>2 More.</p>"
                      "<p class='noted'>Still text.</p>")
    assert [b.kind for b in a.blocks] == ["paragraph", NOTE, NOTE, "paragraph"]
    assert said(a) == ["Text here.", "Still text."]


def test_plain_digits_that_answer_to_a_note_are_not_read(tmp_path):
    a = one(tmp_path, "<p>It is never interpreted.1 Even if it seems so,2 there is more.</p>"
                      f"{FN}1 [One.]</p>{FN}2[Two.]</p>")
    assert said(a) == ["It is never interpreted.", "Even if it seems so, there is more."]
    assert noterefs(a) == ["1", "2"]


def test_numbers_that_only_look_like_references_are_read(tmp_path):
    a = one(tmp_path, "<p>He had 1 of 13.1 per cent, or B1 and 7,1 in all.</p>"
                      f"{FN}2 Nothing answers to this.</p>")
    assert said(a) == ["He had 1 of 13.1 per cent, or B1 and 7,1 in all."]
    a = one(tmp_path, f"<p>Only 13.1 per cent agreed.1</p>{FN}1 A note.</p>")
    assert said(a) == ["Only 13.1 per cent agreed."]


def test_the_nearest_number_above_is_the_one(tmp_path):
    a = one(tmp_path, f"<p>First.1</p>{FN}1 On the first page.</p>"
                      f"<p>Second.1 Third.2</p>{FN}1 Next page.</p>{FN}2 Same.</p>")
    assert noterefs(a) == ["1", "1", "2"]
    assert said(a) == ["First.", "Second.", "Third."]


def test_a_stray_number_goes_only_in_a_book_full_of_them(tmp_path):
    pages = "".join(f"<p>A sentence.1</p>{FN}1 A note.</p>" for _ in range(10))
    assert said(one(tmp_path, pages + "<p>Misnumbered.4 On.</p>"))[-2:] == ["Misnumbered.", "On."]
    assert "Misnumbered.4 On." in said(one(tmp_path, "<p>Misnumbered.4 On.</p>"))


def test_a_sentence_cut_by_a_note_is_read_whole(tmp_path):
    a = one(tmp_path, f"<p>Begin here. The</p>{FN}1 A note.</p>"
                      "<p>dream goes on. Then another.</p>")
    assert said(a) == ["Begin here.", "The dream goes on.", "Then another."]
    first, _, second = a.blocks
    # Both halves stay where they were, and know they are one sentence.
    assert [first.text[s.start:s.end] for s in first.spans] == ["Begin here.", "The"]
    start, end, index = second.carry
    assert (second.text[start:end], index) == ("dream goes on.", 1)
    assert [s.index for s in second.spans] == [2]


def test_one_sentence_over_three_pieces(tmp_path):
    a = one(tmp_path, f"<p>It ran</p>{FN}1 A.</p><p>on and</p>{FN}1 B.</p><p>on. End.</p>")
    assert said(a) == ["It ran on and on.", "End."]
    assert [b.carry for b in a.blocks if b.carry] == [[0, 6, 0], [0, 3, 0]]


def test_a_word_cut_by_the_page_end(tmp_path):
    a = one(tmp_path, f"<p>A dream-thought is a matter of con-</p>{FN}1 A.</p>"
                      f"<p>science and of the dream-</p>{FN}1 B.</p><p>thought itself.</p>")
    assert said(a) == ["A dream-thought is a matter of conscience and of the dream-thought itself."]


def test_a_reference_cut_by_a_note_is_skipped_whole(tmp_path):
    a = one(tmp_path, f"<p>That is so. [Cf. pp.</p>{FN}1 A.</p><p>494 and 520.] It is.</p>")
    assert said(a) == ["That is so.", "It is."]


def test_what_is_not_cut_is_not_joined(tmp_path):
    a = one(tmp_path, f"<p>A Short Title</p>{FN}1 A.</p><p>The text begins.</p>"
                      "<p>one line of verse</p><p>and the next line</p>")
    assert said(a) == ["A Short Title", "The text begins.", "one line of verse",
                       "and the next line"]


def test_a_paragraph_cut_by_the_page_alone(tmp_path):
    long = "It went on for a good while longer than anybody had expected it to, " * 4
    a = one(tmp_path, f"<p>{long}and</p><p>then it stopped. Done.</p>")
    assert said(a)[-2].endswith("and then it stopped.")
    assert said(a)[-1] == "Done."
