"""Generate the icon set the Tauri bundler expects, plus the menu-bar icon.

    python tools/make_tauri_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from make_icon import build, write_app_icon, write_tray_icon  # noqa: E402

ICONS = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

# Sizes named in tauri.conf.json, plus the one the bundler looks for.
APP_SIZES = {
    "32x32.png": 32,
    "128x128.png": 128,
    "128x128@2x.png": 256,
    "icon.png": 512,
}


def main() -> None:
    ICONS.mkdir(parents=True, exist_ok=True)
    for name, px in APP_SIZES.items():
        write_app_icon(px, ICONS / name)
        print(f"  {name} ({px}px)")

    # The .icns the macOS bundle uses for Dock and Finder.
    build(ICONS / "icon.icns")
    print("  icon.icns")

    write_tray_icon(ICONS / "tray.png")
    print("  tray.png (36px, template)")


if __name__ == "__main__":
    main()
