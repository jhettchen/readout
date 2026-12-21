"""Native macOS Reader window (AppKit via PyObjC).

A single page, no tabs: one text area that doubles as the input, drop target,
and preview. A toolbar across the top holds Browse / Load URL / Engine / Voice /
Speed; a transport bar along the bottom holds Read / Play-Pause / Stop / Skip.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSApplicationActivationPolicyRegular,
    NSButton,
    NSColor,
    NSFont,
    NSMenu,
    NSMenuItem,
    NSOpenPanel,
    NSPopUpButton,
    NSScrollView,
    NSTextField,
    NSTextView,
    NSView,
    NSWindow,
)
from Foundation import NSMakeRect, NSObject

from . import config
from .engine import ENGINE_LABELS
from .sources import SourceError, from_file, from_url

log = logging.getLogger(__name__)


def _display_name(path) -> str:
    """Best-effort filename for an error message. Never raises.

    Error handlers call this, so it must not throw for a path that isn't a
    string — that would re-break the very thread it is reporting about.
    """
    try:
        return Path(path).name or str(path)
    except Exception:  # noqa: BLE001
        return repr(path)


# AppKit constants (stable integer values, avoids import-name churn).
_STYLE_MASK = 1 | 2 | 4 | 8  # titled | closable | miniaturizable | resizable
_NSBackingStoreBuffered = 2
_NSDragOperationNone = 0
_NSDragOperationCopy = 1
_NSViewMinXMargin = 1  # flexible left margin: the view tracks the right edge
_NSViewWidthSizable = 2
_NSViewMinYMargin = 8  # flexible bottom margin: the view tracks the top edge
_NSViewHeightSizable = 16
_NSBezelBorder = 2
_NSRoundedBezelStyle = 1

# Layout metrics. Origin is bottom-left, so "top" means a large y.
_PAD = 16  # window edge margin
_TOOLBAR_H = 62  # label row + control row
_TRANSPORT_H = 52
_MIN_SIZE = (640.0, 420.0)


def install_main_menu() -> None:
    """Give the app a main menu, so ⌘V and friends reach the text view.

    macOS routes the standard editing shortcuts through the Edit menu: with
    no main menu installed there is nothing to dispatch them, so ⌘V does
    nothing while right-click → Paste still works (the context menu does not
    use that path). rumps only builds a status-bar menu, so without this the
    Reader window's text area cannot be pasted into from the keyboard.

    Actions are sent to nil, which walks the responder chain to whatever is
    focused. Deliberately no Quit item: the status-bar menu's Quit runs the
    app's own cleanup, whereas terminate: would skip it.
    """
    app = NSApplication.sharedApplication()
    if app.mainMenu() is not None:
        return

    main = NSMenu.alloc().init()

    app_item = NSMenuItem.alloc().init()
    main.addItem_(app_item)
    app_menu = NSMenu.alloc().initWithTitle_("Readout")
    app_menu.addItemWithTitle_action_keyEquivalent_("Hide Readout", "hide:", "h")
    app_menu.addItem_(NSMenuItem.separatorItem())
    app_menu.addItemWithTitle_action_keyEquivalent_("Close Window", "performClose:", "w")
    app_item.setSubmenu_(app_menu)

    edit_item = NSMenuItem.alloc().init()
    main.addItem_(edit_item)
    edit_menu = NSMenu.alloc().initWithTitle_("Edit")
    for title, action, key in (
        ("Undo", "undo:", "z"),
        ("Redo", "redo:", "Z"),  # capital Z means ⇧⌘Z
        (None, None, None),
        ("Cut", "cut:", "x"),
        ("Copy", "copy:", "c"),
        ("Paste", "paste:", "v"),
        ("Select All", "selectAll:", "a"),
    ):
        if title is None:
            edit_menu.addItem_(NSMenuItem.separatorItem())
        else:
            edit_menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
    edit_item.setSubmenu_(edit_menu)

    app.setMainMenu_(main)
    log.debug("Installed main menu (Edit shortcuts now reach the first responder)")


class DropView(NSView):
    """Content view that accepts dragged files."""

    def draggingEntered_(self, sender):
        pb = sender.draggingPasteboard()
        types = pb.types() if pb else []
        if types and "NSFilenamesPboardType" in types:
            return _NSDragOperationCopy
        return _NSDragOperationNone

    def prepareForDragOperation_(self, sender):
        return True

    def performDragOperation_(self, sender):
        pb = sender.draggingPasteboard()
        paths = pb.propertyListForType_("NSFilenamesPboardType") if pb else None
        if paths:
            cb = getattr(self, "on_drop", None)
            if cb:
                cb(list(paths))
                return True
        return False


class _WindowDelegate(NSObject):
    """Revert to a menu-bar-only app when the reader window is closed."""

    def windowWillClose_(self, notification):
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )


class ReaderWindow:
    def __init__(self, app):
        self.app = app
        self._cached_voices: tuple[str, ...] | None = None
        self._engine_label_to_id: dict[str, str] = {}
        self._build()
        self.refresh()

    # -- construction --------------------------------------------------
    def _build(self) -> None:
        install_main_menu()

        W, H = 900, 680
        rect = NSMakeRect(0, 0, W, H)
        self._window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, _STYLE_MASK, _NSBackingStoreBuffered, False
        )
        self._window.setTitle_("Readout")
        self._window.setReleasedWhenClosed_(False)
        self._window.setContentMinSize_(_MIN_SIZE)
        self._window.center()  # otherwise it opens in the screen's bottom-left
        self._window_delegate = _WindowDelegate.alloc().init()
        self._window.setDelegate_(self._window_delegate)

        content = DropView.alloc().initWithFrame_(rect)
        content.registerForDraggedTypes_(["NSFilenamesPboardType"])
        content.on_drop = self._on_drop
        self._window.setContentView_(content)

        # --- Toolbar, pinned to the top edge -------------------------------
        # Two rows: captions above, controls below.
        caption_y = H - 24
        control_y = H - 52
        top = _NSViewMinYMargin
        top_right = _NSViewMinYMargin | _NSViewMinXMargin

        self._browse_btn = self._button(
            content, "Browse…", NSMakeRect(_PAD, control_y - 1, 104, 28), "browse:", top
        )
        self._url_btn = self._button(
            content, "Load URL", NSMakeRect(_PAD + 112, control_y - 1, 104, 28),
            "loadUrl:", top,
        )
        self._browse_btn.setToolTip_("Open a PDF, EPUB, Word, HTML, or text file")
        self._url_btn.setToolTip_("Fetch the article text from a URL in the text area")

        # Right-aligned control group: Engine | Voice | Speed.
        speed_w, voice_w, engine_w, gap = 84, 210, 172, 8
        speed_x = W - _PAD - speed_w
        voice_x = speed_x - gap - voice_w
        engine_x = voice_x - gap - engine_w

        self._engine_popup = self._popup(
            content, NSMakeRect(engine_x, control_y, engine_w, 26),
            "engineChanged:", top_right,
        )
        self._voice_popup = self._popup(
            content, NSMakeRect(voice_x, control_y, voice_w, 26),
            "voiceChanged:", top_right,
        )
        self._speed_popup = self._popup(
            content, NSMakeRect(speed_x, control_y, speed_w, 26),
            "speedChanged:", top_right,
        )
        for popup, caption, x, w in (
            (self._engine_popup, "Engine", engine_x, engine_w),
            (self._voice_popup, "Voice", voice_x, voice_w),
            (self._speed_popup, "Speed", speed_x, speed_w),
        ):
            popup.setToolTip_(caption)
            self._label(content, NSMakeRect(x + 2, caption_y, w, 14), top_right, 11.0
                        ).setStringValue_(caption)

        for eid, label in ENGINE_LABELS.items():
            self._engine_label_to_id[label] = eid
        self._engine_popup.addItemsWithTitles_(list(ENGINE_LABELS.values()))
        self._speed_popup.addItemsWithTitles_([f"{s:g}x" for s in config.SPEEDS])

        # --- Text area, absorbing all resize -------------------------------
        self._scroll, self._text = self._text_area(
            content,
            NSMakeRect(
                _PAD, _TRANSPORT_H, W - 2 * _PAD, H - _TOOLBAR_H - _TRANSPORT_H
            ),
        )

        # --- Status + transport, pinned to the bottom ----------------------
        self._status = self._label(
            content, NSMakeRect(_PAD, 18, 380, 18), _NSViewWidthSizable
        )
        self._status.setStringValue_(
            "Drop a file, paste text, or paste a URL — then hit Read."
        )

        right = _NSViewMinXMargin
        btn_y, btn_h = 11, 30
        specs = [
            ("\u23ee", 48, "skipBack:", "Skip back"),
            ("\u23ed", 48, "skipFwd:", "Skip forward"),
            ("Stop", 64, "stop:", "Stop playback"),
            ("Play", 72, "togglePlay:", "Play or pause"),
            ("Read", 84, "read:", "Read the text above aloud"),
        ]
        x = W - _PAD - sum(w for _, w, _, _ in specs) - gap * (len(specs) - 1)
        made = []
        for title, w, action, tip in specs:
            b = self._button(content, title, NSMakeRect(x, btn_y, w, btn_h), action, right)
            b.setToolTip_(tip)
            made.append(b)
            x += w + gap
        self._skipb_btn, self._skipf_btn, self._stop_btn, self._play_btn, self._read_btn = made

    def _button(self, container, title, frame, action, mask=0):
        b = NSButton.alloc().initWithFrame_(frame)
        b.setTitle_(title)
        b.setBezelStyle_(_NSRoundedBezelStyle)
        b.setTarget_(self)
        b.setAction_(action)
        b.setAutoresizingMask_(mask)
        container.addSubview_(b)
        return b

    def _popup(self, container, frame, action, mask=0):
        p = NSPopUpButton.alloc().initWithFrame_(frame)
        p.setTarget_(self)
        p.setAction_(action)
        p.setAutoresizingMask_(mask)
        container.addSubview_(p)
        return p

    def _label(self, container, frame, mask=0, size=12.0):
        l = NSTextField.alloc().initWithFrame_(frame)
        l.setEditable_(False)
        l.setBezeled_(False)
        l.setDrawsBackground_(False)
        l.setSelectable_(False)
        l.setFont_(NSFont.systemFontOfSize_(size))
        l.setTextColor_(NSColor.secondaryLabelColor())
        l.setAutoresizingMask_(mask)
        container.addSubview_(l)
        return l

    def _text_area(self, container, frame):
        scroll = NSScrollView.alloc().initWithFrame_(frame)
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        scroll.setAutohidesScrollers_(True)
        scroll.setBorderType_(_NSBezelBorder)
        scroll.setAutoresizingMask_(_NSViewWidthSizable | _NSViewHeightSizable)

        cw = max(frame.size.width - 16, 100)
        tv = NSTextView.alloc().initWithFrame_(
            NSMakeRect(0, 0, cw, frame.size.height)
        )
        tv.setMinSize_((0.0, 0.0))
        tv.setMaxSize_((1.0e7, 1.0e7))
        tv.setVerticallyResizable_(True)
        tv.setHorizontallyResizable_(False)
        tv.setAutoresizingMask_(_NSViewWidthSizable)
        tv.setTextContainerInset_((8.0, 8.0))
        tv.setRichText_(False)
        tv.setEditable_(True)
        tv.setSelectable_(True)
        tv.setFont_(NSFont.systemFontOfSize_(14.0))

        scroll.setDocumentView_(tv)
        container.addSubview_(scroll)
        return scroll, tv

    # -- show ----------------------------------------------------------
    def show(self) -> None:
        # A menu-bar (accessory) app can't reliably bring a window to the
        # front; promote to a regular app so the reader can become key.
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyRegular
        )
        self._window.makeKeyAndOrderFront_(None)
        self._window.makeFirstResponder_(self._text)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    # -- toolbar actions ----------------------------------------------
    def browse_(self, sender):
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        if panel.runModal() == 1:
            url = panel.URLs()[0]
            self._load_file(url.path())

    def loadUrl_(self, sender):
        text = self._current_text().strip()
        if not text:
            self._set_status("Paste a URL into the text area, then Load URL.")
            return
        self._load_url(text)

    def engineChanged_(self, sender):
        eid = self._engine_label_to_id.get(sender.titleOfSelectedItem())
        if eid:
            self.app.commands.put(("set_engine", eid))

    def voiceChanged_(self, sender):
        v = sender.titleOfSelectedItem()
        if v:
            self.app.commands.put(("set_voice", v))

    def speedChanged_(self, sender):
        v = sender.titleOfSelectedItem()
        if v and v.endswith("x"):
            self.app.commands.put(("set_speed", float(v[:-1])))

    # -- transport actions --------------------------------------------
    def read_(self, sender):
        text = self._current_text().strip()
        if not text:
            self._set_status("Nothing to read.")
            return
        self.app.commands.put(("read_text", text))

    def togglePlay_(self, sender):
        self.app.commands.put(("toggle_play",))

    def stop_(self, sender):
        self.app.commands.put(("stop",))

    def skipFwd_(self, sender):
        self.app.commands.put(("skip_forward",))

    def skipBack_(self, sender):
        self.app.commands.put(("skip_back",))

    # -- loading -------------------------------------------------------
    def _on_drop(self, paths):
        if not paths:
            return
        self._load_file(paths[0])

    def _load_file(self, path: str) -> None:
        self._set_status(f"Loading {Path(path).name}…")
        threading.Thread(target=self._load_file_bg, args=(path,), daemon=True).start()

    def _load_file_bg(self, path: str) -> None:
        try:
            doc = from_file(path)
        except SourceError as e:
            self._fail(str(e))
        except Exception as e:  # noqa: BLE001 - this runs on a worker thread
            # Anything uncaught here would kill the thread silently and leave
            # the status line stuck on "Loading…" forever. Build the message
            # with _display_name, which cannot raise: a handler that throws
            # would put us right back in that state.
            log.exception("Unexpected error loading file: %r", path)
            self._fail(f"Could not read {_display_name(path)}: {e}")
        else:
            self._apply_async(lambda: self._apply_document(doc))

    def _load_url(self, url: str) -> None:
        self._set_status("Loading article…")
        threading.Thread(target=self._load_url_bg, args=(url,), daemon=True).start()

    def _load_url_bg(self, url: str) -> None:
        try:
            doc = from_url(url)
        except SourceError as e:
            self._fail(str(e))
        except Exception as e:  # noqa: BLE001 - this runs on a worker thread
            log.exception("Unexpected error loading URL: %s", url)
            self._fail(f"Could not load that URL: {e}")
        else:
            self._apply_async(lambda: self._apply_document(doc))

    def _apply_async(self, fn) -> None:
        self.app.commands.put(("window_apply", fn))

    def _fail(self, message: str) -> None:
        """Show a load error in the status line, from any thread.

        The message is bound to a local before the lambda is built: Python
        unbinds an ``except ... as e`` variable when the handler exits, so a
        closure over ``e`` would raise NameError by the time the main thread
        runs it.
        """
        self._apply_async(lambda: self._set_status(f"Error: {message}"))

    def _apply_document(self, doc) -> None:
        self._text.setString_(doc.text)
        label = doc.title or doc.source
        self._set_status(f"Loaded from {label} · {doc.word_count} words")

    # -- state helpers -------------------------------------------------
    def _current_text(self) -> str:
        return self._text.string()

    def _set_text(self, text: str) -> None:
        self._text.setString_(text)

    def _set_status(self, msg: str) -> None:
        self._status.setStringValue_(msg)

    def refresh(self) -> None:
        """Sync popups and transport with the app's current state."""
        app = self.app
        if app.engine_id in self._engine_label_to_id.values():
            self._engine_popup.selectItemWithTitle_(ENGINE_LABELS.get(app.engine_id, ""))

        voices = tuple(app.voices)
        if voices != self._cached_voices:
            self._cached_voices = voices
            self._voice_popup.removeAllItems()
            self._voice_popup.addItemsWithTitles_(list(voices) if voices else ["Loading…"])
        if app.voice:
            self._voice_popup.selectItemWithTitle_(app.voice)

        self._speed_popup.selectItemWithTitle_(f"{app.speed:g}x")
        state = app.player.state
        self._play_btn.setTitle_("Pause" if state == "playing" else "Play")
