"""Global hotkey listener built on pynput."""

from __future__ import annotations

import ctypes
import logging

from pynput import keyboard

log = logging.getLogger(__name__)


def accessibility_trusted() -> bool | None:
    """Return True/False if this process is a trusted Accessibility client.

    pynput's global hotkey relies on the macOS Accessibility API. Returns
    None if the status cannot be queried.
    """
    try:
        framework = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        framework.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(framework.AXIsProcessTrusted())
    except Exception:
        return None


class GlobalHotkey:
    def __init__(self, combo: str, callback):
        self.combo = combo
        self._callback = callback
        self._hotkey = keyboard.GlobalHotKeys({combo: self._on_activate})

    def _on_activate(self) -> None:
        try:
            self._callback()
        except Exception:
            # never let an exception take down the listener thread
            log.exception("Hotkey callback raised an exception")

    def start(self) -> None:
        self._hotkey.start()
        trusted = accessibility_trusted()
        if trusted is False:
            log.warning(
                "Accessibility permission is NOT granted for this process. "
                "The global hotkey %s will not fire until you grant it in "
                "System Settings -> Privacy & Security -> Accessibility and "
                "restart the terminal app.",
                self.combo,
            )
        elif trusted is True:
            log.info("Global hotkey active: %s", self.combo)
        else:
            log.info("Global hotkey registered: %s (trust status unknown)", self.combo)

    def stop(self) -> None:
        try:
            self._hotkey.stop()
        except Exception:
            pass
