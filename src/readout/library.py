"""The library: what has been opened, and how far into it you got.

It remembers where documents are rather than keeping copies, so removing one
here never touches the file, and a fetched article is fetched again.

Pasted text is not remembered. Text also arrives from the global hotkey,
taken from whatever was selected in another app, and quietly keeping that on
disk is not something anybody asked for.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

import pymupdf

from .article import Article
from .pdf_structured import PDF_LOCK

log = logging.getLogger(__name__)

_KEEP = 200  # entries; the oldest fall off the end, unless bookmarked
COVER_WIDTH = 320  # pixels, twice the size it is shown at


def data_dir() -> Path:
    """Where the library lives. READOUT_DATA moves it, for tests."""
    override = os.environ.get("READOUT_DATA")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "Readout"


@dataclass
class Entry:
    id: str
    source: str  # a file path or a URL
    kind: str
    title: str
    author: str = ""
    words: int = 0
    sentences: int = 0
    opened: float = 0.0
    size: int = 0  # bytes, to recognise a file that has moved
    index: int = 0  # the sentence to resume at
    # A fingerprint of that sentence. If the document has been edited since,
    # the number points somewhere else and this finds the right place again.
    mark: str = ""
    # Whether that place was read or clicked, rather than only scrolled to.
    heard: bool = False
    finished: bool = False
    cover: bool = False
    # {"index", "mark"} each, found again after an edit as the place is. The
    # words themselves are not stored; they come from the document.
    bookmarks: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        # The file may have been edited by hand, or be from another version.
        self.bookmarks = [
            {"index": max(0, b["index"]), "mark": str(b.get("mark", ""))}
            for b in (self.bookmarks if isinstance(self.bookmarks, list) else [])
            if isinstance(b, dict) and isinstance(b.get("index"), int)]

    @property
    def is_file(self) -> bool:
        return "://" not in self.source

    @property
    def bookmarked(self) -> list[int]:
        """The bookmarked sentences, in reading order."""
        return sorted({b["index"] for b in self.bookmarks})


def _mark(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).encode()).hexdigest()[:12]


def _entry_id(source: str) -> str:
    return hashlib.sha1(source.encode()).hexdigest()[:16]


class Library:
    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or data_dir()
        self._path = self.folder / "library.json"
        self._covers = self.folder / "covers"
        self._lock = threading.Lock()
        self._entries: dict[str, Entry] = self._load()
        # Fingerprints of what is open now, so saving a place is a lookup.
        self._marks: dict[str, list[str]] = {}

    # -- storage -------------------------------------------------------

    def _load(self) -> dict[str, Entry]:
        try:
            data = json.loads(self._path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            # Set it aside rather than write over it: it may be repairable.
            log.warning("Library unreadable, starting afresh: %s", e)
            try:
                self._path.replace(self._path.with_suffix(".damaged.json"))
            except OSError:
                pass
            return {}
        known = {f.name for f in fields(Entry)}
        out = {}
        for item in data.get("documents", []) if isinstance(data, dict) else []:
            try:
                e = Entry(**{k: v for k, v in item.items() if k in known})
            except (TypeError, AttributeError):
                continue
            out[e.id] = e
        return out

    def _save(self) -> None:
        """Write the whole file beside the old one, then swap them, so being
        quit halfway through cannot leave half a library."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            temp = self._path.with_suffix(".tmp")
            temp.write_text(json.dumps(
                {"documents": [asdict(e) for e in self._entries.values()]},
                ensure_ascii=False, indent=1), "utf-8")
            temp.replace(self._path)
        except OSError as e:
            log.warning("Could not save the library: %s", e)

    # -- opening and keeping a place -----------------------------------

    def opened(self, source: str, article: Article,
               cover: bytes | None = None) -> Entry:
        """Record that a document was opened. Returns a copy of its entry,
        whose ``index`` is the sentence to resume at."""
        size = 0
        if "://" not in source:
            path = Path(source).expanduser().absolute()
            source = str(path)
            try:
                size = path.stat().st_size
            except OSError:
                pass
        marks = [_mark(s.text) for s in article.sentences]

        with self._lock:
            entry = self._entries.get(_entry_id(source)) or self._moved(source, size)
            if entry is None:
                entry = Entry(id=_entry_id(source), source=source, kind=article.kind,
                              title=article.title)
                self._entries[entry.id] = entry
            entry.source, entry.kind, entry.size = source, article.kind, size
            entry.title, entry.author = article.title, article.author
            entry.words, entry.sentences = article.word_count, len(marks)
            entry.opened = time.time()
            entry.index = self._find(entry.index, entry.mark, marks)
            for b in entry.bookmarks:
                b["index"] = self._find(b["index"], b["mark"], marks)
            if cover:
                entry.cover = self._write_cover(entry.id, cover)
            self._marks[entry.id] = marks
            for old in sorted(self._entries.values(), key=lambda e: -e.opened)[_KEEP:]:
                if not old.bookmarks:
                    self._drop(old.id)
            self._save()
            return replace(entry, index=0 if entry.finished else entry.index)

    def _moved(self, source: str, size: int) -> Entry | None:
        """The entry for this same file under the path it used to have."""
        name = os.path.basename(source)
        for e in self._entries.values():
            if (e.is_file and size and e.size == size
                    and os.path.basename(e.source) == name
                    and not os.path.exists(e.source)):
                return e
        return None

    @staticmethod
    def _find(index: int, mark: str, marks: list[str]) -> int:
        """Where the saved sentence is now: the nearest one that matches."""
        if not marks:
            return 0
        at = min(index, len(marks) - 1)
        if not mark or marks[at] == mark:
            return at
        same = [i for i, m in enumerate(marks) if m == mark]
        return min(same, key=lambda i: abs(i - at)) if same else at

    def keep_place(self, entry_id: str, index: int, finished: bool = False,
                   heard: bool = True) -> None:
        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None:
                return  # removed from the library while still open
            marks = self._marks.get(entry_id, [])
            entry.index = max(0, min(index, max(entry.sentences - 1, 0)))
            entry.mark = marks[entry.index] if entry.index < len(marks) else ""
            entry.finished = finished
            entry.heard = heard
            self._save()

    def bookmark(self, entry_id: str, index: int, on: bool) -> None:
        """Add or remove the bookmark at a sentence."""
        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None:
                raise ValueError("That document is no longer in the library")
            marks = self._marks.get(entry_id, [])
            if on and not 0 <= index < len(marks):
                raise ValueError("No such sentence")
            kept = [b for b in entry.bookmarks if b["index"] != index]
            if on:
                kept.append({"index": index, "mark": marks[index]})
            entry.bookmarks = kept
            self._save()

    # -- the list ------------------------------------------------------

    def list(self) -> list[dict]:
        with self._lock:
            entries = sorted(self._entries.values(), key=lambda e: -e.opened)
            return [{**asdict(e),
                     "missing": e.is_file and not os.path.exists(e.source)}
                    for e in entries]

    def source_of(self, entry_id: str) -> str:
        with self._lock:
            entry = self._entries.get(entry_id)
        if entry is None:
            raise ValueError("That document is no longer in the library")
        return entry.source

    def remove(self, entry_id: str) -> None:
        """Forget a document. The file itself is left alone."""
        with self._lock:
            self._drop(entry_id)
            self._save()

    def _drop(self, entry_id: str) -> None:
        # Only ids already in the list, so this can never name another file.
        if self._entries.pop(entry_id, None) is not None:
            self._marks.pop(entry_id, None)
            (self._covers / f"{entry_id}.jpg").unlink(missing_ok=True)

    # -- covers --------------------------------------------------------

    def cover(self, entry_id: str) -> bytes:
        with self._lock:
            known = entry_id in self._entries
        if known:
            try:
                return (self._covers / f"{entry_id}.jpg").read_bytes()
            except OSError:
                pass
        raise ValueError("No cover for that document")

    def _write_cover(self, entry_id: str, data: bytes) -> bool:
        try:
            self._covers.mkdir(parents=True, exist_ok=True)
            (self._covers / f"{entry_id}.jpg").write_bytes(data)
            return True
        except OSError as e:
            log.warning("Could not save a cover: %s", e)
            return False


def shrink(image: bytes, name: str = "") -> bytes | None:
    """An image as a small JPEG, or None if it cannot be read.

    Book covers are often several megabytes; a shelf of them should not be.
    """
    try:
        with PDF_LOCK:
            kind = name.rsplit(".", 1)[-1].lower() if "." in name else "png"
            doc = pymupdf.open(stream=image, filetype=kind)
            try:
                page = doc[0]
                zoom = COVER_WIDTH / page.rect.width
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                return pix.tobytes("jpeg", jpg_quality=85)
            finally:
                doc.close()
    except Exception as e:  # noqa: BLE001 - a missing cover is not an error
        log.info("No cover from %s: %s", name or "image", e)
        return None
