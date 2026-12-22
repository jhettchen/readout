"""Text-to-speech engine abstraction and concrete implementations.

All engines expose the same interface so the interface never has to care
which backend is active:

    ``sample_rate`` -> int (always 24000, so the audio player stays fixed)
    ``list_voices()`` -> list[str]
    ``async stream(text, voice, speed, lang, cancel_event)``
        yields ``(samples, sample_rate)`` numpy float32 mono chunks

Engines:
    * ``KokoroEngine``  — local, ONNX, near real-time, true streaming.
    * ``SayEngine``     — local, macOS built-in ``say`` voices.
    * ``EdgeTTSEngine`` — cloud, Azure neural voices via edge-tts.
"""

from __future__ import annotations

import asyncio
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


class KokoroEngine(Engine):
    """Thin wrapper around kokoro-onnx exposing only what the app needs."""

    id = "kokoro"
    name = "Kokoro (natural)"

    def __init__(self, model_path: str, voices_path: str):
        super().__init__()
        from kokoro_onnx import Kokoro  # local import keeps app startup snappy

        log.info("Loading Kokoro model: %s", model_path)
        self._kokoro = Kokoro(model_path, voices_path)
        log.info("Kokoro model loaded")

    def list_voices(self) -> list[str]:
        voices = self._kokoro.get_voices()
        log.info("Available voices: %d", len(voices))
        return voices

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

    def list_voices(self) -> list[str]:
        return list(EDGE_VOICES)

    async def stream(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str = "en-us",
        cancel_event: threading.Event | None = None,
    ) -> AsyncGenerator[tuple[np.ndarray, int], None]:
        import edge_tts  # local import; only needed for the cloud engine

        pct = int(round((speed - 1.0) * 100))
        pct = max(-90, min(pct, 300))
        rate = f"{pct:+d}%"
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
