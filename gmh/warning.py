"""Waarschuwingsrand: rood knipperende rand met aftelklok, als apart proces.

Zolang je uit beeld bent (de "geen gezicht"-klok loopt) toont dit proces op elk
scherm een rode rand die knippert, en bovenaan in het midden hoeveel seconden het
nog duurt voordat het scherm vergrendelt (of vervaagt).

Puur iets om naar te kijken: geen toetsenbordfocus, een lege invoerregio (klikken
gaan erdoorheen), geen sneltoetsblokkade, geen exclusieve zone (vensters schuiven
niet op) en het lockt nooit iets. Gaat hier iets mis, dan stopt alleen de rand;
de dienst lockt gewoon.

Licht gehouden: geen GLib, geen OpenCV of numpy. De rand bestaat uit vier smalle
layer-shell-vlakken per scherm met 1x1-buffers die de compositor opschaalt; knipperen
is alleen een andere buffer aanhangen. De aftelklok wordt hier met een ingebouwd
bitmapfont getekend en alleen opnieuw als het getal verandert.

Protocol met de dienst (stdin):
  "deadline <seconden>"  nog zoveel seconden; dit proces telt zelf verder af
  "close"                weg
Het proces stopt ook bij het einde van stdin (dienst weg), na SILENCE_TIMEOUT zonder
bericht, of als de deadline al STALE_AFTER voorbij is (dan had er al iets moeten gebeuren).
"""

import logging
import math
import os
import selectors
import struct
import subprocess
import sys
import time

from .wire import Wire

log = logging.getLogger("gmh")

BORDER = 12          # dikte van de rand (logische pixels)
BADGE_MARGIN = 16    # ruimte tussen de bovenrand en de aftelklok
BLINK = 0.25         # halve periode: ~2 Hz knipperen
SILENCE_TIMEOUT = 10.0
STALE_AFTER = 3.0
RENDER_SCALE = 2     # aftelklok in dubbele resolutie: scherp op HiDPI, de compositor schaalt

LABEL_LOCK = "Vergrendelt over"
LABEL_SOFT = "Vervaagt over"

# Dienstkant
DRIFT = 0.2       # pas een nieuwe deadline sturen als hij zoveel verschoven is
KEEPALIVE = 3.0   # en anders af en toe, ruim binnen SILENCE_TIMEOUT
MAX_STARTS = 3    # per keer uit beeld
REAP_AFTER_MS = 1000

# layer-shell
LAYER_OVERLAY = 3
TOP, BOTTOM, LEFT, RIGHT = 1, 2, 4, 8
# Randen: anker, gevraagde grootte, marges (boven, rechts, onder, links).
# Links en rechts laten de hoeken vrij, zodat die niet dubbel rood worden.
EDGES = (
    (TOP | LEFT | RIGHT, (0, BORDER), (0, 0, 0, 0)),
    (BOTTOM | LEFT | RIGHT, (0, BORDER), (0, 0, 0, 0)),
    (TOP | BOTTOM | LEFT, (BORDER, 0), (BORDER, 0, BORDER, 0)),
    (TOP | BOTTOM | RIGHT, (BORDER, 0), (BORDER, 0, BORDER, 0)),
)

# Kleuren (r, g, b, dekking)
BRIGHT_RED = (235, 25, 25, 0.9)
FAINT_RED = (235, 25, 25, 0.25)
PILL_RED = (185, 20, 20, 0.94)

# --- aftelklok tekenen ---

# 5 breed, 7 hoog plus 2 rijen voor staartjes (g). Alleen wat we nodig hebben.
GLYPHS = {
    "0": (".XXX.", "X...X", "X..XX", "X.X.X", "XX..X", "X...X", ".XXX."),
    "1": ("..X..", ".XX..", "..X..", "..X..", "..X..", "..X..", ".XXX."),
    "2": (".XXX.", "X...X", "....X", "...X.", "..X..", ".X...", "XXXXX"),
    "3": ("XXXXX", "...X.", "..X..", "...X.", "....X", "X...X", ".XXX."),
    "4": ("...X.", "..XX.", ".X.X.", "X..X.", "XXXXX", "...X.", "...X."),
    "5": ("XXXXX", "X....", "XXXX.", "....X", "....X", "X...X", ".XXX."),
    "6": ("..XX.", ".X...", "X....", "XXXX.", "X...X", "X...X", ".XXX."),
    "7": ("XXXXX", "....X", "...X.", "..X..", ".X...", ".X...", ".X..."),
    "8": (".XXX.", "X...X", "X...X", ".XXX.", "X...X", "X...X", ".XXX."),
    "9": (".XXX.", "X...X", "X...X", ".XXXX", "....X", "...X.", ".XX.."),
    "V": ("X...X", "X...X", "X...X", "X...X", "X...X", ".X.X.", "..X.."),
    "a": (".....", ".....", ".XXX.", "....X", ".XXXX", "X...X", ".XXXX"),
    "d": ("....X", "....X", ".XXXX", "X...X", "X...X", "X...X", ".XXXX"),
    "e": (".....", ".....", ".XXX.", "X...X", "XXXXX", "X....", ".XXX."),
    "g": (".....", ".....", ".XXXX", "X...X", "X...X", "X...X", ".XXXX", "....X", ".XXX."),
    "l": (".XX..", "..X..", "..X..", "..X..", "..X..", "..X..", ".XXX."),
    "n": (".....", ".....", "X.XX.", "XX..X", "X...X", "X...X", "X...X"),
    "o": (".....", ".....", ".XXX.", "X...X", "X...X", "X...X", ".XXX."),
    "r": (".....", ".....", "X.XX.", "XX..X", "X....", "X....", "X...."),
    "s": (".....", ".....", ".XXXX", "X....", ".XXX.", "....X", "XXXX."),
    "t": ("..X..", "..X..", "XXXXX", "..X..", "..X..", "..X..", "...XX"),
    "v": (".....", ".....", "X...X", "X...X", "X...X", ".X.X.", "..X.."),
    " ": (".....",) * 7,
}
GLYPH_WIDTH, GLYPH_HEIGHT, GLYPH_ROWS = 5, 7, 9

LABEL_SCALE = 3      # logische pixels per fontpixel
NUMBER_SCALE = 6
PAD_Y = 10
GAP = 12             # tussen tekst, getal en "s"


def pixel(r, g, b, alpha):
    """ARGB8888 (little endian: B G R A), voorvermenigvuldigd met alpha."""
    a = max(0.0, min(1.0, alpha))
    return bytes((round(b * a), round(g * a), round(r * a), round(a * 255)))


def text_width(text):
    """Breedte in fontpixels, met één pixel tussen de tekens."""
    return max(0, len(text) * (GLYPH_WIDTH + 1) - 1)


def text_rows(text):
    """GLYPH_ROWS rijen met de runs (begin, eind) van gekleurde fontpixels."""
    glyphs = [GLYPHS.get(char, GLYPHS[" "]) for char in text]
    rows = []
    for row in range(GLYPH_ROWS):
        line = ".".join(glyph[row] if row < len(glyph) else "." * GLYPH_WIDTH for glyph in glyphs)
        runs, start = [], None
        for x, cell in enumerate(line + "."):
            if cell == "X" and start is None:
                start = x
            elif cell != "X" and start is not None:
                runs.append((start, x))
                start = None
        rows.append(runs)
    return rows


def _layout(label, number_text):
    """Breedtes in logische pixels: (tekst, getal, s, inhoud)."""
    label_w = text_width(label) * LABEL_SCALE
    number_w = text_width(number_text) * NUMBER_SCALE
    unit_w = text_width("s") * LABEL_SCALE
    return label_w, number_w, unit_w, label_w + GAP + number_w + GAP + unit_w


def countdown_size(label):
    """Vaste grootte van de aftelklok (logische pixels), passend voor twee cijfers."""
    descender = (GLYPH_ROWS - GLYPH_HEIGHT) * LABEL_SCALE  # de staart van de g
    height = PAD_Y + GLYPH_HEIGHT * NUMBER_SCALE + descender + PAD_Y
    content = _layout(label, "88")[3]
    return content + height, height  # aan beide kanten een halve hoogte: de ronde kap


def render_countdown(number, label=LABEL_LOCK, scale=RENDER_SCALE):
    """Rode pil met witte tekst, bv. "Vergrendelt over 4 s".

    Geeft (breedte, hoogte, pixels) in apparaatpixels: ARGB8888, voorvermenigvuldigd.
    De grootte hangt niet van het getal af.
    """
    logical_w, logical_h = countdown_size(label)
    width, height = logical_w * scale, logical_h * scale
    canvas = bytearray(width * height * 4)

    # De pil, met zachte randen aan de ronde kanten.
    fill = pixel(*PILL_RED)
    radius = height / 2
    for y in range(height):
        dy = abs(y + 0.5 - radius)
        if dy >= radius:
            continue
        dx = math.sqrt(radius * radius - dy * dy)
        left, right = radius - dx, width - radius + dx
        first, last = math.ceil(left), math.floor(right)
        row = y * width * 4
        canvas[row + first * 4 : row + last * 4] = fill * (last - first)
        for x, cover in ((first - 1, first - left), (last, right - last)):
            if 0 <= x < width and cover > 0:
                canvas[row + x * 4 : row + x * 4 + 4] = pixel(
                    PILL_RED[0], PILL_RED[1], PILL_RED[2], PILL_RED[3] * cover)

    # Tekst en getal, onderaan op één lijn, samen gecentreerd.
    number_text = str(max(0, int(number)))
    label_w, number_w, _unit_w, content_w = _layout(label, number_text)
    x = (logical_w - content_w) // 2
    baseline = PAD_Y + GLYPH_HEIGHT * NUMBER_SCALE  # onderkant van de cijfers
    white = pixel(255, 255, 255, 1.0)
    parts = (
        (label, x, LABEL_SCALE),
        (number_text, x + label_w + GAP, NUMBER_SCALE),
        ("s", x + label_w + GAP + number_w + GAP, LABEL_SCALE),
    )
    for text, left, size in parts:
        top = baseline - GLYPH_HEIGHT * size
        block = size * scale
        for index, runs in enumerate(text_rows(text)):
            if not runs:
                continue
            y0 = (top + index * size) * scale
            for y in range(max(0, y0), min(height, y0 + block)):
                row = y * width * 4
                for start, end in runs:
                    x0, x1 = left * scale + start * block, left * scale + end * block
                    canvas[row + x0 * 4 : row + x1 * 4] = white * (x1 - x0)
    return width, height, bytes(canvas)


def seconds_left(deadline, now):
    """Het getal op de klok: hele seconden naar boven afgerond, nooit negatief."""
    return max(0, math.ceil(round(deadline - now, 3)))


# --- Wayland ---


class Item:
    """Eén layer-shell-vlak: een rand of de aftelklok."""

    def __init__(self, output, kind):
        self.output = output
        self.kind = kind  # "edge" of "countdown"
        self.surface = self.viewport = self.layer = self.buffer = None
        self.number = None
        self.size = (0, 0)
        self.configured = False


class WarningWindows:
    """De vlakken op alle schermen. Alleen tekenen, nooit invoer."""

    REQUIRED = {"wl_compositor": 4, "wl_shm": 1, "zwlr_layer_shell_v1": 1, "wp_viewporter": 1}

    def __init__(self, label, wire=None):
        self.label = label
        self.wire = wire or Wire()
        self.globals = {}
        self.outputs = {}       # registry-naam -> wl_output-object (na binden)
        self.items = []
        self.started = False
        self.bright = True
        self.number = None
        self.pool = None
        self.pool_size = (0, 0)
        self.released = set()   # buffers die de compositor niet meer gebruikt
        self.retired = set()    # vervangen buffers, weg zodra ze vrij zijn
        self.badge_size = countdown_size(label)

        wire = self.wire
        self.registry = wire.new_id(self._registry_event)
        wire.send(1, 1, self.registry)
        wire.roundtrip()
        for interface, version in self.REQUIRED.items():
            if interface not in self.globals or self.globals[interface][1] < version:
                raise RuntimeError(f"compositor biedt {interface} v{version} niet aan")
        self.compositor = self._bind("wl_compositor", 4)
        self.shm = self._bind("wl_shm", 1)
        self.layer_shell = self._bind("zwlr_layer_shell_v1", 1)
        self.viewporter = self._bind("wp_viewporter", 1)
        self.edge_buffers = self._edge_buffers()
        for name in list(self.outputs):
            self._add_output(name)
        self.started = True

    def _bind(self, interface, version):
        new = self.wire.new_id()
        self.wire.send(self.registry, 0, self.globals[interface][0], interface, version, new)
        return new

    def _edge_buffers(self):
        """Twee 1x1-buffers in één pool: [zwak, fel]."""
        pixels = pixel(*FAINT_RED) + pixel(*BRIGHT_RED)
        fd = os.memfd_create("gmh-warning")
        try:
            os.write(fd, pixels)
            pool = self.wire.new_id()
            self.wire.send(self.shm, 0, pool, len(pixels), fd=fd)
            buffers = []
            for index in range(2):
                buffer = self.wire.new_id()
                self.wire.send(pool, 0, buffer, 4 * index, 1, 1, 4, 0)
                buffers.append(buffer)
            self.wire.send(pool, 1)  # de buffers blijven bestaan
        finally:
            os.close(fd)
        return buffers

    # --- schermen ---

    def _registry_event(self, opcode, body):
        name = struct.unpack_from("=I", body)[0]
        if opcode == 0:
            length = struct.unpack_from("=I", body, 4)[0]
            interface = body[8 : 8 + length - 1].decode()
            version = struct.unpack_from("=I", body, 8 + (length + 3) // 4 * 4)[0]
            if interface == "wl_output":
                self.outputs[name] = None
                if self.started:
                    self._add_output(name)
            else:
                self.globals.setdefault(interface, (name, version))
        elif opcode == 1 and name in self.outputs:
            del self.outputs[name]
            for item in [i for i in self.items if i.output == name]:
                self._remove(item)

    def _add_output(self, name):
        output = self.wire.new_id()
        self.wire.send(self.registry, 0, name, "wl_output", 1, output)
        self.outputs[name] = output
        for anchor, size, margins in EDGES:
            self._make_item(name, output, "edge", anchor, size, margins)
        self._make_item(name, output, "countdown", TOP, self.badge_size,
                        (BORDER + BADGE_MARGIN, 0, 0, 0))

    def _make_item(self, name, output, kind, anchor, size, margins):
        wire = self.wire
        item = Item(name, kind)
        item.surface = wire.new_id()
        wire.send(self.compositor, 0, item.surface)
        region = wire.new_id()
        wire.send(self.compositor, 1, region)     # leeg: geen enkele klik komt hier aan
        wire.send(item.surface, 5, region)        # set_input_region
        wire.send(region, 0)
        item.viewport = wire.new_id()
        wire.send(self.viewporter, 1, item.viewport, item.surface)
        item.layer = wire.new_id(lambda opcode, body, i=item: self._layer_event(i, opcode, body))
        wire.send(self.layer_shell, 0, item.layer, item.surface, output, LAYER_OVERLAY, "gmh-warning")
        wire.send(item.layer, 0, *size)          # set_size
        wire.send(item.layer, 1, anchor)         # set_anchor
        wire.send(item.layer, 2, -1)             # geen exclusieve zone: niets schuift op
        wire.send(item.layer, 3, *margins)       # set_margin
        wire.send(item.layer, 4, 0)              # nooit toetsenbordfocus
        wire.send(item.surface, 6)               # commit
        self.items.append(item)

    def _remove(self, item):
        wire = self.wire
        if item in self.items:
            self.items.remove(item)
        wire.handlers.pop(item.layer, None)
        wire.send(item.layer, 7)      # destroy
        wire.send(item.viewport, 0)
        wire.send(item.surface, 0)
        self._retire(item.buffer)

    def _layer_event(self, item, opcode, body):
        if opcode == 1:  # closed
            self._remove(item)
            return
        serial, width, height = struct.unpack("=III", body)
        self.wire.send(item.layer, 6, serial)  # ack_configure
        if item.kind == "countdown":
            width, height = width or self.badge_size[0], height or self.badge_size[1]
        if width == 0 or height == 0:
            print("waarschuwingsrand: een vlak kreeg geen afmetingen", file=sys.stderr, flush=True)
            return
        self.wire.send(item.viewport, 2, width, height)  # set_destination
        item.size = (width, height)
        item.configured = True
        self._present(item)

    # --- tekenen ---

    def _present(self, item):
        wire = self.wire
        if item.kind == "edge":
            buffer = self.edge_buffers[self.bright]
        else:
            if self.number is None or self.pool is None:
                return
            if item.number != self.number:
                width, height = self.pool_size
                buffer = wire.new_id()
                wire.handlers[buffer] = lambda _opcode, _body, b=buffer: self._on_release(b)
                wire.send(self.pool, 0, buffer, 0, width, height, width * 4, 0)
                self._retire(item.buffer)
                item.buffer, item.number = buffer, self.number
            buffer = item.buffer
        wire.send(item.surface, 1, buffer, 0, 0)        # attach
        wire.send(item.surface, 2, 0, 0, *item.size)    # damage
        wire.send(item.surface, 6)                      # commit

    def _on_release(self, buffer):
        if buffer in self.retired:
            self._destroy_buffer(buffer)
        else:
            self.released.add(buffer)

    def _retire(self, buffer):
        if buffer is None or buffer in self.edge_buffers:
            return
        if buffer in self.released:
            self._destroy_buffer(buffer)
        else:
            self.retired.add(buffer)

    def _destroy_buffer(self, buffer):
        self.wire.send(buffer, 0)
        self.wire.handlers.pop(buffer, None)
        self.released.discard(buffer)
        self.retired.discard(buffer)

    def blink(self, bright):
        self.bright = bool(bright)
        for item in self.items:
            if item.kind == "edge" and item.configured:
                self._present(item)

    def show_number(self, number):
        """Nieuw getal: één keer tekenen, in een nieuwe pool die alle schermen delen."""
        width, height, pixels = render_countdown(number, self.label)
        fd = os.memfd_create("gmh-warning-countdown")
        try:
            os.write(fd, pixels)
            pool = self.wire.new_id()
            self.wire.send(self.shm, 0, pool, len(pixels), fd=fd)
        finally:
            os.close(fd)
        if self.pool is not None:
            self.wire.send(self.pool, 1)  # bestaande buffers blijven geldig
        self.pool, self.pool_size, self.number = pool, (width, height), number
        for item in self.items:
            if item.kind == "countdown" and item.configured:
                self._present(item)

    def dispatch(self):
        self.wire.dispatch()

    def fileno(self):
        return self.wire.sock.fileno()

    def close(self):
        # De compositor ruimt alle vlakken op als de verbinding dichtgaat.
        self.wire.sock.close()


# --- het proces ---


class WarningProcess:
    """Hoofdlus: stdin lezen, knipperen, aftellen. Zonder Wayland te testen."""

    def __init__(self, soft=False, stdin=0, make_windows=None):
        self.label = LABEL_SOFT if soft else LABEL_LOCK
        self.stdin = stdin
        self.make_windows = make_windows or (lambda: WarningWindows(self.label))
        self.windows = None
        self.deadline = None
        self.last_message = time.monotonic()
        self.pending = b""
        self.running = True
        self.shown = None
        self.bright = True
        self.next_blink = None

    def feed(self, data, now):
        """Bytes van stdin. Leeg: de dienst is weg."""
        if not data:
            self.running = False
            return
        *lines, self.pending = (self.pending + data).split(b"\n")
        for raw in lines:
            words = raw.decode(errors="replace").split()
            if not words:
                continue
            self.last_message = now
            if words[0] == "close":
                self.running = False
                return
            if words[0] == "deadline" and len(words) == 2:
                try:
                    remaining = float(words[1])
                except ValueError:
                    continue
                if math.isfinite(remaining):
                    self.deadline = now + max(0.0, remaining)

    def tick(self, now):
        """Bijwerken. Geeft het aantal seconden tot de volgende tick, of None: stoppen."""
        if not self.running or now - self.last_message > SILENCE_TIMEOUT:
            return None
        if self.deadline is None:
            return self.last_message + SILENCE_TIMEOUT - now + 0.01
        if now > self.deadline + STALE_AFTER:
            return None
        if self.windows is None:
            self.windows = self.make_windows()
            self.next_blink = now + BLINK
        number = seconds_left(self.deadline, now)
        if number != self.shown:
            self.shown = number
            self.windows.show_number(number)
        if now >= self.next_blink:
            self.bright = not self.bright
            self.windows.blink(self.bright)
            while self.next_blink <= now:
                self.next_blink += BLINK
        waits = [self.next_blink - now, self.last_message + SILENCE_TIMEOUT - now,
                 self.deadline + STALE_AFTER - now]
        if number > 0:
            waits.append(self.deadline - now - (number - 1))
        return max(0.001, min(waits) + 0.001)

    def run(self):
        selector = selectors.DefaultSelector()
        selector.register(self.stdin, selectors.EVENT_READ, "stdin")
        watching = False
        try:
            while True:
                timeout = self.tick(time.monotonic())
                if timeout is None:
                    return 0
                if self.windows is not None and not watching:
                    selector.register(self.windows.fileno(), selectors.EVENT_READ, "wayland")
                    watching = True
                for key, _events in selector.select(timeout):
                    if key.data == "stdin":
                        self.feed(os.read(self.stdin, 4096), time.monotonic())
                    else:
                        self.windows.dispatch()
        finally:
            selector.close()
            if self.windows is not None:
                self.windows.close()


def main(soft=False):
    """Ingang voor 'python -m gmh warning [--soft]'."""
    try:
        return WarningProcess(soft).run()
    except KeyboardInterrupt:
        return 0
    except (OSError, ConnectionError, RuntimeError, KeyError) as error:
        print(f"waarschuwingsrand: {error}", file=sys.stderr, flush=True)
        return 1


# --- dienstkant ---


def default_command(soft):
    return [sys.executable, "-m", "gmh", "warning"] + (["--soft"] if soft else [])


class WarningHandle:
    """Het waarschuwingsproces vanuit de dienst: lui starten, deadlines sturen, sluiten.

    Gooit nooit een fout: de rand is cosmetisch en mag een lock niet tegenhouden of
    vertragen. Problemen komen alleen in de log, en dan stopt de rand voor deze keer.
    """

    def __init__(self, soft=False, command=None):
        self.soft = soft
        self.command = command
        self.process = None
        self.starts = 0
        self.broken = False
        self.sent_deadline = None
        self.sent_at = None

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def show(self, remaining, now):
        """Toon de rand of werk de deadline bij. False als de rand niet (meer) werkt."""
        if self.broken:
            return False
        if self.process is not None and self.process.poll() is not None:
            code = self.process.returncode
            self._discard()
            if code != 0:
                return self._fail(f"proces gestopt (code {code})")
        if self.process is None and not self._start():
            return False
        deadline = now + remaining
        if (self.sent_deadline is not None and abs(deadline - self.sent_deadline) <= DRIFT
                and now - self.sent_at < KEEPALIVE):
            return True
        message = f"deadline {max(0.0, remaining):.2f}\n".encode()
        try:
            if os.write(self.process.stdin.fileno(), message) != len(message):
                raise OSError("pipe vol")
        except (OSError, ValueError) as error:
            self._kill()
            return self._fail(f"niet bereikbaar: {error}")
        self.sent_deadline, self.sent_at = deadline, now
        return True

    def _start(self):
        if self.starts >= MAX_STARTS:
            return self._fail("te vaak gestopt")
        self.starts += 1
        try:
            self.process = subprocess.Popen(
                self.command or default_command(self.soft), stdin=subprocess.PIPE, bufsize=0)
            os.set_blocking(self.process.stdin.fileno(), False)
        except (OSError, subprocess.SubprocessError) as error:
            self.process = None
            return self._fail(f"niet te starten: {error}")
        self.sent_deadline = self.sent_at = None
        return True

    def _fail(self, reason):
        log.warning("waarschuwingsrand: %s", reason)
        self.broken = True
        return False

    def _discard(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            self.process = None

    def _kill(self):
        process = self.process
        self._discard()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()

    def close(self, wait=False):
        """Rand weg. Wacht niet (behalve met wait=True): een lock gaat altijd voor."""
        process, self.process = self.process, None
        if process is None:
            return
        try:
            os.write(process.stdin.fileno(), b"close\n")
        except (OSError, ValueError):
            pass
        try:
            process.stdin.close()  # einde van stdin: ook zonder 'close' stopt hij
        except OSError:
            pass
        if wait:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        elif process.poll() is None:
            # Normaal is hij binnen milliseconden weg; anders even later hard stoppen.
            from gi.repository import GLib

            GLib.timeout_add(REAP_AFTER_MS, _reap, process)


def _reap(process):
    if process.poll() is None:
        log.warning("waarschuwingsrand reageert niet op 'close', wordt gestopt")
        process.kill()
        process.wait()
    return False  # GLib.SOURCE_REMOVE


def run_prototype(seconds, soft):
    """'gmh prototype-warning': de rand aftellen zonder te locken."""
    import resource

    seconds = max(1, min(seconds, 60))
    print(f"waarschuwingsrand: {seconds} s aftellen ({'vervagen' if soft else 'vergrendelen'}), "
          "er wordt niets gelockt", flush=True)
    handle = WarningHandle(soft)
    start = time.monotonic()
    code = 0
    try:
        while True:
            now = time.monotonic()
            remaining = seconds - (now - start)
            if remaining < -0.8:
                break
            if not handle.show(max(0.0, remaining), now):
                print("de waarschuwingsrand kon niet worden getoond (zie hierboven)", flush=True)
                code = 1
                break
            time.sleep(0.5)  # zoals de dienst bij "geen gezicht"
    except KeyboardInterrupt:
        pass
    finally:
        handle.close(wait=True)
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = used.ru_utime + used.ru_stime
    lasted = time.monotonic() - start
    print(f"klaar. CPU waarschuwingsproces: {cpu:.2f} s in {lasted:.1f} s "
          f"({100 * cpu / max(lasted, 0.1):.1f}% van 1 core, inclusief opstarten)", flush=True)
    return code
