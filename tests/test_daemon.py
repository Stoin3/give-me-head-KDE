"""Nieuwe dienstregels: D-Bus-acties tijdens de zachte lock, standby en 'iemand anders'."""

import unittest
from unittest import mock

from facelock import daemon as daemon_module
from facelock.config import Config
from facelock.policy import NO_FACE, UNKNOWN, classify
from facelock.service import STATE_CODES, Refused
from tests.test_softlock import ME, STRANGER, DaemonFixture, soft_config


class SoftLockBypassTest(DaemonFixture):
    def test_dbus_actions_during_soft_lock_lock_for_real(self):
        actions = {
            "inscannen": lambda: self.daemon.start_enrollment("", "x"),
            "gezicht verwijderen": lambda: self.daemon.remove_face("deadbeef"),
            "reconfigure": self.daemon.reconfigure,
        }
        for name, action in actions.items():
            with self.subTest(name):
                handle = self.enter_soft()
                with self.assertRaises(Refused):
                    action()
                self.assert_real_lock(handle)
                self.daemon.locked = False
                self.locks.clear()


class MarkerTest(DaemonFixture):
    def test_stale_marker_is_removed_once_locked(self):
        self.daemon.set_locked(True)
        self.marker.unlink.assert_called()


class StandbyTest(DaemonFixture):
    def make(self, config=None, references=1):
        self.cleanup()
        self.daemon = daemon_module.Daemon(config or soft_config(), dry_run=False)
        self.daemon.watcher = mock.MagicMock(ok=True)
        self.daemon.faces.references = [1] * references
        self.daemon.resume_checks()
        return self.daemon

    def test_disabled_never_checks(self):
        daemon = self.make(soft_config(enabled=False))
        self.assertEqual(daemon.state, "uitgeschakeld")
        self.assertFalse(daemon.monitoring)
        daemon.on_idle(False)
        self.assertIsNone(daemon.timer)

    def test_without_faces_never_locks(self):
        daemon = self.make(references=0)
        self.assertEqual(daemon.state, "geen gezichten")
        self.assertIsNone(daemon.timer)

    def test_enabled_with_faces_checks(self):
        daemon = self.make()
        self.assertTrue(daemon.monitoring)
        self.assertIsNotNone(daemon.timer)

    def test_every_state_has_a_code_and_text(self):
        for state in list(daemon_module.STATUS_TEXT) + ["hervat"]:
            self.assertIn(state, STATE_CODES)


class UnknownFaceOptionTest(unittest.TestCase):
    def test_someone_else_can_count_as_absent(self):
        box = (100.0, 60.0, 80.0, 100.0)
        self.assertEqual(classify(Config(lock_on_unknown=False), UNKNOWN, box), (NO_FACE, None))
        self.assertEqual(classify(Config(), UNKNOWN, box), (UNKNOWN, box))


class StrangerWithOptionOffTest(DaemonFixture):
    def test_stranger_fades_instead_of_locking(self):
        self.daemon.config.lock_on_unknown = False
        self.see(ME)
        self.now += 1
        # Zelfde plek als jij: pas bij de periodieke hercontrole (5 s) herkend als onbekend.
        self.see(STRANGER, 9)
        self.assertIsNotNone(self.daemon.soft)
        self.assertEqual(self.locks, [])


if __name__ == "__main__":
    unittest.main()
