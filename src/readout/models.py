"""Fetching the Kokoro model files on first use.

Kokoro needs 337 MB of weights. Bundling them would make every build copy a
third of a gigabyte and the installed app roughly 700 MB, so they are
downloaded the first time the Kokoro engine is actually selected. Edge TTS
and macOS `say` work immediately with no download at all.

Downloads are verified against a pinned SHA-256 before the file is moved
into place. A model file is code in every sense that matters -- it is fed
straight to onnxruntime -- so a truncated download or a substituted asset
must not be able to land in the cache as if it were genuine.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
import threading
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

_BASE = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
)


@dataclass(frozen=True)
class ModelSpec:
    name: str
    url: str
    sha256: str
    size: int  # bytes, for the progress bar and a cheap sanity check


KOKORO_MODELS = (
    ModelSpec(
        name="kokoro-v1.0.onnx",
        url=f"{_BASE}/kokoro-v1.0.onnx",
        sha256="beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a",
        size=325_505_369,
    ),
    ModelSpec(
        name="voices-v1.0.bin",
        url=f"{_BASE}/voices-v1.0.bin",
        sha256="bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
        size=28_214_398,
    ),
)


def cache_dir() -> Path:
    """Where downloaded models live.

    Application Support on macOS, so the files survive moving or reinstalling
    the app and are never written inside the bundle, which a signed app
    cannot modify anyway.
    """
    override = os.environ.get("READOUT_MODELS")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Readout" / "models"
    return Path.home() / ".local" / "share" / "readout" / "models"


def locate(name: str) -> Path | None:
    """Find a model wherever it already is, cache included."""
    found = config.find_model(name)
    if found is not None:
        return found
    candidate = cache_dir() / name
    return candidate if candidate.exists() else None


def missing() -> list[ModelSpec]:
    return [m for m in KOKORO_MODELS if locate(m.name) is None]


def ready() -> bool:
    return not missing()


@dataclass
class Progress:
    """Shared state the HTTP layer polls while a download runs."""

    state: str = "idle"  # idle | downloading | verifying | done | error
    file: str = ""
    received: int = 0
    total: int = sum(m.size for m in KOKORO_MODELS)
    error: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)

    def snapshot(self) -> dict:
        # Readiness touches the filesystem, so compute it outside the lock
        # and never let an I/O error escape: this runs on the HTTP path,
        # where a raised exception would turn a status poll into a 500.
        try:
            on_disk = ready()
        except OSError:
            on_disk = False
        with self.lock:
            return {
                "state": self.state,
                "file": self.file,
                "received": self.received,
                "total": self.total,
                "ready": self.state == "done" or on_disk,
                "error": self.error,
            }

    def set(self, **kw) -> None:
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)


def _download_one(spec: ModelSpec, dest: Path, progress: Progress, base: int) -> None:
    """Fetch one model to a temporary file, verify it, then move it in."""
    part = dest.with_suffix(dest.suffix + ".part")
    digest = hashlib.sha256()
    progress.set(state="downloading", file=spec.name)

    req = urllib.request.Request(spec.url, headers={"User-Agent": "Readout"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            digest.update(chunk)
            progress.set(received=base + f.tell())

    progress.set(state="verifying")
    actual = digest.hexdigest()
    if actual != spec.sha256:
        part.unlink(missing_ok=True)
        # Refuse it rather than caching it: this file is fed to onnxruntime.
        raise ValueError(
            f"{spec.name} failed its checksum (expected {spec.sha256[:12]}…, "
            f"got {actual[:12]}…). The download was not kept."
        )
    part.replace(dest)
    log.info("Installed %s (%d bytes)", spec.name, dest.stat().st_size)


def download(progress: Progress) -> None:
    """Download whatever is missing. Blocking; run it on a thread."""
    try:
        todo = missing()
        if not todo:
            progress.set(state="done", received=progress.total)
            return

        target = cache_dir()
        target.mkdir(parents=True, exist_ok=True)

        free = shutil.disk_usage(target).free
        needed = sum(m.size for m in todo)
        if free < needed * 1.1:
            raise OSError(
                f"Not enough disk space: {needed // (1 << 20)} MB needed, "
                f"{free // (1 << 20)} MB free."
            )

        progress.set(total=needed, received=0, error="")
        base = 0
        for spec in todo:
            _download_one(spec, target / spec.name, progress, base)
            base += spec.size
        progress.set(state="done", file="", received=progress.total)
    except Exception as e:  # noqa: BLE001 - reported to the UI, not raised
        log.exception("Model download failed")
        progress.set(state="error", error=str(e))


def start(progress: Progress) -> bool:
    """Kick off a download if one is not already running."""
    with progress.lock:
        if progress.state in ("downloading", "verifying"):
            return False
        progress.state = "downloading"
        progress.error = ""
        progress.received = 0
    threading.Thread(target=download, args=(progress,), daemon=True,
                     name="model-download").start()
    return True
