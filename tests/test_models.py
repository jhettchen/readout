"""Model download: location, verification, and failure handling."""

from __future__ import annotations

import hashlib

import pytest

from readout import models


class TestLocation:
    def test_cache_dir_respects_the_override(self, tmp_path, monkeypatch):
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        assert models.cache_dir() == tmp_path

    def test_locate_finds_a_file_in_the_cache(self, tmp_path, monkeypatch):
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        monkeypatch.setattr(models.config, "find_model", lambda name: None)
        (tmp_path / "voices-v1.0.bin").write_bytes(b"x")
        assert models.locate("voices-v1.0.bin") == tmp_path / "voices-v1.0.bin"

    def test_locate_returns_none_when_absent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        monkeypatch.setattr(models.config, "find_model", lambda name: None)
        assert models.locate("kokoro-v1.0.onnx") is None

    def test_missing_lists_what_is_absent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        monkeypatch.setattr(models.config, "find_model", lambda name: None)
        assert len(models.missing()) == 2
        assert models.ready() is False


class TestVerification:
    def _spec(self, payload, sha=None):
        return models.ModelSpec(
            name="test.bin",
            url="http://example.invalid/test.bin",
            sha256=sha or hashlib.sha256(payload).hexdigest(),
            size=len(payload),
        )

    def _serve(self, monkeypatch, payload):
        class FakeResponse:
            def __init__(self): self._data = payload
            def read(self, n): 
                out, self._data = self._data[:n], self._data[n:]
                return out
            def __enter__(self): return self
            def __exit__(self, *a): return False
        monkeypatch.setattr(models.urllib.request, "urlopen",
                            lambda *a, **k: FakeResponse())

    def test_good_download_lands_in_place(self, tmp_path, monkeypatch):
        payload = b"a model file" * 100
        self._serve(monkeypatch, payload)
        dest = tmp_path / "test.bin"
        models._download_one(self._spec(payload), dest, models.Progress(), 0)
        assert dest.read_bytes() == payload

    def test_wrong_checksum_is_refused(self, tmp_path, monkeypatch):
        """A substituted or truncated model must never reach the cache."""
        self._serve(monkeypatch, b"not the real model")
        spec = self._spec(b"the real model", sha="0" * 64)
        dest = tmp_path / "test.bin"
        with pytest.raises(ValueError, match="checksum"):
            models._download_one(spec, dest, models.Progress(), 0)
        assert not dest.exists()

    def test_no_partial_file_is_left_behind(self, tmp_path, monkeypatch):
        self._serve(monkeypatch, b"truncated")
        spec = self._spec(b"whole payload", sha="1" * 64)
        dest = tmp_path / "test.bin"
        with pytest.raises(ValueError):
            models._download_one(spec, dest, models.Progress(), 0)
        assert list(tmp_path.iterdir()) == []


class TestProgress:
    def test_snapshot_is_json_shaped(self):
        p = models.Progress()
        snap = p.snapshot()
        assert set(snap) >= {"state", "received", "total", "ready", "error"}

    def test_errors_are_reported_not_raised(self, tmp_path, monkeypatch):
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        monkeypatch.setattr(models.config, "find_model", lambda name: None)
        monkeypatch.setattr(models.shutil, "disk_usage", lambda p: (_ for _ in ()).throw(
            RuntimeError("disk went away")))
        p = models.Progress()
        models.download(p)  # must not raise
        assert p.snapshot()["state"] == "error"
        assert "disk went away" in p.snapshot()["error"]

    def test_snapshot_survives_an_unreadable_cache(self, monkeypatch):
        """A status poll must not 500 because the filesystem misbehaved."""
        monkeypatch.setattr(models, "ready", lambda: (_ for _ in ()).throw(
            OSError("permission denied")))
        assert models.Progress().snapshot()["ready"] is False

    def test_refuses_when_disk_space_is_short(self, tmp_path, monkeypatch):
        import collections
        monkeypatch.setenv("READOUT_MODELS", str(tmp_path))
        monkeypatch.setattr(models.config, "find_model", lambda name: None)
        Usage = collections.namedtuple("Usage", "total used free")
        monkeypatch.setattr(models.shutil, "disk_usage", lambda p: Usage(0, 0, 1024))
        p = models.Progress()
        models.download(p)
        assert p.snapshot()["state"] == "error"
        assert "disk space" in p.snapshot()["error"]
