"""Het minimale deel van het Wayland-draadprotocol, zonder GLib.

Gedeeld door de overlay van de zachte lock en de waarschuwingsrand.
"""

import os
import socket
import struct


def string_argument(text):
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class Wire:
    """Het minimale deel van het Wayland-draadprotocol."""

    def __init__(self, sock=None):
        """sock: een al verbonden socket (tests); anders die van $WAYLAND_DISPLAY."""
        if sock is None:
            path = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
            if not path.startswith("/"):
                path = os.path.join(os.environ["XDG_RUNTIME_DIR"], path)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(path)
        self.sock = sock
        self.buffer = b""
        self.handlers = {}
        self.last_id = 1
        self.handlers[1] = self._display_event

    def new_id(self, handler=None):
        self.last_id += 1
        if handler:
            self.handlers[self.last_id] = handler
        return self.last_id

    def send(self, obj, opcode, *values, fd=None):
        payload = b""
        for value in values:
            if isinstance(value, str):
                payload += string_argument(value)
            else:
                payload += struct.pack("=i" if value < 0 else "=I", value)
        message = struct.pack("=II", obj, (8 + len(payload)) << 16 | opcode) + payload
        if fd is None:
            self.sock.sendall(message)
        else:
            socket.send_fds(self.sock, [message], [fd])

    def dispatch(self):
        # Bestandsdescriptors (zoals de keymap) hebben we niet nodig: bij een
        # gewone recv sluit de kernel ze zelf.
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("Wayland-verbinding gesloten")
        self.buffer += data
        while len(self.buffer) >= 8:
            obj, word = struct.unpack_from("=II", self.buffer)
            size, opcode = word >> 16, word & 0xFFFF
            if len(self.buffer) < size:
                break
            body, self.buffer = self.buffer[8:size], self.buffer[size:]
            handler = self.handlers.get(obj)
            if handler:
                handler(opcode, body)

    def _display_event(self, opcode, body):
        if opcode == 0:
            raise ConnectionError(f"Wayland-protocolfout: {body[12:].rstrip(bytes(1))!r}")

    def roundtrip(self):
        done = []
        callback = self.new_id(lambda *_: done.append(True))
        self.send(1, 0, callback)
        while not done:
            self.dispatch()
