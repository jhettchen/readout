"""The library: places kept, files left alone, damage survived."""

from __future__ import annotations

import json
import urllib.error

import docx
import pymupdf
import pytest

from readout.article import from_text
from readout.library import Library, data_dir, shrink
from test_sidecar import call, server  # noqa: F401 - the fixture


def article(*sentences, title="T"):
    return from_text("\n\n".join(sentences), "s", "text", title)


def opened(lib, source, doc, cover=None):
    entry = lib.opened(source, doc, cover)
    return entry.id, entry.index


ABC = ("Alpha is here.", "Beta is here.", "Gamma is here.", "Delta is here.")


@pytest.fixture
def lib(tmp_path):
    return Library(tmp_path / "lib")


@pytest.fixture
def note(tmp_path):
    p = tmp_path / "note.txt"
    p.write_text("\n\n".join(ABC))
    return p


def test_tests_do_not_use_the_real_library(_own_library):
    assert data_dir() == _own_library


def test_place_survives_a_restart(lib, note):
    eid, resume = opened(lib, str(note), article(*ABC))
    assert resume == 0
    lib.keep_place(eid, 2)
    assert opened(Library(lib.folder), str(note), article(*ABC)) == (eid, 2)


def test_place_follows_the_sentence_when_the_document_changes(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.keep_place(eid, 2)
    longer = article("New opening.", "Another line.", *ABC)
    assert opened(lib, str(note), longer)[1] == 4


def test_place_is_clamped_when_its_sentence_is_gone(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.keep_place(eid, 3)
    assert opened(lib, str(note), article("Only this.", "And this."))[1] == 1


def test_finished_document_starts_over(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.keep_place(eid, 3, finished=True)
    assert lib.list()[0]["finished"]
    assert opened(lib, str(note), article(*ABC))[1] == 0


def test_remembers_whether_the_place_was_read_or_scrolled_to(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.keep_place(eid, 2, heard=False)
    assert lib.opened(str(note), article(*ABC)).heard is False
    lib.keep_place(eid, 2)
    assert lib.opened(str(note), article(*ABC)).heard is True


def test_most_recent_first_and_one_entry_per_file(lib, tmp_path):
    for name in ("a", "b", "a"):
        (tmp_path / f"{name}.txt").write_text(name)
        opened(lib, str(tmp_path / f"{name}.txt"), article("Hi there.", title=name))
    assert [e["title"] for e in lib.list()] == ["a", "b"]


def test_moved_file_keeps_its_place(lib, note, tmp_path):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.keep_place(eid, 2)
    (tmp_path / "sub").mkdir()
    moved = note.rename(tmp_path / "sub" / "note.txt")
    assert lib.list()[0]["missing"]
    assert opened(lib, str(moved), article(*ABC)) == (eid, 2)
    assert len(lib.list()) == 1 and not lib.list()[0]["missing"]


def test_copy_of_a_file_is_its_own_document(lib, note, tmp_path):
    opened(lib, str(note), article(*ABC))
    (tmp_path / "sub").mkdir()
    copy = tmp_path / "sub" / "note.txt"
    copy.write_text(note.read_text())
    opened(lib, str(copy), article(*ABC))
    assert len(lib.list()) == 2


def test_removing_leaves_the_file_alone(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC), cover=b"jpeg")
    assert lib.cover(eid) == b"jpeg"
    lib.remove(eid)
    assert lib.list() == [] and note.exists()
    assert not list((lib.folder / "covers").iterdir())
    lib.keep_place(eid, 1)  # still open in the window; must not come back
    assert lib.list() == []


@pytest.mark.parametrize("eid", ["", "../library", "nope"])
def test_cover_ids_cannot_reach_other_files(lib, note, eid):
    opened(lib, str(note), article(*ABC))
    lib.remove(eid)
    with pytest.raises(ValueError):
        lib.cover(eid)
    assert len(lib.list()) == 1


def test_damaged_library_is_set_aside(lib, note):
    opened(lib, str(note), article(*ABC))
    path = lib.folder / "library.json"
    path.write_text("{ not json")
    fresh = Library(lib.folder)
    assert fresh.list() == []
    assert (lib.folder / "library.damaged.json").read_text() == "{ not json"


def test_unknown_fields_and_bad_entries_are_tolerated(lib, note):
    opened(lib, str(note), article(*ABC))
    path = lib.folder / "library.json"
    data = json.loads(path.read_text())
    data["documents"][0]["from_the_future"] = 1
    data["documents"] += [{"id": "x"}, "nonsense"]
    path.write_text(json.dumps(data))
    assert len(Library(lib.folder).list()) == 1


def test_covers_are_shrunk_and_bad_ones_ignored():
    big = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 1200, 1800))
    big.clear_with(200)
    small = pymupdf.Pixmap(shrink(big.tobytes("png"), "c.png"))
    assert (small.width, small.height) == (320, 480)
    assert shrink(b"junk", "c.png") is None


class TestOverHttp:
    def test_open_read_and_come_back(self, server, tmp_path):  # noqa: F811
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 100), "One is here. Two is here. Three is here.")
        doc.save(str(tmp_path / "p.pdf"))
        _, d = call(server, "/document", {"path": str(tmp_path / "p.pdf")})
        assert d["resume"] == 0
        call(server, "/library/place", {"id": d["library_id"], "index": 2})

        entry = call(server, "/library")[1]["documents"][0]
        assert (entry["title"], entry["index"], entry["sentences"]) == ("p", 2, 3)
        r, body = call(server, f"/cover?id={entry['id']}", raw=True)
        assert r.headers["Content-Type"] == "image/jpeg" and body[:2] == b"\xff\xd8"

        _, again = call(server, "/document", {"library": entry["id"]})
        assert again["resume"] == 2 and again["doc_id"]

    def test_word_and_text_files_are_listed_without_covers(self, server, tmp_path):  # noqa: F811
        d = docx.Document()
        d.add_paragraph("Hello there.")
        d.save(str(tmp_path / "w.docx"))
        (tmp_path / "t.txt").write_text("Hello there.")
        for name in ("w.docx", "t.txt"):
            call(server, "/document", {"path": str(tmp_path / name)})
        assert [e["cover"] for e in call(server, "/library")[1]["documents"]] == [False, False]

    def test_pasted_text_is_not_remembered(self, server, _own_library):  # noqa: F811
        _, d = call(server, "/document", {"text": "A private thought."})
        assert d["library_id"] == ""
        assert call(server, "/library")[1]["documents"] == []
        assert not list(_own_library.iterdir())

    def test_missing_file_says_so(self, server, tmp_path):  # noqa: F811
        p = tmp_path / "t.txt"
        p.write_text("Hello there.")
        _, d = call(server, "/document", {"path": str(p)})
        p.unlink()
        assert call(server, "/library")[1]["documents"][0]["missing"]
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/document", {"library": d["library_id"]})
        assert "File not found" in e.value.read().decode()
        call(server, "/library/remove", {"id": d["library_id"]})
        assert call(server, "/library")[1]["documents"] == []

    @pytest.mark.parametrize("path", ["/library", "/cover?id=x"])
    def test_needs_the_token(self, server, path):  # noqa: F811
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, path, token=None)
        assert e.value.code == 401


def bookmarked(lib, note, doc):
    return lib.opened(str(note), doc).bookmarked


def test_bookmarks_survive_a_restart_in_reading_order(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    for index in (3, 1, 3):
        lib.bookmark(eid, index, on=True)
    again = Library(lib.folder)
    assert bookmarked(again, note, article(*ABC)) == [1, 3]
    again.bookmark(eid, 1, on=False)
    assert bookmarked(Library(lib.folder), note, article(*ABC)) == [3]


def test_bookmarks_follow_their_sentences_when_the_document_changes(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.bookmark(eid, 1, on=True)
    lib.bookmark(eid, 3, on=True)
    longer = article("New opening.", ABC[0], ABC[1], "Something else.", *ABC[2:])
    assert bookmarked(lib, note, longer) == [2, 5]
    # Removing one goes by where it is now.
    lib.bookmark(eid, 2, on=False)
    assert bookmarked(lib, note, article(*ABC)) == [3]


def test_bookmark_needs_a_real_sentence_in_a_known_document(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    for index in (-1, len(ABC)):
        with pytest.raises(ValueError):
            lib.bookmark(eid, index, on=True)
    with pytest.raises(ValueError):
        lib.bookmark("nope", 0, on=True)


def test_bookmarked_documents_do_not_fall_off_the_end(lib, tmp_path, monkeypatch):
    monkeypatch.setattr("readout.library._KEEP", 2)
    ids = []
    for n in range(5):
        p = tmp_path / f"{n}.txt"
        p.write_text(f"Document {n}.")
        ids.append(opened(lib, str(p), article(f"Document {n}."))[0])
        if n == 0:
            lib.bookmark(ids[0], 0, on=True)
    assert {d["id"] for d in lib.list()} == {ids[0], ids[3], ids[4]}


def test_damaged_bookmarks_are_dropped_and_the_document_kept(lib, note):
    eid, _ = opened(lib, str(note), article(*ABC))
    lib.bookmark(eid, 2, on=True)
    path = lib.folder / "library.json"
    data = json.loads(path.read_text())
    data["documents"][0]["bookmarks"] += ["x", {"mark": "y"}, {"index": "3"}, None]
    path.write_text(json.dumps(data))
    assert bookmarked(Library(lib.folder), note, article(*ABC)) == [2]


def test_bookmarks_over_http(server, note):
    _, d = call(server, "/document", {"path": str(note)})
    assert d["bookmarks"] == []
    call(server, "/library/bookmark", {"id": d["library_id"], "index": 2, "on": True})
    assert call(server, "/document", {"path": str(note)})[1]["bookmarks"] == [2]
    call(server, "/library/bookmark", {"id": d["library_id"], "index": 2, "on": False})
    assert call(server, "/document", {"path": str(note)})[1]["bookmarks"] == []
