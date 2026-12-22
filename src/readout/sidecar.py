"""The sidecar HTTP API that the Tauri app talks to.

Deliberately built on http.server rather than FastAPI/uvicorn. This process
gets frozen with PyInstaller, and every dependency is another thing to fight
in that step; the traffic is one local client issuing a handful of requests,
which a threading stdlib server handles without strain.

Security model: bind 127.0.0.1 on an ephemeral port and require a bearer
token. Any process on the machine can reach a loopback port, so the token is
what stops another local program from driving your speakers or using the API
to fetch URLs. Port and token are printed to stdout as one JSON line at
startup, which is how the Rust side learns them; they are never written to
disk or passed as arguments, where other processes could read them.

    {"ready": true, "port": 51234, "token": "..."}
"""

from __future__ import annotations

import hmac
import io
import json
import logging
import secrets
import socket
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import numpy as np

from . import config
from .capture import capture_selection
from .article import Article, from_document, from_text, from_trafilatura_xml
from .library import Library, shrink
from .engine import ENGINE_LABELS, ENGINE_REGISTRY, Interrupted
from .log import setup_logging
from . import models
from .pdf_structured import PdfFile
from .sources import SourceError, from_file, from_url
from .sources.docx import DocxFile
from .sources.epub import EpubFile
from .web_structured import structured_from_html_file, structured_from_url

log = logging.getLogger(__name__)

_MAX_BODY = 8 * 1024 * 1024  # a pasted document, not a file upload


# Shared download state, polled by the UI while models are fetched.
MODEL_PROGRESS = models.Progress()


class EngineCache:
    """Builds engines on demand and keeps them, so Kokoro loads once."""

    def __init__(self) -> None:
        self._engines: dict[str, object] = {}
        self._lock = threading.Lock()

    def get(self, engine_id: str):
        if engine_id not in ENGINE_REGISTRY:
            raise ValueError(f"Unknown engine: {engine_id}")
        with self._lock:
            if engine_id not in self._engines:
                log.info("Building engine %s", engine_id)
                self._engines[engine_id] = self._build(engine_id)
            return self._engines[engine_id]

    def _build(self, engine_id: str):
        cls = ENGINE_REGISTRY[engine_id]
        if engine_id == "kokoro":
            model = models.locate("kokoro-v1.0.onnx")
            voices = models.locate("voices-v1.0.bin")
            if model is None or voices is None:
                raise SourceError(
                    "Kokoro's voice model is not downloaded yet."
                )
            return cls(str(model), str(voices))
        return cls()

    def voices(self, engine_id: str) -> tuple[list[str], str]:
        """An engine's voices, and the one to start on."""
        engine = self.get(engine_id)
        voices = list(engine.list_voices())
        return voices, engine.default_voice(voices)


def _wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    """Pack float32 mono samples as a 16-bit WAV the WebView can play."""
    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class OpenDocuments:
    """Files the UI is showing, so page images and a book's pictures need not
    reopen them.

    They are asked for by an id issued here, never by path.
    """

    KEEP = 2  # the current document, and the last one while its requests drain

    def __init__(self) -> None:
        self._files: dict[str, PdfFile | EpubFile | DocxFile] = {}
        self._lock = threading.Lock()

    def add(self, opened: PdfFile | EpubFile | DocxFile) -> str:
        doc_id = secrets.token_urlsafe(8)
        with self._lock:
            self._files[doc_id] = opened
            stale = [self._files.pop(k) for k in list(self._files)[:-self.KEEP]]
        for old in stale:
            old.close()
        return doc_id

    def get(self, doc_id: str) -> PdfFile | EpubFile | DocxFile:
        with self._lock:
            opened = self._files.get(doc_id)
        if opened is None:
            raise ValueError("That document is no longer open")
        return opened


class Handler(BaseHTTPRequestHandler):
    server_version = "Readout/1.0"
    protocol_version = "HTTP/1.1"

    # -- plumbing ------------------------------------------------------
    def log_message(self, fmt, *args):  # quieter than the default stderr spam
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        # Constant-time: a timing oracle on a loopback port is still an oracle.
        return hmac.compare_digest(header[len(prefix):], self.server.token)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode("utf-8"), "application/json")

    def _error(self, code: int, message: str) -> None:
        log.info("%s -> %d %s", self.path, code, message)
        self._json(code, {"error": message})

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > _MAX_BODY:
            raise ValueError("Request body too large")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    # -- routes --------------------------------------------------------
    def do_GET(self) -> None:
        route = urlparse(self.path)
        if route.path == "/health":
            # Unauthenticated on purpose: it reveals nothing and lets the
            # Rust side wait for readiness without holding the token yet.
            return self._json(200, {"ok": True, "version": config.get_version()})
        if not self._authorized():
            return self._error(401, "Unauthorized")
        try:
            if route.path == "/engines":
                return self._json(200, {"engines": [
                    {"id": eid, "label": label} for eid, label in ENGINE_LABELS.items()
                ], "speeds": config.SPEEDS, "default_engine": config.DEFAULT_ENGINE})
            if route.path == "/voices":
                eid = (parse_qs(route.query).get("engine") or [""])[0]
                voices, default = self.server.engines.voices(eid)
                return self._json(200, {
                    "engine": eid, "voices": voices, "default": default,
                    "whole_passages": self.server.engines.get(eid).whole_passages})
            if route.path == "/page":
                q = {k: v[0] for k, v in parse_qs(route.query).items()}
                pdf = self.server.documents.get(q.get("doc", ""))
                if not isinstance(pdf, PdfFile):
                    raise ValueError("That document has no pages")
                image, kind = pdf.render(int(q.get("n", 0)), int(q.get("w", 1200)))
                return self._send(200, image, kind)
            if route.path == "/library":
                return self._json(200, {"documents": self.server.library.list()})
            if route.path == "/cover":
                eid = (parse_qs(route.query).get("id") or [""])[0]
                return self._send(200, self.server.library.cover(eid), "image/jpeg")
            if route.path == "/image":
                q = {k: v[0] for k, v in parse_qs(route.query).items()}
                book = self.server.documents.get(q.get("doc", ""))
                if isinstance(book, PdfFile):
                    raise ValueError("No such image in this document")
                return self._send(200, *book.asset(q.get("id", "")))
            if route.path == "/config":
                return self._json(200, config.load_config())
            if route.path == "/selection":
                # Copying the frontmost app's selection needs Accessibility
                # permission; without it this simply finds nothing, which the
                # caller treats as "fall back to the clipboard".
                text = capture_selection()
                return self._json(200, {"text": text or "", "found": bool(text)})
            if route.path == "/models":
                snap = MODEL_PROGRESS.snapshot()
                snap["files"] = [
                    {"name": m.name, "size": m.size,
                     "present": models.locate(m.name) is not None}
                    for m in models.KOKORO_MODELS
                ]
                return self._json(200, snap)
        except (SourceError, ValueError) as e:
            return self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("GET %s failed", route.path)
            return self._error(500, str(e))
        return self._error(404, "Not found")

    def do_POST(self) -> None:
        route = urlparse(self.path)
        if not self._authorized():
            return self._error(401, "Unauthorized")
        try:
            body = self._body()
            if route.path == "/document":
                return self._json(200, self._document(body).to_dict())
            if route.path == "/library/place":
                self.server.library.keep_place(
                    str(body.get("id", "")), int(body.get("index", 0)),
                    finished=bool(body.get("finished", False)),
                    heard=bool(body.get("heard", True)))
                return self._json(200, {"ok": True})
            if route.path == "/library/bookmark":
                self.server.library.bookmark(
                    str(body.get("id", "")), int(body.get("index", -1)),
                    on=bool(body.get("on", True)))
                return self._json(200, {"ok": True})
            if route.path == "/library/remove":
                self.server.library.remove(str(body.get("id", "")))
                return self._json(200, {"ok": True})
            if route.path == "/synthesize":
                return self._synthesize(body)
            if route.path == "/models/download":
                started = models.start(MODEL_PROGRESS)
                return self._json(200, {"started": started,
                                        **MODEL_PROGRESS.snapshot()})
            if route.path == "/config":
                if not isinstance(body, dict):
                    raise ValueError("Config must be an object")
                # Merge, never replace: the file also holds keys this client
                # knows nothing about (the hotkey, for one), and a blind
                # overwrite would quietly drop them.
                merged = {**config.load_config(), **body}
                config.save_config(merged)
                return self._json(200, merged)
        except SourceError as e:
            return self._error(400, str(e))
        except ValueError as e:
            return self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("POST %s failed", route.path)
            return self._error(500, str(e))
        return self._error(404, "Not found")

    # -- handlers ------------------------------------------------------
    def _document(self, body: dict) -> Article:
        """Turn text, a file path, or a URL into a structured article."""
        if body.get("library"):
            source = self.server.library.source_of(str(body["library"]))
            return self._document({"url" if "://" in source else "path": source})
        if body.get("url"):
            url = str(body["url"])
            xml, title = structured_from_url(url)
            return self._remember(url, from_trafilatura_xml(xml, source=url, title=title))
        if body.get("path"):
            path = str(body["path"])
            if path.lower().endswith((".html", ".htm")):
                xml, title = structured_from_html_file(path)
                return self._remember(
                    path, from_trafilatura_xml(xml, source=path, title=title))
            for ending, reader in ((".pdf", PdfFile), (".epub", EpubFile),
                                   (".docx", DocxFile)):
                if path.lower().endswith(ending):
                    return self._open(path, reader(path))
            return self._remember(path, from_document(from_file(path)))
        if body.get("text"):
            return from_text(str(body["text"]), source="Pasted text", kind="text")
        raise ValueError("Provide one of: text, path, url")

    def _open(self, path: str, opened: PdfFile | EpubFile | DocxFile) -> Article:
        try:
            article = opened.article()
            picture = opened.cover()
        except Exception:
            opened.close()
            raise
        article.doc_id = self.server.documents.add(opened)
        return self._remember(path, article, shrink(*picture) if picture else None)

    def _remember(self, source: str, article: Article,
                  cover: bytes | None = None) -> Article:
        entry = self.server.library.opened(source, article, cover)
        article.library_id, article.resume = entry.id, entry.index
        article.heard, article.finished = entry.heard, entry.finished
        article.bookmarks = entry.bookmarked
        return article

    def _synthesize(self, body: dict) -> None:
        """Speak a passage, given as its sentences.

        The reply is the audio, with the second each sentence starts at in a
        header, which is what the highlight goes by. An urgent passage can
        cut short another, whose own request is then answered with 409.
        """
        texts = body.get("sentences")
        if not isinstance(texts, list):
            raise ValueError("sentences must be a list")
        texts = [str(t).strip() for t in texts]
        if not texts or not all(texts):
            raise ValueError("Nothing to synthesize")
        engine_id = str(body.get("engine") or config.DEFAULT_ENGINE)
        voice = str(body.get("voice") or config.DEFAULT_VOICES.get(engine_id, ""))
        try:
            speed = float(body.get("speed", config.DEFAULT_SPEED))
        except (TypeError, ValueError):
            raise ValueError("speed must be a number") from None

        engine = self.server.engines.get(engine_id)
        try:
            samples, starts = engine.read(texts, voice, speed,
                                          urgent=bool(body.get("urgent")))
        except Interrupted as e:
            return self._error(409, str(e))
        rate = engine.sample_rate
        wav = _wav_bytes(samples, rate)
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav)))
        self.send_header("X-Readout-Duration", f"{samples.size / rate:.6f}")
        self.send_header("X-Readout-Starts", ",".join(f"{t:.3f}" for t in starts))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(wav)


class Sidecar(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    # The default backlog of 5 resets connections when scrolling asks for a
    # burst of page images at once.
    request_queue_size = 64

    def __init__(self, host: str = "127.0.0.1", port: int = 0, token: str | None = None):
        super().__init__((host, port), Handler)
        self.token = token or secrets.token_urlsafe(32)
        self.engines = EngineCache()
        self.documents = OpenDocuments()
        self.library = Library()

    @property
    def port(self) -> int:
        return self.socket.getsockname()[1]


def _exit_with_parent(server: "Sidecar") -> None:
    """Shut down when the parent closes our stdin.

    The Tauri shell hands us a stdin pipe it never writes to. If it dies
    without running its cleanup -- a crash, or a SIGKILL -- the pipe closes
    and we read EOF here, rather than lingering as an orphan holding a port
    and, with Kokoro loaded, a few hundred MB of RSS.
    """

    def watch() -> None:
        try:
            while sys.stdin.readline():
                pass  # the parent never writes, but tolerate it if it does
        except Exception:  # noqa: BLE001 - a closed pipe is the normal path
            pass
        log.info("Parent closed stdin; shutting down")
        server.shutdown()

    threading.Thread(target=watch, daemon=True, name="parent-watch").start()


def serve(port: int = 0) -> None:
    setup_logging()
    server = Sidecar(port=port)
    if not sys.stdin.closed:
        _exit_with_parent(server)
    # One JSON line on stdout is the handshake with the Rust side.
    print(json.dumps({"ready": True, "port": server.port, "token": server.token}),
          flush=True)
    log.info("Sidecar listening on 127.0.0.1:%d", server.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    port = 0
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    serve(port)


if __name__ == "__main__":
    main()
