//! The Readout desktop shell.
//!
//! Rust owns the window, the tray, the global hotkey and the lifetime of the
//! Python sidecar. Everything the user sees is drawn by the WebView; this
//! layer exists to give the frontend a port to talk to and a way to be
//! summoned from anywhere.

mod sidecar;

use std::path::PathBuf;
use std::sync::Arc;

use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::TrayIconBuilder,
    Emitter, Manager, WindowEvent,
};
use tauri_plugin_global_shortcut::{Code, Modifiers, Shortcut, ShortcutState};

use sidecar::{Sidecar, SidecarInfo};

/// ⌃⌥R. Not ⌘⇧Space: macOS claims that for Siri/Spotlight, and the old
/// pynput listener could only watch keystrokes, never take one back, so the
/// system won and the hotkey silently never fired.
fn hotkey() -> Shortcut {
    Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyR)
}

struct AppState {
    sidecar: Arc<Sidecar>,
}

/// Paint the native window background to match the theme.
///
/// `titleBarStyle: Transparent` leaves a real title bar whose colour comes
/// from the window, not from CSS, so in light mode it stayed dark. The
/// frontend passes the colour it actually computed from --bg, which keeps
/// the stylesheet the single source of truth.
#[tauri::command]
fn set_window_background(
    window: tauri::WebviewWindow,
    r: u8,
    g: u8,
    b: u8,
) -> Result<(), String> {
    window
        .set_background_color(Some(tauri::window::Color(r, g, b, 255)))
        .map_err(|e| e.to_string())
}

/// Whether the global hotkey actually bound. Another app can hold ⌃⌥R, and a
/// hotkey that silently never fires is the exact failure this app already had
/// once; the UI surfaces this rather than leaving the user guessing.
#[tauri::command]
fn hotkey_status(app: tauri::AppHandle) -> serde_json::Value {
    use tauri_plugin_global_shortcut::GlobalShortcutExt;
    serde_json::json!({
        "accelerator": "\u{2303}\u{2325}R",
        "registered": app.global_shortcut().is_registered(hotkey()),
    })
}

/// Where the frontend should send its requests, and the token to present.
#[tauri::command]
fn sidecar_info(state: tauri::State<'_, AppState>) -> SidecarInfo {
    state.sidecar.info.clone()
}

/// Bring the window up and focus it, creating nothing — the window always
/// exists, it is only ever hidden.
fn surface(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// The checkout to run `uv run readout-sidecar` from, for a dev build. A
/// bundled sidecar makes this irrelevant, and a release build leaves it out:
/// the path is baked in, and names a folder on the machine that built it.
#[cfg(debug_assertions)]
fn project_root() -> Option<PathBuf> {
    // CARGO_MANIFEST_DIR is src-tauri/; the Python package is its parent.
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest.parent().map(|p| p.to_path_buf())
}

#[cfg(not(debug_assertions))]
fn project_root() -> Option<PathBuf> {
    None
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_http::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_shortcut(hotkey())
                .expect("the hotkey is a compile-time constant and must parse")
                .with_handler(|app, _shortcut, event| {
                    // Fires on press and release; acting on both would
                    // toggle twice per keystroke.
                    if event.state() == ShortcutState::Pressed {
                        surface(app);
                        let _ = app.emit("readout://hotkey", ());
                    }
                })
                .build(),
        )
        .setup(|app| {
            let handle = app.handle().clone();

            // Start the backend before showing anything, so the UI never
            // renders controls that cannot work yet.
            let resources = app.path().resource_dir().ok();
            let sidecar = match Sidecar::start(resources, project_root()) {
                Ok(s) => Arc::new(s),
                Err(e) => {
                    log::error!("Sidecar failed to start: {e}");
                    // Surface it rather than dying silently: a window that
                    // never appears is the worst possible failure mode.
                    tauri::async_runtime::block_on(async {
                        use tauri_plugin_dialog::DialogExt;
                        handle
                            .dialog()
                            .message(format!("Readout could not start its speech backend.\n\n{e}"))
                            .title("Readout")
                            .blocking_show();
                    });
                    std::process::exit(1);
                }
            };
            app.manage(AppState { sidecar: sidecar.clone() });

            // Tray: Readout stays reachable with the window closed, which is
            // what makes the global hotkey worth having.
            let show = MenuItem::with_id(app, "show", "Open Readout", true, None::<&str>)?;
            let sep = PredefinedMenuItem::separator(app)?;
            let quit = MenuItem::with_id(app, "quit", "Quit Readout", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &sep, &quit])?;

            // A dedicated icon without the tile: macOS masks a template image
            // to one colour, which would turn the app icon into a blob.
            let tray_icon = tauri::image::Image::from_bytes(
                include_bytes!("../icons/tray.png"),
            )?;

            TrayIconBuilder::with_id("main")
                .icon_templated(tray_icon)
                .menu(&menu)
                .show_menu_on_left_click(true)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "show" => surface(app),
                    "quit" => {
                        if let Some(state) = app.try_state::<AppState>() {
                            state.sidecar.shutdown();
                        }
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app)?;

            surface(&handle);
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                // Closing hides; the tray and hotkey keep working. Quit is
                // explicit, from the tray or ⌘Q.
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .invoke_handler(tauri::generate_handler![sidecar_info, hotkey_status, set_window_background])
        .build(tauri::generate_context!())
        .expect("error while building Readout")
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { .. } = event {
                if let Some(state) = app.try_state::<AppState>() {
                    state.sidecar.shutdown();
                }
            }
        });
}
