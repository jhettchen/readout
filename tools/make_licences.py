"""Gather the licences of everything inside Readout.app into one text file.

    uv run python tools/make_licences.py build/THIRD-PARTY-LICENSES.txt

Python packages are found by following readout's own requirements, and Rust
crates by asking cargo, so a new dependency is picked up without being listed
here. A package that ships no licence text is still named, with the licence it
declares.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
TARGET = "aarch64-apple-darwin"
LICENCE = re.compile(r"(licen[cs]e|copying|notice|copyright)", re.I)
SOURCE = "https://github.com/jhettchen/readout"

# Shipped inside a package that says nothing about them itself.
NOTES = {
    "espeakng-loader": "Contains eSpeak NG, GPL-3.0-or-later: "
                       "https://github.com/espeak-ng/espeak-ng",
    "soundfile": "Contains libsndfile, LGPL-2.1-or-later: "
                 "https://github.com/libsndfile/libsndfile",
    "pymupdf": "Contains MuPDF, AGPL-3.0: https://mupdf.com",
}


def python_packages() -> dict[str, Distribution]:
    found: dict[str, Distribution] = {}

    def visit(name: str, extras: set[str]) -> None:
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in found:
            return
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            return  # optional, or for another system
        found[key] = dist
        for line in dist.requires or []:
            need = Requirement(line)
            if need.marker is None or any(
                    need.marker.evaluate({"extra": e}) for e in extras or {""}):
                visit(need.name, need.extras)

    visit("readout", set())
    del found["readout"]
    return found


def python_entries():
    for key, dist in sorted(python_packages().items()):
        meta = dist.metadata
        kinds = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or []
                 if c.startswith("License ::")]
        declared = (meta.get("License-Expression") or ", ".join(kinds)
                    or (meta.get("License") or "").split("\n")[0] or "see below")
        texts = [Path(dist.locate_file(f)) for f in dist.files or []
                 if LICENCE.search(f.name) and f.suffix not in (".py", ".pyc")]
        yield f"{meta['Name']} {dist.version}", declared, NOTES.get(key), texts


def rust_entries():
    out = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--locked",
         "--filter-platform", TARGET],
        cwd=ROOT / "src-tauri", check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    nodes = {n["id"]: n for n in data["resolve"]["nodes"]}
    root = data["resolve"]["root"]
    seen, queue = {root}, [root]
    while queue:
        for dep in nodes[queue.pop()]["deps"]:
            # kind null is an ordinary dependency; the others only build.
            if any(k["kind"] is None for k in dep["dep_kinds"]) and dep["pkg"] not in seen:
                seen.add(dep["pkg"])
                queue.append(dep["pkg"])
    crates = [p for p in data["packages"] if p["id"] in seen - {root}]
    for p in sorted(crates, key=lambda p: (p["name"], p["version"])):
        folder = Path(p["manifest_path"]).parent
        texts = sorted(f for f in folder.iterdir()
                       if f.is_file() and LICENCE.search(f.name) and f.suffix != ".rs")
        yield f"{p['name']} {p['version']}", p["license"] or "see below", None, texts


def main(target: Path) -> None:
    python_licence = Path(sys.base_prefix) / "lib" / (
        f"python{sys.version_info.major}.{sys.version_info.minor}") / "LICENSE.txt"
    sections = [
        ("Python", [(f"Python {sys.version.split()[0]}", "PSF-2.0", None,
                     [python_licence])]),
        ("Python packages", list(python_entries())),
        ("Rust crates", list(rust_entries())),
    ]
    # The same text turns up again and again, so each is printed once, numbered.
    numbers: dict[str, int] = {}
    lines = ["Readout is free software under the GNU Affero General Public License,",
             "version 3 or later. Its licence is in LICENSE.txt, beside this file, and",
             f"its source is at {SOURCE}", "",
             "It includes the software below. The numbers refer to the licence texts",
             "at the end."]
    bare = []
    for title, entries in sections:
        lines += ["", "", title, "=" * len(title), ""]
        for name, declared, note, files in entries:
            refs = []
            for f in files:
                text = f.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    refs.append(numbers.setdefault(text, len(numbers) + 1))
            where = " ".join(f"[{n}]" for n in dict.fromkeys(refs))
            if not refs:
                bare.append(name)
            lines.append(f"{name} -- {declared} {where}".rstrip())
            if note:
                lines.append(f"    {note}")
    for text, n in numbers.items():
        lines += ["", "", "-" * 72, f"[{n}]", "-" * 72, "", text]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    counts = ", ".join(f"{len(e)} {t}" for t, e in sections)
    print(f"{counts}; {len(numbers)} texts; {len(bare)} declared by name only")
    if bare:
        print("  " + ", ".join(bare))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
