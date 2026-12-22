#!/usr/bin/env bash
# Build Readout.app, standalone: no Python, no uv, no checkout needed to run it.
#
#   tools/build_release.sh            # build and sign
#   tools/build_release.sh --install  # also install to ~/Applications
#
# Two stages. PyInstaller freezes the Python sidecar into a self-contained
# directory, then Tauri bundles that directory into the app as a resource.
# The freeze is the slow half, so it is skipped when its output is newer
# than every Python source file.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"

DIST="build/dist/readout-sidecar/readout-sidecar"
TARGET="aarch64-apple-darwin"
APP="src-tauri/target/$TARGET/release/bundle/macos/Readout.app"

needs_freeze() {
  [[ ! -x "$DIST" ]] && return 0
  [[ -n "$(find src readout-sidecar.spec tools/sidecar_main.py \
             pyproject.toml README.md \
             -newer "$DIST" -print -quit 2>/dev/null)" ]]
}

if needs_freeze; then
  echo "==> Freezing the sidecar (this takes a couple of minutes)"
  # The frozen copy carries readout's version and README as they were when it
  # was last installed here, which can be long ago.
  uv sync --quiet --reinstall-package readout
  uv run pyinstaller readout-sidecar.spec \
    --noconfirm --clean --distpath build/dist --workpath build/work
else
  echo "==> Sidecar is up to date; skipping the freeze"
fi

echo "==> Collecting licences"
uv run python tools/make_licences.py build/THIRD-PARTY-LICENSES.txt

# The compiler writes source paths into the binary for its panic messages.
# Shorten them, so the app does not name the home folder it was built in.
# Naming a target keeps the flags off the compiler's own plug-ins, which macOS
# has refused to load when they were built with them.
echo "==> Building the app"
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$HOME/.cargo=/cargo"$'\x1f'"--remap-path-prefix=$ROOT=/readout"
( cd src-tauri && cargo tauri build --target "$TARGET" --bundles app )

# Drop the debugging symbols, which are large and name local paths too.
/usr/bin/strip -S -x "$APP/Contents/MacOS/readout"

if grep -rlaF "$HOME" "$APP"; then
  echo "==> Stopping: the files above contain the path of your home folder" >&2
  exit 1
fi

# Ad-hoc signing, --deep so the frozen sidecar's own binaries are covered.
# Without a stable signature macOS treats each rebuild as a new app and
# forgets any permission already granted to it.
echo "==> Signing"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

echo "==> Built $(du -sh "$APP" | cut -f1) at $APP"

if [[ "${1:-}" == "--install" ]]; then
  # Quit is asynchronous. Replacing the bundle under a live process leaves
  # it running against a half-swapped app, which shows an empty window.
  osascript -e 'quit app "Readout"' 2>/dev/null || true
  for _ in $(seq 1 20); do
    pgrep -f "Applications/Readout.app/Contents/MacOS" >/dev/null || break
    sleep 0.5
  done
  pkill -f "Applications/Readout.app/Contents/MacOS" 2>/dev/null || true
  sleep 1
  mkdir -p ~/Applications  # not every Mac has one
  rm -rf ~/Applications/Readout.app
  cp -R "$APP" ~/Applications/
  /System/Library/Frameworks/CoreServices.framework/Frameworks/\
LaunchServices.framework/Support/lsregister -f ~/Applications/Readout.app
  echo "==> Installed to ~/Applications/Readout.app"
fi
