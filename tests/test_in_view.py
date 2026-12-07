"""Ontgrendeld blijven zolang je in beeld bent: weggekeken of alleen je lichaam."""

import unittest
from unittest import mock

import numpy as np

from gmh.config import Config
from gmh.policy import IN_VIEW, NO_FACE, OWNER, TRACK_GAP, UNKNOWN, Policy
from gmh.vision import BODY_CACHE_TIME

from test_softlock import (ME, ME_LOOKING_AWAY, STRANGER, DaemonFixture, FakeBodies,
                            soft_config)

FACE = (100.0, 60.0, 80.0, 100.0)
MY_BODY = (60.0, 40.0, 200.0, 200.0)    # om de plek van je gezicht heen
ELSEWHERE = (250.0, 0.0, 60.0, 150.0)   # iemand anders, opzij in beeld


class PolicyInViewTest(unittest.TestCase):
    def setUp(self):
        self.policy = Policy(Config())

    def test_in_view_keeps_the_absence_timer_from_running(self):
        self.policy.observe(OWNER, FACE, 0, True)
        for second in range(1, 60):
            self.assertTrue(self.policy.tracking(second))
            self.assertIsNone(self.policy.observe(IN_VIEW, MY_BODY, second, False))

    def test_no_tracking_without_a_recognized_face_first(self):
        self.assertFalse(self.policy.tracking(0))

    def test_tracking_stops_after_a_gap(self):
        self.policy.observe(OWNER, FACE, 0, True)
        self.policy.observe(NO_FACE, None, 1, False)
        self.assertTrue(self.policy.tracking(TRACK_GAP - 0.5))
        self.assertFalse(self.policy.tracking(TRACK_GAP + 0.5))

    def test_tracking_stops_after_the_maximum_time(self):
        self.policy.observe(OWNER, FACE, 0, True)
        now = 0
        while now < 600:
            now += 1
            self.policy.observe(IN_VIEW, MY_BODY, now, False)
        self.assertFalse(self.policy.tracking(now))

    def test_option_off_never_tracks(self):
        policy = Policy(Config(stay_while_in_view=False))
        policy.observe(OWNER, FACE, 0, True)
        self.assertFalse(policy.tracking(0.5))

    def test_alternating_unknown_and_in_view_still_locks(self):
        self.policy.observe(OWNER, FACE, 0, True)
        now, reason = 0.0, None
        for result in [UNKNOWN, IN_VIEW] * 5:
            now += 0.8
            reason = reason or self.policy.observe(result, FACE, now, True)
        self.assertIsNotNone(reason)

    def test_near(self):
        self.policy.observe(OWNER, FACE, 0, True)
        self.assertTrue(self.policy.near(MY_BODY))
        self.assertTrue(self.policy.near((130.0, 70.0, 70.0, 90.0)))  # hoofd iets gedraaid
        self.assertFalse(self.policy.near(ELSEWHERE))


class DaemonInViewTest(DaemonFixture):
    def assert_not_faded_or_locked(self):
        self.assertIsNone(self.daemon.soft)
        self.assertEqual(self.locks, [])

    def test_looking_away_does_not_lock(self):
        self.see(ME)
        self.now += 0.5
        self.see(ME_LOOKING_AWAY, 30)
        self.assert_not_faded_or_locked()
        self.assertEqual(self.daemon.state, IN_VIEW)

    def test_face_out_of_view_but_body_there_does_not_lock(self):
        FakeBodies.boxes = [MY_BODY]
        self.see(ME)
        self.now += 0.5
        self.see(None, 30)
        self.assert_not_faded_or_locked()
        self.assertEqual(self.daemon.state, IN_VIEW)

    def test_coming_back_into_view_is_recognized(self):
        FakeBodies.boxes = [MY_BODY]
        self.see(ME)
        self.now += 0.5
        self.see(None, 10)
        self.now += 0.5
        self.see(ME)
        self.assertEqual(self.daemon.state, OWNER)

    def test_walking_away_still_fades(self):
        FakeBodies.boxes = [MY_BODY]
        self.see(ME)
        self.now += 0.5
        self.see(None, 5)
        FakeBodies.boxes = []
        self.now += 0.5
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)

    def test_someone_elsewhere_in_view_does_not_count(self):
        FakeBodies.boxes = [ELSEWHERE]
        self.see(ME)
        self.now += 0.5
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)

    def test_body_after_a_gap_does_not_count(self):
        self.see(ME)
        self.now += TRACK_GAP + 1  # niets gezien: het spoor is weg
        FakeBodies.boxes = [MY_BODY]
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)

    def test_stranger_looking_straight_at_the_screen_still_locks(self):
        self.see(ME)
        self.now += 0.5
        self.see(None)  # even weg, dan zit er iemand anders
        self.now += 0.5
        self.see(STRANGER, 3)
        self.assertTrue(self.locks)

    def test_stranger_in_your_place_does_not_count_as_your_body(self):
        FakeBodies.boxes = [MY_BODY]
        self.daemon.config.lock_on_unknown = False  # onbekend telt dan als "geen gezicht"
        self.see(ME)
        self.now += 0.5
        self.see(None)
        self.now += 0.5
        self.see(STRANGER, 3.5)
        self.assertIsNotNone(self.daemon.soft)

    def test_in_view_does_not_lift_the_soft_lock(self):
        FakeBodies.boxes = []
        handle = self.enter_soft()
        FakeBodies.boxes = [MY_BODY]
        self.now += 0.5
        self.see(ME_LOOKING_AWAY, 2)
        self.see(None, 2)
        self.assertFalse(handle.closed)

    def test_maximum_time_in_view(self):
        FakeBodies.boxes = [MY_BODY]
        self.daemon.config.in_view_max_time = 30
        self.see(ME)
        self.now += 0.5
        self.see(None, 34)
        self.assertIsNotNone(self.daemon.soft)

    def test_option_off(self):
        self.daemon.config.stay_while_in_view = False
        FakeBodies.boxes = [MY_BODY]
        self.see(ME)
        self.now += 0.5
        self.see(None, 3.5)
        self.assertIsNotNone(self.daemon.soft)


class DaemonInViewNoSoftLockTest(DaemonFixture):
    def setUp(self):
        super().setUp()
        self.daemon.config = soft_config(soft_lock=False)
        self.daemon.policy = Policy(self.daemon.config)

    def test_looking_away_does_not_lock(self):
        self.see(ME)
        self.now += 0.5
        self.see(ME_LOOKING_AWAY, 30)
        self.assertEqual(self.locks, [])

    def test_walking_away_locks(self):
        self.see(ME)
        self.now += 0.5
        self.see(None, 3.5)
        self.assertTrue(self.locks)



# Gezichten als (breedte, score, weggedraaid, x, detectiescore, scherp); zie FakeFaces.
ME_CUT_OFF = (80, 0.15, False, -20)          # half links uit beeld: lage score
STRANGER_CUT_OFF = (80, 0.1, False, 270)     # rechts afgesneden
STRANGER_DOUBTFUL = (80, 0.3)                # recht vooruit, net onder de drempel
STRANGER_TURNED = (80, 0.1, True)
STRANGER_WEAK = (80, 0.1, False, 100, 0.85)  # zwakke detectie (bewogen, half verborgen)
STRANGER_BLURRY = (80, 0.1, False, 100, 0.95, False)
STRANGER_SMALL = (34, 0.1)


class DaemonDoubtTest(DaemonFixture):
    """Alleen een zekere waarneming van iemand anders lockt snel."""

    def setUp(self):
        super().setUp()
        self.daemon.config = soft_config(soft_lock=False)
        self.daemon.policy = Policy(self.daemon.config)

    def first_lock_after(self, face, seconds):
        start = self.now
        self.see(face, seconds)
        return self.locks[0] - start if self.locks else None

    def test_clear_frontal_stranger_still_locks_fast(self):
        self.assertLessEqual(self.first_lock_after(STRANGER, 3), 1.0)

    def test_clear_frontal_stranger_in_your_place_still_locks_fast(self):
        self.see(ME)
        self.now += 0.5
        self.see(None)  # even weg (anders geldt de vorige herkenning nog)
        self.now += 0.5
        self.assertLessEqual(self.first_lock_after(STRANGER, 3), 1.0)

    def test_doubtful_faces_never_lock_fast(self):
        wait = self.daemon.config.no_face_lock_after
        for face in (STRANGER_CUT_OFF, STRANGER_DOUBTFUL, STRANGER_TURNED, STRANGER_WEAK,
                     STRANGER_BLURRY, STRANGER_SMALL, ME_CUT_OFF):
            with self.subTest(face=face):
                self.daemon.policy.reset()
                self.locks.clear()
                elapsed = self.first_lock_after(face, wait + 1)
                # Geen snelle lock, alleen de gewone wachttijd zonder gezicht.
                self.assertIsNotNone(elapsed)
                self.assertGreaterEqual(elapsed, wait - 0.1)
                self.now += 10

    def test_face_cut_off_at_the_edge_while_tracking_does_not_lock(self):
        self.see(ME)
        self.now += 0.5
        self.see(ME_CUT_OFF, 30)
        self.assertEqual(self.locks, [])
        self.assertEqual(self.daemon.state, IN_VIEW)

    def test_leaning_out_at_the_edge_does_not_lock(self):
        self.see((70, 0.8, False, 240))  # herkend, rechts tegen de rand
        self.now += 0.5
        self.see((60, 0.12, False, 280), 3)  # verder uit beeld: lage score
        self.see((40, 0.05, True, 295), 30)
        self.assertEqual(self.locks, [])
        self.assertEqual(self.daemon.state, IN_VIEW)

    def test_doubtful_face_elsewhere_while_tracking_is_not_you(self):
        self.see(ME)
        self.now += 0.5
        self.see(STRANGER_CUT_OFF, 3.5)
        self.assertTrue(self.locks)


class BodyCacheDaemonTest(DaemonFixture):
    """NanoDet niet bij elke controle als het beeld niet verandert."""

    def setUp(self):
        super().setUp()
        self.calls = 0
        self.scene = np.full((480, 640, 3), 90, np.uint8)
        self.daemon.camera.read = lambda: self.scene.copy()
        detect = FakeBodies.detect

        def counting(bodies, frame):
            self.calls += 1
            return detect(bodies, frame)

        patch = mock.patch.object(FakeBodies, "detect", counting)
        patch.start()
        self.addCleanup(patch.stop)
        FakeBodies.boxes = [MY_BODY]

    def test_unchanged_scene_reuses_the_body(self):
        self.see(ME)
        self.now += 0.5
        self.see(None, 10)  # 21 controles
        self.assertEqual(self.daemon.state, IN_VIEW)
        self.assertLessEqual(self.calls, 10 / BODY_CACHE_TIME + 1)
        self.assertGreater(self.calls, 1)  # verloopt: toch af en toe opnieuw

    def test_changed_scene_runs_the_detector_again(self):
        self.see(ME)
        self.now += 0.5
        self.see(None)
        FakeBodies.boxes = []
        self.scene = np.full((480, 640, 3), 200, np.uint8)  # je bent opgestaan
        self.now += 0.5
        self.see(None)
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.daemon.state, NO_FACE)

    def test_cached_body_expires(self):
        self.see(ME)
        self.now += 0.5
        self.see(None)
        FakeBodies.boxes = []  # weg, maar het beeld lijkt hetzelfde
        self.now += 0.5
        self.see(None, BODY_CACHE_TIME + 3.5)
        self.assertIsNotNone(self.daemon.soft)

    def test_cache_does_not_outlive_the_track(self):
        self.see(ME)
        self.now += 0.5
        self.see(None)
        self.daemon.policy.reset()  # bv. na een lock of hervatten
        self.daemon.policy.observe(OWNER, (100.0, 60.0, 80.0, 100.0), self.now, True)
        FakeBodies.boxes = []
        self.now += 0.5
        self.see(None)
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.daemon.state, NO_FACE)


if __name__ == "__main__":
    unittest.main()
