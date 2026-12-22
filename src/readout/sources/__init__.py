"""Document extraction: turn files, URLs, and pasted text into normalized text.

The rest of the app only ever sees a :class:`Document`, so the UI never has to
care whether the source was a PDF, EPUB, web page, or plain text.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


class SourceError(Exception):
    """Raised when a document cannot be loaded or extracted."""


class NoTextError(SourceError):
    """Raised when a document loads but contains no extractable text."""


def _normalize(text: str) -> str:
    """Collapse excessive blank lines and strip trailing whitespace per line."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if not ln.strip():
            blank += 1
            if blank <= 2:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    while out and not out[0]:
        out.pop(0)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


@dataclass
class Document:
    text: str
    source: str  # display label: filename, URL, or "Pasted text"
    kind: str  # 'text' | 'pdf' | 'epub' | 'docx' | 'html' | 'url'
    title: str = ""

    def __post_init__(self) -> None:
        self.text = _normalize(self.text)
        if not self.text.strip():
            raise NoTextError(f"No extractable text in {self.source}")
        if not self.title:
            self.title = self.source

    @property
    def word_count(self) -> int:
        return len(self.text.split())


def from_text(text: str) -> Document:
    return Document(text=text, source="Pasted text", kind="text")


def from_file(path: str | Path) -> Document:
    path = Path(path).expanduser()
    if not path.exists():
        raise SourceError(f"File not found: {path}")
    ext = path.suffix.lower().lstrip(".")

    if ext == "pdf":
        from .pdf import extract_pdf

        return Document(text=extract_pdf(path), source=path.name, kind="pdf", title=path.stem)
    if ext == "epub":
        from .epub import extract_epub

        return Document(text=extract_epub(path), source=path.name, kind="epub", title=path.stem)
    if ext == "docx":
        from .docx import extract_docx

        return Document(text=extract_docx(path), source=path.name, kind="docx", title=path.stem)
    if ext in ("html", "htm"):
        from .web import extract_html

        return Document(text=extract_html(path), source=path.name, kind="html", title=path.stem)

    if ext == "rtf":
        # Read as plain text it would be mostly formatting codes.
        raise SourceError("Readout cannot open RTF files. Save it as a Word "
                          "document or plain text first.")

    # Everything else: treat as plain text (covers .txt/.md/.rst and friends).
    from .text import extract_text

    return Document(text=extract_text(path), source=path.name, kind="text", title=path.stem)


def from_url(url: str) -> Document:
    from .web import extract_url

    text, title = extract_url(url)
    return Document(text=text, source=url, kind="url", title=title or url)


SUPPORTED_EXTENSIONS = [
    "pdf",
    "epub",
    "docx",
    "html",
    "htm",
    "txt",
    "text",
    "md",
    "markdown",
    "rst",
]
