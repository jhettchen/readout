# PyInstaller spec for the Readout sidecar.
#
# Produces a single self-contained directory the Tauri bundle carries, so the
# installed app needs no Python, no uv and no checkout.
#
# Written as a spec rather than a command line because the collection rules
# matter and belong under review: onnxruntime ships native libraries that the
# dependency analyser does not see, and several packages load data files at
# runtime that a naive freeze silently omits.

import sys
import sysconfig
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

datas = []
binaries = []
hiddenimports = []

# onnxruntime: the .dylibs are loaded by the extension module, not imported,
# so nothing in the import graph points at them.
binaries += collect_dynamic_libs("onnxruntime")
datas += collect_data_files("onnxruntime")
hiddenimports += collect_submodules("onnxruntime")

# kokoro-onnx keeps its tokeniser and phoneme tables as package data.
datas += collect_data_files("kokoro_onnx")
hiddenimports += collect_submodules("kokoro_onnx")

# These resolve backends and locale data at runtime.
for pkg in ("soundfile", "miniaudio", "espeakng_loader", "language_tags"):
    try:
        datas += collect_data_files(pkg)
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass  # optional at build time; absence is reported by the smoke test

# trafilatura and its justext dependency read stoplists and settings files.
datas += collect_data_files("trafilatura")
datas += collect_data_files("justext")
datas += collect_data_files("courlan")

# python-docx falls back on its own templates for a file that has no styles
# part, which is how TextEdit saves Word documents.
# It finds them by way of docx/parts/../templates, so docx/parts has to exist
# as a folder too.
datas += collect_data_files("docx")
datas += collect_data_files("docx", include_py_files=True,
                            includes=["parts/__init__.py"])

hiddenimports += [
    "readout.engine",
    "readout.sources",
    "readout.sources.text",
    "readout.sources.pdf",
    "readout.sources.docx",
    "readout.sources.epub",
    "readout.sources.web",
    "readout.web_structured",
    "readout.article",
    "readout.library",
    "readout.richtext",
    "readout.pdf_structured",
    "readout.sentences",
    "readout.models",
    "edge_tts",
    "numpy",
]

# Python keeps a record of the folder it was installed in, which on a developer's
# Mac is in their home folder and has their name in it. Freeze a copy without.
SCRUBBED = Path("build/scrubbed").resolve()
SCRUBBED.mkdir(parents=True, exist_ok=True)
_record = sysconfig._get_sysconfigdata_name()
(SCRUBBED / f"{_record}.py").write_text(
    Path(find_spec(_record).origin).read_text()
    .replace(sys.base_prefix, "/python").replace(str(Path.home()), "/home"))

a = Analysis(
    ["tools/sidecar_main.py"],
    pathex=[str(SCRUBBED), "src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    # The sidecar never draws anything; dropping the GUI stacks keeps the
    # bundle from carrying two toolkits it will never load.
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "PySide6", "IPython",
              "pytest", "rumps", "AppKit", "Foundation", "objc", "pynput"],
    noarchive=False,
)

# Says which folder this checkout was in, on the machine that built it.
a.datas = [d for d in a.datas if not d[0].endswith("direct_url.json")]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="readout-sidecar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    target_arch=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="readout-sidecar",
)
