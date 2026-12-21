#!/usr/bin/env bash
set -euo pipefail

# Launch Readout from the project directory.
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
exec uv run readout
