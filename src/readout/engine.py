"""Text-to-speech engine abstraction and concrete implementations.

All engines expose the same interface so the interface never has to care
which backend is active:

    ``sample_rate`` -> int (always 24000, so the audio player stays fixed)
    ``list_voices()`` -> list[str]
    ``async stream(text, voice, speed, lang, cancel_event)``
        yields ``(samples, sample_rate)`` numpy float32 mono chunks
    ``read(sentences, voice, speed, urgent)``
        returns the samples of a passage and when each sentence starts in it

Engines that can say when each word falls read a passage in one go, so the
voice carries over from one sentence to the next. ``whole_passages`` says which.

Engines:
    * ``KokoroEngine``  — local, ONNX, near real-time, true streaming.
    * ``SayEngine``     — local, macOS built-in ``say`` voices.
    * ``EdgeTTSEngine`` — cloud, Azure neural voices via edge-tts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import subprocess
import tempfile
import threading
from typing import AsyncGenerator

import numpy as np

from .config import DEFAULT_VOICES

log = logging.getLogger(__name__)

# ~200 ms per chunk at 24000 Hz.
_CHUNK = 4800
SAMPLE_RATE = 24000


def _resample_mono(samples, src_rate: int, dst_rate: int) -> np.ndarray:
    """Linear-interpolate a (possibly multichannel) buffer to mono @ dst_rate."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr.mean(axis=1)
    if src_rate == dst_rate:
        return arr.astype(np.float32)
    n = int(round(arr.size * dst_rate / src_rate))
    x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def _iter_chunks(samples, src_rate: int, dst_rate: int):
    """Yield (samples, dst_rate) float32 chunks of ~200 ms."""
    arr = _resample_mono(samples, src_rate, dst_rate)
    for i in range(0, arr.size, _CHUNK):
        yield arr[i : i + _CHUNK], dst_rate


class Engine:
    """Base class describing the common engine interface."""

    id = "base"
    name = "Base"
    # Whether read() speaks a passage in one breath, or only joins sentences.
    whole_passages = False

    def __init__(self) -> None:
        self.sample_rate = SAMPLE_RATE

    def list_voices(self) -> list[str]:  # pragma: no cover - abstract
        raise NotImplementedError

    def default_voice(self, voices: list[str]) -> str:
        """The voice to start on, out of the ones this engine has."""
        want = DEFAULT_VOICES.get(self.id, "")
        return want if want in voices else (voices or [""])[0]

    async def stream(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str = "en-us",
        cancel_event: threading.Event | None = None,
    ) -> AsyncGenerator[tuple[np.ndarray, int], None]:  # pragma: no cover - abstract
        raise NotImplementedError

    def read(self, sentences: list[str], voice: str, speed: float,
             urgent: bool = False) -> tuple[np.ndarray, list[float]]:
        """Speak a passage: its samples, and the second each sentence starts.

        Somebody is waiting to hear an urgent one. It may cut short whatever
        else is being read, which then raises Interrupted.
        """
        return read_one_by_one(self, sentences, voice, speed)


def read_one_by_one(engine, sentences: list[str], voice: str,
                    speed: float) -> tuple[np.ndarray, list[float]]:
    """A passage from an engine that only knows how to speak one text."""

    async def run() -> tuple[np.ndarray, list[float]]:
        parts: list[np.ndarray] = []
        starts, size = [], 0
        for sentence in sentences:
            starts.append(size / engine.sample_rate)
            gen = engine.stream(sentence, voice, speed)
            try:
                async for chunk, _ in gen:
                    parts.append(np.asarray(chunk, dtype=np.float32).reshape(-1))
                    size += parts[-1].size
            finally:
                await gen.aclose()
        return (np.concatenate(parts) if parts else np.zeros(0, np.float32)), starts

    return asyncio.run(run())


class Interrupted(Exception):
    """A passage was given up for a more urgent one."""


class _Interruptible:
    """An onnxruntime session whose work can be stopped from another thread.

    Kokoro takes the whole processor. Passages prepared in advance would
    otherwise hold up the sentence somebody has just clicked.
    """

    def __init__(self, session) -> None:
        self._session = session
        self._here = threading.local()  # each request has a thread of its own
        self._running: set = set()
        self._lock = threading.Lock()

    def __getattr__(self, name: str):
        return getattr(self._session, name)

    def run(self, outputs, inputs):
        return self._session.run(outputs, inputs, getattr(self._here, "options", None))

    def interrupt(self) -> None:
        with self._lock:
            for options in self._running:
                options.terminate = True

    @contextlib.contextmanager
    def work(self):
        import onnxruntime

        options = self._here.options = onnxruntime.RunOptions()
        with self._lock:
            self._running.add(options)
        try:
            yield
        except Exception as e:
            if options.terminate:
                raise Interrupted("Gave way to another passage") from e
            raise
        finally:
            self._here.options = None
            with self._lock:
                self._running.discard(options)


class KokoroEngine(Engine):
    """Thin wrapper around kokoro-onnx exposing only what the app needs."""

    id = "kokoro"
    name = "Kokoro (natural)"

    def __init__(self, model_path: str, voices_path: str):
        super().__init__()
        from kokoro_onnx import Kokoro  # local import keeps app startup snappy

        log.info("Loading Kokoro model: %s", model_path)
        self._kokoro = Kokoro(model_path, voices_path)
        self._kokoro.sess = self._session = _Interruptible(self._kokoro.sess)
        log.info("Kokoro model loaded")

    def list_voices(self) -> list[str]:
        voices = self._kokoro.get_voices()
        log.info("Available voices: %d", len(voices))
        return voices

    @property
    def whole_passages(self) -> bool:
        # Older exports of the model do not report how long each sound lasts.
        return self._kokoro.has_timings

    def read(self, sentences: list[str], voice: str, speed: float,
             urgent: bool = False) -> tuple[np.ndarray, list[float]]:
        if not self.whole_passages:
            return super().read(sentences, voice, speed)
        if urgent:
            self._session.interrupt()
        tokenizer = self._kokoro.tokenizer
        # Sounds come back timed one by one, so knowing how many each sentence
        # has says where the next one starts.
        sounds = [" ".join(tokenizer.known(tokenizer.phonemize(s, "en-us")).split())
                  for s in sentences]
        passage = " ".join(s for s in sounds if s)
        if not passage:
            return np.zeros(0, np.float32), [0.0] * len(sentences)
        log.info("Reading %d sentences, %d sounds (voice=%s, speed=%s)",
                 len(sentences), len(passage), voice, speed)
        # Read in overlapping stretches rather than separate ones, so that the
        # voice does not start afresh in the middle of a long passage.
        with self._session.work():
            samples, rate, timed = self._kokoro.create_timed(
                passage, voice, speed, is_phonemes=True, continuous=True)
        starts, at = [], 0
        for s in sounds:
            starts.append(timed[at].start if at < len(timed) else samples.size / rate)
            at += len(s) + 1 if s else 0
        starts[0] = 0.0
        return samples, starts

    async def stream(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str = "en-us",
        cancel_event: threading.Event | None = None,
    ) -> AsyncGenerator[tuple[np.ndarray, int], None]:
        """Yield (samples, sample_rate) chunks as they are synthesized."""
        log.info("Synthesizing %d chars (voice=%s, speed=%s)", len(text), voice, speed)
        async for samples, sample_rate in self._kokoro.create_stream(
            text, voice=voice, speed=speed, lang=lang
        ):
            if cancel_event is not None and cancel_event.is_set():
                log.info("Synthesis cancelled")
                break
            yield samples, sample_rate
        log.info("Synthesis stream finished")


# The Mac's sound effects and singing voices, which it lists among the rest.
_NOVELTY = frozenset({
    "Albert", "Bad News", "Bahh", "Bells", "Boing", "Bubbles", "Cellos",
    "Deranged", "Good News", "Hysterical", "Jester", "Organ", "Pipe Organ",
    "Superstar", "Trinoids", "Whisper", "Wobble", "Zarvox",
})


class SayEngine(Engine):
    """macOS built-in ``say`` voices (local, no network, better lexicon)."""

    id = "say"
    name = "Mac voices"

    def list_voices(self) -> list[str]:
        try:
            out = subprocess.run(
                ["say", "-v", "?"], capture_output=True, text=True, timeout=10
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        voices: list[str] = []
        for line in out.splitlines():
            m = re.match(r"^\s*(.+?)\s+([a-z]{2}_[A-Z]{2})\s", line)
            if m and m.group(2).startswith("en_"):
                voices.append(m.group(1).strip())
        seen: set[str] = set()
        result: list[str] = []
        for v in voices:
            if v not in seen:
                seen.add(v)
                result.append(v)
        log.info("say voices: %d", len(result))
        return result

    def default_voice(self, voices: list[str]) -> str:
        # The same voice goes by several names, depending on the macOS version
        # and on whether a better copy of it was downloaded: "Samantha",
        # "Samantha (English (US))", "Samantha (Enhanced)".
        want = DEFAULT_VOICES[self.id]
        same = [v for v in voices if v.split(" (")[0] == want]
        for better in ("(Premium)", "(Enhanced)"):
            for v in same:
                if v.endswith(better):
                    return v
        plain = [v for v in voices if v not in _NOVELTY]
        return (same or plain or voices or [""])[0]

    async def stream(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str = "en-us",
        cancel_event: threading.Event | None = None,
    ) -> AsyncGenerator[tuple[np.ndarray, int], None]:
        # Apple's default speaking rate is ~175 words/minute; scale by `speed`.
        rate = int(round(175 * max(0.25, min(speed, 4.0))))
        fd, path = tempfile.mkstemp(prefix="kr_say_", suffix=".aiff")
        os.close(fd)
        try:
            cmd = ["say", "-o", path, "-v", voice, "-r", str(rate), "--", text]
            log.info("say (%s): %d chars, rate=%d wpm", voice, len(text), rate)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            while proc.returncode is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    await proc.wait()
                    log.info("say cancelled")
                    return
                await asyncio.sleep(0.05)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"say exited with code {proc.returncode} (voice={voice!r})"
                )
            data, sr = await asyncio.to_thread(_read_audio_file, path)
            for chunk, out_sr in _iter_chunks(data, sr, self.sample_rate):
                yield chunk, out_sr
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class EdgeTTSEngine(Engine):
    """Azure neural voices via the free edge-tts service (cloud)."""

    id = "edge"
    name = "Edge (online)"
    whole_passages = True

    def list_voices(self) -> list[str]:
        return list(EDGE_VOICES)

    def read(self, sentences: list[str], voice: str, speed: float,
             urgent: bool = False) -> tuple[np.ndarray, list[float]]:
        import edge_tts

        log.info("Edge TTS (%s): %d sentences", voice, len(sentences))
        mp3 = bytearray()
        words: list[tuple[str, float]] = []  # and the second each is said

        async def fetch() -> None:
            comm = edge_tts.Communicate(" ".join(sentences), voice=voice,
                                        rate=_edge_rate(speed), boundary="WordBoundary")
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    mp3.extend(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    words.append((chunk["text"], chunk["offset"] / 1e7))

        asyncio.run(fetch())
        if not mp3:
            raise RuntimeError("Edge TTS returned no audio")
        samples = _decode_mp3(bytes(mp3), self.sample_rate)
        return samples, sentence_starts(sentences, words, samples.size / self.sample_rate)

    async def stream(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str = "en-us",
        cancel_event: threading.Event | None = None,
    ) -> AsyncGenerator[tuple[np.ndarray, int], None]:
        import edge_tts  # local import; only needed for the cloud engine

        rate = _edge_rate(speed)
        log.info("Edge TTS (%s): %d chars, rate=%s", voice, len(text), rate)
        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        mp3 = bytearray()
        async for chunk in comm.stream():
            if cancel_event is not None and cancel_event.is_set():
                log.info("Edge TTS cancelled")
                break
            if chunk["type"] == "audio":
                mp3.extend(chunk["data"])
        else:
            if not mp3:
                raise RuntimeError("Edge TTS returned no audio")
            samples = await asyncio.to_thread(
                _decode_mp3, bytes(mp3), self.sample_rate
            )
            for chunk, out_sr in _iter_chunks(
                samples, self.sample_rate, self.sample_rate
            ):
                yield chunk, out_sr


def _edge_rate(speed: float) -> str:
    pct = int(round((speed - 1.0) * 100))
    return f"{max(-90, min(pct, 300)):+d}%"


def sentence_starts(sentences: list[str], words: list[tuple[str, float]],
                    length: float) -> list[float]:
    """When each sentence starts, from when each word of the passage is said.

    The words are looked up in the text in order. One that is not there, such
    as a number the service has written out, is passed over.
    """
    text = " ".join(sentences)
    said: list[tuple[int, float]] = []  # (offset in the text, seconds)
    at = 0
    for word, when in words:
        found = text.find(word, at)
        # A match far ahead is another instance of a word that was missed.
        if word and 0 <= found <= at + 80:
            said.append((found, when))
            at = found + len(word)

    starts, begins = [], 0
    for s in sentences:
        starts.append(next((when for where, when in said if where >= begins), length))
        begins += len(s) + 1
    if starts:
        starts[0] = 0.0
    return starts


def _read_audio_file(path: str):
    import soundfile as sf

    data, sr = sf.read(path, dtype="float32")
    return data, sr


def _decode_mp3(data: bytes, sample_rate: int) -> np.ndarray:
    import miniaudio

    decoded = miniaudio.decode(
        data,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=1,
        sample_rate=sample_rate,
    )
    return np.asarray(decoded.samples, dtype=np.float32)


# Curated, stable Azure neural voices (English). Edge TTS supports many more,
# but these cover the common accents and pronounce proper nouns well.
EDGE_VOICES = [
    "en-US-AriaNeural",
    "en-US-JennyNeural",
    "en-US-GuyNeural",
    "en-US-AnaNeural",
    "en-US-ChristopherNeural",
    "en-US-EricNeural",
    "en-US-MichelleNeural",
    "en-GB-SoniaNeural",
    "en-GB-RyanNeural",
    "en-GB-LibbyNeural",
    "en-AU-NatashaNeural",
    "en-AU-WilliamNeural",
    "en-CA-ClaraNeural",
    "en-CA-LiamNeural",
    "en-IE-ConnorNeural",
    "en-IE-EmilyNeural",
]

ENGINE_REGISTRY: dict[str, type[Engine]] = {
    "say": SayEngine,
    "kokoro": KokoroEngine,
    "edge": EdgeTTSEngine,
}

ENGINE_LABELS: dict[str, str] = {
    eid: cls.name for eid, cls in ENGINE_REGISTRY.items()
}
