# Readout

A Speechify-style menu-bar app for macOS. Select text anywhere, hit a global
hotkey, and it starts reading aloud immediately — no paste/run/play-file
workflow. Local by default, with optional cloud voices.

For longer material there's a **Reader window**: drop in a PDF, EPUB, Word
document, or article URL and have the whole thing read to you.

## How it works

- **Global hotkey** (`⌃⌥R`) → copies your current selection, reads it, and
  restores your previous clipboard. This is the "select text and hear it" flow.
- **Read Clipboard** menu item → read whatever text you've already copied
  (use this for long pasted articles).
- **Paste Text…** menu item → read short text you paste/type.
- **Open Reader…** menu item → open the Reader window for files and URLs.
- Controls: Play/Pause, Stop, Skip Forward, Skip Back, plus **Engine**, **Voice**,
  and **Speed** pickers.

> Skip Forward/Back move by one audio chunk, not by sentence or paragraph. How
> far that is depends on the engine: Kokoro streams a chunk per phrase, while
> `say` and Edge TTS are sliced into fixed ~200 ms chunks. Treat skip as a nudge
> past a stumble rather than real navigation.

## The Reader window

**Open Reader…** opens a single-page window that is input, drop target, and
preview all at once. A toolbar across the top holds Browse / Load URL / Engine /
Voice / Speed; a transport bar along the bottom holds Read / Play-Pause / Stop /
Skip.

Three ways to get text in:

- **Drag and drop** a file onto the window.
- **Browse…** to pick a file.
- Paste a URL into the text area and hit **Load URL** to pull the article text.

Whatever loads lands in the text area as editable plain text — trim the
front matter or footnotes before hitting **Read**. The status line reports the
source and word count.

### Supported formats

| Format | Extensions | Extracted with | Notes |
| --- | --- | --- | --- |
| PDF | `.pdf` | PyMuPDF | Text-layer only; a scanned PDF with no selectable text is reported as such rather than read as silence |
| EPUB | `.epub` | ebooklib + BeautifulSoup | Chapters are read in spine order |
| Word | `.docx` | python-docx | Includes table cell contents |
| HTML | `.html`, `.htm` | trafilatura | Article text only; boilerplate stripped |
| Web page | *(URL)* | trafilatura | Fetches, then strips nav/comments |
| Plain text | `.txt`, `.md`, `.rst`, and anything else | built-in | UTF-8/UTF-16 detected, falls back to latin-1 |

Password-protected PDFs and pages with no readable article text surface a plain
error in the status line.

## Engines

The app has a swappable **Engine** menu so you can pick the voice that fits the
text:

| Engine | Type | Best for | Notes |
| --- | --- | --- | --- |
| **Kokoro (local)** | local, ONNX | privacy + instant streaming | near real-time on Apple Silicon, 54 voices |
| **macOS say (local)** | local, built-in | better pronunciation of proper nouns | free, no network, ~44 English voices |
| **Edge TTS (cloud)** | cloud, Azure neural | best naturalness & pronunciation | needs internet, 16 curated English voices |

> **Why switch engines?** Kokoro's phonemizer (espeak-ng) mispronounces some
> proper nouns (e.g. "Hegel" → "Hedge-el"). The macOS `say` voices and Edge TTS
> use much larger pronunciation lexicons, so they handle names like *Hegel*,
> *Kantian*, and *Brandom* correctly.

Each engine remembers its own last-used voice.

## Setup

```bash
# 1. One-time: install uv (isolated Python 3.12)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Download the Kokoro model files into models/ (only needed for the
#    "Kokoro (local)" engine; the say/edge engines need no model files)
mkdir -p models
curl -L -o models/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx
curl -L -o models/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin

# 3. Run it
./run.sh
```

> The Kokoro model files total ~337 MB and are gitignored. Put them anywhere and
> set `READOUT_MODELS=/path/to/dir` if you don't want them in `./models`.

## Install as an app (no terminal)

```bash
uv run python tools/build_app.py        # -> ~/Applications/Readout.app
```

That builds a double-clickable `Readout.app` you can launch from Finder,
Spotlight or the Dock, and drag into **Login Items** to start at login. It is a
launcher bundle, not a frozen app: the executable is a small script that runs
`uv run readout` from this checkout, so the 337 MB of model files stay out of
the bundle and the app always runs the current source. Rebuild it after moving
the checkout. Logs go to `~/Library/Logs/Readout.log`.

Launching from the bundle also fixes permission attribution: macOS grants
Accessibility to the *launching* app, so a terminal launch grants it to
Terminal, while the bundle is granted as **Readout** in System Settings and
keeps that grant on its own.

## Grant Accessibility permission (required for the hotkey)

The hotkey reads your selection by simulating ⌘C, which macOS blocks without
permission:

1. Open **System Settings → Privacy & Security → Accessibility**.
2. Enable **Readout** (or, if you launched with `./run.sh`, your terminal app).
3. Quit and relaunch Readout.

> The default used to be `⌘⇧Space`, which macOS reserves for Siri/Spotlight.
> pynput listens passively and cannot suppress a keystroke the system has
> claimed, so that shortcut could never fire — pressing it opened Siri instead.
> A config still holding it is migrated to `⌃⌥R` on launch.

If the hotkey is flaky, you can still copy text manually and use
**Read Clipboard** from the menu.

## Configuration

Settings are stored at `~/.config/readout/config.json`:

```json
{
  "engine": "kokoro",
  "voices": {
    "kokoro": "af_heart",
    "say": "Samantha",
    "edge": "en-US-AriaNeural"
  },
  "speed": 1.0,
  "hotkey": "<ctrl>+<alt>+r"
}
```

- `engine` — `"kokoro"`, `"say"`, or `"edge"`.
- `voices` — per-engine default voice (set automatically when you change the
  Voice menu, so you usually don't edit this by hand).
- `speed` — playback multiplier.
- `hotkey` — pynput format, e.g. `<ctrl>+<alt>+<space>`.

## Logging

The app logs to stderr. For more detail:

```bash
READOUT_DEBUG=1 ./run.sh              # verbose debug logging
READOUT_LOG_FILE=~/kr.log ./run.sh    # also write to a file
```

## Tests

The document extractors are covered by a pytest suite that builds real PDF,
DOCX, and EPUB fixtures on the fly and never touches the network:

```bash
uv run pytest
```

The audio and UI layers (engines, player, menu bar, AppKit window) are not
covered — they need a sound device and a window server.

## Layout

```
src/readout/
├── app.py        # menu-bar app; marshals all work onto the main thread
├── engine.py     # Engine interface + Kokoro / say / Edge TTS backends
├── window.py     # native AppKit Reader window
├── player.py     # streaming PortAudio playback, play/pause/skip
├── capture.py    # clipboard round-trip for "read my selection"
├── hotkey.py     # global hotkey + Accessibility trust check
├── config.py     # paths, defaults, settings persistence
├── log.py        # logging setup
└── sources/      # PDF / EPUB / DOCX / HTML / URL / text extraction

tests/            # pytest suite covering sources/
tools/            # icon + .app bundle builders
```

## Roadmap

- [x] Menu-bar app + global hotkey, local-only Kokoro
- [x] Streaming playback, play/pause/skip, voice + speed picker
- [x] Swappable engines: Kokoro (local), macOS `say` (local), Edge TTS (cloud)
- [x] Reader window: drop a PDF/EPUB/DOCX or load a URL → read it aloud
- [ ] True audiobook mode: remember position, resume, chapter navigation
- [ ] Sentence/paragraph-level skip instead of fixed audio chunks
- [ ] OCR fallback for scanned PDFs
- [ ] Browser extension
