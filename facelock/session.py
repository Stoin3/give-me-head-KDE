"""Vergrendelen en de lockstatus opvragen. Gedeeld door dienst en overlay."""

import os
import subprocess

from gi.repository import Gio, GLib

SCREENSAVER = "org.freedesktop.ScreenSaver"


def session_id():
    """De grafische sessie. Een user service hoort zelf niet bij een sessie."""
    result = subprocess.run(
        ["loginctl", "show-user", str(os.getuid()), "--property=Display", "--value"],
        capture_output=True, text=True, timeout=5, check=True,
    )
    if not result.stdout.strip():
        raise RuntimeError("geen grafische sessie gevonden")
    return result.stdout.strip()


def lock_session():
    subprocess.run(["loginctl", "lock-session", session_id()],
                   capture_output=True, text=True, timeout=5, check=True)


def screen_is_locked(bus):
    """False bij twijfel: dan blijft de aanvrager het proberen."""
    try:
        reply = bus.call_sync(
            SCREENSAVER, "/ScreenSaver", SCREENSAVER, "GetActive", None,
            GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 2000, None,
        )
    except GLib.Error:
        return False
    return reply.unpack()[0]
