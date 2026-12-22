"""EPUB structure. Books are zipped by hand so they can be broken on purpose."""

from __future__ import annotations

import struct
import zipfile

import pytest

from readout.sources import NoTextError, SourceError
from readout.sources.epub import EpubFile

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 40, 30)


def book(tmp_path, pages, toc=(), css="", extra=None, creator="Ada Quay", nav=False, meta=""):
    """pages: {file name: body html}; toc: [(title, href)]."""
    path = tmp_path / "b.epub"
    kinds = {n: "application/xhtml+xml" for n in pages}
    manifest = "".join(f'<item id="i{i}" href="{n.replace(" ", "%20")}" media-type="{k}"/>'
                       for i, (n, k) in enumerate(kinds.items()))
    spine = "".join(f'<itemref idref="i{i}"/>' for i in range(len(kinds)))
    manifest += ('<item id="t" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>'
                 if nav else
                 '<item id="t" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml",
                   '<container><rootfiles><rootfile full-path="O/b.opf"/></rootfiles></container>')
        z.writestr("O/b.opf", f"""<package xmlns:dc="http://purl.org/dc/elements/1.1/">
            <metadata><dc:title>The Book</dc:title><dc:creator>{creator}</dc:creator>{meta}</metadata>
            <manifest>{manifest}<item id="pic" href="img/p.png" media-type="image/png"/>
            <item id="gone" href="gone.xhtml" media-type="application/xhtml+xml"/>
            </manifest><spine>{spine}<itemref idref="gone"/></spine></package>""")
        z.writestr("O/toc.ncx", "<ncx><navMap>" + "".join(
            f"<navPoint><navLabel><text>{t}</text></navLabel><content src='{h}'/></navPoint>"
            for t, h in toc) + "</navMap></ncx>")
        if nav:
            z.writestr("O/nav.xhtml", nav)
        z.writestr("O/s.css", css)
        z.writestr("O/img/p.png", PNG)
        for n, body in pages.items():
            z.writestr(f"O/{n}", f'<html><head><title/><link rel="stylesheet" href="s.css"/>'
                                 f'</head><body>{body}</body></html>')
        for n, data in (extra or {}).items():
            z.writestr(n, data)
    return EpubFile(path)


def one(tmp_path, body, **kw):
    return book(tmp_path, {"c.xhtml": body}, **kw).article()


def shape(a):
    return [(b.kind, b.text) for b in a.blocks]


def test_title_author_and_missing_files(tmp_path):
    a = one(tmp_path, "<p>Hello there.</p>")
    assert (a.title, a.author, a.kind) == ("The Book", "Ada Quay", "epub")


def test_headings_quotes_and_inline_styles(tmp_path):
    a = one(tmp_path, "<h2>Top</h2><p>Some <b>bold</b> and <i>slanted</i>.</p>"
                      "<blockquote><p>Said so.</p></blockquote><hr/>")
    assert [b.kind for b in a.blocks] == ["heading", "paragraph", "quote", "rule"]
    p = a.blocks[1]
    assert {p.text[x:y]: m for x, y, m in p.marks} == {"bold": "strong", "slanted": "em"}


def test_styling_by_class_is_understood(tmp_path):
    """Calibre never writes <i>; it writes class="italic1"."""
    a = one(tmp_path, '<p class="c">An <span class="it">odd</span> one.</p><p class="no">Gone.</p>',
            css=".it { font-style: italic } p.c, div.x { text-align:center } .no{display:none}")
    assert len(a.blocks) == 1 and a.blocks[0].align == "center"
    assert a.blocks[0].marks == [[3, 6, "em"]]


def test_lists_keep_numbers_and_nesting(tmp_path):
    a = one(tmp_path, '<ol start="3"><li>Three<ul><li>Inner</li></ul></li>'
                      "<li><p>Four</p><p>More of four</p></li></ol>")
    assert [(b.marker, b.level, b.text) for b in a.blocks] == [
        ("3.", 1, "Three"), ("\u2022", 2, "Inner"), ("4.", 1, "Four"), ("", 1, "More of four")]


def test_pictures_are_found_sized_and_served(tmp_path):
    opened = book(tmp_path, {"c d.xhtml": '<p>Before <img src="img/p.png" alt="A pear"/> after.</p>'
                                          '<p><img src="img/none.png"/></p>'})
    a = opened.article()
    assert shape(a) == [("paragraph", "Before after."), ("image", "")]
    img = a.blocks[1]
    assert (img.alt, img.width, img.height) == ("A pear", 40, 30)
    assert opened.asset(img.image) == (PNG, "image/png")


@pytest.mark.parametrize("name", ["O/c.xhtml", "O/b.opf", "../../etc/passwd", "O/none.png"])
def test_only_pictures_can_be_asked_for(tmp_path, name):
    opened = book(tmp_path, {"c.xhtml": "<p>Hi there.</p>"})
    with pytest.raises(ValueError):
        opened.asset(name)


def test_drop_cap_picture_rejoins_its_word(tmp_path):
    a = one(tmp_path, '<p><img src="img/p.png" alt="T"/>he end.</p>')
    assert shape(a) == [("paragraph", "The end.")]


def test_note_links_and_notes_are_silent(tmp_path):
    a = one(tmp_path, '<p>So.<sup><a href="#n">1</a></sup> And <a href="#x">2</a> more.</p>'
                      '<aside epub:type="footnote" id="n"><p>1. Aside.</p></aside>')
    assert [s.text for s in a.sentences] == ["So.", "And 2 more."]
    assert a.blocks[1].kind == "note"


def test_chapters_from_ncx_promote_plain_titles(tmp_path):
    a = book(tmp_path, {"a.xhtml": '<p id="x">The Arrival</p><p>Text here.</p>',
                        "b b.xhtml": "<h1>Two</h1><p>More text.</p>"},
             toc=[("The Arrival", "a.xhtml#x"), ("Two", "b%20b.xhtml"),
                  ("Lost", "zzz.xhtml")]).article()
    assert [(c.title, c.block) for c in a.chapters] == [("The Arrival", 0), ("Two", 2)]
    assert a.blocks[0].kind == "heading"


def test_chapters_from_nav_keep_nesting(tmp_path):
    nav = ('<html><body><nav epub:type="landmarks"><ol><li><a href="a.xhtml">No</a></li></ol></nav>'
           '<nav epub:type="toc"><ol><li><a href="a.xhtml">Part</a><ol><li>'
           '<a href="a.xhtml#s">Inner</a></li></ol></li></ol></nav></body></html>')
    a = book(tmp_path, {"a.xhtml": '<h1>Part</h1><p>Text.</p><h2 id="s">Inner</h2><p>Text.</p>'},
             nav=nav).article()
    assert [(c.title, c.level, c.block) for c in a.chapters] == [("Part", 0, 0), ("Inner", 1, 2)]


def test_headings_stand_in_for_a_missing_toc(tmp_path):
    a = one(tmp_path, "<h1>One</h1><p>Text.</p><h1>Two</h1><p>Text.</p>")
    assert [c.title for c in a.chapters] == ["One", "Two"]


def test_table_becomes_rows_but_layout_table_does_not(tmp_path):
    a = one(tmp_path, "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
                      "<table><tr><td>Just a box.</td></tr></table>")
    assert [b.kind for b in a.blocks] == ["table", "paragraph"]
    assert [r["header"] for r in a.blocks[0].rows] == [True, False]


def test_scripts_never_get_through(tmp_path):
    a = one(tmp_path, "<script>alert(1)</script><p>Safe &lt;b&gt; text.</p><!-- no -->")
    assert shape(a) == [("paragraph", "Safe <b> text.")]


def test_copy_protected_book_is_refused(tmp_path):
    lock = ('<encryption><EncryptedData><CipherData><CipherReference URI="O/c.xhtml"/>'
            "</CipherData></EncryptedData></encryption>")
    with pytest.raises(SourceError, match="copy-protected"):
        book(tmp_path, {"c.xhtml": "<p>x</p>"}, extra={"META-INF/encryption.xml": lock})


def test_obfuscated_fonts_are_not_copy_protection(tmp_path):
    lock = '<encryption><CipherReference URI="O/font.otf"/></encryption>'
    assert one(tmp_path, "<p>Fine.</p>", extra={"META-INF/encryption.xml": lock}).sentences


def test_book_without_text_is_reported(tmp_path):
    with pytest.raises(NoTextError):
        one(tmp_path, '<img src="img/p.png"/>')


def test_cover_is_the_one_the_book_names_or_its_opening_picture(tmp_path):
    opened = book(tmp_path, {"c.xhtml": '<img src="img/p.png"/><p>Text here.</p>'})
    opened.article()
    assert opened.cover() == (PNG, "O/img/p.png")
    named = book(tmp_path, {"c.xhtml": "<p>Text here.</p>"},
                 meta='<meta name="cover" content="pic"/>')
    named.article()
    assert named.cover() == (PNG, "O/img/p.png")
    plain = book(tmp_path, {"c.xhtml": "<p>Text here.</p>"})
    plain.article()
    assert plain.cover() is None
