# Readout

A desktop app for macOS that opens PDFs, EPUBs, Word documents and web
articles, and reads them aloud. Documents keep their own look: PDFs show their
real pages, and books keep their chapters, pictures and formatting. Each
sentence is highlighted as it is spoken, and clicking any sentence starts
reading from there.

There is a library that reopens everything where you stopped, bookmarks, a
sidebar for finding your way around, and nine colour schemes. The look is
inspired by the first Macs, and the reading experience by Speechify.

Speech comes from one of three engines: a local neural one, macOS's own
voices, or Microsoft Edge's cloud voices. The first two work offline.

## How it works

The interface is a [Tauri](https://tauri.app) app: a Rust shell around a
WebView, with the reading surface written in plain HTML, CSS and JavaScript.
There is no Node, no bundler and no frontend build step.

Speech and document handling stay in Python, which runs as a *sidecar*: a
child process the Rust shell starts, supervises and shuts down with it. The
two talk over HTTP on a loopback port, behind a bearer token.

```
┌─ Readout.app ────────────────────────────────────┐
│  Rust: window · tray · global hotkey ⌃⌥R         │
│  ┌─ WebView ────────────────────────────────┐    │
│  │  reader · player bar · highlighting      │    │
│  │  audio playback (Web Audio)              │    │
│  └──────────────────────────────────────────┘    │
└───────────────┬──────────────────────────────────┘
                │  127.0.0.1:<random port>, bearer token
┌───────────────▼──────────────────────────────────┐
│  Python sidecar (frozen with PyInstaller)        │
│  sources/ · engine.py · sentences.py · models.py │
└──────────────────────────────────────────────────┘
```

The port and token are passed to the Rust side as a single JSON line on the
sidecar's stdout. They are never written to disk or put on a command line,
where other processes on the machine could read them. The WebView reaches
the sidecar through Tauri's HTTP plugin, which is scoped to `127.0.0.1`.

Documents are opened and read on your Mac. Text leaves it only with the Edge
engine, which sends each passage to Microsoft to be spoken. The only other
connections are fetching a link you paste and downloading the Kokoro model.

The sidecar also exits on its own if the app dies without cleaning up: it
holds a stdin pipe the parent never writes to, and reads EOF when the parent
goes away.

## Passages and sentences

Audio is rendered a passage at a time: a few sentences of one paragraph,
spoken together. A voice given one sentence at a time starts afresh with each,
which sounds disjointed however good it is.

The highlight still goes by sentence, because each passage comes back with the
time every sentence in it starts:

- **Kokoro** reports how long each sound lasts, so counting the sounds in each
  sentence says where the next begins.
- **Edge** reports when each word is said, which is matched to the text.
- **`say`** reports nothing, so it is still given one sentence at a time.

So **skip moves by sentence**, and **clicking any sentence reads from there**.
The first passage after pressing play is short, to be ready soon, and they get
longer from there. Clicking somewhere else interrupts whatever Kokoro was
preparing.

Splitting is rule-based rather than a language model, because the sidecar is
frozen and every dependency is weight. It handles titles against
sentence-ending abbreviations (`Mr. Jones` does not split; `3 p.m. They left`
does), initials, dotted acronyms, decimals, ellipses, and dialogue — a
boundary requires what follows to look like a sentence start, which is what
keeps `"Is that so?" she asked.` together.

## The library

The start screen lists the documents and articles opened before, newest
first, with a cover, how far you got and how long is left. Opening one goes
back to that sentence, even if the file has been edited or moved and opened
again from its new place.

- It keeps paths, not copies. The × on a cover forgets the document and
  leaves the file alone; articles are fetched again each time.
- Pasted text, and anything read with the hotkey, is not remembered.
- It holds the last 200, and never drops anything that has bookmarks. It lives
  in `~/Library/Application Support/Readout/`: `library.json` and a `covers`
  folder. `READOUT_DATA` moves both.

## The sidebar

Beside a document is its table of contents, or for a PDF, small pictures of
its pages. A PDF that carries its own outline has both, with a switch between
them. Wherever you are is marked, and clicking an entry goes there.

The button by "New", or ⌥⌘S, hides it, and that is remembered. In a window
under 720 points wide it stays closed until asked for, then covers the text
and leaves once something is picked. Documents with no pages, headings or
bookmarks have no sidebar.

## Bookmarks

**⌘D**, or the ribbon at the top left, bookmarks the sentence being read, or
the first one on screen if you have scrolled away from it. Doing it again there
removes it. A ribbon in the margin shows where each one is.

The sidebar lists them under Bookmarks. Clicking one goes there, ready to
play from that sentence; the × beside it, or the Delete key, removes it.

They are saved with the document in the library and follow their sentences if
the file is edited, so removing the document there removes them too. Pasted
text is not remembered and cannot have any.

## Size

**⌘+**, **⌘−** and **⌘0** resize whatever is on screen, as do the buttons at
the top right of a document. PDF pages zoom, and ⌘0 fits them to the window.
Books, Word files and other text change their text size, from 70% to 300%, and
headings, tables and pictures grow with it; the start screen follows the same
size. The line being read stays put, and both sizes are remembered.

## Colours

Nine schemes, from the menu at the top right: Black & white, Reverse,
Platinum, Sepia, Forest floor, Pastel pink, Green screen, Amber and Game Boy.
Until one is chosen, it follows the system between the first two. PDF pages
keep their own colours in all of them.

## Supported formats

| Source | Handled by |
| --- | --- |
| Pasted or typed text | — |
| `.txt`, `.md` | built-in, with BOM/encoding detection |
| `.pdf` | PyMuPDF |
| `.epub` | built-in, with BeautifulSoup and lxml |
| `.docx` | python-docx |
| `.html`, URLs | trafilatura |

Fetched articles keep their headings, quotes and lists: trafilatura's XML
output is parsed into a small fixed set of block kinds, so no third-party
HTML ever reaches the WebView. Reference markers like `[1]` and
`[citation needed]` are stripped, since a reader's eye skips them but a voice
would read them out.

### Books and Word documents

EPUB and `.docx` files keep their headings, bold and italics, pictures, lists
and tables, set in Readout's own type.

- A bar at the top moves between chapters. They come from a book's table of
  contents, or from the headings when it has none and in Word.
- A table is read a row at a time; numbered steps are read with their number.
- Footnotes and the numbers pointing at them are shown but not read. Many
  books, scanned ones above all, do not label either: footnotes are then known
  by their class name, and their numbers by a note that answers to them.
- A sentence cut in two by a footnote is read, and highlighted, as one.
- Brackets that only point elsewhere, such as `[Cf. pp. 494 and 520.]` or
  `(Freud, 1900a, 57)`, are skipped. Brackets that say something are read.
- Not shown: footnotes in Word files, and pictures in Windows' EMF and WMF
  formats. Copy-protected books are refused.

### PDFs

A PDF opens as its own pages, with the sentence being read marked on the page.
**Page / Text** in the bar at the top switches to the text alone.

- Click any sentence to read from there.
- Type a page number to jump to it; **⌘+**, **⌘−** and **⌘0** zoom, as does a
  pinch.
- Running headers, footers and page numbers stay on the page but are not read.
- Footnotes, and the small numbers that point to them, are shown and not read.
  A sentence that a footnote or the end of a page cuts in two is read as one.
- Brackets that only point elsewhere are skipped, as in books.
- Scroll away while it reads and the page stays where you put it; "Back to
  sentence" returns.

A PDF stores words at positions, not paragraphs, so sentences are rebuilt from
the layout. A footnote is recognised as small type at the foot of a page that
starts with a number, or a mark such as `*`, that the text above also has.
Notes gathered at the end of a chapter or book are read like any other text.
Ordinary prose in one or more columns works well. Tables, equations
and code are read in whatever order they were drawn. Scanned PDFs have no text
to read and are refused.

## Engines

| Engine | Where it runs | Notes |
| --- | --- | --- |
| **Kokoro** | locally | Neural, offline. Needs a 337 MB model, downloaded on first use. |
| **macOS `say`** | locally | Always available, no download, no network. |
| **Edge TTS** | Microsoft's servers | 16 curated English voices. Sends the text being read. |

Readout starts on the Mac's own voices, which need no download. Each engine
remembers its own voice. Kokoro's model files are verified
against a pinned SHA-256 before being installed, and cached in
`~/Library/Application Support/Readout/models`.

## Install

There is no download yet, so the app has to be built. That needs a Mac with:

- Xcode's command line tools (`xcode-select --install`)
- [uv](https://docs.astral.sh/uv/), which also fetches Python 3.12
- [Rust](https://rustup.rs), and Tauri's command line tool:
  `cargo install tauri-cli --version "^2" --locked`

Then, from a copy of this repository:

```bash
tools/build_release.sh --install
```

That freezes the sidecar with PyInstaller, builds and signs the app, and
installs it to `~/Applications`. The freeze is the slow half and is skipped
when nothing in `src/` has changed. The finished app is about 270 MB, most
of which is onnxruntime and numpy inside the frozen sidecar. It is
self-contained: running it needs no Python, no `uv` and no copy of this
repository.

It needs macOS 14 or later, and has been built and tested only on Apple
silicon. It is signed ad-hoc, not
with a Developer ID, so a copy sent to another Mac will be blocked at first;
System Settings → Privacy & Security has the button to open it anyway.

## Using it

- **⌃⌥R** from anywhere summons the window and brings text with it: whatever
  is selected in the app you came from, or failing that the clipboard.
- **Space** plays and pauses, **←/→** move a sentence at a time, and **Esc**
  goes back to the start screen.
- **⌘+**, **⌘−** and **⌘0** change the size; **⌥⌘S** shows or hides the
  sidebar; **⌘D** adds or removes a bookmark.
- Drop a document anywhere on the window to read it.
- Closing the window leaves Readout in the menu bar; quit from there.

The hotkey is bound through Carbon, which needs no Accessibility permission.
Capturing the *selection* does need it — without the grant, ⌃⌥R quietly falls
back to the clipboard. macOS claims ⌘⇧Space for itself, which is why the
hotkey is ⌃⌥R.

## Development

```bash
uv sync                      # Python side
cd src-tauri && cargo tauri dev   # run against `uv run readout-sidecar`
```

In development the Rust shell falls back to running the sidecar through
`uv` from this checkout, so there is no need to freeze it on every change.
A bundled sidecar always wins when one is present.

```bash
uv run pytest                # 350 tests
uv run readout-sidecar       # run the backend alone; prints port and token
```

## Layout

```
src/readout/        the sidecar
  sidecar.py        HTTP API
  sentences.py      sentence splitting
  article.py        the structured document the frontend renders
  library.py        opened documents, covers, reading positions, bookmarks
  references.py     brackets not worth reading, and page shorthand
  notes.py          unlabelled footnotes, and the sentences they cut
  richtext.py       styled text, lists and tables, for EPUB and Word
  pdf_structured.py PDF layout to sentences, and page images
  engine.py         Kokoro / say / Edge
  models.py         Kokoro model download and verification
  web_structured.py articles and HTML files, headings and lists kept
  sources/          PDF, EPUB, DOCX, HTML, text extraction
  capture.py        clipboard and selection
ui/                 the frontend: index.html, styles.css, app.js;
                    render.js draws documents, pages.js the PDF pages,
                    passages.js decides what is spoken together,
                    library.js the start screen's shelf,
                    sidebar.js the contents, page pictures and
                    bookmarks
src-tauri/          the Rust shell
tools/              icon generation, release build, licence texts
tests/              pytest suite
```

## Configuration

`~/.config/readout/config.json` holds the chosen engine, each engine's voice,
and the speed. The app writes it; editing it by hand works too.

These environment variables are for development:

| Variable | Does |
| --- | --- |
| `READOUT_DATA` | moves the library |
| `READOUT_MODELS` | says where Kokoro's model files are |
| `READOUT_LOG_FILE` | also writes the log to a file |
| `READOUT_DEBUG` | logs more |

## Roadmap

- Search within a document
- Time left in the chapter and the whole document
- Media keys and AirPods controls
- A signed download, so it opens on any Apple silicon Mac
- Save a chapter or document as audio
- Scanned PDFs, using the Mac's own text recognition
- Custom pronunciations
- Sleep timer
- Word-level highlighting

## Credits

Readout was built with AI models. DeepSeek Pro wrote the original version, a
menu-bar app that read selected text and documents aloud; that is everything
in the first commit. Its speech engines and clipboard capture are still in use
nearly unchanged.

Claude has done the work since, through Claude Code (Opus 5 and 5.6).

(The first commit names Claude as co-author. That is a mistake: the code in it
is DeepSeek's.)

## Licence

Copyright (C) 2026 jhettchen. Readout is free software under the
[GNU Affero General Public License](../LICENSE), version 3 or later: use it,
change it and share it, and if you pass on a changed version, share its source
under the same terms. It comes with no warranty.

PyMuPDF, which reads the PDFs, is under the AGPL as well.
