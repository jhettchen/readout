"""Readout — a Speechify-style menu-bar app for macOS."""

from .app import run

__all__ = ["run"]


def main() -> None:
    """Console-script entry point (see pyproject.toml)."""
    run()
