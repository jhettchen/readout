"""Draw Readout's icons as pixel art and write the .icns, using AppKit only.

The mark is a page being read aloud, drawn as a 1-bit icon the way classic
Mac OS icons were: whole black and white pixels, no greys and no gradients.
It sits on a white rounded tile, because macOS puts icons of any other shape
on a grey one.

There are two drawings. The detailed one has 32 x 32 cells; the simple one is
for 64 pixels and under, and the menu bar, where the detailed one's lines
would blur together. Every cell is a whole number of pixels at every size, so
edges stay sharp.

    python tools/make_icon.py out/Readout.icns
"""

from __future__ import annotations

import math
import subprocess
import sys
import tempfile
from pathlib import Path

from AppKit import (
    NSBezierPath,
    NSBitmapImageRep,
    NSColor,
    NSDeviceRGBColorSpace,
    NSGraphicsContext,
    NSRectFill,
)
from Foundation import NSMakeRect

_PNG = 4  # NSBitmapImageFileTypePNG
# (size, scale) pairs for the .iconset. Nothing under 64 pixels: macOS 27 puts
# an icon's own 16 and 32 pixel drawings on a grey tile, whatever their shape,
# but shrinks a larger one cleanly when they are missing.
_VARIANTS = [(32, 2)] + [(s, m) for s in (128, 256, 512) for m in (1, 2)]

# "#" is black; anything else shows the white tile.
PAGE = """
############...............
#..........##..............
#..........#.#.............
#..........#..#............
#..######..#...#...........
#..........#....#..........
#..........#######....#....
#..######........#.....#...
#................#.....#...
#................#..#...#..
#..############..#...#..#..
#................#...#...#.
#................#.#..#..#.
#.##############.#..#.#..#.
#.##############.#..#.#..#.
#.##..........##.#..#.#..#.
#.##############.#..#.#..#.
#.##############.#.#..#..#.
#................#...#...#.
#................#...#..#..
#..############..#..#...#..
#................#.....#...
#................#.....#...
#..########......#....#....
#................#.........
#................#.........
#................#.........
##################.........
""".split()

SMALL_PAGE = """
######......
#....##.....
#.##.###....
#......#..#.
#......#...#
#.####.#.#.#
#.####.#.#.#
#......#...#
#.####.#..#.
#......#....
########....
""".split()

# Pixels per cell, and how much of the canvas the tile fills. macOS expects
# about 0.82, and shrinks a larger tile onto a grey one.
_LAYOUT = {
    32: (SMALL_PAGE, 2, 0.82),
    64: (SMALL_PAGE, 3, 0.82),
    128: (PAGE, 3, 0.82),
    256: (PAGE, 5, 0.805),
    512: (PAGE, 11, 0.805),
    1024: (PAGE, 22, 0.805),
}


def _tile(px: int, side: float) -> NSBezierPath:
    """The rounded square macOS uses, as a superellipse centred on the canvas."""
    path = NSBezierPath.bezierPath()
    centre, radius = px / 2, side / 2
    for i in range(240):
        t = 2 * math.pi * i / 240
        x = centre + radius * math.copysign(abs(math.cos(t)) ** 0.4, math.cos(t))
        y = centre + radius * math.copysign(abs(math.sin(t)) ** 0.4, math.sin(t))
        (path.lineToPoint_ if i else path.moveToPoint_)((x, y))
    path.closePath()
    return path


def _cells(rows: list[str], px: int, cell: int) -> None:
    """Fill the black cells, centred on whole pixels."""
    left = (px - len(rows[0]) * cell) // 2
    top = (px - len(rows) * cell) // 2
    NSColor.blackColor().setFill()
    for r, row in enumerate(rows):
        for c, mark in enumerate(row):
            if mark == "#":
                y = px - top - (r + 1) * cell  # AppKit counts from the bottom
                NSRectFill(NSMakeRect(left + c * cell, y, cell, cell))


def write_png(px: int, path: Path, draw) -> None:
    """Run ``draw`` on a transparent canvas of exactly ``px`` pixels.

    A bitmap of its own rather than an NSImage, which on a Retina Mac comes
    out at twice the size asked for.
    """
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(  # noqa: E501
        None, px, px, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0
    )
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(
            NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        )
        draw()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(_PNG, {})
    if not data.writeToFile_atomically_(str(path), True):
        raise RuntimeError(f"could not write {path}")


def write_app_icon(px: int, path: Path) -> None:
    rows, cell, fill = _LAYOUT[px]

    def draw() -> None:
        # No outline: macOS trims icons to a tile shape of its own and gives
        # that an edge, which would leave slivers of one drawn here.
        NSColor.whiteColor().setFill()
        _tile(px, px * fill).fill()
        _cells(rows, px, cell)

    write_png(px, path, draw)


def write_tray_icon(path: Path) -> None:
    """The simple page in black on clear, for macOS to tint as a template.

    Shown 18 points high, so 36 pixels is exact on a Retina display.
    """
    write_png(36, path, lambda: _cells(SMALL_PAGE, 36, 3))


def build(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "Readout.iconset"
        iconset.mkdir()
        for size, mult in _VARIANTS:
            suffix = "" if mult == 1 else "@2x"
            write_app_icon(size * mult, iconset / f"icon_{size}x{size}{suffix}.png")
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True
        )
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "Readout.icns")
    print("wrote", build(target.expanduser().resolve()))
