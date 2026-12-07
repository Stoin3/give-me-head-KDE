"""Zachte lock: beslisregels, fail-safes in de dienst en de bewaking van de overlay.

Er wordt niets echt gelockt en er verschijnt geen overlay.
"""

import io
import sys
import time
import unittest
from unittest import mock

import numpy as np
from gi.repository import GLib

from gmh import daemon as daemon_module
from gmh import overlay, softlock
from gmh.config import Config
from gmh.policy import NO_FACE, OWNER, UNKNOWN, Policy, SoftLock, classify
from gmh.vision import CameraError

NEAR = (100.0, 60.0, 80.0, 100.0)
FAR = (100.0, 60.0, 34.0, 42.0)


def soft_config(**changes):
    # Deze tests rekenen met 3 s zonder gezicht (los van de standaardwaarde).
    config = Config(soft_lock=True, no_face_lock_after=3.0)
    for key, value in changes.items():
        setattr(config, key, value)
    return config


class RulesTest(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertFalse(Config().soft_lock)

    def test_background_unknown_counts_as_no_face(self):
        self.assertEqual(classify(soft_config(), UNKNOWN, FAR), (NO_FACE, None))
        self.assertEqual(classify(soft_config(), UNKNOWN, NEAR), (UNKNOWN, NEAR))
        self.assertEqual(classify(soft_config(), OWNER, FAR), (OWNER, FAR))
        self.assertEqual(classify(Config(), UNKNOWN, FAR), (UNKNOWN, FAR))

    def test_near_unknown_locks_after_about_two_seconds(self):
        policy, now = Policy(soft_config()), 0.0
        while not policy.observe(UNKNOWN, NEAR, now, True):
            now += policy.next_delay(UNKNOWN, now, idle=True)
            self.assertLess(now, 3)
        self.assertAlmostEqual(now, 2.0, delta=0.1)

    def test_separate_glimpses_of_unknown_do_not_add_up(self):
        policy = Policy(soft_config())
        for second in (0.0, 5.0, 10.0):
            self.assertIsNone(policy.observe(UNKNOWN, NEAR, second, True))

    def test_two_consecutive_hits_release(self):
        soft = SoftLock(soft_config(), 0)
        self.assertFalse(soft.observe(OWNER, 1.0))
        self.assertTrue(soft.observe(OWNER, 1.5))

    def test_hits_must_be_consecutive(self):
        soft = SoftLock(soft_config(), 0)
        for now, result in enumerate([OWNER, NO_FACE, OWNER, UNKNOWN, OWNER]):
            self.assertFalse(soft.observe(result, now))

    def test_hits_in_quick_succession_count_once(self):
        soft = SoftLock(soft_config(), 0)
        self.assertFalse(soft.observe(OWNER, 1.0))
        self.assertFalse(soft.observe(OWNER, 1.05))

    def test_no_release_once_real_lock_requested(self):
        soft = SoftLock(soft_config(), 0)
        soft.locking = True
        self.assertFalse(soft.observe(OWNER, 1.0))
        self.assertFalse(soft.observe(OWNER, 2.0))


class FakeOverlay:
    def __init__(self, on_failed):
        self.on_failed = on_failed
        self.closed = False

    def close(self):
        self.closed = True


class FakeCamera:
    is_open = True
    error = False

    def read(self):
        if self.error:
            raise CameraError("weg")
        return "frame"

    def close(self):
        pass


class FakeFaces:
    """face is None, of (breedte, score[, weggedraaid[, x[, detectiescore[, scherp]]]])."""

    size = (320, 240)  # detectiebeeld

    def __init__(self, _config):
        self.face = None
        self.references = [1]

    def largest(self, _frame):
        if self.face is None:
            return None
        defaults = (False, 100, 0.95, True)  # recht vooruit, x, detectiescore, scherp
        width, _score, away, x, detection, _sharp = tuple(self.face) + defaults[len(self.face) - 2:]
        # YuNet-rij: kader, dan ogen, neus en mondhoeken, en de detectiescore.
        # Standaard recht vooruit.
        nose_x = x + width * (0.5 + (0.3 if away else 0))
        return [x, 60, width, 100,
                x + width * 0.3, 90, x + width * 0.7, 90, nose_x, 110,
                x + width * 0.35, 130, x + width * 0.65, 130, detection]

    def crop(self, _frame, _face):
        """Scherpe ruis, of een egaal vlak als het gezicht onscherp moet zijn."""
        if len(self.face) > 5 and not self.face[5]:
            return np.full((112, 112, 3), 128, np.uint8)
        return np.random.default_rng(0).integers(0, 255, (112, 112, 3), dtype=np.uint8)

    def embed(self, _crop):
        return None

    def score(self, _embedding):
        return self.face[1]


ME, STRANGER, BYSTANDER = (80, 0.8), (80, 0.1), (34, 0.1)
ME_LOOKING_AWAY = (80, 0.15, True)  # gedraaid hoofd: lage score


class FakeBodies:
    """Lichamen in beeld, in detectiepixels. Standaard niemand."""

    boxes = []

    def detect(self, _frame):
        return list(self.boxes)


class DaemonFixture(unittest.TestCase):
    """Dienst met nepcamera, nepklok en zonder echte lock of overlay."""

    def setUp(self):
        self.now = 1000.0
        self.locks = []
        self.marker = mock.MagicMock()
        patches = [
            mock.patch.object(daemon_module, "Faces", FakeFaces),
            mock.patch.object(daemon_module, "Camera", lambda _config: FakeCamera()),
            mock.patch.object(daemon_module, "Bodies", FakeBodies),
            mock.patch.object(FakeBodies, "boxes", []),
            mock.patch.object(daemon_module, "OverlayHandle", FakeOverlay),
            mock.patch.object(daemon_module, "lock_session", lambda: self.locks.append(self.now)),
            mock.patch.object(daemon_module.control, "SOFT_MARKER", self.marker),
            mock.patch.object(daemon_module.control, "PAUSE_FLAG",
                              mock.MagicMock(**{"exists.return_value": False})),
            mock.patch.object(daemon_module.time, "monotonic", lambda: self.now),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.daemon = daemon_module.Daemon(soft_config(), dry_run=False)
        self.daemon.watcher = mock.MagicMock(ok=True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.daemon.end_soft()
        self.daemon.cancel()
        # Mocht er toch een timer achterblijven: deze dienst doet niets meer.
        self.daemon.check = self.daemon.request_lock = lambda *_: None

    def see(self, face, seconds=0.0):
        """Doe controles met dit gezicht gedurende 'seconds' (nepklok)."""
        self.daemon.faces.face = face
        end = self.now + seconds
        while True:
            self.daemon.check()
            if self.now >= end:
                return
            self.now += 0.5

    def enter_soft(self):
        self.see(ME)
        self.now += 1
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)
        self.assertEqual(self.locks, [])
        return self.daemon.overlay

    def assert_real_lock(self, overlay_handle):
        self.assertEqual(len(self.locks), 1)
        self.assertTrue(self.daemon.soft.locking)
        # De overlay blijft staan tot het scherm bevestigd gelockt is.
        self.assertFalse(overlay_handle.closed)
        self.daemon.set_locked(True)
        self.assertTrue(overlay_handle.closed)
        self.assertIsNone(self.daemon.soft)


class DaemonTest(DaemonFixture):
    def test_no_face_shows_overlay_instead_of_locking(self):
        self.enter_soft()
        self.marker.touch.assert_called()

    def test_owner_returning_removes_overlay_after_two_checks(self):
        handle = self.enter_soft()
        self.now += 0.5
        self.see(ME)
        self.assertFalse(handle.closed)
        self.now += 0.5
        self.see(ME)
        self.assertTrue(handle.closed)
        self.assertIsNone(self.daemon.soft)
        self.assertEqual(self.locks, [])

    def test_every_check_during_soft_lock_runs_recognition(self):
        self.enter_soft()
        self.see(ME)
        scores = []
        self.daemon.faces.score = lambda _e: scores.append(1) or 0.8
        self.now += 0.5
        self.see(ME)
        self.assertEqual(len(scores), 1)

    def test_near_stranger_during_soft_lock_locks(self):
        handle = self.enter_soft()
        self.see(STRANGER, 2.5)
        self.assert_real_lock(handle)

    def test_bystander_does_not_lock_or_release(self):
        handle = self.enter_soft()
        self.see(BYSTANDER, 10)
        self.assertEqual(self.locks, [])
        self.assertFalse(handle.closed)

    def test_timeout_locks(self):
        handle = self.enter_soft()
        self.daemon.on_soft_timeout()
        self.assert_real_lock(handle)

    def test_camera_lost_locks(self):
        handle = self.enter_soft()
        self.daemon.camera.error = True
        self.daemon.check()
        self.assert_real_lock(handle)

    def test_overlay_failure_locks(self):
        handle = self.enter_soft()
        handle.on_failed("gecrasht")
        self.assert_real_lock(handle)

    def test_pause_and_reload_cannot_bypass(self):
        for command in ("pause", "reload"):
            with self.subTest(command):
                handle = self.enter_soft()
                reply = self.daemon.run_command(command)
                self.assertIn("geweigerd", reply)
                self.assertFalse(self.daemon.paused)
                self.assert_real_lock(handle)
                self.daemon.locked = False
                self.locks.clear()

    def test_system_events_lock(self):
        for reason in ("slaapstand", "klep dicht", "andere sessie actief"):
            with self.subTest(reason):
                handle = self.enter_soft()
                self.assertTrue(self.daemon.on_system_event(reason))
                self.assert_real_lock(handle)
                self.daemon.locked = False
                self.locks.clear()

    def test_failed_lock_is_retried_and_overlay_stays(self):
        handle = self.enter_soft()
        self.daemon.escalate("test")
        # Doe wat GLib doet als de timer afgaat: aanroepen en de bron verwijderen.
        # Anders blijft de oude timer achter en vuurt hij in een latere test.
        pending = self.daemon.timer
        self.daemon.on_timer()
        GLib.source_remove(pending)
        self.assertEqual(len(self.locks), 2)
        self.assertFalse(handle.closed)

    def test_without_system_watcher_locks_for_real(self):
        self.daemon.watcher.ok = False
        self.see(ME)
        self.now += 1
        self.see(None, 3.0)
        self.assertIsNone(self.daemon.soft)
        self.assertEqual(len(self.locks), 1)

    def test_overlay_that_cannot_start_locks(self):
        with mock.patch.object(daemon_module, "OverlayHandle", side_effect=OSError("nee")):
            self.see(ME)
            self.now += 1
            self.see(None, 3.0)
        self.assertIsNone(self.daemon.soft)
        self.assertEqual(len(self.locks), 1)

    def test_camera_busy_without_soft_lock_does_not_lock(self):
        self.daemon.camera.error = True
        self.daemon.check()
        self.assertEqual(self.locks, [])

    def test_soft_lock_disabled_keeps_old_behaviour(self):
        self.daemon.config.soft_lock = False
        self.see(ME)
        self.now += 1
        self.see(None, 3.0)
        self.assertIsNone(self.daemon.soft)
        self.assertEqual(len(self.locks), 1)

    def test_dry_run_never_locks_or_shows_overlay(self):
        self.daemon.dry_run = True
        self.see(ME)
        self.now += 1
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)
        self.assertIsNone(self.daemon.overlay)
        self.see(STRANGER, 3)
        self.assertEqual(self.locks, [])


class OverlayHandleTest(unittest.TestCase):
    """Echte kindprocessen die zich als kapotte overlay gedragen."""

    def run_child(self, code, seconds=1.5):
        failures = []
        handle = softlock.OverlayHandle(failures.append, [sys.executable, "-c", code])
        self.addCleanup(handle.close)
        context, end = GLib.MainContext.default(), time.monotonic() + seconds
        while time.monotonic() < end and not failures:
            context.iteration(False)
            time.sleep(0.01)
        return handle, failures

    def test_crash_is_reported(self):
        _, failures = self.run_child("raise SystemExit(3)")
        self.assertIn("onverwacht gestopt", failures[0])

    def test_killed_overlay_is_reported(self):
        _, failures = self.run_child(
            "import os,signal; print('ready',flush=True); os.kill(os.getpid(), signal.SIGKILL)")
        self.assertTrue(failures)

    def test_failed_message_is_reported(self):
        _, failures = self.run_child("print('failed geen blur',flush=True); input(); input()", 0.8)
        self.assertEqual(failures[0], "geen blur")

    def test_never_ready_is_reported(self):
        with mock.patch.object(softlock, "READY_TIMEOUT_MS", 300):
            _, failures = self.run_child("import time; time.sleep(30)")
        self.assertEqual(failures[0], "niet op tijd klaar")

    def test_close_is_silent(self):
        handle, failures = self.run_child(
            "import sys\nprint('ready',flush=True)\n"
            "for line in sys.stdin:\n    if line=='close\\n': break", 0.5)
        self.assertTrue(handle.ready)
        handle.close()
        self.assertEqual(failures, [])
        self.assertEqual(handle.process.returncode, 0)


class GuardianTest(unittest.TestCase):
    """De bewaking in het overlayproces zelf, zonder Wayland."""

    def make(self):
        process = overlay.OverlayProcess("blur", 0.5, True, 65)
        process.windows = mock.MagicMock(ready_once=True, keyboard_focus=1)
        process.check_effects = lambda: None
        process.say = lambda _text: None
        process.requests = []

        def start_locking():
            process.locking = True
            process.requests.append(1)

        process.start_locking = start_locking
        stderr = mock.patch("sys.stderr", io.StringIO())
        stderr.start()
        self.addCleanup(stderr.stop)
        return process

    def test_healthy_overlay_does_nothing(self):
        process = self.make()
        process.watchdog()
        self.assertEqual(process.requests, [])

    def test_silent_daemon_causes_lock(self):
        process = self.make()
        process.last_ping -= overlay.PING_TIMEOUT + 1
        process.watchdog()
        self.assertEqual(process.requests, [1])

    def test_closed_pipe_causes_lock(self):
        process = self.make()
        with mock.patch.object(overlay.os, "read", return_value=b""):
            process.on_stdin(0, None)
        self.assertEqual(process.requests, [1])

    def test_lost_keyboard_focus_causes_lock(self):
        process = self.make()
        process.windows.keyboard_focus = None
        process.watchdog()
        self.assertEqual(process.requests, [1])

    def test_not_ready_in_time_causes_lock(self):
        process = self.make()
        process.windows.ready_once = False
        process.started -= overlay.READY_TIMEOUT + 1
        process.watchdog()
        self.assertEqual(process.requests, [1])

    def test_maximum_duration_causes_lock(self):
        process = self.make()
        process.started -= 100
        process.last_ping = time.monotonic()
        process.watchdog()
        self.assertEqual(process.requests, [1])

    def test_close_is_ignored_while_locking(self):
        process = self.make()
        process.locking = True
        process.quit = mock.MagicMock()
        with mock.patch.object(overlay.os, "read", return_value=b"close\n"):
            process.on_stdin(0, None)
        process.quit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
