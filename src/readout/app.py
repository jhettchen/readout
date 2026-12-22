"""The menu-bar app that ties everything together."""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time

import rumps

from . import config
from .capture import capture_selection, read_clipboard
from .engine import ENGINE_LABELS, EdgeTTSEngine, KokoroEngine, SayEngine
from .hotkey import GlobalHotkey
from .log import setup_logging
from .player import Player

log = logging.getLogger(__name__)


class ReaderApp(rumps.App):
    def __init__(self):
        super().__init__("Readout", title="\u25c9", quit_button=None)

        settings = config.load_config()

        self.engine_id = settings.get("engine", config.DEFAULT_ENGINE)
        if self.engine_id not in ENGINE_LABELS:
            self.engine_id = config.DEFAULT_ENGINE

        per_engine = settings.get("voices")
        if not isinstance(per_engine, dict):
            per_engine = {}
        legacy_voice = settings.get("voice")
        self._engine_voices = dict(per_engine)
        self.voice = self._engine_voices.get(self.engine_id) or (
            legacy_voice if self.engine_id == "kokoro" else None
        ) or config.DEFAULT_VOICES.get(self.engine_id, config.DEFAULT_VOICE)

        try:
            self.speed = float(settings.get("speed", config.DEFAULT_SPEED))
        except (TypeError, ValueError):
            self.speed = config.DEFAULT_SPEED
        self.hotkey_combo = settings.get("hotkey", config.DEFAULT_HOTKEY)
        if self.hotkey_combo in config.SUPERSEDED_HOTKEYS:
            # Saved from a build whose default the system itself claims; keeping
            # it would leave the user with a hotkey that silently never fires.
            log.warning(
                "Hotkey %s is claimed by macOS and cannot work; switching to %s",
                config.format_hotkey(self.hotkey_combo),
                config.format_hotkey(config.DEFAULT_HOTKEY),
            )
            self.hotkey_combo = config.DEFAULT_HOTKEY
            self._save_settings()  # persist, so the warning fires only once

        log.info("==============================================")
        log.info("Readout v%s", config.get_version())
        log.info("  Engine: %s", self.engine_id)
        log.info(
            "  Hotkey: %s  (%s)",
            config.format_hotkey(self.hotkey_combo),
            self.hotkey_combo,
        )
        log.info("  Voice:  %s", self.voice)
        log.info("  Speed:  %sx", self.speed)
        log.info("==============================================")

        self.engine = None
        self.voices: list[str] = []
        self._engine_ready = threading.Event()

        self.player = Player(sample_rate=config.SAMPLE_RATE)
        self.commands: "queue.Queue[tuple]" = queue.Queue()

        self._stop_event = threading.Event()
        self._session = 0
        self._tts_thread: threading.Thread | None = None
        self._reading = False
        self._pending_text: str | None = None
        self._last_text: str | None = None
        self._voice_items: dict[str, rumps.MenuItem] = {}
        self._engine_items: dict[str, rumps.MenuItem] = {}
        self.reader_window = None

        self._build_menu()
        self.timer = rumps.Timer(self._tick, 0.2)
        self.timer.start()

        self.hotkey = GlobalHotkey(self.hotkey_combo, self._on_hotkey)
        try:
            self.hotkey.start()
        except Exception as e:
            log.error("Failed to start global hotkey: %s", e)
            self._status(f"Hotkey error: {e}")

        # Load the voice engine on a background thread so the first read is instant.
        threading.Thread(target=self._preload_engine, daemon=True).start()

    # -- menu ----------------------------------------------------------
    def _build_menu(self) -> None:
        self.title_item = rumps.MenuItem(f"Readout v{config.get_version()}")
        self.title_item.set_callback(None)

        self.hint_item = rumps.MenuItem(
            f"Read selection: {config.format_hotkey(self.hotkey_combo)}"
        )
        self.hint_item.set_callback(None)

        self.read_clipboard_item = rumps.MenuItem(
            "Read Clipboard", callback=lambda _: self.commands.put(("read_clipboard",))
        )
        self.paste_item = rumps.MenuItem("Paste Text\u2026", callback=self._paste_text)
        self.reader_item = rumps.MenuItem(
            "Open Reader\u2026", callback=lambda _: self.commands.put(("open_reader",))
        )

        self.play_item = rumps.MenuItem(
            "Play", callback=lambda _: self.commands.put(("toggle_play",))
        )
        self.stop_item = rumps.MenuItem(
            "Stop", callback=lambda _: self.commands.put(("stop",))
        )
        self.skip_back_item = rumps.MenuItem(
            "Skip Back", callback=lambda _: self.commands.put(("skip_back",))
        )
        self.skip_fwd_item = rumps.MenuItem(
            "Skip Forward", callback=lambda _: self.commands.put(("skip_forward",))
        )

        self.engine_menu = rumps.MenuItem("Engine")
        self._build_engine_menu()

        self.voice_menu = rumps.MenuItem("Voice")
        self.voice_menu.add(rumps.MenuItem("Loading\u2026"))

        self.speed_menu = rumps.MenuItem("Speed")
        self._build_speed_menu()

        self.status_item = rumps.MenuItem("Ready")
        self.status_item.set_callback(None)

        quit_item = rumps.MenuItem("Quit", callback=self._on_quit)

        self.menu = [
            self.title_item,
            self.hint_item,
            None,
            self.read_clipboard_item,
            self.paste_item,
            self.reader_item,
            None,
            self.play_item,
            self.stop_item,
            self.skip_back_item,
            self.skip_fwd_item,
            None,
            self.engine_menu,
            self.voice_menu,
            self.speed_menu,
            None,
            self.status_item,
            None,
            quit_item,
        ]

    def _build_engine_menu(self) -> None:
        self._engine_items.clear()
        for engine_id, label in ENGINE_LABELS.items():
            item = rumps.MenuItem(
                label,
                callback=lambda _, eid=engine_id: self.commands.put(("set_engine", eid)),
            )
            self._engine_items[engine_id] = item
            self.engine_menu.add(item)
        self._update_engine_checkmarks()

    def _build_speed_menu(self) -> None:
        self._speed_items: dict[float, rumps.MenuItem] = {}
        for s in config.SPEEDS:
            item = rumps.MenuItem(
                f"{s:g}x", callback=lambda _, v=s: self.commands.put(("set_speed", v))
            )
            self._speed_items[s] = item
            self.speed_menu.add(item)
        self._update_speed_checkmarks()

    def _build_voice_menu(self) -> None:
        self.voice_menu.clear()
        self._voice_items.clear()
        if not self.voices:
            self.voice_menu.add(rumps.MenuItem("Loading\u2026"))
            return

        if self.engine_id == "kokoro":
            groups = [
                ("US Female", lambda v: v.startswith("af_")),
                ("US Male", lambda v: v.startswith("am_")),
                ("UK Female", lambda v: v.startswith("bf_")),
                ("UK Male", lambda v: v.startswith("bm_")),
                ("Other", lambda v: True),
            ]
            seen: set[str] = set()
            for group_name, pred in groups:
                members = sorted(v for v in self.voices if pred(v) and v not in seen)
                if not members:
                    continue
                seen.update(members)
                sub = rumps.MenuItem(group_name)
                for v in members:
                    item = rumps.MenuItem(
                        v,
                        callback=lambda _, name=v: self.commands.put(("set_voice", name)),
                    )
                    self._voice_items[v] = item
                    sub.add(item)
                self.voice_menu.add(sub)
        else:
            for v in self.voices:
                item = rumps.MenuItem(
                    v,
                    callback=lambda _, name=v: self.commands.put(("set_voice", name)),
                )
                self._voice_items[v] = item
                self.voice_menu.add(item)

        self._update_voice_checkmarks()

    def _update_engine_checkmarks(self) -> None:
        for engine_id, item in self._engine_items.items():
            item.state = 1 if engine_id == self.engine_id else 0

    def _update_speed_checkmarks(self) -> None:
        for s, item in self._speed_items.items():
            item.state = 1 if abs(s - self.speed) < 1e-6 else 0

    def _update_voice_checkmarks(self) -> None:
        for v, item in self._voice_items.items():
            item.state = 1 if v == self.voice else 0

    # -- settings ------------------------------------------------------
    def _save_settings(self) -> None:
        self._engine_voices[self.engine_id] = self.voice
        config.save_config(
            {
                "engine": self.engine_id,
                "voices": self._engine_voices,
                "speed": self.speed,
                "hotkey": self.hotkey_combo,
            }
        )

    # -- engine --------------------------------------------------------
    def _build_engine(self):
        if self.engine_id == "kokoro":
            model = config.find_model("kokoro-v1.0.onnx")
            voices = config.find_model("voices-v1.0.bin")
            if model is None or voices is None:
                raise FileNotFoundError(
                    "Kokoro model files not found. Put kokoro-v1.0.onnx and "
                    "voices-v1.0.bin in the models/ folder (or set "
                    "READOUT_MODELS)."
                )
            return KokoroEngine(str(model), str(voices))
        if self.engine_id == "say":
            return SayEngine()
        if self.engine_id == "edge":
            return EdgeTTSEngine()
        raise ValueError(f"Unknown engine: {self.engine_id}")

    def _open_reader(self) -> None:
        if self.reader_window is None:
            from .window import ReaderWindow

            self.reader_window = ReaderWindow(self)
        self.reader_window.show()

    def _preload_engine(self) -> None:
        try:
            t0 = time.time()
            self.engine = self._build_engine()
            self.voices = self.engine.list_voices()
            self._engine_ready.set()
            log.info(
                "Engine '%s' ready in %.2fs (%d voices)",
                self.engine_id,
                time.time() - t0,
                len(self.voices),
            )
            self.commands.put(("engine_ready",))
        except Exception as e:
            self._engine_ready.set()
            log.exception("Failed to load engine %s", self.engine_id)
            self.commands.put(("error", f"Failed to load engine: {e}"))

    # -- hotkey --------------------------------------------------------
    def _on_hotkey(self) -> None:
        log.info("Hotkey pressed — capturing selection")
        text = capture_selection()
        if text:
            log.info("Captured %d chars", len(text))
            self.commands.put(("read_text", text))
        else:
            log.info("No selection captured")
            self.commands.put(("status", "Nothing selected"))

    # -- command handling (main thread, via timer) ---------------------
    def _tick(self, _timer) -> None:
        while True:
            try:
                cmd = self.commands.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_command(cmd)
            except Exception as e:
                self._status(f"Error: {e}")
        self._update_ui()

    def _handle_command(self, cmd: tuple) -> None:
        kind = cmd[0]
        log.debug("Command: %s", kind)
        if kind == "read_clipboard":
            self._start_reading(read_clipboard())
        elif kind == "read_text":
            self._start_reading(cmd[1])
        elif kind == "open_reader":
            self._open_reader()
        elif kind == "window_apply":
            cmd[1]()
        elif kind == "toggle_play":
            self._toggle_play()
        elif kind == "stop":
            self._stop()
        elif kind == "skip_forward":
            self.player.skip_forward()
        elif kind == "skip_back":
            self.player.skip_back()
        elif kind == "set_engine":
            self._set_engine(cmd[1])
        elif kind == "set_voice":
            self.voice = cmd[1]
            self._update_voice_checkmarks()
            self._save_settings()
        elif kind == "set_speed":
            self.speed = cmd[1]
            self._update_speed_checkmarks()
            self._save_settings()
        elif kind == "engine_ready":
            self._build_voice_menu()
            if self._pending_text is not None:
                text = self._pending_text
                self._pending_text = None
                self._start_reading(text)
        elif kind == "status":
            self._status(cmd[1])
        elif kind == "error":
            self._status(cmd[1])
        elif kind == "synth_failed":
            self._reading = False
            self.player.stop()
            self._status(f"TTS error: {cmd[1][:80]}")

    def _set_engine(self, engine_id: str) -> None:
        if engine_id == self.engine_id or engine_id not in ENGINE_LABELS:
            return
        # Remember the outgoing engine's voice before switching away.
        self._engine_voices[self.engine_id] = self.voice
        self._stop()
        self.engine_id = engine_id
        self.engine = None
        self.voices = []
        self._engine_ready.clear()
        self._update_engine_checkmarks()

        self.voice = self._engine_voices.get(engine_id) or config.DEFAULT_VOICES.get(
            engine_id, config.DEFAULT_VOICE
        )
        self.voice_menu.clear()
        self.voice_menu.add(rumps.MenuItem("Loading\u2026"))
        self._save_settings()
        self._status(f"Loading {ENGINE_LABELS[engine_id]}\u2026")
        threading.Thread(target=self._preload_engine, daemon=True).start()

    # -- reading / playback -------------------------------------------
    def _start_reading(self, text: str | None) -> None:
        text = (text or "").strip()
        if not text:
            log.info("Nothing to read (empty text)")
            self._status("Nothing to read")
            return
        self._last_text = text
        log.info(
            "Reading %d chars (engine=%s, voice=%s, speed=%s)",
            len(text),
            self.engine_id,
            self.voice,
            self.speed,
        )

        if self.engine is None:
            if not self._engine_ready.is_set():
                log.info("Engine still loading — queuing text")
                self._pending_text = text
                self._status("Loading voice\u2026")
            else:
                log.warning("Voice engine not available")
                self._status("Voice engine not available")
            return

        self._stop_event.set()
        stop_evt = threading.Event()
        self._stop_event = stop_evt

        sid = self.player.new_session()
        self._session = sid
        try:
            self.player.play()
        except Exception as e:
            log.exception("Audio error")
            self._status(f"Audio error: {e}")
            return

        self._reading = True
        self._tts_thread = threading.Thread(
            target=self._tts_worker,
            args=(text, self.voice, self.speed, sid, stop_evt),
            daemon=True,
        )
        self._tts_thread.start()
        self._status("Reading\u2026")

    def _toggle_play(self) -> None:
        s = self.player.state
        if s == "playing":
            self.player.pause()
        elif s == "paused":
            self.player.play()
        elif self._last_text:
            self._start_reading(self._last_text)

    def _stop(self) -> None:
        log.info("Stop requested")
        self._reading = False
        self._stop_event.set()
        self.player.stop()
        self._status("Stopped")

    def _tts_worker(self, text, voice, speed, sid, stop_evt) -> None:
        try:
            asyncio.run(self._produce(text, voice, speed, sid, stop_evt))
        except Exception as e:
            log.exception("Synthesis failed (engine=%s)", self.engine_id)
            self.commands.put(("synth_failed", str(e)))

    async def _produce(self, text, voice, speed, sid, stop_evt) -> None:
        gen = self.engine.stream(text, voice, speed, cancel_event=stop_evt)
        n_chunks = 0
        ok = False
        try:
            async for samples, _sr in gen:
                if stop_evt.is_set() or sid != self._session:
                    log.info("Synthesis stopped early (session %d)", sid)
                    break
                n_chunks += 1
                size = samples.size if hasattr(samples, "size") else len(samples)
                log.debug("Chunk %d: %s samples", n_chunks, size)
                self.player.push(samples, sid)
            ok = True
        finally:
            await gen.aclose()
            if ok and not stop_evt.is_set() and sid == self._session:
                self.player.end(sid)
                log.info("Synthesis complete: %d chunks queued", n_chunks)

    # -- UI ------------------------------------------------------------
    def _update_ui(self) -> None:
        if self.reader_window is not None:
            self.reader_window.refresh()
        s = self.player.state
        if s == "playing":
            self.title = "\u25b6"
        elif s == "paused":
            self.title = "\u23f8"
        else:
            self.title = "\u25c9"
        self.play_item.title = "Pause" if s == "playing" else "Play"

        if self._reading and s == "idle":
            log.info("Playback finished")
            self.player.stop()  # close the now-silent stream
            self._reading = False
            self._status("Finished")

    def _status(self, msg: str) -> None:
        self.status_item.title = msg

    # -- dialogs -------------------------------------------------------
    def _paste_text(self, _sender) -> None:
        window = rumps.Window(
            message="Paste or type text to read aloud:",
            title="Readout",
            default_text="",
            ok="Read",
            cancel="Cancel",
        )
        response = window.run()
        if response.clicked and response.text.strip():
            self.commands.put(("read_text", response.text))

    # -- quit ----------------------------------------------------------
    def _on_quit(self, _sender) -> None:
        log.info("Quitting")
        self._stop_event.set()
        try:
            self.hotkey.stop()
        except Exception:
            pass
        self.player.stop()
        if self.reader_window is not None:
            self.reader_window._window.close()
        rumps.quit_application()


def run() -> None:
    setup_logging()
    log.info("Readout starting (pid %d)", os.getpid())
    ReaderApp().run()
