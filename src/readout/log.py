"""Logging setup so the sidecar reports what it's doing.

When launched from a terminal (``uv run readout-sidecar``), Readout writes timestamped
log lines to stderr. Set ``READOUT_DEBUG=1`` for verbose chunk-level
output, and ``READOUT_LOG_FILE=/path/to.log`` to also write to a file.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_DATE_FORMAT = "%H:%M:%S"

_configured = False


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    _configured = True

    level = logging.DEBUG if os.environ.get("READOUT_DEBUG") else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)

    # Clear handlers left behind by libraries or repeated setup.
    root.handlers.clear()

    formatter = logging.Formatter(_FORMAT, _DATE_FORMAT)

    stream = logging.StreamHandler(stream=sys.stderr)
    stream.setFormatter(formatter)
    stream.setLevel(level)
    root.addHandler(stream)

    log_file = os.environ.get("READOUT_LOG_FILE")
    if log_file:
        try:
            path = Path(log_file).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = logging.FileHandler(path, encoding="utf-8")
            file_handler.setFormatter(formatter)
            file_handler.setLevel(logging.DEBUG)
            root.addHandler(file_handler)
        except OSError:
            pass
