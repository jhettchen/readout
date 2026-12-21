"""Streaming audio playback with play/pause/stop/skip controls.

The design keeps every synthesized chunk in an ordered list with an index, so
"skip back" can replay earlier chunks without losing the ability to move
forward again. The PortAudio callback drains chunks as they become available,
outputting silence while it waits for the producer to catch up.
"""

from __future__ import annotations

import logging
import threading
from typing import List

import numpy as np
import sounddevice as sd

log = logging.getLogger(__name__)


class Player:
    def __init__(self, sample_rate: int = 24000, channels: int = 1):
        self.sample_rate = sample_rate
        self.channels = channels

        self._lock = threading.RLock()
        self._chunks: List[np.ndarray] = []
        self._index = 0
        self._buf_pos = 0
        self._ended = False
        self._session = 0
        self._stream: sd.OutputStream | None = None
        self._state = "idle"  # idle | playing | paused

    # -- state ---------------------------------------------------------
    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    # -- producer side (called from the TTS worker thread) -------------
    def new_session(self) -> int:
        """Reset buffers and return the new session id."""
        with self._lock:
            self._session += 1
            self._chunks = []
            self._index = 0
            self._buf_pos = 0
            self._ended = False
            log.debug("New playback session %d", self._session)
            return self._session

    def push(self, chunk, session: int) -> None:
        if chunk is None:
            return
        arr = np.ascontiguousarray(np.asarray(chunk, dtype=np.float32).reshape(-1))
        if arr.size == 0:
            return
        with self._lock:
            if session != self._session:
                return
            self._chunks.append(arr)

    def end(self, session: int) -> None:
        """Signal that no more chunks will be produced for this session."""
        with self._lock:
            if session != self._session:
                return
            self._ended = True
            log.debug("Session %d ended (%d chunks buffered)", session, len(self._chunks))

    # -- consumer side (PortAudio callback thread) ---------------------
    def _callback(self, outdata, frames, time_info, status):
        outdata.fill(0.0)
        filled = 0
        while filled < frames:
            with self._lock:
                if self._index >= len(self._chunks):
                    if self._ended:
                        self._state = "idle"
                    # otherwise we're waiting on the producer: emit silence
                    return
                chunk = self._chunks[self._index]
                if self._buf_pos >= len(chunk):
                    self._index += 1
                    self._buf_pos = 0
                    continue
                take = min(frames - filled, len(chunk) - self._buf_pos)
                outdata[filled : filled + take, 0] = chunk[
                    self._buf_pos : self._buf_pos + take
                ]
                self._buf_pos += take
                filled += take

    # -- controls ------------------------------------------------------
    def play(self) -> None:
        with self._lock:
            if self._stream is None:
                self._stream = sd.OutputStream(
                    samplerate=self.sample_rate,
                    channels=self.channels,
                    dtype="float32",
                    callback=self._callback,
                )
            if not self._stream.active:
                self._stream.start()
            self._state = "playing"
            log.debug("Audio stream playing")

    def pause(self) -> None:
        with self._lock:
            if self._stream is not None and self._stream.active:
                self._stream.stop()
            self._state = "paused"
            log.debug("Audio stream paused")

    def stop(self) -> None:
        with self._lock:
            if self._stream is not None:
                try:
                    if self._stream.active:
                        self._stream.stop()
                except Exception:
                    pass
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            self._state = "idle"
            log.debug("Audio stream stopped")

    def skip_forward(self) -> None:
        with self._lock:
            self._index += 1
            self._buf_pos = 0
            log.debug("Skip forward -> chunk %d", self._index)

    def skip_back(self) -> None:
        with self._lock:
            if self._buf_pos > 0:
                self._buf_pos = 0  # restart current chunk
            else:
                self._index = max(0, self._index - 1)
                self._buf_pos = 0
            log.debug("Skip back -> chunk %d", self._index)
