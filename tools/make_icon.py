"""Draw Readout's app icon and write an .icns, using AppKit only.

No image libraries involved: the glyph is five rounded bars over a gradient
rounded square, which stays legible down to 16pt where a detailed mark would
turn to mush.

    python tools/make_icon.py out/Readout.icns
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from AppKit import (
    NSBezierPath,
    NSBitmapImageRep,
    NSColor,
    NSGradient,
    NSGraphicsContext,
    NSImage,
)
from Foundation import NSMakeRect

_PNG = 4  # NSBitmapImageFileTypePNG
# (size, scale) pairs iconutil expects in an .iconset.
_VARIANTS = [(s, m) for s in (16, 32, 128, 256, 512) for m in (1, 2)]

_TOP = (0.42, 0.35, 0.89)  # indigo
_BOTTOM = (0.25, 0.18, 0.62)  # deeper violet
_BARS = (0.30, 0.56, 0.84, 0.62, 0.38)  # relative bar heights


def _draw(px: int) -> NSImage:
    img = NSImage.alloc().initWithSize_((px, px))
    img.lockFocus()
    ctx = NSGraphicsContext.currentContext()
    ctx.setShouldAntialias_(True)

    # Rounded-square background, matching macOS's squircle proportions.
    inset = px * 0.055
    radius = px * 0.225
    body = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(inset, inset, px - 2 * inset, px - 2 * inset), radius, radius
    )
    NSGradient.alloc().initWithStartingColor_endingColor_(
        NSColor.colorWithCalibratedRed_green_blue_alpha_(*_BOTTOM, 1.0),
        NSColor.colorWithCalibratedRed_green_blue_alpha_(*_TOP, 1.0),
    ).drawInBezierPath_angle_(body, 90.0)

    # Waveform bars, centred.
    NSColor.whiteColor().setFill()
    bar_w = px * 0.078
    gap = px * 0.055
    span = len(_BARS) * bar_w + (len(_BARS) - 1) * gap
    x = (px - span) / 2.0
    for rel in _BARS:
        h = px * rel
        bar = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x, (px - h) / 2.0, bar_w, h), bar_w / 2.0, bar_w / 2.0
        )
        bar.fill()
        x += bar_w + gap

    img.unlockFocus()
    return img


def _write_png(img: NSImage, path: Path) -> None:
    tiff = img.TIFFRepresentation()
    rep = NSBitmapImageRep.imageRepWithData_(tiff)
    data = rep.representationUsingType_properties_(_PNG, {})
    if not data.writeToFile_atomically_(str(path), True):
        raise RuntimeError(f"could not write {path}")


def build(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "Readout.iconset"
        iconset.mkdir()
        for size, mult in _VARIANTS:
            px = size * mult
            suffix = "" if mult == 1 else "@2x"
            _write_png(_draw(px), iconset / f"icon_{size}x{size}{suffix}.png")
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True
        )
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "Readout.icns")
    print("wrote", build(target.expanduser().resolve()))
