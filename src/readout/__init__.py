"""Readout — read anything aloud.

The package imports nothing at module level. The sidecar is frozen with
PyInstaller, and a module-level import here is one the frozen binary must
carry whether it needs it or not.

The user interface is the Tauri app in ``src-tauri``; this package is its
speech and document backend. See ``readout.sidecar`` for the HTTP API.
"""

__all__ = ["main"]


def main() -> None:
    """Console-script entry point: run the sidecar (see pyproject.toml)."""
    from .sidecar import main as _main

    _main()
