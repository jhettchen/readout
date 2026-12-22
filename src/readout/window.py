"""Native macOS Reader window (AppKit via PyObjC).

One calm reading surface: a window whose middle is a rounded, opaque text
card, a quiet row of source/voice controls above it, and a centred transport
below. The primary button merges Read and Play/Pause, so there is exactly one
obvious thing to press at any moment.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from AppKit import (
    NSApplication,
    NSBezierPath,
    NSApplicationActivationPolicyAccessory,
    NSApplicationActivationPolicyRegular,
    NSButton,
    NSColor,
    NSFont,
    NSImage,
    NSImageSymbolConfiguration,
    NSMenu,
    NSMenuItem,
    NSMutableParagraphStyle,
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
_NSViewMinXMargin = 1  # flexible left margin: tracks the right edge
_NSViewWidthSizable = 2
_NSViewMaxXMargin = 4  # with MinXMargin, keeps a view centred
_NSViewMinYMargin = 8  # flexible bottom margin: tracks the top edge
_NSViewHeightSizable = 16
_NSNoBorder = 0
_NSRoundedBezelStyle = 1
_NSImageOnly = 1
_NSTextAlignmentCenter = 1  # AppKit: left=0, center=1, right=2
_NSWindowTitleHidden = 1
_NSEventModifierFlagCommand = 1 << 20

# Layout metrics. Origin is bottom-left, so "top" means a large y.
_PAD = 24
_CONTROL_ROW_H = 56  # source + voice controls, above the card
_TRANSPORT_H = 112  # transport buttons + status line, below the card
_MIN_SIZE = (640.0, 480.0)
_MEASURE = 660.0  # max text column width; longer lines are tiring to read
_PLACEHOLDER = "Drop a PDF, EPUB or Word file here\nor paste text, or a URL"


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
    """Content view: window background, dragged files, and hover state."""

    def drawRect_(self, rect):
        NSColor.windowBackgroundColor().setFill()
        NSBezierPath.fillRect_(rect)

    def draggingEntered_(self, sender):
        pb = sender.draggingPasteboard()
        types = pb.types() if pb else []
        if types and "NSFilenamesPboardType" in types:
            self._set_hover(True)
            return _NSDragOperationCopy
        return _NSDragOperationNone

    def draggingExited_(self, sender):
        self._set_hover(False)

    def draggingEnded_(self, sender):
        self._set_hover(False)

    def prepareForDragOperation_(self, sender):
        return True

    def performDragOperation_(self, sender):
        self._set_hover(False)
        pb = sender.draggingPasteboard()
        paths = pb.propertyListForType_("NSFilenamesPboardType") if pb else None
        if paths:
            cb = getattr(self, "on_drop", None)
            if cb:
                cb(list(paths))
                return True
        return False

    def _set_hover(self, hovering: bool) -> None:
        cb = getattr(self, "on_hover", None)
        if cb:
            cb(hovering)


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

        W, H = 820, 700
        rect = NSMakeRect(0, 0, W, H)
        self._window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, _STYLE_MASK, _NSBackingStoreBuffered, False
        )
        self._window.setTitle_("Readout")
        self._window.setTitleVisibility_(_NSWindowTitleHidden)
        self._window.setTitlebarAppearsTransparent_(True)
        self._window.setReleasedWhenClosed_(False)
        self._window.setContentMinSize_(_MIN_SIZE)
        self._window.center()  # otherwise it opens in the screen's bottom-left
        self._window_delegate = _WindowDelegate.alloc().init()
        self._window.setDelegate_(self._window_delegate)

        content = DropView.alloc().initWithFrame_(rect)
        content.registerForDraggedTypes_(["NSFilenamesPboardType"])
        content.on_drop = self._on_drop
        content.on_hover = self._set_hover
        self._window.setContentView_(content)

        # A solid window background, deliberately not NSVisualEffectView:
        # behind-window vibrancy samples the desktop, so the window picked up
        # whatever colour the wallpaper happened to be and the reading card
        # never painted as a solid surface.
        # DropView.drawRect_ fills the background, resolving the dynamic
        # colour on every draw. A CGColor set on a layer is snapshotted at
        # the appearance in force when it was created and then never adapts,
        # which left the chrome dark while the card turned white.

        top = _NSViewMinYMargin
        top_right = _NSViewMinYMargin | _NSViewMinXMargin
        centred = _NSViewMinXMargin | _NSViewMaxXMargin

        # --- Source + voice row, pinned to the top -------------------------
        row_y = H - _CONTROL_ROW_H + 16
        self._browse_btn = self._text_button(
            content, "Open\u2026", NSMakeRect(_PAD, row_y, 86, 24), "browse:", top
        )
        self._browse_btn.setKeyEquivalent_("o")
        self._browse_btn.setKeyEquivalentModifierMask_(_NSEventModifierFlagCommand)
        self._browse_btn.setToolTip_("Open a PDF, EPUB, Word, HTML or text file  (⌘O)")

        self._url_btn = self._text_button(
            content, "Fetch URL", NSMakeRect(_PAD + 94, row_y, 92, 24), "loadUrl:", top
        )
        self._url_btn.setToolTip_("Fetch the article text from a URL in the card  (⌘L)")
        self._url_btn.setKeyEquivalent_("l")
        self._url_btn.setKeyEquivalentModifierMask_(_NSEventModifierFlagCommand)

        speed_w, voice_w, engine_w, gap = 74, 186, 160, 8
        speed_x = W - _PAD - speed_w
        voice_x = speed_x - gap - voice_w
        engine_x = voice_x - gap - engine_w
        self._engine_popup = self._popup(
            content, NSMakeRect(engine_x, row_y - 2, engine_w, 26),
            "engineChanged:", top_right, "Voice engine",
        )
        self._voice_popup = self._popup(
            content, NSMakeRect(voice_x, row_y - 2, voice_w, 26),
            "voiceChanged:", top_right, "Voice",
        )
        self._speed_popup = self._popup(
            content, NSMakeRect(speed_x, row_y - 2, speed_w, 26),
            "speedChanged:", top_right, "Speed",
        )

        for eid, label in ENGINE_LABELS.items():
            self._engine_label_to_id[label] = eid
        self._engine_popup.addItemsWithTitles_(list(ENGINE_LABELS.values()))
        self._speed_popup.addItemsWithTitles_([f"{s:g}x" for s in config.SPEEDS])

        # --- Reading card, absorbing all resize ----------------------------
        card = NSMakeRect(
            _PAD, _TRANSPORT_H, W - 2 * _PAD, H - _CONTROL_ROW_H - _TRANSPORT_H
        )
        self._scroll, self._text = self._text_area(content, card)

        self._placeholder = self._label(
            content,
            NSMakeRect(card.origin.x, card.origin.y + card.size.height / 2 - 30,
                       card.size.width, 48),
            _NSViewWidthSizable | _NSViewHeightSizable,
            15.0,
        )
        self._placeholder.setStringValue_(_PLACEHOLDER)
        self._placeholder.setAlignment_(_NSTextAlignmentCenter)

        # --- Transport, centred along the bottom ---------------------------
        # Symmetric trio so the primary button sits exactly on the window's
        # centre line; Stop lives in the corner rather than skewing the group.
        btn_y, sz = 48, 34
        primary_w = 128
        total = sz + gap + primary_w + gap + sz
        x = (W - total) / 2.0

        self._skipb_btn = self._symbol_button(
            content, "backward.end.fill", NSMakeRect(x, btn_y, sz, sz),
            "skipBack:", centred, "Skip back",
        )
        x += sz + gap
        self._primary_btn = self._text_button(
            content, "Read", NSMakeRect(x, btn_y, primary_w, sz), "primary:", centred
        )
        self._primary_btn.setKeyEquivalent_("r")
        self._primary_btn.setKeyEquivalentModifierMask_(_NSEventModifierFlagCommand)
        self._primary_btn.setToolTip_("Read the text in the card aloud  (⌘R)")
        try:
            self._primary_btn.setBezelColor_(NSColor.controlAccentColor())
        except Exception:  # noqa: BLE001 - tinting is cosmetic only
            pass
        x += primary_w + gap
        self._skipf_btn = self._symbol_button(
            content, "forward.end.fill", NSMakeRect(x, btn_y, sz, sz),
            "skipFwd:", centred, "Skip forward",
        )
        # A bare glyph alone in the corner read as a stray dot; label it so it
        # is legible as a control, and keep it quiet so it doesn't compete
        # with the primary button.
        self._stop_btn = self._text_button(
            content, "Stop", NSMakeRect(W - _PAD - 64, btn_y + 4, 64, 26),
            "stop:", _NSViewMinXMargin,
        )
        self._stop_btn.setBordered_(False)
        self._stop_btn.setToolTip_("Stop playback")

        self._status = self._label(
            content, NSMakeRect(_PAD, 20, W - 2 * _PAD, 18), _NSViewWidthSizable, 12.0
        )
        self._status.setAlignment_(_NSTextAlignmentCenter)
        self._status.setStringValue_("Ready")

    # -- widget factories ----------------------------------------------
    def _text_button(self, container, title, frame, action, mask=0):
        b = NSButton.alloc().initWithFrame_(frame)
        b.setTitle_(title)
        b.setBezelStyle_(_NSRoundedBezelStyle)
        b.setTarget_(self)
        b.setAction_(action)
        b.setAutoresizingMask_(mask)
        container.addSubview_(b)
        return b

    def _symbol_button(self, container, symbol, frame, action, mask=0, tip=""):
        """A borderless SF Symbol button — native-looking transport control."""
        b = NSButton.alloc().initWithFrame_(frame)
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, tip)
        if img is not None:
            # Default symbols render small and timid at this size; ask for a
            # larger point size so the transport reads as a real control set.
            try:
                cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_scale_(
                    16.0, 0.0, 3
                )
                img = img.imageWithSymbolConfiguration_(cfg) or img
            except Exception:  # noqa: BLE001 - sizing is cosmetic
                pass
            b.setImage_(img)
            b.setImagePosition_(_NSImageOnly)
            b.setBordered_(False)
        else:  # pragma: no cover - only on an OS without SF Symbols
            b.setTitle_(tip or symbol)
            b.setBezelStyle_(_NSRoundedBezelStyle)
        b.setTarget_(self)
        b.setAction_(action)
        b.setAutoresizingMask_(mask)
        b.setToolTip_(tip)
        container.addSubview_(b)
        return b

    def _popup(self, container, frame, action, mask=0, tip=""):
        p = NSPopUpButton.alloc().initWithFrame_(frame)
        p.setTarget_(self)
        p.setAction_(action)
        p.setAutoresizingMask_(mask)
        p.setToolTip_(tip)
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
        scroll.setBorderType_(_NSNoBorder)
        scroll.setDrawsBackground_(True)
        scroll.setBackgroundColor_(NSColor.textBackgroundColor())
        scroll.setAutoresizingMask_(_NSViewWidthSizable | _NSViewHeightSizable)
        scroll.setWantsLayer_(True)
        layer = scroll.layer()
        if layer is not None:
            layer.setCornerRadius_(12.0)
            layer.setMasksToBounds_(True)
            # A hairline keeps the card from dissolving into the backdrop,
            # which in dark mode are only a few percent apart in luminance.
            layer.setBorderWidth_(1.0)
            layer.setBorderColor_(NSColor.separatorColor().CGColor())
            # No layer background colour here on purpose: the scroll view's
            # own drawsBackground/backgroundColor pair tracks the appearance,
            # whereas a CGColor on the layer would freeze at build time.

        cw = max(frame.size.width - 16, 100)
        tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, cw, frame.size.height))
        tv.setMinSize_((0.0, 0.0))
        tv.setMaxSize_((1.0e7, 1.0e7))
        tv.setVerticallyResizable_(True)
        tv.setHorizontallyResizable_(False)
        tv.setAutoresizingMask_(_NSViewWidthSizable)
        tv.setTextContainerInset_((28.0, 26.0))
        tv.setRichText_(False)
        tv.setEditable_(True)
        tv.setSelectable_(True)
        tv.setFont_(NSFont.systemFontOfSize_(16.0))
        tv.setDrawsBackground_(False)

        # Looser leading: prose set solid is hard to follow at this width.
        para = NSMutableParagraphStyle.alloc().init()
        para.setLineSpacing_(5.0)
        # No paragraph spacing: extracted documents already carry blank lines
        # between paragraphs, and adding more on top double-spaces them.
        para.setParagraphSpacing_(0.0)
        tv.setDefaultParagraphStyle_(para)
        # NSForegroundColorAttributeName must be named: typing attributes that
        # omit it fall back to black, which is invisible in dark mode.
        tv.setTextColor_(NSColor.textColor())
        tv.setTypingAttributes_(
            {
                "NSFont": NSFont.systemFontOfSize_(16.0),
                "NSParagraphStyle": para,
                "NSColor": NSColor.textColor(),
            }
        )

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

    # -- source actions ------------------------------------------------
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
            self._set_status("Paste a URL into the card, then Fetch URL.")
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

    # -- transport actions ---------------------------------------------
    def primary_(self, sender):
        """Read / Pause / Resume, whichever the current state calls for."""
        state = self.app.player.state
        if state in ("playing", "paused"):
            self.app.commands.put(("toggle_play",))
            return
        text = self._current_text().strip()
        if not text:
            self._set_status("Nothing to read yet.")
            return
        self.app.commands.put(("read_text", text))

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

    def _set_hover(self, hovering: bool) -> None:
        """Outline the card while a file is dragged over the window."""
        layer = self._scroll.layer()
        if layer is None:
            return
        if hovering:
            layer.setBorderWidth_(2.0)
            layer.setBorderColor_(NSColor.controlAccentColor().CGColor())
        else:
            layer.setBorderWidth_(1.0)  # back to the resting hairline
            layer.setBorderColor_(NSColor.separatorColor().CGColor())

    def _load_file(self, path: str) -> None:
        self._set_status(f"Loading {_display_name(path)}\u2026")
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
        self._set_status("Loading article\u2026")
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
        self._set_text(doc.text)
        label = doc.title or doc.source
        self._set_status(f"{label} \u00b7 {doc.word_count:,} words")

    # -- state helpers -------------------------------------------------
    def _current_text(self) -> str:
        return self._text.string()

    def _set_text(self, text: str) -> None:
        """Replace the card's text, keeping font and colour applied.

        setString_ can drop the view's attributes, so they are reasserted
        rather than assumed — getting this wrong once already produced black
        text on a dark background.
        """
        self._text.setString_(text)
        self._text.setFont_(NSFont.systemFontOfSize_(16.0))
        self._text.setTextColor_(NSColor.textColor())

    def _set_status(self, msg: str) -> None:
        self._status.setStringValue_(msg)

    def _apply_measure(self) -> None:
        """Keep the text column to a readable width on a wide window.

        Full-bleed lines across an 1100px window are tiring to read, so the
        container is padded symmetrically until the column is at most
        _MEASURE wide. Recomputed on resize, but only written when it has
        actually changed — refresh() runs five times a second and setting the
        inset forces a relayout of the whole text.
        """
        width = self._scroll.frame().size.width
        inset = max(28.0, (width - _MEASURE) / 2.0)
        if abs(self._text.textContainerInset().width - inset) > 1.0:
            self._text.setTextContainerInset_((inset, 26.0))

    def refresh(self) -> None:
        """Sync popups, transport, and placeholder with the app's state."""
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
        self._primary_btn.setTitle_(
            "Pause" if state == "playing" else "Resume" if state == "paused" else "Read"
        )
        self._apply_measure()
        has_text = bool(self._current_text().strip())
        self._placeholder.setHidden_(has_text)
        for b in (self._stop_btn, self._skipf_btn, self._skipb_btn):
            b.setEnabled_(state != "idle")
