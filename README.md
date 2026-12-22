# Readout

A desktop app for macOS that reads things aloud: pasted text, documents, or
a web article fetched from a URL. It highlights each sentence as it speaks
it, and you can click any sentence to start reading from there.

Three voices are available — a local neural voice, macOS's own, and Microsoft
Edge's cloud voices — and the app works offline with the first two.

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
the sidecar through Tauri's HTTP plugin, scoped to `127.0.0.1` — page code
cannot reach anything else, so a document cannot leave the machine.

The sidecar also exits on its own if the app dies without cleaning up: it
holds a stdin pipe the parent never writes to, and reads EOF when the parent
goes away.

## Sentence-by-sentence synthesis

Audio is rendered one sentence at a time rather than one document at a time.
That single decision is what makes most of the interface work:

- **The highlight is exact on every engine.** Kokoro and `say` report no
  timing data at all, so a whole-document render would leave the UI guessing
  where the voice had reached. Here the sentence being played *is* the
  sentence highlighted.
- **Skip moves by sentence**, not by a fixed slice of audio.
- **Click any sentence to read from there.**
- Sentences are rendered a few ahead, so playback stays gapless.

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
- It holds the last 200, in `~/Library/Application Support/Readout/`:
  `library.json` and a `covers` folder. `READOUT_DATA` moves both.

## The sidebar

Beside a document is its table of contents, or for a PDF, small pictures of
its pages. A PDF that carries its own outline has both, with a switch between
them. Wherever you are is marked, and clicking an entry goes there.

The button by "New", or ⌥⌘S, hides it, and that is remembered. In a window
under 720 points wide it stays closed until asked for, then covers the text
and leaves once something is picked. Documents with neither pages nor
headings have no sidebar.

## Size

**⌘+**, **⌘−** and **⌘0** resize whatever is on screen, as do the buttons at
the top right of a document. PDF pages zoom, and ⌘0 fits them to the window.
Books, Word files and other text change their text size, from 70% to 300%, and
headings, tables and pictures grow with it; the start screen follows the same
size. The line being read stays put, and both sizes are remembered.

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
- Footnotes and the numbers pointing at them are shown but not read.
- Not shown: footnotes in Word files, and pictures in Windows' EMF and WMF
  formats. Copy-protected books are refused.

### PDFs

A PDF opens as its own pages, with the sentence being read marked on the page.
**Page / Text** in the bar at the top switches to the text alone.

- Click any sentence to read from there.
- Type a page number to jump to it; **⌘+**, **⌘−** and **⌘0** zoom, as does a
  pinch.
- Running headers, footers and page numbers stay on the page but are not read.
- Scroll away while it reads and the page stays where you put it; "Back to
  sentence" returns.

A PDF stores words at positions, not paragraphs, so sentences are rebuilt from
the layout. Ordinary prose in one or more columns works well. Tables, equations
and code are read in whatever order they were drawn. Scanned PDFs have no text
to read and are refused.

## Engines

| Engine | Where it runs | Notes |
| --- | --- | --- |
| **Kokoro** | locally | Neural, offline. Needs a 337 MB model, downloaded on first use. |
| **macOS `say`** | locally | Always available, no download, no network. |
| **Edge TTS** | Microsoft's servers | 16 curated English voices. Sends the text being read. |

Each engine remembers its own voice. Kokoro's model files are verified
against a pinned SHA-256 before being installed, and cached in
`~/Library/Application Support/Readout/models`.

## Install

Download or build the app, then drag it to `/Applications`. It is
self-contained: no Python, no `uv`, no copy of this repository.

```bash
tools/build_release.sh --install
```

That freezes the sidecar with PyInstaller, builds and signs the app, and
installs it to `~/Applications`. The freeze is the slow half and is skipped
when nothing in `src/` has changed. The finished app is about 270 MB, most
of which is onnxruntime and numpy inside the frozen sidecar.

The app is signed ad-hoc, not with a Developer ID, so macOS will warn the
first time you open it. Right-click the app and choose Open to get past it.

## Using it

- **⌃⌥R** from anywhere summons the window and brings text with it: whatever
  is selected in the app you came from, or failing that the clipboard.
- **Space** plays and pauses, **←/→** move a sentence at a time.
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
uv run pytest                # 250 tests
uv run readout-sidecar       # run the backend alone; prints port and token
```

## Layout

```
src/readout/        the sidecar
  sidecar.py        HTTP API
  sentences.py      sentence splitting
  article.py        the structured document the frontend renders
  library.py        opened documents, covers and reading positions
  richtext.py       styled text, lists and tables, for EPUB and Word
  pdf_structured.py PDF layout to sentences, and page images
  engine.py         Kokoro / say / Edge
  models.py         Kokoro model download and verification
  sources/          PDF, EPUB, DOCX, HTML, text extraction
  capture.py        clipboard and selection
ui/                 the frontend: index.html, styles.css, app.js;
                    render.js draws documents, pages.js the PDF pages,
                    library.js the start screen's shelf,
                    sidebar.js the contents and page pictures
src-tauri/          the Rust shell
tools/              icon generation, release build
tests/              pytest suite
```

## Configuration

`~/.config/readout/config.json` holds the chosen engine, each engine's voice,
and the speed. The app writes it; editing it by hand works too.

## Roadmap

- Word-level highlighting (Edge TTS can report it; Kokoro and `say` cannot)
- Developer ID signing and notarization
