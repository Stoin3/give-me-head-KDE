"""Wat de dienst nodig heeft voor de zachte lock: het overlayproces en systeemsignalen."""

import logging
import os
import subprocess
import sys

from gi.repository import Gio, GLib

from .session import session_id

log = logging.getLogger("facelock")

READY_TIMEOUT_MS = 3000
PING_INTERVAL_MS = 1000


class OverlayHandle:
    """Start de overlay en houdt hem in de gaten.

    on_failed(reden) wordt aangeroepen bij elke manier waarop de overlay niet meer
    te vertrouwen is, behalve na close().
    """

    def __init__(self, on_failed, command=None):
        self.on_failed = on_failed
        self.ready = False
        self.closed = False
        self.buffer = b""
        self.process = subprocess.Popen(
            command or [sys.executable, "-m", "facelock", "overlay"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
        )
        os.set_blocking(self.process.stdin.fileno(), False)
        self.watch = GLib.unix_fd_add_full(
            GLib.PRIORITY_DEFAULT, self.process.stdout.fileno(),
            GLib.IOCondition.IN | GLib.IOCondition.HUP, self._on_output,
        )
        self.ping_timer = GLib.timeout_add(PING_INTERVAL_MS, self._ping)
        self.ready_timer = GLib.timeout_add(READY_TIMEOUT_MS, self._not_ready)

    def _ping(self):
        try:
            if os.write(self.process.stdin.fileno(), b"ping\n") != 5:
                raise OSError("pipe vol")
        except OSError as error:
            self.ping_timer = None
            self._failed(f"niet meer bereikbaar: {error}")
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _not_ready(self):
        self.ready_timer = None
        if not self.ready:
            self._failed("niet op tijd klaar")
        return GLib.SOURCE_REMOVE

    def _on_output(self, descriptor, _condition):
        data = os.read(descriptor, 4096)
        if not data:
            self.watch = None
            self._failed(f"onverwacht gestopt (code {self.process.poll()})")
            return GLib.SOURCE_REMOVE
        *lines, self.buffer = (self.buffer + data).split(b"\n")
        for line in lines:
            text = line.decode(errors="replace")
            if text == "ready":
                self.ready = True
                log.info("overlay staat, invoer geblokkeerd")
            elif text.startswith("failed "):
                self._failed(text[7:])
        return GLib.SOURCE_CONTINUE

    def _failed(self, reason):
        if not self.closed:
            self.on_failed(reason)

    def close(self):
        if self.closed:
            return
        self.closed = True
        for source in (self.watch, self.ping_timer, self.ready_timer):
            if source is not None:
                GLib.source_remove(source)
        self.watch = self.ping_timer = self.ready_timer = None
        try:
            os.write(self.process.stdin.fileno(), b"close\n")
        except OSError:
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


class SystemWatcher:
    """Slaapstand en sessiewissel (logind) en de klep (UPower).

    on_event(reden) geeft True terug als er een lock is aangevraagd. Bij slaapstand
    houdt een 'delay'-inhibitor het systeem even tegen tot het scherm gelockt is.
    """

    LOGIN = "org.freedesktop.login1"
    MANAGER = "org.freedesktop.login1.Manager"
    PROPERTIES = "org.freedesktop.DBus.Properties"

    def __init__(self, on_event):
        self.on_event = on_event
        self.inhibit_fd = None
        self.release_timer = None
        self.ok = False
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
            session = self.bus.call_sync(
                self.LOGIN, "/org/freedesktop/login1", self.MANAGER, "GetSession",
                GLib.Variant("(s)", (session_id(),)), GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE, 2000, None,
            ).unpack()[0]
            self.bus.signal_subscribe(
                self.LOGIN, self.MANAGER, "PrepareForSleep", "/org/freedesktop/login1",
                None, Gio.DBusSignalFlags.NONE, self._on_sleep)
            self.bus.signal_subscribe(
                self.LOGIN, self.PROPERTIES, "PropertiesChanged", session,
                None, Gio.DBusSignalFlags.NONE, self._on_session)
            # Controleert meteen of UPower bereikbaar is.
            self.bus.call_sync(
                "org.freedesktop.UPower", "/org/freedesktop/UPower", self.PROPERTIES, "Get",
                GLib.Variant("(ss)", ("org.freedesktop.UPower", "LidIsClosed")),
                GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 2000, None)
            self.bus.signal_subscribe(
                "org.freedesktop.UPower", self.PROPERTIES, "PropertiesChanged",
                "/org/freedesktop/UPower", None, Gio.DBusSignalFlags.NONE, self._on_upower)
            self._inhibit()
            self.ok = True
        except (GLib.Error, OSError, subprocess.SubprocessError, RuntimeError) as error:
            log.error("slaapstand/klep niet te bewaken, dus geen zachte lock: %s", error)

    def _inhibit(self):
        if self.inhibit_fd is not None:
            return
        reply, descriptors = self.bus.call_with_unix_fd_list_sync(
            self.LOGIN, "/org/freedesktop/login1", self.MANAGER, "Inhibit",
            GLib.Variant("(ssss)", ("sleep", "facelock", "locken voor slaapstand", "delay")),
            GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, 2000, None, None,
        )
        self.inhibit_fd = descriptors.get(reply.unpack()[0])

    def _release(self):
        if self.release_timer is not None:
            GLib.source_remove(self.release_timer)
            self.release_timer = None
        if self.inhibit_fd is not None:
            os.close(self.inhibit_fd)
            self.inhibit_fd = None

    def _release_late(self):
        self.release_timer = None
        self._release()
        return GLib.SOURCE_REMOVE

    def screen_locked(self):
        if self.release_timer is not None:  # we wachtten hierop om te gaan slapen
            self._release()

    def _on_sleep(self, *args):
        if args[-1].unpack()[0]:
            if self.on_event("slaapstand"):
                self.release_timer = GLib.timeout_add(3000, self._release_late)
            else:
                self._release()
        else:
            self._release()
            try:
                self._inhibit()
            except GLib.Error as error:
                self.ok = False
                log.error("geen slaapstand-inhibitor meer: %s", error)

    def _on_session(self, *args):
        _interface, changed, _invalidated = args[-1].unpack()
        if changed.get("Active") is False:
            self.on_event("andere sessie actief")

    def _on_upower(self, *args):
        _interface, changed, _invalidated = args[-1].unpack()
        if changed.get("LidIsClosed") is True:
            self.on_event("klep dicht")
