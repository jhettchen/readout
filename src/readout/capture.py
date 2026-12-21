"""Clipboard helpers and "copy the current selection" capture.

Reading a selection without losing whatever was already on the clipboard:
save clipboard -> send Cmd+C -> read clipboard -> restore old clipboard.
Sending Cmd+C via System Events requires the app (Terminal, when run via
``uv run``) to be granted Accessibility permission in System Settings.
"""

from __future__ import annotations

import logging
import subprocess
import time

log = logging.getLogger(__name__)


def _pbpaste() -> str:
    r = subprocess.run(["pbpaste"], capture_output=True, text=True)
    return r.stdout


def _pbcopy(s: str) -> None:
    subprocess.run(["pbcopy"], input=s.encode("utf-8"), capture_output=True)


def _send_copy() -> None:
    subprocess.run(
        [
            "osascript",
            "-e",
            'tell application "System Events" to keystroke "c" using {command down}',
        ],
        capture_output=True,
    )


def read_clipboard() -> str:
    """Return the current clipboard text (used by the Read Clipboard action)."""
    text = _pbpaste().strip()
    log.debug("Read clipboard: %d chars", len(text))
    return text


def capture_selection() -> str | None:
    """Copy the frontmost app's current selection and return it.

    Returns ``None`` if there was nothing selected (or copying failed).
    """
    old = _pbpaste()
    log.debug("Clipboard before capture: %d chars", len(old))
    _send_copy()
    time.sleep(0.12)
    new = _pbpaste()
    log.debug("Clipboard after Cmd+C: %d chars", len(new))
    if new != old and new.strip():
        _pbcopy(old)  # put back whatever was on the clipboard before
        log.debug("Restored original clipboard (%d chars)", len(old))
        return new.strip()
    return None
