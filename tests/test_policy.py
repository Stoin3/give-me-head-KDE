"""Timingtests met een nepklok: python -m unittest discover tests"""

import unittest

from gmh.config import Config
from gmh.policy import IN_VIEW, NO_FACE, OWNER, UNKNOWN, Policy, touched_edges

BOX = (100.0, 60.0, 80.0, 100.0)


def run_until_lock(policy, results, start=0.0):
    """Speel waarnemingen af op het ritme dat de policy zelf kiest."""
    now = start
    for result in results:
        reason = policy.observe(result, None if result == NO_FACE else BOX, now, True)
        if reason:
            return now - start, reason
        now += policy.next_delay(result, now, idle=True)
    return None, None


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.policy = Policy(Config())

    def test_no_face_locks_after_five_seconds(self):
        elapsed, reason = run_until_lock(self.policy, [NO_FACE] * 20)
        self.assertAlmostEqual(elapsed, 5.0, delta=0.11)
        self.assertIn("geen gezicht", reason)

    def test_unknown_locks_after_two_misses(self):
        elapsed, reason = run_until_lock(self.policy, [UNKNOWN] * 5)
        self.assertAlmostEqual(elapsed, 0.8)
        self.assertIn("2x", reason)

    def test_single_unknown_then_owner_does_not_lock(self):
        elapsed, _ = run_until_lock(self.policy, [UNKNOWN, OWNER, UNKNOWN, OWNER])
        self.assertIsNone(elapsed)

    def test_alternating_unknown_and_no_face_still_locks(self):
        elapsed, _ = run_until_lock(self.policy, [UNKNOWN, NO_FACE] * 5)
        self.assertLess(elapsed, 3.2)

    def test_owner_resets_no_face_timer(self):
        elapsed, _ = run_until_lock(self.policy, [NO_FACE] * 5 + [OWNER] + [NO_FACE] * 5)
        self.assertIsNone(elapsed)

    def test_two_checks_in_quick_succession_count_as_one_miss(self):
        self.assertIsNone(self.policy.observe(UNKNOWN, BOX, 10.0, True))
        self.assertIsNone(self.policy.observe(UNKNOWN, BOX, 10.05, True))
        self.assertIsNotNone(self.policy.observe(UNKNOWN, BOX, 10.8, True))

    def test_intervals(self):
        self.assertEqual(self.policy.next_delay(OWNER, 0, idle=False), 5.0)
        self.assertEqual(self.policy.next_delay(OWNER, 0, idle=True), 1.0)

    def test_recognition_schedule(self):
        self.assertTrue(self.policy.needs_recognition(BOX, 0))
        self.policy.observe(OWNER, BOX, 0, True)
        self.assertFalse(self.policy.needs_recognition(BOX, 1))
        self.assertFalse(self.policy.needs_recognition((110.0, 62.0, 82.0, 102.0), 2))
        self.assertTrue(self.policy.needs_recognition((200.0, 60.0, 80.0, 100.0), 2))  # verspringt
        self.assertTrue(self.policy.needs_recognition((100.0, 60.0, 130.0, 160.0), 2))  # andere maat
        self.assertTrue(self.policy.needs_recognition(BOX, 5.0))  # periodiek

    def test_unverified_check_does_not_postpone_reverification(self):
        self.policy.observe(OWNER, BOX, 0, True)
        for second in range(1, 5):
            self.policy.observe(OWNER, BOX, second, False)
        self.assertTrue(self.policy.needs_recognition(BOX, 5.0))

    def test_reappearing_face_is_recognized_again(self):
        self.policy.observe(OWNER, BOX, 0, True)
        self.policy.observe(NO_FACE, None, 1, False)
        self.assertTrue(self.policy.needs_recognition(BOX, 1.5))



SIZE = (320, 240)  # detectiebeeld


class EdgeTest(unittest.TestCase):
    """Leun je aan de rand uit beeld, dan telt alles aan die kant nog als jouw plek."""

    def anchored(self, box, size=SIZE):
        policy = Policy(Config())
        policy.observe(OWNER, box, 0, True, size)
        return policy

    def test_touched_edges(self):
        self.assertEqual(touched_edges((100.0, 60.0, 80.0, 100.0), SIZE), frozenset())
        self.assertEqual(touched_edges((0.0, 60.0, 20.0, 100.0), SIZE), {"links"})
        self.assertEqual(touched_edges((250.0, 150.0, 70.0, 90.0), SIZE), {"rechts", "onder"})
        self.assertEqual(touched_edges((0.0, 60.0, 20.0, 100.0), None), frozenset())

    def test_lenient_towards_the_edge_you_leaned_out_of(self):
        clipped = self.anchored((0.0, 60.0, 20.0, 100.0))  # half buiten beeld, links
        middle = self.anchored((150.0, 60.0, 20.0, 100.0))  # zelfde maat, midden in beeld
        self.assertTrue(clipped.near((45.0, 70.0, 60.0, 90.0)))
        self.assertFalse(middle.near((195.0, 70.0, 60.0, 90.0)))

    def test_lenient_towards_the_outside_only(self):
        policy = self.anchored((280.0, 60.0, 40.0, 100.0))  # rechts afgesneden
        self.assertTrue(policy.near((300.0, 160.0, 20.0, 80.0)))   # schouder, nog verder naar rechts
        self.assertFalse(policy.near((100.0, 60.0, 60.0, 100.0)))  # de andere kant op: niet
        self.assertFalse(policy.near((290.0, -150.0, 30.0, 40.0)))  # te ver omhoog: niet

    def test_edges_follow_the_anchor(self):
        policy = self.anchored((0.0, 60.0, 20.0, 100.0))
        policy.observe(IN_VIEW, (150.0, 60.0, 20.0, 100.0), 1, False, SIZE)
        self.assertEqual(policy.edges, frozenset())
        self.assertFalse(policy.near((195.0, 70.0, 60.0, 90.0)))

    def test_without_size_no_edges(self):
        policy = self.anchored((0.0, 60.0, 20.0, 100.0), size=None)
        self.assertFalse(policy.near((45.0, 70.0, 60.0, 90.0)))

    def test_reset_forgets_edges(self):
        policy = self.anchored((0.0, 60.0, 20.0, 100.0))
        policy.reset()
        self.assertEqual(policy.edges, frozenset())

    def test_still_you_needs_a_track_and_your_place(self):
        policy = self.anchored((100.0, 60.0, 80.0, 100.0))
        self.assertTrue(policy.still_you((110.0, 60.0, 80.0, 100.0), 1))
        self.assertFalse(policy.still_you((260.0, 0.0, 50.0, 60.0), 1))  # ergens anders
        self.assertFalse(policy.still_you((110.0, 60.0, 80.0, 100.0), 10))  # spoor weg


if __name__ == "__main__":
    unittest.main()
