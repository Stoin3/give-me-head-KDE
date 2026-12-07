"""Ontgrendeld blijven zolang je in beeld bent: weggekeken of alleen je lichaam."""

import unittest

from facelock.config import Config
from facelock.policy import IN_VIEW, NO_FACE, OWNER, UNKNOWN, Policy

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
        self.assertTrue(self.policy.tracking(1.5))
        self.assertFalse(self.policy.tracking(2.5))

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
        self.now += 3  # niets gezien: het spoor is weg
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


if __name__ == "__main__":
    unittest.main()
