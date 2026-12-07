"""Waarschuwingsrand: beslisregels in de dienst, het protocol met het proces, het
tekenen van de aftelklok en de Wayland-verzoeken (tegen een nepcompositor).

Er verschijnt geen echte rand en er wordt niets gelockt.
"""

import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from gi.repository import GLib

from gmh import daemon as daemon_module
from gmh import warning
from gmh.config import Config
from gmh.policy import UNKNOWN
from gmh.wire import Wire
from tests.test_softlock import ME, DaemonFixture


class FakeWarning:
    """Neemt op wat de dienst met de rand doet."""

    made = []

    def __init__(self, soft=False):
        self.soft = soft
        self.shows = []
        self.closed = False
        FakeWarning.made.append(self)

    def show(self, remaining, now):
        assert not self.closed
        self.shows.append((round(remaining, 2), now))
        return True

    def close(self, wait=False):
        self.closed = True


class DaemonWarningTest(DaemonFixture):
    def setUp(self):
        super().setUp()
        FakeWarning.made = []
        patch = mock.patch.object(daemon_module, "WarningHandle", FakeWarning)
        patch.start()
        self.addCleanup(patch.stop)
        # Vaste waarden, los van de standaardwaarden van de detectie.
        self.daemon.config.warning_border = True
        self.daemon.config.warning_delay = 1.0
        self.daemon.config.no_face_lock_after = 3.0
        self.daemon.config.soft_lock = False
        self.addCleanup(self.daemon.stop_warning)

    def walk_away(self, seconds):
        self.see(ME)
        self.now += 0.5
        self.see(None, seconds)

    @property
    def handle(self):
        return self.daemon.warning

    def test_off_by_default(self):
        self.assertFalse(Config().warning_border)
        self.daemon.config.warning_border = False
        self.walk_away(2)
        self.assertEqual(FakeWarning.made, [])

    def test_appears_after_delay_and_counts_down(self):
        self.walk_away(0.5)  # 0,5 s weg: nog niet (tegen flikkeren)
        self.assertIsNone(self.handle)
        self.now += 0.5
        self.see(None)       # 1 s weg
        handle = self.handle
        self.assertIsNotNone(handle)
        self.assertFalse(handle.soft)
        self.assertEqual(handle.shows[-1][0], 2.0)  # 3 s na wegkijken: nog 2 s
        self.now += 0.5
        self.see(None)
        self.assertEqual(handle.shows[-1][0], 1.5)
        self.assertEqual(self.locks, [])

    def test_removed_when_locking(self):
        self.walk_away(2)
        handle = self.handle
        while not self.locks:
            self.now += 0.5
            self.see(None)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_removed_when_you_come_back(self):
        self.walk_away(1.5)
        handle = self.handle
        self.now += 0.5
        self.see(ME)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_not_for_an_unknown_face(self):
        self.walk_away(1.5)
        handle = self.handle
        self.daemon.update_warning(UNKNOWN, self.now + 0.5)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_soft_lock_says_fade_and_disappears_when_fading(self):
        self.daemon.config.soft_lock = True
        self.walk_away(1.5)
        handle = self.handle
        self.assertTrue(handle.soft)
        self.see(None, 2)
        self.assertIsNotNone(self.daemon.soft)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)
        self.see(None, 2)  # tijdens de zachte lock: geen rand
        self.assertIsNone(self.daemon.warning)

    def test_pause_removes_it(self):
        self.walk_away(1.5)
        handle = self.handle
        with mock.patch.object(daemon_module.control, "PAUSE_FLAG"):
            self.daemon.run_command("pause")
        self.assertTrue(handle.closed)

    def test_switched_off_removes_it(self):
        self.walk_away(1.5)
        handle = self.handle
        self.daemon.config.warning_border = False
        self.now += 0.5
        self.see(None)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_reconfigure_removes_it(self):
        self.walk_away(1.5)
        handle = self.handle
        self.daemon.faces.set_config = lambda _config: None
        with mock.patch.object(daemon_module.configuration, "load", return_value=Config()):
            self.daemon.reconfigure()
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_switching_to_soft_lock_restarts_with_other_text(self):
        self.walk_away(1.5)
        first = self.handle
        self.daemon.config.soft_lock = True
        self.now += 0.5
        self.see(None)
        self.assertTrue(first.closed)
        self.assertTrue(self.handle.soft)

    def test_dry_run_shows_it_until_it_would_have_locked(self):
        self.daemon.dry_run = True
        self.walk_away(1.5)
        handle = self.handle
        self.assertIsNotNone(handle)
        self.see(None, 2)
        self.assertEqual(self.locks, [])
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.warning)

    def test_counts_to_the_end_of_the_grace_period(self):
        self.daemon.grace_until = self.now + 10
        self.walk_away(1.5)
        self.assertAlmostEqual(self.handle.shows[-1][0], 8.0, delta=0.01)

    def test_broken_warning_process_never_delays_the_lock(self):
        def broken(soft):
            return warning.WarningHandle(soft, [sys.executable, "-c", "raise SystemExit(2)"])

        with mock.patch.object(daemon_module, "WarningHandle", broken), \
                self.assertLogs("gmh", "WARNING"):
            self.see(ME)
            self.now += 0.5
            started = self.now
            self.see(None, 1.5)
            time.sleep(0.3)  # het kind is dan zeker gestopt
            while not self.locks:
                self.now += 0.5
                self.see(None)
        self.assertLessEqual(self.locks[0] - started, 3.5)


class FakeChild:
    """Een kindproces dat elke regel van stdin naar een bestand schrijft."""

    def __init__(self, test, extra=""):
        handle, self.path = tempfile.mkstemp(prefix="gmh-warning-test-")
        os.close(handle)
        test.addCleanup(os.unlink, self.path)
        self.command = [sys.executable, "-c", (
            "import sys\n"
            f"out = open({self.path!r}, 'a')\n"
            f"{extra}\n"
            "for line in sys.stdin:\n"
            "    out.write(line); out.flush()\n"
            "    if line == 'close\\n': break\n")]

    def lines(self, expected=None, seconds=2.0):
        end = time.monotonic() + seconds
        while True:
            lines = Path(self.path).read_text().splitlines()
            if expected is None or len(lines) >= expected or time.monotonic() > end:
                return lines
            time.sleep(0.01)


class WarningHandleTest(unittest.TestCase):
    def make(self, child, soft=False):
        handle = warning.WarningHandle(soft, child.command)
        self.addCleanup(handle.close, True)
        return handle

    def test_starts_lazily_and_sends_deadline(self):
        child = FakeChild(self)
        handle = self.make(child)
        self.assertIsNone(handle.process)
        self.assertTrue(handle.show(3.0, 100.0))
        self.assertTrue(handle.running)
        self.assertEqual(child.lines(1), ["deadline 3.00"])

    def test_only_sends_when_deadline_moves_or_for_keepalive(self):
        child = FakeChild(self)
        handle = self.make(child)
        handle.show(3.0, 100.0)
        handle.show(2.5, 100.5)    # zelfde deadline
        handle.show(2.1, 100.95)   # 0,05 s verschoven: niet sturen
        handle.show(4.0, 101.0)    # nieuwe deadline (opnieuw weg)
        handle.show(1.0, 104.0)    # zelfde deadline, maar keepalive
        self.assertEqual(child.lines(3), ["deadline 3.00", "deadline 4.00", "deadline 1.00"])

    def test_close_sends_close_and_does_not_wait(self):
        child = FakeChild(self)
        handle = self.make(child)
        handle.show(3.0, 100.0)
        process = handle.process
        begin = time.monotonic()
        handle.close()
        self.assertLess(time.monotonic() - begin, 0.2)
        self.assertIsNone(handle.process)
        self.assertEqual(process.wait(timeout=2), 0)
        self.assertEqual(child.lines(2)[-1], "close")

    def test_hanging_process_is_killed_after_close(self):
        child = FakeChild(self, "import time; time.sleep(30)")
        handle = self.make(child)
        handle.show(3.0, 100.0)
        process = handle.process
        with mock.patch.object(warning, "REAP_AFTER_MS", 50), self.assertLogs("gmh", "WARNING"):
            handle.close()
            context, end = GLib.MainContext.default(), time.monotonic() + 2
            while process.poll() is None and time.monotonic() < end:
                context.iteration(False)
                time.sleep(0.01)
        self.assertIsNotNone(process.poll())

    def test_crashed_process_is_logged_not_restarted(self):
        handle = warning.WarningHandle(False, [sys.executable, "-c", "raise SystemExit(3)"])
        self.addCleanup(handle.close, True)
        self.assertTrue(handle.show(3.0, 100.0))
        handle.process.wait(timeout=5)
        with self.assertLogs("gmh", "WARNING") as logs:
            self.assertFalse(handle.show(2.5, 100.5))
        self.assertIn("code 3", logs.output[0])
        self.assertFalse(handle.show(2.0, 101.0))
        self.assertTrue(handle.broken)

    def test_process_that_ends_by_itself_is_restarted_a_few_times(self):
        handle = warning.WarningHandle(False, [sys.executable, "-c", "pass"])
        self.addCleanup(handle.close, True)
        with self.assertLogs("gmh", "WARNING"):
            for second in range(warning.MAX_STARTS + 1):
                handle.show(3.0, 100.0 + second * 10)
                handle.process and handle.process.wait(timeout=5)
        self.assertEqual(handle.starts, warning.MAX_STARTS)
        self.assertTrue(handle.broken)

    def test_command_that_cannot_start_is_logged(self):
        handle = warning.WarningHandle(False, ["/nonexistent/gmh-warning"])
        with self.assertLogs("gmh", "WARNING"):
            self.assertFalse(handle.show(3.0, 100.0))
        handle.close()

    def test_tests_never_start_the_real_process(self):
        handle = warning.WarningHandle(False)
        with self.assertRaises(AssertionError):
            handle.show(3.0, 100.0)


class RenderTest(unittest.TestCase):
    def test_size_and_format(self):
        width, height, pixels = warning.render_countdown(4, warning.LABEL_LOCK, scale=2)
        logical = warning.countdown_size(warning.LABEL_LOCK)
        self.assertEqual((width, height), (logical[0] * 2, logical[1] * 2))
        self.assertEqual(len(pixels), width * height * 4)

    def test_number_changes_pixels_not_size(self):
        four = warning.render_countdown(4)
        three = warning.render_countdown(3)
        twelve = warning.render_countdown(12)
        self.assertEqual(four[:2], three[:2])
        self.assertEqual(four[:2], twelve[:2])
        self.assertNotEqual(four[2], three[2])
        self.assertNotEqual(three[2], twelve[2])

    def test_pill_with_white_text_and_clear_corners(self):
        width, height, pixels = warning.render_countdown(7, scale=1)

        def at(x, y):
            offset = (y * width + x) * 4
            return pixels[offset : offset + 4]

        self.assertEqual(at(0, 0), bytes(4))                  # hoek: doorzichtig
        self.assertEqual(at(width - 1, height - 1), bytes(4))
        self.assertGreater(at(width // 2, 2)[3], 200)         # pil
        self.assertEqual(at(width // 2, 2)[2], max(at(width // 2, 2)[:3]))  # rood
        self.assertIn(b"\xff\xff\xff\xff", pixels)            # witte tekst
        for x in range(width):  # voorvermenigvuldigd: kleur nooit boven alpha
            b, g, r, a = at(x, height // 2)
            self.assertLessEqual(max(b, g, r), a)

    def test_soft_text_is_different(self):
        lock = warning.render_countdown(5, warning.LABEL_LOCK)
        soft = warning.render_countdown(5, warning.LABEL_SOFT)
        self.assertLess(soft[0], lock[0])

    def test_every_label_character_has_a_glyph(self):
        for text in (warning.LABEL_LOCK, warning.LABEL_SOFT, "0123456789s"):
            for char in text:
                self.assertIn(char, warning.GLYPHS)
        for glyph in warning.GLYPHS.values():
            self.assertIn(len(glyph), (warning.GLYPH_HEIGHT, warning.GLYPH_ROWS))
            self.assertTrue(all(len(row) == warning.GLYPH_WIDTH for row in glyph))

    def test_seconds_left(self):
        self.assertEqual(warning.seconds_left(10.0, 7.0), 3)
        self.assertEqual(warning.seconds_left(10.0, 7.2), 3)
        self.assertEqual(warning.seconds_left(10.0, 9.99), 1)
        self.assertEqual(warning.seconds_left(10.0, 9.9999), 0)  # op de ms afgerond
        self.assertEqual(warning.seconds_left(10.0, 10.0), 0)
        self.assertEqual(warning.seconds_left(10.0, 12.0), 0)


class FakeWindows:
    def __init__(self):
        self.numbers = []
        self.blinks = []

    def show_number(self, number):
        self.numbers.append(number)

    def blink(self, bright):
        self.blinks.append(bright)


class WarningProcessTest(unittest.TestCase):
    def make(self, soft=False):
        self.windows = FakeWindows()
        process = warning.WarningProcess(soft, make_windows=lambda: self.windows)
        process.last_message = 0.0
        return process

    def test_nothing_shown_before_a_deadline(self):
        process = self.make()
        self.assertGreater(process.tick(1.0), 0)
        self.assertIsNone(process.windows)

    def test_counts_down_on_its_own_clock(self):
        process = self.make()
        process.feed(b"deadline 3\n", 0.0)
        process.tick(0.0)
        self.assertEqual(self.windows.numbers, [3])
        for now in (0.3, 0.6, 0.9):
            process.tick(now)
        self.assertEqual(self.windows.numbers, [3])
        process.tick(1.01)
        process.tick(2.5)
        process.tick(3.0)
        self.assertEqual(self.windows.numbers, [3, 2, 1, 0])

    def test_blinks_about_twice_a_second(self):
        process = self.make()
        process.feed(b"deadline 5\n", 0.0)
        now = 0.0
        while now < 2.0:
            timeout = process.tick(now)
            self.assertLessEqual(timeout, warning.BLINK + 0.01)
            now += timeout
        self.assertGreaterEqual(len(self.windows.blinks), 7)
        self.assertEqual(self.windows.blinks[:4], [False, True, False, True])

    def test_wakes_up_for_the_next_number(self):
        process = self.make()
        process.feed(b"deadline 2.1\n", 0.0)
        process.next_blink = 100.0  # alleen het getal telt hier
        timeout = process.tick(0.0)
        self.assertAlmostEqual(timeout, 0.1, delta=0.01)

    def test_new_deadline_replaces_the_old_one(self):
        process = self.make()
        process.feed(b"deadline 3\n", 0.0)
        process.tick(0.0)
        process.feed(b"deadline 9.5\n", 1.0)
        process.tick(1.0)
        self.assertEqual(self.windows.numbers, [3, 10])

    def test_lines_may_arrive_in_pieces_and_garbage_is_ignored(self):
        process = self.make()
        process.feed(b"dead", 0.0)
        process.feed(b"line 4\nhallo\ndeadline nan\ndeadline x\n", 0.0)
        process.tick(0.0)
        self.assertEqual(self.windows.numbers, [4])

    def test_stops_on_close(self):
        process = self.make()
        process.feed(b"deadline 3\nclose\n", 0.0)
        self.assertIsNone(process.tick(0.0))

    def test_stops_when_the_daemon_is_gone(self):
        process = self.make()
        process.feed(b"deadline 3\n", 0.0)
        process.feed(b"", 0.5)
        self.assertIsNone(process.tick(0.5))

    def test_stops_after_silence(self):
        process = self.make()
        process.feed(b"deadline 60\n", 0.0)
        self.assertIsNotNone(process.tick(warning.SILENCE_TIMEOUT - 0.1))
        self.assertIsNone(process.tick(warning.SILENCE_TIMEOUT + 0.1))

    def test_stops_some_time_after_the_deadline(self):
        process = self.make()
        process.feed(b"deadline 1\n", 0.0)
        self.assertIsNotNone(process.tick(1.0 + warning.STALE_AFTER - 0.1))
        self.assertIsNone(process.tick(1.0 + warning.STALE_AFTER + 0.1))

    def test_run_reads_stdin_and_exits(self):
        reader, writer = os.pipe()
        wayland, other = socket.socketpair()
        self.addCleanup(wayland.close)
        self.addCleanup(other.close)
        windows = FakeWindows()
        windows.fileno = wayland.fileno
        windows.dispatch = lambda: None
        windows.close = lambda: None
        process = warning.WarningProcess(False, stdin=reader, make_windows=lambda: windows)
        os.write(writer, b"deadline 0.4\n")
        threading.Timer(0.6, os.write, (writer, b"close\n")).start()
        begin = time.monotonic()
        self.assertEqual(process.run(), 0)
        self.assertLess(time.monotonic() - begin, 2)
        self.assertEqual(windows.numbers, [1, 0])
        os.close(reader)
        os.close(writer)


# --- nepcompositor ---

# Welke verzoeken een string bevatten; de rest zijn alleen 32-bitsgetallen.
STRING_REQUESTS = {("wl_registry", 0): "usun", ("zwlr_layer_shell_v1", 0): "noous"}
NEW_OBJECTS = {
    ("wl_display", 0): "wl_callback", ("wl_display", 1): "wl_registry",
    ("wl_compositor", 0): "wl_surface", ("wl_compositor", 1): "wl_region",
    ("wl_shm", 0): "wl_shm_pool", ("wl_shm_pool", 0): "wl_buffer",
    ("wp_viewporter", 1): "wp_viewport", ("zwlr_layer_shell_v1", 0): "zwlr_layer_surface_v1",
}
GLOBALS = [
    (1, "wl_compositor", 5), (2, "wl_shm", 1), (3, "zwlr_layer_shell_v1", 4),
    (4, "wp_viewporter", 1), (5, "wl_seat", 7), (6, "wl_output", 3), (7, "wl_output", 3),
]
SCREEN = (1920, 1080)


class FakeCompositor(threading.Thread):
    """Net genoeg van een compositor om de verzoeken van de rand na te lopen."""

    def __init__(self, sock):
        super().__init__(daemon=True)
        self.sock = sock
        self.objects = {1: "wl_display"}
        self.bound = {}         # interface -> id
        self.layers = {}        # layer-surface-id -> eigenschappen
        self.surfaces = {}      # surface-id -> eigenschappen
        self.regions = {}       # region-id -> rechthoeken
        self.pools = {}         # pool-id -> inhoud
        self.buffers = {}       # buffer-id -> (pool-inhoud, offset, w, h)
        self.destroyed = []
        self.errors = []
        self.serial = 0

    def event(self, obj, opcode, *values):
        payload = b""
        for value in values:
            if isinstance(value, str):
                raw = value.encode() + b"\0"
                payload += struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)
            else:
                payload += struct.pack("=I", value)
        self.sock.sendall(struct.pack("=II", obj, (8 + len(payload)) << 16 | opcode) + payload)

    def run(self):
        buffer, fds = b"", []
        try:
            while True:
                data, new_fds, _flags, _address = socket.recv_fds(self.sock, 65536, 16)
                if not data:
                    return
                buffer += data
                fds += new_fds
                while len(buffer) >= 8:
                    obj, word = struct.unpack_from("=II", buffer)
                    size, opcode = word >> 16, word & 0xFFFF
                    if len(buffer) < size:
                        break
                    body, buffer = buffer[8:size], buffer[size:]
                    self.request(obj, opcode, body, fds)
        except OSError:
            return
        except Exception as error:  # zichtbaar maken in de test
            self.errors.append(repr(error))

    def parse(self, interface, opcode, body):
        signature = STRING_REQUESTS.get((interface, opcode))
        if signature is None:
            return list(struct.unpack(f"={len(body) // 4}i", body))
        values, offset = [], 0
        for kind in signature:
            if kind == "s":
                length = struct.unpack_from("=I", body, offset)[0]
                values.append(body[offset + 4 : offset + 4 + length - 1].decode())
                offset += 4 + (length + 3) // 4 * 4
            else:
                values.append(struct.unpack_from("=I", body, offset)[0])
                offset += 4
        return values

    def request(self, obj, opcode, body, fds):
        interface = self.objects.get(obj)
        if interface is None:
            self.errors.append(f"onbekend object {obj}")
            return
        args = self.parse(interface, opcode, body)
        new = NEW_OBJECTS.get((interface, opcode))
        if new:
            self.objects[args[0]] = new
        key = (interface, opcode)
        if key == ("wl_display", 0):
            self.event(args[0], 0, 0)  # wl_callback.done
        elif key == ("wl_display", 1):
            for name, global_interface, version in GLOBALS:
                self.event(args[0], 0, name, global_interface, version)
        elif key == ("wl_registry", 0):
            name, global_interface, version, new_id = args
            self.objects[new_id] = global_interface
            self.bound.setdefault(global_interface, []).append((new_id, version, name))
        elif key == ("wl_compositor", 0):
            self.surfaces[args[0]] = {"input": None, "attached": [], "commits": 0}
        elif key == ("wl_compositor", 1):
            self.regions[args[0]] = []
        elif key == ("wl_region", 1):
            self.regions[obj].append(tuple(args))
        elif key == ("wl_surface", 5):
            self.surfaces[obj]["input"] = list(self.regions[args[0]])
            self.surfaces[obj]["input_before_commit"] = self.surfaces[obj]["commits"] == 0
        elif key == ("wl_surface", 1):
            self.surfaces[obj]["attached"].append(args[0])
        elif key == ("wl_surface", 6):
            self.surfaces[obj]["commits"] += 1
            for layer_id, layer in self.layers.items():
                if layer["surface"] == obj and not layer["configured"]:
                    layer["configured"] = True
                    self.serial += 1
                    self.event(layer_id, 0, self.serial, *self.size(layer))
        elif key == ("wl_shm", 0):
            fd = fds.pop(0)
            self.pools[args[0]] = os.pread(fd, args[1], 0)
            os.close(fd)
        elif key == ("wl_shm_pool", 0):
            new_id, offset, width, height, stride, _format = args
            self.buffers[new_id] = (self.pools[obj], offset, width, height)
        elif key == ("zwlr_layer_shell_v1", 0):
            new_id, surface, output, layer, namespace = args
            self.layers[new_id] = {"surface": surface, "output": output, "layer": layer,
                                   "namespace": namespace, "configured": False}
        elif interface == "zwlr_layer_surface_v1":
            names = {0: "size", 1: "anchor", 2: "zone", 3: "margin", 4: "keyboard", 6: "ack"}
            if opcode == 7:
                self.destroyed.append(obj)
            else:
                self.layers[obj][names[opcode]] = args if len(args) > 1 else args[0]
        elif opcode == 0 and interface in ("wl_buffer", "wl_surface", "wp_viewport", "wl_region",
                                           "wl_shm_pool"):
            self.destroyed.append(obj)

    def size(self, layer):
        width, height = layer.get("size", [0, 0])
        anchor, margin = layer.get("anchor", 0), layer.get("margin", [0, 0, 0, 0])
        if width == 0 and anchor & 12 == 12:
            width = SCREEN[0] - margin[1] - margin[3]
        if height == 0 and anchor & 3 == 3:
            height = SCREEN[1] - margin[0] - margin[2]
        return width, height


class WaylandRequestsTest(unittest.TestCase):
    def setUp(self):
        client, server = socket.socketpair()
        client.settimeout(2)
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        self.compositor = FakeCompositor(server)
        self.compositor.start()
        self.windows = warning.WarningWindows(warning.LABEL_LOCK, wire=Wire(client))
        self.sync()

    def sync(self):
        # Twee keer: verzoeken die de rand stuurt als reactie op een gebeurtenis
        # (bv. buffer weg na 'release') komen pas na de eerste sync aan.
        self.windows.wire.roundtrip()
        self.windows.wire.roundtrip()
        self.assertEqual(self.compositor.errors, [])

    def layers(self, kind=None):
        size = warning.countdown_size(warning.LABEL_LOCK)
        return [layer for layer in self.compositor.layers.values()
                if kind is None or (layer["size"] == list(size)) == (kind == "countdown")]

    def test_five_surfaces_per_screen(self):
        self.assertEqual(len(self.layers()), 10)
        self.assertEqual(len(self.layers("countdown")), 2)
        outputs = {layer["output"] for layer in self.layers()}
        self.assertEqual(len(outputs), 2)

    def test_never_takes_input_or_focus(self):
        self.assertNotIn("wl_seat", self.compositor.bound)
        for layer in self.layers():
            self.assertEqual(layer["layer"], warning.LAYER_OVERLAY)
            self.assertEqual(layer["keyboard"], 0)
            self.assertEqual(layer["zone"], -1)  # vensters schuiven niet op
            surface = self.compositor.surfaces[layer["surface"]]
            self.assertEqual(surface["input"], [])  # lege invoerregio: klikken gaan erdoor
            self.assertTrue(surface["input_before_commit"])

    def test_edges_are_anchored_to_the_sides(self):
        anchors = sorted(layer["anchor"] for layer in self.layers("edge"))
        self.assertEqual(anchors, sorted([13, 14, 7, 11] * 2))
        countdown = self.layers("countdown")[0]
        self.assertEqual(countdown["anchor"], warning.TOP)
        self.assertGreater(countdown["margin"][0], warning.BORDER)

    def test_edges_blink_with_two_buffers(self):
        edge = self.compositor.surfaces[self.layers("edge")[0]["surface"]]
        self.assertEqual(len(edge["attached"]), 1)
        self.windows.blink(False)
        self.windows.blink(True)
        self.sync()
        first, faint, bright = edge["attached"]
        self.assertEqual(first, bright)
        self.assertNotEqual(faint, bright)
        content, offset, width, height = self.compositor.buffers[faint]
        self.assertEqual((width, height), (1, 1))
        self.assertLess(content[offset + 3], self.compositor.buffers[bright][0][4 + 3])

    def test_countdown_gets_a_rendered_buffer(self):
        countdown = self.compositor.surfaces[self.layers("countdown")[0]["surface"]]
        self.assertEqual(countdown["attached"], [])  # nog geen getal
        self.windows.show_number(4)
        self.sync()
        buffer = countdown["attached"][-1]
        content, offset, width, height = self.compositor.buffers[buffer]
        expected = warning.render_countdown(4, warning.LABEL_LOCK)
        self.assertEqual((width, height), expected[:2])
        self.assertEqual(content[offset : offset + width * height * 4], expected[2])

    def test_old_countdown_buffers_are_destroyed_once_released(self):
        self.windows.show_number(4)
        self.sync()
        countdown = self.compositor.surfaces[self.layers("countdown")[0]["surface"]]
        old = countdown["attached"][-1]
        self.windows.show_number(3)
        self.sync()
        self.assertNotIn(old, self.compositor.destroyed)
        self.compositor.event(old, 0)  # wl_buffer.release
        self.sync()
        self.assertIn(old, self.compositor.destroyed)

    def test_screen_unplugged_and_plugged_in(self):
        self.compositor.event(self.windows.registry, 1, 7)  # global_remove
        self.sync()
        self.assertEqual(len(self.windows.items), 5)
        self.assertGreaterEqual(len(self.compositor.destroyed), 5)
        self.compositor.event(self.windows.registry, 0, 8, "wl_output", 3)
        self.sync()
        self.assertEqual(len(self.windows.items), 10)

    def test_closed_by_the_compositor(self):
        layer_id = next(iter(self.compositor.layers))
        self.compositor.event(layer_id, 1)
        self.sync()
        self.assertEqual(len(self.windows.items), 9)


if __name__ == "__main__":
    unittest.main()
