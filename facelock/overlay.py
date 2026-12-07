"""De overlay van de zachte lock, als apart proces.

Een layer-shell-vlak op elk scherm (laag 'overlay') met exclusieve
toetsenbordfocus. De buffer is 1x1 pixel en wordt door de compositor opgeschaald;
de blur doet KWin zelf. Zonder gebeurtenissen kost dit proces niets.

Dit proces is ook de bewaker: valt de dienst weg, hangt hij, of gaat er iets mis
met de overlay, dan vraagt het een echte lock aan en blijft het staan tot het
scherm echt op slot is.

Protocol met de dienst:
  stdin : "ping" (elke seconde), "close" (weg zonder locken)
  stdout: "ready" (zichtbaar en input geblokkeerd), "failed <reden>"
"""

import os
import signal
import socket
import struct
import sys
import time

from gi.repository import Gio, GLib

from .session import lock_session, screen_is_locked

READY_TIMEOUT = 2.0
PING_TIMEOUT = 5.0
FADE_OUT = 0.3  # past ruim binnen de 1 s die de dienst wacht bij 'close'

# KWin-effecten die vensterinhoud tonen en boven de overlay kunnen tekenen.
LEAKING_EFFECTS = {"overview", "windowview", "desktopgrid", "tileseditor"}

# evdev-codes
KEY_L = 38
META_KEYS = {125, 126}
MOD_SHIFT, MOD_CTRL, MOD_ALT, MOD_META = 0x01, 0x04, 0x08, 0x40
KEY_NAMES = {
    1: "Escape", 15: "Tab", 28: "Enter", 29: "Ctrl", 32: "D", 38: "L", 56: "Alt",
    57: "Spatie", 59: "F1", 60: "F2", 61: "F3", 62: "F4", 87: "F11", 88: "F12",
    97: "Ctrl", 99: "PrintScreen", 100: "AltGr", 103: "Omhoog", 105: "Links",
    106: "Rechts", 108: "Omlaag", 125: "Meta", 126: "Meta",
}
# Alleen deze toetsen worden zonder modifier gemeld. Andere toetsen nooit:
# iemand kan per ongeluk een wachtwoord typen.
ALWAYS_REPORT = {1, 15, 29, 56, 59, 60, 61, 62, 87, 88, 97, 99, 100, 125, 126}


def string_argument(text):
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


class Wire:
    """Het minimale deel van het Wayland-draadprotocol."""

    def __init__(self):
        path = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        if not path.startswith("/"):
            path = os.path.join(os.environ["XDG_RUNTIME_DIR"], path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(2)
        self.sock.connect(path)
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


FADE_STEPS = 24


class Surface:
    def __init__(self):
        self.surface = self.layer = self.viewport = None
        self.configured = self.presented = False
        self.size = (0, 0)
        self.step = 0


class OverlayWindows:
    """De vlakken zelf. on_problem(reden) betekent: niet meer betrouwbaar."""

    REQUIRED = {
        "wl_compositor": 4, "wl_shm": 1, "wl_seat": 5,
        "zwlr_layer_shell_v1": 4, "wp_viewporter": 1,
    }

    def __init__(self, style, tint, inhibit, on_problem, on_event=lambda text: None,
                 on_meta_l=lambda: None, fade=0.0):
        self.style = style
        self.fade = max(0.0, fade)
        self.fade_started = None
        self.fading_out = None  # (begin, duur) tijdens het uitfaden
        self.on_problem = on_problem
        self.on_event = on_event
        self.on_meta_l = on_meta_l
        self.wire = Wire()
        self.globals = {}
        self.outputs = {}
        self.surfaces = []
        self.started = False
        self.blur_capable = False
        self.keyboard_focus = None
        self.inhibitor_active = False
        self.want_inhibit = inhibit
        self.ready_once = False
        self.held = set()
        self.modifiers = 0

        wire = self.wire
        self.registry = wire.new_id(self._registry_event)
        wire.send(1, 1, self.registry)
        wire.roundtrip()

        required = dict(self.REQUIRED)
        if style == "blur":
            required["ext_background_effect_manager_v1"] = 1
        if inhibit:
            required["zwp_keyboard_shortcuts_inhibit_manager_v1"] = 1
        for interface, version in required.items():
            if interface not in self.globals or self.globals[interface][1] < version:
                raise RuntimeError(f"compositor biedt {interface} v{version} niet aan")
        if not self.outputs:
            raise RuntimeError("geen scherm gevonden")

        self.compositor = self._bind("wl_compositor", 4)
        self.shm = self._bind("wl_shm", 1)
        self.seat = self._bind("wl_seat", 5, self._seat_event)
        self.layer_shell = self._bind("zwlr_layer_shell_v1", 4)
        self.viewporter = self._bind("wp_viewporter", 1)
        if style == "blur":
            self.effects = self._bind("ext_background_effect_manager_v1", 1, self._effects_event)
        if inhibit:
            self.inhibit_manager = self._bind("zwp_keyboard_shortcuts_inhibit_manager_v1", 1)
        self.seat_capabilities = 0
        wire.roundtrip()
        if self.seat_capabilities & 3 != 3:
            raise RuntimeError("geen toetsenbord of aanwijzer op de seat")
        if style == "blur" and not self.blur_capable:
            raise RuntimeError("compositor kan nu niet blurren (blur-effect uit?)")

        self.pointer = wire.new_id(self._pointer_event)
        wire.send(self.seat, 0, self.pointer)
        self.keyboard = wire.new_id(self._keyboard_event)
        wire.send(self.seat, 1, self.keyboard)

        alpha = 1.0 if style == "opaque" else tint
        # Stap 0 is volledig doorzichtig (maar blokkeert de invoer al), de laatste is de echte tint.
        steps = FADE_STEPS if self.fade > 0 else 1
        self.buffers = self._make_buffers(
            [alpha * i / (steps - 1) for i in range(steps)] if steps > 1 else [alpha])
        for output_global in self.outputs:
            self._make_surface(output_global)
        self.started = True

    # --- opzetten ---

    def _bind(self, interface, version, handler=None):
        new = self.wire.new_id(handler)
        name = self.globals[interface][0]
        self.wire.send(self.registry, 0, name, interface, version, new)
        return new

    def _make_buffers(self, alphas):
        """Eén 1x1-buffer per stap van de fade, allemaal in één shm-pool."""
        level = 24  # donkergrijs, voorvermenigvuldigd met alpha
        pixels = b""
        for alpha in alphas:
            a = round(max(0.0, min(1.0, alpha)) * 255)
            pixels += bytes([level * a // 255] * 3 + [a])  # ARGB8888, little endian: B G R A
        fd = os.memfd_create("facelock-overlay")
        buffers = []
        try:
            os.write(fd, pixels)
            pool = self.wire.new_id()
            self.wire.send(self.shm, 0, pool, len(pixels), fd=fd)  # de fd telt niet mee in de payload
            for index in range(len(alphas)):
                buffer = self.wire.new_id()
                self.wire.send(pool, 0, buffer, 4 * index, 1, 1, 4, 0)
                buffers.append(buffer)
        finally:
            os.close(fd)
        return buffers

    # --- fade ---

    def _target_step(self):
        last = len(self.buffers) - 1
        now = time.monotonic()
        if self.fading_out is not None:
            begin, duration = self.fading_out
            done = 1.0 if duration <= 0 else (now - begin) / duration
            return max(0, round(last * (1 - done)))
        if self.fade <= 0 or self.fade_started is None:
            return last
        done = (now - self.fade_started) / self.fade
        return min(last, round(last * done))

    def _show_step(self, item, step):
        """Toon stap 'step' en vraag het volgende frame aan als er nog iets komt.

        Nooit een lege buffer: dan verdwijnt het vlak en daarmee de invoerblokkade.
        """
        wire = self.wire
        last = len(self.buffers) - 1
        width, height = item.size
        wire.send(item.surface, 1, self.buffers[step], 0, 0)
        wire.send(item.surface, 2, 0, 0, width, height)
        if self.style == "opaque" and step == last and self.fading_out is None:
            region = self._region(width, height)
            wire.send(item.surface, 4, region)  # set_opaque_region pas als hij echt dekt
            wire.send(region, 0)
        elif self.style == "opaque":
            wire.send(item.surface, 4, 0)
        item.step = step
        moving = step != last if self.fading_out is None else step > 0
        if moving or not item.presented:
            frame = wire.new_id(lambda *_, s=item: self._on_frame(s))
            wire.send(item.surface, 3, frame)
        wire.send(item.surface, 6)  # commit

    def _on_frame(self, item):
        item.presented = True
        if self.fade_started is None:
            self.fade_started = time.monotonic()
        step = self._target_step()
        if step != item.step or (self.fading_out is None and step != len(self.buffers) - 1):
            self._show_step(item, step)

    def fade_out(self, duration):
        """Laat de donkere laag verdwijnen. De invoer blijft geblokkeerd tot het proces stopt."""
        if self.fading_out is None:
            self.fading_out = (time.monotonic(), duration)
            for item in self.surfaces:
                if item.configured:
                    self._show_step(item, self._target_step())

    def _make_surface(self, output_global):
        wire = self.wire
        output = wire.new_id()
        wire.send(self.registry, 0, output_global, "wl_output", 1, output)
        item = Surface()
        item.surface = wire.new_id()
        wire.send(self.compositor, 0, item.surface)
        item.viewport = wire.new_id()
        wire.send(self.viewporter, 1, item.viewport, item.surface)
        item.layer = wire.new_id(lambda opcode, body, s=item: self._layer_event(s, opcode, body))
        wire.send(self.layer_shell, 0, item.layer, item.surface, output, 3, "facelock")
        wire.send(item.layer, 1, 15)   # aan alle randen
        wire.send(item.layer, 2, -1)   # ook over panelen heen
        wire.send(item.layer, 4, 1)    # exclusieve toetsenbordfocus
        wire.send(item.surface, 6)     # commit
        self.surfaces.append(item)
        if self.want_inhibit:
            inhibitor = wire.new_id(self._inhibitor_event)
            wire.send(self.inhibit_manager, 1, inhibitor, item.surface, self.seat)

    def _region(self, width, height):
        region = self.wire.new_id()
        self.wire.send(self.compositor, 1, region)
        self.wire.send(region, 1, 0, 0, width, height)
        return region

    def _layer_event(self, item, opcode, body):
        wire = self.wire
        if opcode == 1:  # closed
            self.on_problem("de compositor heeft de overlay gesloten")
            return
        serial, width, height = struct.unpack("=III", body)
        wire.send(item.layer, 6, serial)  # ack_configure
        if width == 0 or height == 0:
            self.on_problem("de overlay kreeg geen afmetingen")
            return
        wire.send(item.viewport, 2, width, height)
        item.size = (width, height)
        if self.style == "blur":
            region = self._region(width, height)
            if not item.configured:
                item.effect = wire.new_id()
                wire.send(self.effects, 1, item.effect, item.surface)
            wire.send(item.effect, 1, region)  # set_blur_region
            wire.send(region, 0)
        item.configured = True
        # De eerste stap van de fade is bijna doorzichtig, maar blokkeert de invoer al.
        self._show_step(item, max(self._target_step(), 0) if self.fade_started else 0)

    @property
    def ready(self):
        return (
            bool(self.surfaces)
            and all(s.presented for s in self.surfaces)
            and self.keyboard_focus is not None
            and (not self.want_inhibit or self.inhibitor_active)
        )

    def missing(self):
        parts = []
        if not all(s.presented for s in self.surfaces):
            parts.append("niet zichtbaar")
        if self.keyboard_focus is None:
            parts.append("geen toetsenbordfocus")
        if self.want_inhibit and not self.inhibitor_active:
            parts.append("sneltoetsen niet geblokkeerd")
        return ", ".join(parts)

    # --- gebeurtenissen ---

    def _registry_event(self, opcode, body):
        name = struct.unpack_from("=I", body)[0]
        if opcode == 0:
            length = struct.unpack_from("=I", body, 4)[0]
            interface = body[8 : 8 + length - 1].decode()
            version = struct.unpack_from("=I", body, 8 + (length + 3) // 4 * 4)[0]
            if interface == "wl_output":
                self.outputs[name] = version
                if self.started:
                    self.on_problem("er is een scherm bijgekomen")
            else:
                self.globals.setdefault(interface, (name, version))
        elif opcode == 1 and self.outputs.pop(name, None) is not None and self.started:
            self.on_problem("er is een scherm weggevallen")

    def _seat_event(self, opcode, body):
        if opcode == 0:
            capabilities = struct.unpack_from("=I", body)[0]
            if self.started and capabilities & 3 != 3:
                self.on_problem("toetsenbord of aanwijzer verdwenen")
            self.seat_capabilities = capabilities

    def _effects_event(self, opcode, body):
        if opcode == 0:
            self.blur_capable = bool(struct.unpack_from("=I", body)[0] & 1)
            if self.started and not self.blur_capable:
                self.on_problem("blur is weggevallen")

    def _pointer_event(self, opcode, body):
        if opcode == 0:  # enter: cursor verbergen
            serial = struct.unpack_from("=I", body)[0]
            self.wire.send(self.pointer, 0, serial, 0, 0, 0)
        # Klikken, bewegen en scrollen komen hier aan en doen niets.

    def _keyboard_event(self, opcode, body):
        if opcode == 1:  # enter
            self.keyboard_focus = struct.unpack_from("=I", body, 4)[0]
            self.on_event("toetsenbordfocus gekregen")
        elif opcode == 2:  # leave
            self.keyboard_focus = None
            self.held.clear()
            self.on_event("toetsenbordfocus VERLOREN")
        elif opcode == 3:  # key
            _serial, _time, key, state = struct.unpack("=IIII", body)
            if state == 0:
                self.held.discard(key)
                return
            self.held.add(key)
            meta = bool(self.held & META_KEYS) or bool(self.modifiers & MOD_META)
            if key == KEY_L and meta:
                self.on_event("ontvangen: Meta+L")
                self.on_meta_l()
            elif key in ALWAYS_REPORT or self.modifiers & (MOD_CTRL | MOD_ALT | MOD_META):
                prefix = [name for mask, name in
                          ((MOD_META, "Meta"), (MOD_CTRL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"))
                          if self.modifiers & mask and name != KEY_NAMES.get(key)]
                self.on_event("ontvangen: " + "+".join(prefix + [KEY_NAMES.get(key, f"toets {key}")]))
        elif opcode == 4:  # modifiers
            _serial, depressed, latched, _locked, _group = struct.unpack("=IIIII", body)
            self.modifiers = depressed | latched

    def _inhibitor_event(self, opcode, _body):
        self.inhibitor_active = opcode == 0
        self.on_event("sneltoetsblokkade " + ("actief" if opcode == 0 else "UIT (door de compositor)"))
        if opcode == 1 and self.started and self.ready_once:
            self.on_problem("de sneltoetsblokkade is uitgezet")


class OverlayProcess:
    """Hoofdlus van het overlayproces, met alle vangnetten."""

    def __init__(self, style, tint, inhibit, max_seconds, prototype=False, fade=0.0):
        self.prototype = prototype
        self.fade = fade
        self.max_seconds = max_seconds
        self.loop = GLib.MainLoop()
        self.started = time.monotonic()
        self.last_ping = self.started
        self.locking = False
        self.effects_seen = None
        self.exit_code = 0
        self.arguments = (style, tint, inhibit)
        self.windows = None
        self.reported = set()

    def say(self, text):
        try:
            print(text, flush=True)
        except OSError:
            pass  # de dienst is weg; dat merken we ook via stdin

    def event(self, text):
        if self.prototype:
            self.say(f"{time.monotonic() - self.started:6.2f}s  {text}")

    # --- echt locken ---

    def fail(self, reason):
        """Iets klopt niet: echt locken en blijven staan tot dat gelukt is."""
        if self.prototype:
            if reason not in self.reported:
                self.reported.add(reason)
                self.event(f"PROBLEEM (de echte zachte lock zou nu echt locken): {reason}")
            return
        if not self.locking:
            self.say(f"failed {reason}")
            print(f"overlay: echt locken, {reason}", file=sys.stderr, flush=True)
            self.start_locking()

    def start_locking(self):
        if self.locking:
            return
        self.locking = True
        self._try_lock()
        GLib.timeout_add(200, self._wait_for_lock, time.monotonic())

    def _try_lock(self):
        try:
            lock_session()
        except Exception as error:  # blijven proberen, wat er ook misgaat
            print(f"overlay: locken mislukt: {error}", file=sys.stderr, flush=True)

    def _wait_for_lock(self, since):
        if screen_is_locked(self.bus):
            self.event("scherm is echt gelockt")
            self.quit(0)
            return GLib.SOURCE_REMOVE
        if time.monotonic() - since > 3:
            self._try_lock()
            GLib.timeout_add(200, self._wait_for_lock, time.monotonic())
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    # --- bewaking ---

    def on_wayland(self, *_):
        try:
            self.windows.wire.dispatch()
        except Exception as error:
            # Zonder Wayland-verbinding is de overlay weg: locken is al wat kan.
            self.fail(f"Wayland: {error}")
            if self.prototype:
                self.quit(1)
            return GLib.SOURCE_REMOVE
        self.check_ready()
        return GLib.SOURCE_CONTINUE

    def check_ready(self):
        if not self.windows.ready_once and self.windows.ready:
            self.windows.ready_once = True
            self.say("ready")
            self.event(f"overlay staat op {len(self.windows.surfaces)} scherm(en), input geblokkeerd")

    def on_stdin(self, descriptor, _condition):
        data = os.read(descriptor, 4096)
        if not data:
            self.fail("de dienst is weggevallen")
            return GLib.SOURCE_REMOVE
        for line in data.decode(errors="replace").split():
            if line == "ping":
                self.last_ping = time.monotonic()
            elif line == "close" and not self.locking:
                self.close_gently()
        return GLib.SOURCE_CONTINUE

    def close_gently(self):
        """Eigenaar terug: kort uitfaden, dan weg. Kan nog omslaan naar locken."""
        windows = self.windows
        if windows is None or windows.fade <= 0 or not windows.ready_once:
            self.quit(0)
            return
        if windows.fading_out is not None:
            return
        windows.fade_out(FADE_OUT)

        def done():
            if not self.locking:
                self.quit(0)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(int(FADE_OUT * 1000) + 30, done)

    def watchdog(self):
        now = time.monotonic()
        windows = self.windows
        if self.prototype:
            if now - self.started >= self.max_seconds:
                self.close_gently()
        else:
            if now - self.last_ping > PING_TIMEOUT:
                self.fail("de dienst reageert niet meer")
            elif now - self.started > self.max_seconds:
                self.fail("maximale duur van de zachte lock overschreden")
            elif windows.ready_once and windows.keyboard_focus is None:
                self.fail("toetsenbordfocus verloren")
        if not windows.ready_once and now - self.started > READY_TIMEOUT:
            self.fail(f"overlay niet op tijd klaar: {windows.missing()}")
        self.check_effects()
        return GLib.SOURCE_CONTINUE

    def check_effects(self):
        try:
            reply = self.bus.call_sync(
                "org.kde.KWin", "/Effects", "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", ("org.kde.kwin.Effects", "activeEffects")),
                GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 500, None,
            )
        except GLib.Error as error:
            self.fail(f"KWin-effecten niet op te vragen: {error.message}")
            return
        active = set(reply.unpack()[0])
        if active != self.effects_seen:
            self.event(f"actieve KWin-effecten: {', '.join(sorted(active)) or '-'}")
            self.effects_seen = active
        if active & LEAKING_EFFECTS:
            self.fail(f"KWin-effect boven de overlay: {', '.join(sorted(active & LEAKING_EFFECTS))}")

    def inhibit_notifications(self):
        """Niet storen zolang dit proces leeft; Plasma ruimt dit zelf op."""
        try:
            self.bus.call_sync(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications", "Inhibit",
                GLib.Variant("(ssa{sv})", ("facelock", "zachte lock", {})),
                GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 500, None,
            )
            self.event("meldingen op 'niet storen' gezet")
        except GLib.Error as error:
            print(f"overlay: 'niet storen' mislukt: {error.message}", file=sys.stderr, flush=True)

    def on_signal(self):
        if self.prototype:
            self.quit(0)
        else:
            self.fail("overlay kreeg een stopsignaal")
        return GLib.SOURCE_CONTINUE

    def quit(self, code):
        self.exit_code = code
        self.loop.quit()

    def run(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        try:
            self.windows = OverlayWindows(
                *self.arguments, on_problem=self.fail, on_event=self.event,
                on_meta_l=self.start_locking,  # Meta+L lockt ook in het prototype
                fade=self.fade,
            )
        except Exception as error:
            if self.prototype:
                self.say(f"overlay kan niet worden opgezet: {error}")
                return 1
            self.fail(f"overlay kan niet worden opgezet: {error}")
            self.loop.run()
            return 1
        self.inhibit_notifications()
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, number, self.on_signal)
        GLib.io_add_watch(self.windows.wire.sock.fileno(), GLib.PRIORITY_DEFAULT,
                          GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.on_wayland)
        if not self.prototype:
            GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, sys.stdin.fileno(),
                                  GLib.IOCondition.IN | GLib.IOCondition.HUP, self.on_stdin)
        GLib.timeout_add(250, self.watchdog)
        self.loop.run()
        return self.exit_code


def run_prototype(config, seconds, style, inhibit):
    """Testoverlay die vanzelf verdwijnt en niet echt lockt (behalve bij Meta+L)."""
    seconds = max(1, min(seconds, 15))
    # Harde garantie: SIGALRM beëindigt het proces ook als de lus vastzit.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(seconds + 3)
    process = OverlayProcess(style, config.overlay_tint, inhibit, seconds, prototype=True,
                             fade=config.overlay_fade)
    print(f"prototype: {seconds} s, stijl {style}, sneltoetsblokkade {'aan' if inhibit else 'uit'}",
          flush=True)

    from .softlock import SystemWatcher

    # Alleen melden: in het prototype wordt hierop niet gelockt.
    watcher = SystemWatcher(lambda reason: bool(process.event(f"systeemsignaal: {reason}")))

    def notify(urgency, delay):
        def send():
            GLib.spawn_async(
                ["notify-send", "-a", "facelock", "-u", urgency, f"testmelding ({urgency})",
                 "Zie je deze tekst boven de overlay?"],
                flags=GLib.SpawnFlags.SEARCH_PATH,
            )
            process.event(f"testmelding verstuurd ({urgency})")
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(delay, send)

    notify("normal", 2000)
    notify("critical", 4000)
    before, since = time.process_time(), time.monotonic()
    code = process.run()
    used, lasted = time.process_time() - before, time.monotonic() - since
    del watcher
    print(f"prototype afgelopen. CPU overlayproces: {used:.2f} s in {lasted:.1f} s "
          f"({100 * used / lasted:.1f}% van 1 core, inclusief opstarten)", flush=True)
    return code
