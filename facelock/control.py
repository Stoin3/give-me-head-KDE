"""Bestanden in $XDG_RUNTIME_DIR (verdwijnen bij afmelden of herstarten).

De besturing zelf loopt via D-Bus, zie service.py.
"""

import os
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
PAUSE_FLAG = RUNTIME / "facelock.paused"  # blijft staan tot 'resume' of herstart van de laptop
SOFT_MARKER = RUNTIME / "facelock.softlock"  # bestaat zolang een zachte lock niet is afgerond
