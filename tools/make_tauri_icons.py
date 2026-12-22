"""Generate the icon set the Tauri bundler expects, plus a tray icon.

Reuses the app-icon drawing from make_icon.py. The tray icon is drawn
separately and deliberately: macOS renders a menu-bar icon as a template,
masking it to a single colour so it can invert with the menu bar, and a
gradient squircle masked that way becomes an illegible black blob. The bars
alone survive it.

    python tools/make_tauri_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from AppKit import NSBezierPath, NSColor, NSGraphicsContext, NSImage
from Foundation import NSMakeRect

sys.path.insert(0, str(Path(__file__).parent))
from make_icon import _BARS, _draw, _write_png, build  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "src-tauri" / "icons"

# Sizes named in tauri.conf.json, plus the ones the bundler looks for.
APP_SIZES = {
    "32x32.png": 32,
    "128x128.png": 128,
    "128x128@2x.png": 256,
    "icon.png": 512,
}


def _draw_tray(px: int) -> NSImage:
    """Bars only, in black with alpha — a template image."""
    img = NSImage.alloc().initWithSize_((px, px))
    img.lockFocus()
    NSGraphicsContext.currentContext().setShouldAntialias_(True)

    count = len(_BARS)
    gap = px * 0.085
    width = (px - gap * (count - 1)) / count * 0.78
    span = width * count + gap * (count - 1)
    x = (px - span) / 2.0
    radius = width / 2.0

    NSColor.blackColor().setFill()
    for rel in _BARS:
        height = px * 0.82 * rel
        rect = NSMakeRect(x, (px - height) / 2.0, width, height)
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            rect, radius, radius
        ).fill()
        x += width + gap

    img.unlockFocus()
    img.setTemplate_(True)
    return img


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    for name, px in APP_SIZES.items():
        _write_png(_draw(px), ICONS / name)
        print(f"  {name} ({px}px)")

    # The .icns the macOS bundle uses for Dock and Finder.
    build(ICONS / "icon.icns")
    print("  icon.icns")

    for name, px in (("tray.png", 22), ("tray@2x.png", 44)):
        _write_png(_draw_tray(px), ICONS / name)
        print(f"  {name} ({px}px, template)")


if __name__ == "__main__":
    main()
