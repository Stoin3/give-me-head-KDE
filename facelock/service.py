"""D-Bus-interface org.kde.FaceLock op de sessiebus (zie data/org.kde.FaceLock.xml).

Alleen processen van dezelfde gebruiker kunnen de sessiebus gebruiken. Wat de
zachte lock zou kunnen omzeilen, weigert de dienst tijdens een zachte lock (en
lockt dan echt), net als vroeger via de unix-socket.
"""

import json
import logging

from gi.repository import Gio, GLib

from .config import PROJECT

log = logging.getLogger("facelock")

NAME = "org.kde.FaceLock"
PATH = "/org/kde/FaceLock"
INTERFACE = "org.kde.FaceLock"
ERROR = "org.kde.FaceLock.Error"

# Interne statussen (Nederlands, zoals in de log) naar vaste codes voor de module.
STATE_CODES = {
    None: "starting",
    "hervat": "active",
    "aanwezig": "present",
    "in beeld": "in-view",
    "geen gezicht": "absent",
    "onbekend gezicht": "unknown",
    "zachte lock": "faded",
    "gelockt": "locked",
    "gepauzeerd": "paused",
    "camera niet beschikbaar": "camera-busy",
    "uitgeschakeld": "disabled",
    "geen gezichten": "no-faces",
    "inscannen": "enrolling",
}


class Refused(Exception):
    pass


class Service:
    def __init__(self, daemon):
        self.daemon = daemon
        self.connection = None
        self.registration = None

    def start(self):
        """Registreer het object en claim de naam. SystemExit als hij al draait."""
        info = Gio.DBusNodeInfo.new_for_xml((PROJECT / "data/org.kde.FaceLock.xml").read_text())
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.registration = self.connection.register_object(
            PATH, info.interfaces[0], self._on_call, None, None)
        reply = self.connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
            GLib.Variant("(su)", (NAME, 4)),  # DBUS_NAME_FLAG_DO_NOT_QUEUE
            GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None,
        ).unpack()[0]
        if reply not in (1, 4):  # primaire eigenaar / al eigenaar
            self.stop()
            raise SystemExit("facelock draait al (stop eerst: systemctl --user stop facelock)")

    def stop(self):
        if self.connection is None:
            return
        if self.registration:
            self.connection.unregister_object(self.registration)
            self.registration = None
        try:
            self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "ReleaseName", GLib.Variant("(s)", (NAME,)), None, Gio.DBusCallFlags.NONE, 1000, None)
        except GLib.Error:
            pass

    # --- signalen ---

    def emit(self, signal, variant=None):
        if self.connection is None:
            return
        try:
            self.connection.emit_signal(None, PATH, INTERFACE, signal, variant)
        except GLib.Error as error:
            log.warning("D-Bus-signaal %s mislukt: %s", signal, error.message)

    def status_changed(self):
        self.emit("StatusChanged", GLib.Variant("(ssb)", self.status()))

    def faces_changed(self):
        self.emit("FacesChanged")

    def status(self):
        daemon = self.daemon
        state = STATE_CODES.get(daemon.state, "active")
        return state, daemon.status_text(), bool(daemon.paused)

    # --- methoden ---

    def _on_call(self, _connection, sender, _path, _interface, method, parameters, invocation):
        daemon = self.daemon
        try:
            args = parameters.unpack()
            if method == "GetStatus":
                invocation.return_value(GLib.Variant("(ssb)", self.status()))
            elif method == "Describe":
                invocation.return_value(GLib.Variant("(s)", (daemon.run_command("status"),)))
            elif method in ("Pause", "Resume"):
                reply = daemon.run_command(method.lower())
                if reply.startswith("geweigerd"):
                    raise Refused(reply)
                invocation.return_value(GLib.Variant("(s)", (reply,)))
            elif method == "Reconfigure":
                daemon.reconfigure()
                invocation.return_value(None)
            elif method == "ListFaces":
                faces = [face.to_json() for face in daemon.store.faces()]
                invocation.return_value(GLib.Variant("(s)", (json.dumps(faces, ensure_ascii=False),)))
            elif method == "ListCameras":
                from .vision import list_cameras

                cameras = [{"path": path, "name": name} for path, name in list_cameras()]
                invocation.return_value(GLib.Variant("(s)", (json.dumps(cameras, ensure_ascii=False),)))
            elif method == "RenameFace":
                daemon.store.rename(*args)
                self.faces_changed()
                invocation.return_value(None)
            elif method == "RemoveFace":
                daemon.remove_face(args[0])
                invocation.return_value(None)
            elif method == "StartEnrollment":
                descriptor = daemon.start_enrollment(*args)
                fds = Gio.UnixFDList.new_from_array([descriptor])  # neemt de fd over
                invocation.return_value_with_unix_fd_list(GLib.Variant("(h)", (0,)), fds)
                log.info("inscannen gestart door %s", sender)
            elif method == "FinishEnrollment":
                daemon.finish_enrollment()
                invocation.return_value(None)
            elif method == "CancelEnrollment":
                daemon.cancel_enrollment()
                invocation.return_value(None)
            else:
                invocation.return_dbus_error(f"{ERROR}.UnknownMethod", method)
        except Refused as error:
            invocation.return_dbus_error(f"{ERROR}.Refused", str(error))
        except KeyError as error:
            invocation.return_dbus_error(f"{ERROR}.NotFound", f"onbekend gezicht: {error}")
        except (ValueError, PermissionError) as error:
            invocation.return_dbus_error(f"{ERROR}.Invalid", str(error))
        except Exception as error:
            log.exception("D-Bus-aanroep %s mislukt", method)
            invocation.return_dbus_error(f"{ERROR}.Failed", str(error))


def call(method, *args, signature=None, timeout=10000):
    """Roep een methode aan (start de dienst zo nodig via D-Bus-activatie).

    Geeft de antwoordwaarden als tuple, of gooit GLib.Error.
    """
    connection = Gio.bus_get_sync(Gio.BusType.SESSION)
    parameters = GLib.Variant(signature, args) if signature else None
    reply = connection.call_sync(NAME, PATH, INTERFACE, method, parameters, None,
                                 Gio.DBusCallFlags.NONE, timeout, None)
    return reply.unpack() if reply is not None else ()


def call_with_fd(method, *args, signature):
    connection = Gio.bus_get_sync(Gio.BusType.SESSION)
    reply, fds = connection.call_with_unix_fd_list_sync(
        NAME, PATH, INTERFACE, method, GLib.Variant(signature, args), None,
        Gio.DBusCallFlags.NONE, 15000, None, None)
    return fds.get(reply.unpack()[0])


def error_text(error):
    """De leesbare tekst uit een GLib.Error van D-Bus."""
    message = error.message
    if message.startswith("GDBus.Error:"):
        message = message.split(" ", 1)[-1]
    return message
