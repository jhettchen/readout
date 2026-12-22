"""Readout — read anything aloud.

The package deliberately imports nothing at module level. The sidecar is
frozen with PyInstaller and must not drag in rumps, AppKit or PyObjC: those
belong to the old menu-bar front end, which the Tauri app replaces, and a
frozen binary that imports them fails at startup on a machine where they are
not installed.
"""

__all__ = ["run", "main"]


def run() -> None:
    """Start the legacy menu-bar app (kept until the Tauri app supersedes it)."""
    from .app import run as _run

    _run()


def main() -> None:
    """Console-script entry point (see pyproject.toml)."""
    run()
