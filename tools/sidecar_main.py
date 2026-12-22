"""Frozen entry point for the sidecar.

PyInstaller runs its entry script as ``__main__`` with no package context, so
pointing it straight at ``src/readout/sidecar.py`` makes every relative
import in the package fail. Importing through the package name instead keeps
``from . import config`` working exactly as it does in development.
"""

from readout.sidecar import main

if __name__ == "__main__":
    main()
