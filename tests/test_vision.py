"""Wanneer is een niet-herkend gezicht zeker iemand anders, en de lichaamscache."""

import unittest

import numpy as np

from gmh.config import Config
from gmh.vision import BODY_CACHE_TIME, BodyCache, doubt, thumbnail

SIZE = (320, 240)  # detectiebeeld
SHARP = 100.0


def row(x=100.0, y=60.0, width=80.0, height=100.0, nose=0.5, detection=0.95):
    """YuNet-rij: kader, ogen, neus, mondhoeken, detectiescore. Standaard recht vooruit."""
    return [x, y, width, height,
            x + width * 0.3, y + 30, x + width * 0.7, y + 30, x + width * nose, y + 50,
            x + width * 0.35, y + 70, x + width * 0.65, y + 70, detection]


class DoubtTest(unittest.TestCase):
    def setUp(self):
        self.config = Config()

    def test_clear_frontal_stranger_is_sure(self):
        self.assertIsNone(doubt(row(), 0.1, SIZE, self.config, SHARP))
        self.assertIsNone(doubt(row(), 0.1, SIZE, self.config))  # scherpte niet gemeten

    def test_cut_off_at_the_edge(self):
        for face in (row(x=-20), row(x=250), row(y=2), row(y=150),
                     row(x=3, width=80)):
            with self.subTest(face=face[:4]):
                self.assertEqual(doubt(face, 0.1, SIZE, self.config, SHARP), "aan de rand")

    def test_landmark_outside_the_image(self):
        face = row(x=10)
        face[4] = -5.0  # geschat oog buiten beeld, kader nog net binnen
        self.assertEqual(doubt(face, 0.1, SIZE, self.config, SHARP), "aan de rand")

    def test_edge_depends_on_image_height(self):
        face = row(y=136)  # onderkant op 236
        self.assertEqual(doubt(face, 0.1, (320, 240), self.config, SHARP), "aan de rand")
        self.assertIsNone(doubt(face, 0.1, (320, 320), self.config, SHARP))

    def test_turned(self):
        self.assertEqual(doubt(row(nose=0.85), 0.1, SIZE, self.config, SHARP), "weggedraaid")

    def test_weak_detection(self):
        self.assertIn("detectie", doubt(row(detection=0.85), 0.1, SIZE, self.config, SHARP))

    def test_small(self):
        self.assertEqual(doubt(row(width=34), 0.1, SIZE, self.config, SHARP), "klein")

    def test_blurry(self):
        self.assertEqual(doubt(row(), 0.1, SIZE, self.config, 3.0), "onscherp")

    def test_borderline_score(self):
        self.assertEqual(doubt(row(), 0.3, SIZE, self.config, SHARP), "twijfelscore")
        self.assertIsNone(doubt(row(), 0.25, SIZE, self.config, SHARP))


def frame(level=100, seed=0):
    image = np.random.default_rng(seed).integers(0, 40, (480, 640, 3), dtype=np.uint8)
    return (image + level).astype(np.uint8)


class BodyCacheTest(unittest.TestCase):
    BODY = (60.0, 40.0, 200.0, 200.0)

    def setUp(self):
        self.cache = BodyCache()
        self.thumb = thumbnail(frame())
        self.cache.put(self.thumb, self.BODY, 10.0, "spoor")

    def test_thumbnail(self):
        self.assertEqual(self.thumb.shape, (48, 64))
        self.assertIsNone(thumbnail("geen beeld"))

    def test_same_scene_is_reused(self):
        self.assertEqual(self.cache.get(thumbnail(frame(seed=1)), 11.0, "spoor"), self.BODY)

    def test_changed_scene_is_not_reused(self):
        self.assertIsNone(self.cache.get(thumbnail(frame(level=140)), 11.0, "spoor"))

    def test_expires(self):
        self.assertIsNotNone(self.cache.get(self.thumb, 10.0 + BODY_CACHE_TIME, "spoor"))
        self.assertIsNone(self.cache.get(self.thumb, 10.1 + BODY_CACHE_TIME, "spoor"))
        self.assertIsNone(self.cache.get(self.thumb, 9.0, "spoor"))  # klok terug: niet vertrouwen

    def test_reuse_does_not_extend_the_lifetime(self):
        self.cache.get(self.thumb, 12.0, "spoor")
        self.assertIsNone(self.cache.get(self.thumb, 10.1 + BODY_CACHE_TIME, "spoor"))

    def test_other_track_is_not_reused(self):
        self.assertIsNone(self.cache.get(self.thumb, 11.0, "nieuw spoor"))

    def test_clear_and_missing_thumbnail(self):
        self.assertIsNone(self.cache.get(None, 11.0, "spoor"))
        self.cache.put(None, self.BODY, 11.0, "spoor")
        self.assertIsNone(self.cache.get(self.thumb, 11.5, "spoor"))


if __name__ == "__main__":
    unittest.main()
