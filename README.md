# Readout

A Speechify-style menu-bar app for macOS. Select text anywhere, hit a global
hotkey, and it starts reading aloud immediately — no paste/run/play-file
workflow. Local by default, with optional cloud voices.

## How it works

- **Global hotkey** (`⌘⇧Space`) → copies your current selection, reads it, and
  restores your previous clipboard. This is the "select text and hear it" flow.
- **Read Clipboard** menu item → read whatever text you've already copied
  (use this for long pasted articles).
- **Paste Text…** menu item → read short text you paste/type.
- Controls: Play/Pause, Stop, Skip Forward, Skip Back, plus **Engine**, **Voice**,
  and **Speed** pickers.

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

> The Kokoro model files total ~337 MB. Put them anywhere and set
> `READOUT_MODELS=/path/to/dir` if you don't want them in `./models`.

## Grant Accessibility permission (required for the hotkey)

The hotkey reads your selection by simulating ⌘C, which macOS blocks without
permission:

1. Open **System Settings → Privacy & Security → Accessibility**.
2. Add your terminal app (e.g. **Terminal** or **iTerm2**) and enable it.
3. Quit and relaunch the terminal, then run `./run.sh` again.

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
  "hotkey": "<cmd>+<shift>+<space>"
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

## Roadmap

- [x] Menu-bar app + global hotkey, local-only Kokoro
- [x] Streaming playback, play/pause/skip, voice + speed picker
- [x] Swappable engines: Kokoro (local), macOS `say` (local), Edge TTS (cloud)
- [ ] Drop a PDF → extract text → read it aloud ("audiobook" mode)
- [ ] Browser extension
