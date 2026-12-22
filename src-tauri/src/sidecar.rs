//! Spawning and supervising the Python TTS sidecar.
//!
//! The sidecar binds a loopback port and prints one JSON line to stdout:
//!
//! ```text
//! {"ready": true, "port": 51234, "token": "..."}
//! ```
//!
//! We read that line to learn where to talk and what token to present. The
//! token is never written to disk or passed on a command line, where other
//! local processes could read it — stdout of a child we own is the one
//! channel nothing else on the machine can see.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde::Serialize;

/// How long to wait for the handshake line before giving up. Kokoro's import
/// of onnxruntime is the slow part on a cold start.
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Debug, Clone, Serialize)]
pub struct SidecarInfo {
    pub port: u16,
    pub token: String,
}

pub struct Sidecar {
    pub info: SidecarInfo,
    child: Mutex<Option<Child>>,
}

impl Sidecar {
    /// Start the sidecar and wait for its handshake.
    pub fn start(
        resource_dir: Option<PathBuf>,
        project_root: Option<PathBuf>,
    ) -> Result<Self, String> {
        let mut cmd = Self::command(resource_dir, project_root)?;
        // stdin stays an open pipe we never write to. If this process dies
        // without running its cleanup -- a crash, or a SIGKILL -- the pipe
        // closes, the sidecar reads EOF and exits itself. Without this an
        // orphan survives holding a port and, with Kokoro loaded, a few
        // hundred MB of RSS.
        cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).stdin(Stdio::piped());

        let mut child = cmd.spawn().map_err(|e| format!("Could not start the TTS backend: {e}"))?;

        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "The TTS backend gave us no stdout to read".to_string())?;

        let info = match Self::handshake(stdout) {
            Ok(info) => info,
            Err(e) => {
                // Don't leave an orphan behind if the handshake failed.
                let _ = child.kill();
                let _ = child.wait();
                return Err(e);
            }
        };

        Ok(Self { info, child: Mutex::new(Some(child)) })
    }

    /// The bundled sidecar binary if there is one, otherwise `uv run` from a
    /// checkout. Phase 5 ships the frozen binary; until then this keeps the
    /// build loop fast, since freezing on every iteration is painful.
    fn command(
        resource_dir: Option<PathBuf>,
        project_root: Option<PathBuf>,
    ) -> Result<Command, String> {
        // The frozen sidecar, shipped inside the app bundle.
        if let Some(res) = resource_dir {
            let bundled = res.join("sidecar").join("readout-sidecar");
            if bundled.is_file() {
                log::info!("Using bundled sidecar at {}", bundled.display());
                return Ok(Command::new(bundled));
            }
        }

        let root = project_root.ok_or_else(|| {
            "No bundled TTS backend, and no checkout to run it from.".to_string()
        })?;

        // `uv` is normally outside the GUI app's inherited PATH, so look for it
        // where it actually installs rather than trusting PATH.
        let uv = ["~/.local/bin/uv", "/opt/homebrew/bin/uv", "/usr/local/bin/uv"]
            .iter()
            .map(|p| PathBuf::from(shellexpand(p)))
            .find(|p| p.is_file())
            .ok_or_else(|| "Could not find uv to start the TTS backend.".to_string())?;

        let mut cmd = Command::new(uv);
        cmd.arg("run").arg("readout-sidecar").current_dir(root);
        Ok(cmd)
    }

    /// Read the one JSON line the sidecar prints when it is listening.
    fn handshake(stdout: std::process::ChildStdout) -> Result<SidecarInfo, String> {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            let result = match reader.read_line(&mut line) {
                Ok(0) => Err("The TTS backend exited before it was ready.".to_string()),
                Ok(_) => Ok(line),
                Err(e) => Err(format!("Could not read from the TTS backend: {e}")),
            };
            let _ = tx.send(result);
            // Keep draining so a chatty sidecar can never block on a full pipe.
            let mut sink = String::new();
            while reader.read_line(&mut sink).unwrap_or(0) > 0 {
                sink.clear();
            }
        });

        let started = Instant::now();
        let line = rx
            .recv_timeout(HANDSHAKE_TIMEOUT)
            .map_err(|_| {
                format!(
                    "The TTS backend did not start within {}s.",
                    HANDSHAKE_TIMEOUT.as_secs()
                )
            })??;

        let parsed: serde_json::Value = serde_json::from_str(line.trim())
            .map_err(|e| format!("The TTS backend sent something unreadable: {e}"))?;

        let port = parsed
            .get("port")
            .and_then(|v| v.as_u64())
            .ok_or_else(|| "The TTS backend did not report a port.".to_string())?;
        let token = parsed
            .get("token")
            .and_then(|v| v.as_str())
            .ok_or_else(|| "The TTS backend did not report a token.".to_string())?;

        log::info!("TTS backend ready on port {port} in {:?}", started.elapsed());
        Ok(SidecarInfo { port: port as u16, token: token.to_string() })
    }

    /// Stop the sidecar. Called on app exit so we never orphan a process
    /// holding a port and, with Kokoro loaded, a few hundred MB of RSS.
    pub fn shutdown(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

impl Drop for Sidecar {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn shellexpand(p: &str) -> String {
    match p.strip_prefix("~/") {
        Some(rest) => match std::env::var("HOME") {
            Ok(home) => format!("{home}/{rest}"),
            Err(_) => p.to_string(),
        },
        None => p.to_string(),
    }
}
