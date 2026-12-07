"""Inscannen: houding, ring, kwaliteitseisen, opslag en een hele sessie met nepcamera."""

import math
import os
import socket
import stat
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from gi.repository import GLib

from facelock import enroll
from facelock.config import Config
from facelock.enroll import TICKS, EnrollmentSession, Scan, head_pose, select_consistent, unpack
from facelock.store import FaceStore

SIZE = (320, 240)


def face_row(yaw=0.0, pitch=0.0, cx=160.0, cy=120.0, width=80.0):
    """Synthetisch YuNet-resultaat. yaw/pitch in 'eenheden' van de schaalconstanten."""
    s = width / 80
    eye_y, mouth_y = cy - 10 * s, cy + 20 * s
    nose_x = cx + yaw * enroll.YAW_SCALE * 30 * s
    nose_y = eye_y + (0.5 + pitch * enroll.PITCH_SCALE) * (mouth_y - eye_y)
    return np.array([cx - width / 2, cy - 50 * s, width, 100 * s,
                     cx - 15 * s, eye_y, cx + 15 * s, eye_y, nose_x, nose_y,
                     cx - 12 * s, mouth_y, cx + 12 * s, mouth_y, 0.95], np.float32)


def circle(step):
    """Houding op een cirkel; image-yaw is gespiegeld t.o.v. de ring."""
    angle = 2 * math.pi * step / 90
    return {"yaw": -1.4 * math.cos(angle), "pitch": 1.4 * math.sin(angle)}


class PoseTest(unittest.TestCase):
    def test_neutral_and_turns(self):
        yaw, pitch = head_pose(face_row())
        self.assertAlmostEqual(yaw, 0, places=3)
        turned_yaw, _ = head_pose(face_row(yaw=1))
        self.assertGreater(turned_yaw, yaw)
        _, down = head_pose(face_row(pitch=1))
        self.assertGreater(down, pitch)


class ScanTest(unittest.TestCase):
    def start(self):
        scan, now = Scan(0.0), 0.0
        while scan.phase == "position":
            scan.update([face_row()], SIZE, 120, now)
            now += 0.05
            self.assertLess(now, 2)
        return scan, now

    def test_needs_steady_frontal_face_before_scanning(self):
        scan = Scan(0.0)
        for i in range(30):  # onrustig hoofd
            scan.update([face_row(yaw=(-1) ** i * 2)], SIZE, 120, i * 0.05)
        self.assertEqual(scan.phase, "position")
        scan, _ = self.start()
        self.assertEqual(scan.phase, "scan")

    def test_problems_block_progress(self):
        scan, now = self.start()
        cases = {
            "no-face": [],
            "far": [face_row(width=40)],
            "near": [face_row(width=230)],
            "off-center": [face_row(cx=40)],
            "others": [face_row(), face_row(cx=100, width=70)],
        }
        for problem, faces in cases.items():
            with self.subTest(problem):
                self.assertIsNone(scan.update(faces, SIZE, 120, now))
                self.assertEqual(scan.problem, problem)
        scan.update([face_row()], SIZE, 10, now)
        self.assertEqual(scan.problem, "dark")
        self.assertEqual(scan.lit, 0)

    def test_turning_left_lights_the_left_of_the_ring(self):
        scan, now = self.start()
        # Naar je linkerkant draaien: neus gaat in het (ongespiegelde) beeld naar rechts.
        scan.update([face_row(yaw=1.5)], SIZE, 120, now)
        lit = [i for i, on in enumerate(scan.ticks) if on]
        self.assertTrue(lit)
        for tick in lit:
            angle = 360 * tick / TICKS
            self.assertTrue(150 <= angle <= 210, angle)

    def test_full_circle_completes_with_samples(self):
        scan, now = self.start()
        step = 0
        while not scan.complete:
            pose = circle(step) if step % 15 else {}
            wanted = scan.update([face_row(**pose)], SIZE, 120, now)
            if wanted:
                scan.add(*wanted, np.zeros((112, 112, 3), np.uint8), 100.0, now)
            step += 1
            now += 1 / 30
            self.assertLess(step, 1000, "cirkel voltooit nooit")
        self.assertGreaterEqual(len(scan.center), 3)
        self.assertGreaterEqual(scan.samples, 12)
        self.assertEqual(scan.progress, 1.0)

    def test_blurry_samples_are_refused(self):
        scan, now = self.start()
        for i in range(10):
            scan.add("center", 0, None, 100.0, now + i)
        self.assertFalse(scan.add("sector", 3, None, 20.0, now + 20))

    def test_manual_finish_only_after_effort(self):
        scan, now = self.start()
        self.assertFalse(scan.can_finish(now + 60))
        for i in range(50):  # ruim half rondje
            scan.update([face_row(**circle(i))], SIZE, 120, now)
        scan.center = [(1, None)] * 2
        self.assertFalse(scan.can_finish(now + 5))
        self.assertTrue(scan.can_finish(now + 25))

    def test_outliers_are_dropped(self):
        rng = np.random.default_rng(1)
        me = rng.normal(size=512)
        samples = [me + rng.normal(scale=0.5, size=512) for _ in range(8)] + [rng.normal(size=512)]
        samples = [s / np.linalg.norm(s) for s in samples]
        self.assertEqual(select_consistent(samples), list(range(8)))


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = FaceStore(Path(directory.name) / "faces")
        self.crop = np.full((112, 112, 3), 90, np.uint8)

    def test_create_rename_remove(self):
        face_id = self.store.create("Stijn", [self.crop] * 3)
        [face] = self.store.faces()
        self.assertEqual((face.id, face.name, len(face.samples)), (face_id, "Stijn", 3))
        self.assertTrue(face.thumbnail.endswith("0001.png"))
        self.assertEqual(stat.S_IMODE(os.stat(face.samples[0]).st_mode), 0o400)
        self.assertEqual(stat.S_IMODE(self.store.root.stat().st_mode), 0o700)
        self.store.add(face_id, [self.crop] * 2)
        self.assertEqual(len(self.store.get(face_id).samples), 5)
        self.store.rename(face_id, "  Met   bril ")
        self.assertEqual(self.store.get(face_id).name, "Met bril")
        with self.assertRaises(ValueError):
            self.store.rename(face_id, "   ")
        self.store.remove(face_id)
        self.assertEqual(self.store.faces(), [])

    def test_bad_ids_are_rejected(self):
        for bad in ("../etc", "", "ABCDEFGH", "1234567"):
            with self.subTest(bad), self.assertRaises(KeyError):
                self.store.remove(bad)

    def test_old_flat_layout_is_migrated(self):
        self.store.ensure()
        for i in range(4):
            (self.store.root / f"20250101-1-{i}.png").write_bytes(b"x")
        [face] = self.store.faces()
        self.assertEqual(len(face.samples), 4)
        self.assertEqual(list(self.store.root.glob("*.png")), [])

    def test_insecure_directory_is_refused(self):
        self.store.ensure()
        self.store.root.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.store.faces()


class FakeCamera:
    """Levert frames in (ongeveer) realtime, zoals een webcam."""

    def __init__(self, poses):
        self.poses = poses
        self.opened = self.closed = False
        self.started = None

    def open(self):
        self.opened = True
        self.started = time.monotonic()

    def next_frame(self):
        time.sleep(0.01)
        return np.full((480, 640, 3), 120, np.uint8)

    def close(self):
        self.closed = True


class FakeFaces:
    def __init__(self, camera):
        self.camera = camera
        self.references = np.zeros((0, 512), np.float32)
        self.owners = []
        self.rng = np.random.default_rng(2)
        self.me = self.rng.normal(size=512)

    def detect(self, _frame):
        # Eerst 1 s stil, daarna rondjes van 3 s met af en toe recht vooruit.
        elapsed = time.monotonic() - self.camera.started
        step = int(elapsed * 30)
        pose = circle(step) if elapsed > 1 and step % 15 else {}
        return [face_row(**pose)], 2.0

    def crop(self, _frame, _face, _scale):
        return self.rng.integers(0, 255, (112, 112, 3), dtype=np.uint8)

    def embed(self, _crop):
        vector = self.me + self.rng.normal(scale=0.4, size=512)
        return (vector / np.linalg.norm(vector)).astype(np.float32)


class SessionTest(unittest.TestCase):
    def test_whole_session_over_the_socket(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = FaceStore(Path(directory.name) / "faces")
        store.ensure()
        camera = FakeCamera(None)
        ended, loop = [], GLib.MainLoop()

        def on_end(face_id):
            ended.append(face_id)
            loop.quit()

        session = EnrollmentSession(Config(), camera, FakeFaces(camera), store, "", "Stijn", on_end)
        client = socket.socket(fileno=session.client_fd())
        client.setblocking(False)
        packets = []

        def drain(*_):
            try:
                while data := client.recv(1 << 20):  # leeg: de sessie sloot de socket
                    packets.append(unpack(data))
            except BlockingIOError:
                pass
            return GLib.SOURCE_CONTINUE

        watch = GLib.io_add_watch(client.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, drain)
        GLib.timeout_add_seconds(20, loop.quit)
        session.start()
        loop.run()
        drain()
        GLib.source_remove(watch)
        client.close()

        self.assertEqual(len(ended), 1)
        self.assertIsNotNone(ended[0], packets[-1][0])
        phases = [meta["phase"] for meta, _ in packets]
        self.assertEqual(phases[0], "starting")
        self.assertIn("scan", phases)
        self.assertEqual(phases[-2:], ["processing", "done"])
        self.assertTrue(any(jpeg[:2] == b"\xff\xd8" for _, jpeg in packets))
        [face] = store.faces()
        self.assertEqual(face.name, "Stijn")
        self.assertGreaterEqual(len(face.samples), 12)
        self.assertTrue(camera.closed)

    def test_closing_the_preview_cancels(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = FaceStore(Path(directory.name) / "faces")
        camera = FakeCamera(None)
        ended, loop = [], GLib.MainLoop()
        session = EnrollmentSession(Config(), camera, FakeFaces(camera), store, "", "x",
                                    lambda face_id: (ended.append(face_id), loop.quit()))
        os.close(session.client_fd())
        GLib.timeout_add_seconds(5, loop.quit)
        session.start()
        loop.run()
        self.assertEqual(ended, [None])
        self.assertTrue(camera.closed)


if __name__ == "__main__":
    unittest.main()
