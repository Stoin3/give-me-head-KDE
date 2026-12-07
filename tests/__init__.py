"""Vangnet voor de hele testsuite.

Geen enkele test mag het scherm echt vergrendelen, een echte overlay of
waarschuwingsrand starten of markers in $XDG_RUNTIME_DIR schrijven. Tests vervangen
deze functies zelf; dit vangt alles op wat daar doorheen glipt, zoals een vergeten
GLib-timer die pas vuurt als een latere test een hoofdlus draait (en de mocks al weg zijn).
"""

import atexit
import shutil
import tempfile
from pathlib import Path

from gmh import control, daemon, overlay, session, warning

_runtime = Path(tempfile.mkdtemp(prefix="gmh-test-"))
atexit.register(shutil.rmtree, _runtime, ignore_errors=True)
control.SOFT_MARKER = _runtime / "gmh.softlock"
control.PAUSE_FLAG = _runtime / "gmh.paused"


def _forbidden(*_args, **_kwargs):
    raise AssertionError("een test probeerde het scherm echt te vergrendelen of een overlay te tonen")


session.lock_session = _forbidden
daemon.lock_session = _forbidden
overlay.lock_session = _forbidden
daemon.OverlayHandle = _forbidden
daemon.WarningHandle = _forbidden
warning.default_command = _forbidden  # ook geen echte waarschuwingsrand
