"""Vangnet voor de hele testsuite.

Geen enkele test mag het scherm echt vergrendelen, een echte overlay starten of
markers in $XDG_RUNTIME_DIR schrijven. Tests vervangen deze functies zelf; dit
vangt alles op wat daar doorheen glipt, zoals een vergeten GLib-timer die pas
vuurt als een latere test een hoofdlus draait (en de mocks al weg zijn).
"""

import atexit
import shutil
import tempfile
from pathlib import Path

from facelock import control, daemon, overlay, session

_runtime = Path(tempfile.mkdtemp(prefix="facelock-test-"))
atexit.register(shutil.rmtree, _runtime, ignore_errors=True)
control.SOFT_MARKER = _runtime / "facelock.softlock"
control.PAUSE_FLAG = _runtime / "facelock.paused"


def _forbidden(*_args, **_kwargs):
    raise AssertionError("een test probeerde het scherm echt te vergrendelen of een overlay te tonen")


session.lock_session = _forbidden
daemon.lock_session = _forbidden
overlay.lock_session = _forbidden
daemon.OverlayHandle = _forbidden
