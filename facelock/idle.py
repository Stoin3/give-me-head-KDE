"""Minimale Wayland-client voor ext-idle-notify-v1.

Spreekt het draadprotocol rechtstreeks, zodat er geen swayidle of pywayland
nodig is. Het socket-fd gaat in de hoofdlus: zonder events kost dit niets.
"""

import os
import socket
import struct

_DISPLAY = 1
_REGISTRY = 2
_CALLBACK = 3
_SEAT = 4
_NOTIFIER = 5
_NOTIFICATION = 6


def _string(text):
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class IdleWatcher:
    """Roept on_change(True) aan bij idle en on_change(False) bij nieuwe input."""

    def __init__(self, timeout_ms, on_change):
        self.on_change = on_change
        self._buffer = b""
        self._globals = {}
        self._synced = False

        path = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        if not path.startswith("/"):
            path = os.path.join(os.environ["XDG_RUNTIME_DIR"], path)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(5)
        self._sock.connect(path)

        self._send(_DISPLAY, 1, struct.pack("=I", _REGISTRY))  # get_registry
        self._send(_DISPLAY, 0, struct.pack("=I", _CALLBACK))  # sync
        while not self._synced:
            self.dispatch()

        for interface in ("wl_seat", "ext_idle_notifier_v1"):
            if interface not in self._globals:
                raise RuntimeError(f"compositor biedt {interface} niet aan")
        self._bind("wl_seat", 1, _SEAT)
        version = min(self._globals["ext_idle_notifier_v1"][1], 2)
        self._bind("ext_idle_notifier_v1", version, _NOTIFIER)
        # Versie 2 heeft get_input_idle_notification (opcode 2): die kijkt alleen
        # naar toetsenbord/muis en negeert idle-inhibitors (bv. een video).
        self.ignores_inhibitors = version >= 2
        opcode = 2 if self.ignores_inhibitors else 1
        self._send(_NOTIFIER, opcode, struct.pack("=III", _NOTIFICATION, timeout_ms, _SEAT))

    def fileno(self):
        return self._sock.fileno()

    def close(self):
        self._sock.close()

    def _send(self, obj, opcode, payload):
        self._sock.sendall(struct.pack("=II", obj, (8 + len(payload)) << 16 | opcode) + payload)

    def _bind(self, interface, version, new_id):
        name = self._globals[interface][0]
        payload = struct.pack("=I", name) + _string(interface) + struct.pack("=II", version, new_id)
        self._send(_REGISTRY, 0, payload)

    def dispatch(self):
        """Lees en verwerk events. Blokkeert niet als het fd leesbaar is."""
        data = self._sock.recv(4096)
        if not data:
            raise ConnectionError("Wayland-verbinding gesloten")
        self._buffer += data
        while len(self._buffer) >= 8:
            obj, word = struct.unpack_from("=II", self._buffer)
            size, opcode = word >> 16, word & 0xFFFF
            if len(self._buffer) < size:
                break
            body, self._buffer = self._buffer[8:size], self._buffer[size:]
            self._handle(obj, opcode, body)

    def _handle(self, obj, opcode, body):
        if obj == _DISPLAY and opcode == 0:
            raise ConnectionError(f"Wayland-protocolfout: {body[12:].rstrip(bytes(1))!r}")
        if obj == _REGISTRY and opcode == 0:
            name, length = struct.unpack_from("=II", body)
            interface = body[8 : 8 + length - 1].decode()
            version = struct.unpack_from("=I", body, 8 + (length + 3) // 4 * 4)[0]
            self._globals.setdefault(interface, (name, version))
        elif obj == _CALLBACK:
            self._synced = True
        elif obj == _NOTIFICATION:
            self.on_change(opcode == 0)  # 0 = idled, 1 = resumed
