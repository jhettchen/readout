"""Paths, defaults, and tiny settings persistence for Readout."""

from __future__ import annotations

import json
import os
from pathlib import Path

SAMPLE_RATE = 24000
# The Mac's own voices work at once; Kokoro sounds better, but needs a large
# download first, so it is something to choose rather than where to start.
DEFAULT_ENGINE = "say"
DEFAULT_VOICES = {
    "kokoro": "af_heart",
    "say": "Samantha",
    "edge": "en-US-AriaNeural",
}
DEFAULT_SPEED = 1.0
# ⌘⇧Space collides with macOS's own Siri/Spotlight bindings, and pynput is a
# passive listener that cannot suppress a keystroke the system has claimed, so
# the system wins and Readout never sees it. ⌃⌥R is unclaimed by default.
DEFAULT_HOTKEY = "<ctrl>+<alt>+r"

# Hotkeys that shipped as a previous default and are known to be unusable.
# A config still holding one of these is migrated to DEFAULT_HOTKEY on load,
# rather than leaving the user with a shortcut that silently does nothing.
SUPERSEDED_HOTKEYS = frozenset({"<cmd>+<shift>+<space>"})
SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "readout"
CONFIG_PATH = CONFIG_DIR / "config.json"

VERSION_FALLBACK = "0.1.0"


def get_version() -> str:
    """Return the installed version, reading it from pyproject metadata.

    The single source of truth is ``version`` in ``pyproject.toml``. This
    falls back to ``VERSION_FALLBACK`` only when the package metadata isn't
    available (e.g. running straight from source without an install).
    """
    try:
        from importlib.metadata import version

        return version("readout")
    except Exception:
        return VERSION_FALLBACK

_HOTKEY_SYMBOLS = {
    "cmd": "\u2318",
    "shift": "\u21e7",
    "ctrl": "\u2303",
    "alt": "\u2325",
    "option": "\u2325",
    "space": "Space",
    "enter": "\u23ce",
    "return": "\u23ce",
    "tab": "Tab",
}


def find_model(filename: str) -> Path | None:
    """Locate a model file across a few sensible places."""
    candidates: list[Path] = []
    env_dir = os.environ.get("READOUT_MODELS")
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path.cwd() / "models")
    # source layout: <repo>/src/readout/config.py -> <repo>/models
    candidates.append(Path(__file__).resolve().parent.parent.parent / "models")
    candidates.append(Path.home() / "readout" / "models")
    # Where the app downloads them on first use.
    if os.sys.platform == "darwin":
        candidates.append(
            Path.home() / "Library" / "Application Support" / "Readout" / "models"
        )
    else:
        candidates.append(Path.home() / ".local" / "share" / "readout" / "models")
    for base in candidates:
        p = base / filename
        if p.exists():
            return p
    return None


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


def format_hotkey(combo: str) -> str:
    """Turn a pynput combo string like '<cmd>+<shift>+<space>' into '⌘⇧Space'."""
    parts = combo.replace("<", "").replace(">", "").split("+")
    return "".join(_HOTKEY_SYMBOLS.get(p.lower(), p.title()) for p in parts)
