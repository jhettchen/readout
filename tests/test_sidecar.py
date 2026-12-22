"""The sidecar HTTP API: routing, auth, and the synth contract.

No real TTS here — a stub engine stands in, so the suite stays offline and
fast. Engine behaviour itself is covered by the engine's own code paths.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
import wave
import io

import numpy as np
import pymupdf
import pytest

from readout.engine import Engine, Interrupted
from readout.sidecar import Sidecar, _wav_bytes


class StubEngine(Engine):
    """Yields a constant tone, so duration is predictable."""

    def __init__(self, seconds: float = 0.5):
        super().__init__()
        self.seconds = seconds
        self.calls: list[tuple] = []

    def list_voices(self):
        return ["stub-voice-a", "stub-voice-b"]

    def default_voice(self, voices):
        return voices[1]

    async def stream(self, text, voice, speed, lang="en-us", cancel_event=None):
        self.calls.append((text, voice, speed))
        n = int(self.sample_rate * self.seconds)
        yield np.full(n, 0.25, dtype=np.float32), self.sample_rate


@pytest.fixture
def server():
    srv = Sidecar(port=0)
    stub = StubEngine()
    srv.engines._engines["edge"] = stub
    srv.engines._engines["kokoro"] = stub
    srv.stub = stub
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, path, payload=None, token="use-real", method=None, raw=False):
    url = f"http://127.0.0.1:{srv.port}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    if token is not None:
        req.add_header("Authorization", f"Bearer {srv.token if token == 'use-real' else token}")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read()
        return r, body if raw else json.loads(body)


class TestAuth:
    def test_health_needs_no_token(self, server):
        r, body = call(server, "/health", token=None)
        assert r.status == 200 and body["ok"] is True

    def test_other_routes_require_a_token(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/engines", token=None)
        assert e.value.code == 401

    def test_wrong_token_is_rejected(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/engines", token="not-the-token")
        assert e.value.code == 401

    def test_token_is_long_enough_to_resist_guessing(self, server):
        assert len(server.token) >= 32

    def test_bound_to_loopback_only(self, server):
        assert server.socket.getsockname()[0] == "127.0.0.1"


class TestRoutes:
    def test_engines_lists_all_three(self, server):
        _, body = call(server, "/engines")
        assert {e["id"] for e in body["engines"]} == {"kokoro", "say", "edge"}
        assert body["speeds"]

    def test_starts_on_a_voice_that_needs_no_download_or_network(self, server):
        _, body = call(server, "/engines")
        assert body["default_engine"] == body["engines"][0]["id"] == "say"

    def test_voices_for_an_engine(self, server):
        _, body = call(server, "/voices?engine=edge")
        assert body["voices"] == ["stub-voice-a", "stub-voice-b"]

    def test_unknown_route_is_404(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/nope")
        assert e.value.code == 404

    def test_unknown_engine_is_400(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/voices?engine=nonsense")
        assert e.value.code == 400


class TestDocument:
    def test_from_pasted_text(self, server):
        _, body = call(server, "/document", {"text": "One here. Two here."})
        assert body["sentence_count"] == 2
        assert body["blocks"][0]["spans"][0]["text"] == "One here."

    def test_from_a_file(self, server, tmp_path):
        p = tmp_path / "note.txt"
        p.write_text("Alpha one.\n\nBeta two.", encoding="utf-8")
        _, body = call(server, "/document", {"path": str(p)})
        assert len(body["blocks"]) == 2
        assert body["title"] == "note"

    def test_missing_file_is_400_not_500(self, server, tmp_path):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/document", {"path": str(tmp_path / "nope.txt")})
        assert e.value.code == 400

    def test_no_source_is_400(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/document", {})
        assert e.value.code == 400

    def test_sentence_indices_are_contiguous(self, server):
        # Real words, not "A. B." — single letters are read as initials, which
        # is correct behaviour and would make this a two-sentence document.
        _, body = call(server, "/document",
                       {"text": "One here. Two here.\n\nThree here. Four here."})
        idx = [s["index"] for b in body["blocks"] for s in b["spans"]]
        assert idx == [0, 1, 2, 3]


class TestSynthesize:
    def test_returns_playable_wav(self, server):
        r, body = call(server, "/synthesize",
                       {"sentences": ["Hello there."], "engine": "edge", "voice": "v"},
                       raw=True)
        assert r.headers["Content-Type"] == "audio/wav"
        with wave.open(io.BytesIO(body)) as w:
            assert w.getnchannels() == 1
            assert w.getsampwidth() == 2
            assert w.getframerate() == 24000
            assert w.getnframes() == 12000  # 0.5s at 24kHz

    def test_reports_duration_for_highlight_timing(self, server):
        r, _ = call(server, "/synthesize",
                    {"sentences": ["Hello."], "engine": "edge", "voice": "v"}, raw=True)
        assert float(r.headers["X-Readout-Duration"]) == pytest.approx(0.5, abs=0.01)

    def test_says_when_each_sentence_starts(self, server):
        r, body = call(server, "/synthesize",
                       {"sentences": ["One.", "Two.", "Three."], "engine": "edge",
                        "voice": "v"}, raw=True)
        assert r.headers["X-Readout-Starts"] == "0.000,0.500,1.000"
        with wave.open(io.BytesIO(body)) as w:
            assert w.getnframes() == 36000

    @pytest.mark.parametrize("sentences", [None, [], "Hi.", ["Hi.", ""]])
    def test_needs_a_list_of_sentences(self, server, sentences):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/synthesize", {"sentences": sentences, "engine": "edge"})
        assert e.value.code == 400

    def test_an_interrupted_passage_is_409(self, server, monkeypatch):
        def read(sentences, voice, speed, urgent):
            assert urgent is False
            raise Interrupted("Gave way")
        monkeypatch.setattr(server.stub, "read", read)
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/synthesize", {"sentences": ["Hi."], "engine": "edge"})
        assert e.value.code == 409

    def test_voices_say_whether_passages_are_read_whole(self, server):
        _, body = call(server, "/voices?engine=edge")
        assert body["whole_passages"] is False

    def test_passes_voice_and_speed_through(self, server):
        call(server, "/synthesize",
             {"sentences": ["Hi."], "engine": "edge", "voice": "picked", "speed": 1.5},
             raw=True)
        assert server.stub.calls[-1] == ("Hi.", "picked", 1.5)

    def test_empty_text_is_400(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/synthesize", {"sentences": ["   "], "engine": "edge"})
        assert e.value.code == 400

    def test_bad_speed_is_400(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/synthesize",
                 {"sentences": ["Hi."], "engine": "edge", "speed": "fast"})
        assert e.value.code == 400


class TestWavPacking:
    def test_silence_round_trips(self):
        data = _wav_bytes(np.zeros(100, dtype=np.float32), 24000)
        with wave.open(io.BytesIO(data)) as w:
            assert w.getnframes() == 100

    def test_out_of_range_samples_are_clipped_not_wrapped(self):
        """Without clipping, a hot sample wraps to full-scale noise."""
        data = _wav_bytes(np.array([2.0, -2.0], dtype=np.float32), 24000)
        with wave.open(io.BytesIO(data)) as w:
            pcm = np.frombuffer(w.readframes(2), dtype="<i2")
        assert pcm.tolist() == [32767, -32767]


class TestConfig:
    def test_round_trips(self, server, tmp_path, monkeypatch):
        from readout import config
        monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
        monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
        call(server, "/config", {"engine": "edge", "speed": 1.5})
        _, body = call(server, "/config")
        assert body["engine"] == "edge" and body["speed"] == 1.5

    def test_merges_instead_of_replacing(self, server, tmp_path, monkeypatch):
        """A client that does not know about the hotkey must not erase it."""
        from readout import config
        monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
        monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
        call(server, "/config", {"hotkey": "<ctrl>+<alt>+r", "engine": "say"})
        _, merged = call(server, "/config", {"engine": "edge"})
        assert merged["hotkey"] == "<ctrl>+<alt>+r"
        assert merged["engine"] == "edge"

    def test_non_object_is_400(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/config", ["not", "an", "object"])
        assert e.value.code == 400


class TestModels:
    def test_reports_file_list_and_readiness(self, server):
        _, body = call(server, "/models")
        names = {f["name"] for f in body["files"]}
        assert names == {"kokoro-v1.0.onnx", "voices-v1.0.bin"}
        assert isinstance(body["ready"], bool)
        assert body["total"] > 0

    def test_download_is_not_started_twice(self, server, monkeypatch):
        """A second click must not run two downloads over the same files."""
        from readout import models, sidecar
        monkeypatch.setattr(models, "download", lambda p: None)
        sidecar.MODEL_PROGRESS.set(state="downloading")
        try:
            _, body = call(server, "/models/download", {})
            assert body["started"] is False
        finally:
            sidecar.MODEL_PROGRESS.set(state="idle")


class TestSelection:
    def test_reports_a_captured_selection(self, server, monkeypatch):
        from readout import sidecar
        monkeypatch.setattr(sidecar, "capture_selection", lambda: "selected words")
        _, body = call(server, "/selection")
        assert body == {"text": "selected words", "found": True}

    def test_nothing_selected_is_not_an_error(self, server, monkeypatch):
        """Without Accessibility permission this finds nothing; the caller
        falls back to the clipboard rather than seeing a failure."""
        from readout import sidecar
        monkeypatch.setattr(sidecar, "capture_selection", lambda: None)
        _, body = call(server, "/selection")
        assert body["found"] is False and body["text"] == ""


class TestPdfPages:
    @pytest.fixture
    def pdf_path(self, tmp_path):
        doc = pymupdf.open()
        for n in range(3):
            doc.new_page().insert_text((72, 100), f"Page {'abc'[n]} says hello there.")
        doc.save(str(tmp_path / "three.pdf"))
        return str(tmp_path / "three.pdf")

    def test_document_carries_pages_and_positions(self, server, pdf_path):
        _, d = call(server, "/document", {"path": pdf_path})
        assert d["kind"] == "pdf" and d["doc_id"] and len(d["pages"]) == 3
        assert [b["spans"][0]["rects"][0][0] for b in d["blocks"]] == [0, 1, 2]

    def test_page_image_is_served_by_id(self, server, pdf_path):
        _, d = call(server, "/document", {"path": pdf_path})
        r, body = call(server, f"/page?doc={d['doc_id']}&n=1&w=600", raw=True)
        assert r.headers["Content-Type"] == "image/png" and body[:4] == b"\x89PNG"

    @pytest.mark.parametrize("query", ["doc=nope&n=0", "n=0", "doc={id}&n=9", "doc={id}&n=x"])
    def test_bad_page_requests_are_refused(self, server, pdf_path, query):
        _, d = call(server, "/document", {"path": pdf_path})
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/page?" + query.format(id=d["doc_id"]))
        assert e.value.code == 400

    def test_page_image_needs_the_token(self, server):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, "/page?doc=x&n=0", token=None)
        assert e.value.code == 401

    def test_old_documents_are_closed(self, server, pdf_path):
        ids = [call(server, "/document", {"path": pdf_path})[1]["doc_id"] for _ in range(4)]
        assert list(server.documents._files) == ids[-2:]

    def test_parallel_page_requests(self, server, pdf_path):
        """MuPDF is not thread-safe; the server is threaded."""
        from concurrent.futures import ThreadPoolExecutor
        _, d = call(server, "/document", {"path": pdf_path})
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(lambda i: call(
                server, f"/page?doc={d['doc_id']}&n={i % 3}&w=500", raw=True)[1], range(24)))
        assert len({bytes(g) for g in got}) == 3


class TestDocumentImages:
    @pytest.fixture
    def opened(self, server, tmp_path):
        import docx
        from test_docx_structured import png
        d = docx.Document()
        d.add_paragraph("A picture follows.")
        d.add_picture(png())
        d.save(str(tmp_path / "d.docx"))
        return call(server, "/document", {"path": str(tmp_path / "d.docx")})[1]

    def test_picture_is_served_by_document_and_name(self, server, opened):
        name = opened["blocks"][1]["image"]
        r, body = call(server, f"/image?doc={opened['doc_id']}&id={name}", raw=True)
        assert r.headers["Content-Type"] == "image/png" and body[:4] == b"\x89PNG"

    @pytest.mark.parametrize("path", ["/image?doc={}&id=word/document.xml", "/image?doc={}",
                                      "/page?doc={}&n=0"])
    def test_nothing_else_is(self, server, opened, path):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server, path.format(opened["doc_id"]))
        assert e.value.code == 400


def test_rtf_is_refused_rather_than_read_as_codes(server, tmp_path):
    (tmp_path / "n.rtf").write_text(r"{\rtf1\ansi Hello there.}")
    with pytest.raises(urllib.error.HTTPError) as e:
        call(server, "/document", {"path": str(tmp_path / "n.rtf")})
    assert e.value.code == 400
    assert "RTF" in json.loads(e.value.read())["error"]
    assert call(server, "/library")[1]["documents"] == []
