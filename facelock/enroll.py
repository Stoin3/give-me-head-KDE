"""Gezicht inscannen met live preview, zoals Face ID: beweeg je hoofd in een cirkel.

Scan bevat alleen beslislogica (testbaar zonder camera). EnrollmentSession
koppelt die aan de camera, de preview-socket naar Systeeminstellingen en de opslag.

Houding uit de 5 YuNet-punten: de neus ten opzichte van ogen en mond. De
neutrale houding wordt eerst gemeten, omdat die per persoon en camerahoek
verschilt. Coördinaten in de preview zijn NIET gespiegeld; de ring wel, zodat
"hoofd naar links draaien" links in de ring oplicht, zoals in een spiegel.
"""

import json
import logging
import math
import socket
import struct
import time

import cv2
import numpy as np

from .vision import DETECT_WIDTH, CameraError, brightness, sharpness

log = logging.getLogger("facelock")

TICKS = 48
SECTORS = 8
YAW_SCALE = 0.15      # neusverschuiving / oogafstand bij ~15 graden draaien
PITCH_SCALE = 0.11
TURNED = 1.0          # vanaf hier telt een houding als "gedraaid"
CENTER = 0.45         # hieronder telt hij als "recht vooruit"
MAX_CENTER = 4
MAX_PER_SECTOR = 2
STEADY_FOR = 0.6
MIN_WIDTH = 0.17      # gezichtsbreedte / beeldbreedte
MAX_WIDTH = 0.62
MAX_OFFSET = 0.28     # afstand van het midden / beeldbreedte
MIN_BRIGHTNESS = 40
COMPLETE_TICKS = 0.9
MIN_SCAN_SAMPLES = 12
MANUAL_FINISH_AFTER = 20.0
MAX_DURATION = 180.0
PREVIEW_SIZE = 400
OUTLIER_SIMILARITY = 0.35
MIN_SAMPLES = 6

HINTS = {
    "no-face": "Plaats je gezicht in de cirkel",
    "far": "Kom wat dichterbij",
    "near": "Ga iets verder weg",
    "off-center": "Houd je gezicht in het midden",
    "dark": "Te donker: zorg voor meer licht op je gezicht",
    "others": "Zorg dat alleen jij in beeld bent",
    "steady": "Houd je hoofd even stil…",
    "move": "Beweeg je hoofd langzaam in een cirkel",
    "center": "Kijk nu even recht in de camera",
    "almost": "Nog een klein stukje…",
    "again": "Nog één rondje, iets langzamer",
    "processing": "Bezig met opslaan…",
    "starting": "Camera wordt gestart…",
    "done": "Gezicht ingesteld",
}

# Foutcodes (de module toont een vertaalde tekst; 'message' is voor de terminal en de log).
ERRORS = {
    "camera-open": "De camera kan niet worden geopend. Wordt hij door een andere app gebruikt?",
    "camera-lost": "Het camerabeeld viel weg.",
    "too-few": "Er zijn te weinig duidelijke beelden gelukt. Probeer het opnieuw met meer "
               "licht en alleen jij in beeld.",
    "different-face": "Dit lijkt niet op het gekozen gezicht. Voeg het toe als nieuw gezicht.",
    "timeout": "Het inscannen duurde te lang.",
    "failed": "Er ging iets mis.",
}


def head_pose(face):
    """(yaw, pitch) in ruwe eenheden. yaw groeit als de neus in het beeld naar rechts gaat."""
    points = np.asarray(face[4:14], np.float32).reshape(5, 2)
    right_eye, left_eye, nose, right_mouth, left_mouth = points
    eyes = (right_eye + left_eye) / 2
    mouth = (right_mouth + left_mouth) / 2
    distance = max(float(np.linalg.norm(left_eye - right_eye)), 1.0)
    yaw = (nose[0] - (eyes[0] + mouth[0]) / 2) / distance
    pitch = (nose[1] - eyes[1]) / max(float(mouth[1] - eyes[1]), 1.0)
    return float(yaw), float(pitch)


class Scan:
    def __init__(self, now):
        self.started = now
        self.phase = "position"
        self.scan_started = None
        self.steady = []
        self.yaw0 = self.pitch0 = 0.0
        self.ticks = [False] * TICKS
        self.center = []                       # [(scherpte, uitsnede)]
        self.sectors = [[] for _ in range(SECTORS)]
        self.last_sample = {"center": -10.0, "sector": -10.0}
        self.problem = "no-face"
        self.problem_since = now
        self.screen = None                     # (x, y) in de ring, gespiegeld
        self.sharpness_seen = []

    # --- voortgang ---

    @property
    def lit(self):
        return sum(self.ticks)

    @property
    def samples(self):
        return len(self.center) + sum(len(s) for s in self.sectors)

    @property
    def progress(self):
        return min(1.0, 0.7 * min(1.0, self.lit / (COMPLETE_TICKS * TICKS))
                   + 0.1 * min(len(self.center), 3) / 3
                   + 0.2 * min(self.samples, MIN_SCAN_SAMPLES) / MIN_SCAN_SAMPLES)

    @property
    def complete(self):
        covered = sum(1 for sector in self.sectors if sector)
        return (self.lit >= COMPLETE_TICKS * TICKS and len(self.center) >= 3
                and covered >= SECTORS - 2 and self.samples >= MIN_SCAN_SAMPLES)

    def can_finish(self, now):
        return (self.phase == "scan" and now - self.scan_started >= MANUAL_FINISH_AFTER
                and self.progress >= 0.5 and len(self.center) >= 2)

    # --- per frame ---

    def check(self, faces, size, light):
        """Probleem met dit beeld (sleutel uit HINTS) of None. faces in detectiepixels."""
        if not len(faces):
            return "no-face"
        face = faces[0]
        width, height = size
        if len(faces) > 1 and faces[1][2] > 0.5 * face[2]:
            return "others"
        relative = face[2] / width
        if relative < MIN_WIDTH:
            return "far"
        if relative > MAX_WIDTH:
            return "near"
        offset = max(abs(face[0] + face[2] / 2 - width / 2), abs(face[1] + face[3] / 2 - height / 2))
        limit = MAX_OFFSET if self.phase == "scan" else MAX_OFFSET * 0.7
        if offset / width > limit:
            return "off-center"
        if light < MIN_BRIGHTNESS:
            return "dark"
        return None

    def update(self, faces, size, light, now):
        """Verwerk een frame. Geeft None of ("center"|"sector", index) als er een opname moet komen."""
        problem = self.check(faces, size, light)
        if problem != self.problem:
            self.problem, self.problem_since = problem, now
        self.screen = None
        if problem:
            self.steady.clear()
            return None
        yaw, pitch = head_pose(faces[0])

        if self.phase == "position":
            self.steady.append((now, yaw, pitch))
            self.steady = [s for s in self.steady if now - s[0] <= STEADY_FOR + 0.2]
            yaws = [s[1] for s in self.steady]
            pitches = [s[2] for s in self.steady]
            calm = max(yaws) - min(yaws) < 0.08 and max(pitches) - min(pitches) < 0.06
            if not calm:
                self.steady = self.steady[-1:]
            elif now - self.steady[0][0] >= STEADY_FOR:
                self.yaw0, self.pitch0 = float(np.median(yaws)), float(np.median(pitches))
                self.phase = "scan"
                self.scan_started = now
            return None

        # Gespiegeld: hoofd naar je linkerkant draaien = links in de ring.
        x = -(yaw - self.yaw0) / YAW_SCALE
        y = (pitch - self.pitch0) / PITCH_SCALE
        self.screen = (x, y)
        magnitude = math.hypot(x, y)
        if magnitude >= TURNED:
            angle = math.atan2(y, x) % (2 * math.pi)
            tick = round(angle / (2 * math.pi) * TICKS) % TICKS
            for neighbour in (-1, 0, 1):
                self.ticks[(tick + neighbour) % TICKS] = True
        if magnitude < CENTER and len(self.center) < MAX_CENTER \
                and now - self.last_sample["center"] >= 0.5:
            return ("center", 0)
        if magnitude >= 0.8 * TURNED and now - self.last_sample["sector"] >= 0.35:
            angle = math.atan2(y, x) % (2 * math.pi)
            sector = round(angle / (2 * math.pi) * SECTORS) % SECTORS
            if len(self.sectors[sector]) < MAX_PER_SECTOR:
                return ("sector", sector)
        return None

    def add(self, kind, index, crop, sharp, now):
        """False als de opname te onscherp is (bewogen)."""
        self.sharpness_seen = (self.sharpness_seen + [sharp])[-30:]
        reference = float(np.median(self.sharpness_seen))
        if sharp < max(8.0, 0.5 * reference):
            return False
        if kind == "center":
            self.center.append((sharp, crop))
        else:
            self.sectors[index].append((sharp, crop))
        self.last_sample[kind] = now
        return True

    def crops(self):
        """Alle opnamen, de scherpste frontale eerst (die wordt de miniatuur)."""
        center = [crop for _sharp, crop in sorted(self.center, key=lambda s: -s[0])]
        return center + [crop for sector in self.sectors for _sharp, crop in sector]

    def hint(self, now):
        """Sleutel uit HINTS. De module vertaalt die zelf; HINTS is voor de terminal."""
        if self.problem:
            # Even geen gezicht (knipperen, snelle beweging) niet meteen melden.
            if self.problem in ("no-face", "off-center") and self.phase == "scan" \
                    and now - self.problem_since < 0.6:
                return "move"
            return self.problem
        if self.phase == "position":
            return "steady"
        if self.lit >= COMPLETE_TICKS * TICKS and len(self.center) < 3:
            return "center"
        if self.lit >= COMPLETE_TICKS * TICKS:
            return "again"
        if self.progress >= 0.75:
            return "almost"
        return "move"


def select_consistent(embeddings, threshold=OUTLIER_SIMILARITY):
    """Indices van opnamen die op het gemiddelde lijken (weg met verkeerde detecties)."""
    matrix = np.asarray(embeddings, np.float32)
    mean = matrix.mean(axis=0)
    mean /= max(float(np.linalg.norm(mean)), 1e-6)
    return [i for i, similarity in enumerate(matrix @ mean) if similarity >= threshold]


def pack(meta, jpeg=b""):
    data = json.dumps(meta, separators=(",", ":")).encode()
    return struct.pack("<I", len(data)) + data + jpeg


def unpack(packet):
    length = struct.unpack_from("<I", packet)[0]
    return json.loads(packet[4:4 + length]), packet[4 + length:]


class EnrollmentSession:
    """Eén inscansessie. on_end(face_id of None) wordt precies één keer aangeroepen."""

    def __init__(self, config, camera, faces, store, face_id, name, on_end):
        from gi.repository import GLib

        self.GLib = GLib
        self.config = config
        self.camera = camera
        self.faces = faces
        self.store = store
        self.face_id = face_id or None
        self.name = name
        self.on_end = on_end
        self.scan = None
        self.ended = False
        self.finish_requested = False
        self.sources = {}
        self.ours, self.theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self.ours.setblocking(False)
        if self.face_id:
            store.get(self.face_id)  # KeyError als het gezicht niet bestaat

    def client_fd(self):
        """De socket voor de aanvrager. Daarna is hij niet meer van ons."""
        descriptor = self.theirs.detach()
        self.theirs = None
        return descriptor

    def start(self):
        GLib = self.GLib
        self.sources["hangup"] = GLib.io_add_watch(self.ours.fileno(), GLib.PRIORITY_DEFAULT,
                                                   GLib.IO_HUP | GLib.IO_ERR, self._on_hangup)
        self.sources["timeout"] = GLib.timeout_add_seconds(int(MAX_DURATION), self._on_timeout)
        # Eerst een leeg pakket, zodat de animatie al start terwijl de camera opwarmt.
        self._send({"phase": "starting", "hintCode": "starting", "hint": HINTS["starting"],
                    "ticks": "0" * TICKS, "progress": 0.0})
        self.sources["open"] = GLib.idle_add(self._open_camera)

    def _open_camera(self):
        self.sources.pop("open", None)
        try:
            self.camera.open()
        except CameraError as error:
            self.fail("camera-open", str(error))
            return self.GLib.SOURCE_REMOVE
        self.scan = Scan(time.monotonic())
        self.sources["tick"] = self.GLib.timeout_add(1, self._tick)
        return self.GLib.SOURCE_REMOVE

    def _tick(self):
        try:
            if self._frame():
                return self.GLib.SOURCE_CONTINUE
        except CameraError as error:
            self.fail("camera-lost", str(error))
        except Exception as error:  # nooit met een open camera blijven hangen
            log.exception("inscannen mislukt")
            self.fail("failed", str(error))
        self.sources.pop("tick", None)
        return self.GLib.SOURCE_REMOVE

    def _frame(self):
        frame = self.camera.next_frame()  # wacht op het volgende camerabeeld
        now = time.monotonic()
        faces, scale = self.faces.detect(frame)
        height, width = frame.shape[:2]
        size = (DETECT_WIDTH, height / scale)
        light = brightness(frame, faces[0], scale) if faces else 0.0
        scan = self.scan
        wanted = scan.update(faces, size, light, now)
        if wanted:
            crop = self.faces.crop(frame, faces[0], scale)
            scan.add(*wanted, crop, sharpness(crop), now)

        # Vierkante uitsnede uit het midden voor de ronde preview.
        side = min(width, height)
        left, top = (width - side) // 2, (height - side) // 2
        square = frame[top:top + side, left:left + side]
        preview = cv2.resize(square, (PREVIEW_SIZE, PREVIEW_SIZE), interpolation=cv2.INTER_AREA)
        ok, jpeg = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 80])
        box = None
        if faces:
            x, y, w, h = (np.array(faces[0][:4]) * scale).tolist()
            box = [round((x - left) / side, 4), round((y - top) / side, 4),
                   round(w / side, 4), round(h / side, 4)]
        meta = {
            "phase": scan.phase, "hintCode": scan.hint(now), "hint": HINTS[scan.hint(now)],
            "ticks": "".join("1" if t else "0" for t in scan.ticks),
            "progress": round(scan.progress, 3), "face": box, "samples": scan.samples,
            "pose": None if scan.screen is None else [round(v, 3) for v in scan.screen],
            "canFinish": scan.can_finish(now),
        }
        if not self._send(meta, jpeg.tobytes() if ok else b""):
            return False
        if scan.complete or (self.finish_requested and scan.can_finish(now)):
            self._process()
            return False
        return True

    def request_finish(self):
        self.finish_requested = True

    def _process(self):
        self.camera.close()
        self._send({"phase": "processing", "hintCode": "processing", "hint": HINTS["processing"],
                    "ticks": "1" * TICKS, "progress": 1.0}, final=True)
        self.sources["save"] = self.GLib.idle_add(self._save)

    def _save(self):
        self.sources.pop("save", None)
        try:
            crops = self.scan.crops()
            embeddings = [self.faces.embed(crop) for crop in crops]
            keep = select_consistent(embeddings) if embeddings else []
            if len(keep) < MIN_SAMPLES:
                self.fail("too-few")
                return self.GLib.SOURCE_REMOVE
            crops = [crops[i] for i in keep]
            if self.face_id:
                face = self.store.get(self.face_id)
                own = np.array([e for e, owner in zip(self.faces.references, self.faces.owners)
                                if owner == self.face_id], np.float32).reshape(-1, 512)
                if len(own):
                    best = float(np.max(np.asarray([embeddings[i] for i in keep]) @ own.T))
                    if best < self.config.match_threshold:
                        self.fail("different-face", face_name=face.name)
                        return self.GLib.SOURCE_REMOVE
                self.store.add(self.face_id, crops)
                face_id = self.face_id
            else:
                face_id = self.store.create(self.name, crops)
            log.info("inscannen klaar: %d beelden opgeslagen", len(crops))
            self._send({"phase": "done", "hintCode": "done", "hint": HINTS["done"], "ticks": "1" * TICKS,
                        "progress": 1.0, "faceId": face_id, "samples": len(crops)}, final=True)
            self._end(face_id)
        except Exception as error:
            log.exception("opslaan mislukt")
            self.fail("failed", f"opslaan: {error}")
        return self.GLib.SOURCE_REMOVE

    # --- afsluiten ---

    def _send(self, meta, jpeg=b"", final=False):
        if self.ended:
            return False
        packet = pack(meta, jpeg)
        try:
            if final:
                self.ours.settimeout(1.0)
                self.ours.send(packet)
                self.ours.setblocking(False)
            else:
                self.ours.send(packet)
        except BlockingIOError:
            pass  # Systeeminstellingen loopt achter: dit frame overslaan
        except (OSError, socket.timeout) as error:
            if not final:
                self.cancel(f"preview gesloten ({error})")
                return False
        return True

    def _on_hangup(self, *_):
        self.sources.pop("hangup", None)
        self.cancel("preview gesloten")
        return self.GLib.SOURCE_REMOVE

    def _on_timeout(self):
        self.sources.pop("timeout", None)
        self.fail("timeout")
        return self.GLib.SOURCE_REMOVE

    def fail(self, code, detail="", face_name=""):
        message = ERRORS[code] + (f" ({detail})" if detail else "")
        log.info("inscannen mislukt: %s", message)
        self._send({"phase": "error", "error": code, "hintCode": code, "hint": message,
                    "message": message, "faceName": face_name,
                    "ticks": "0" * TICKS, "progress": 0.0}, final=True)
        self._end(None)

    def cancel(self, reason="afgebroken"):
        if not self.ended:
            log.info("inscannen afgebroken: %s", reason)
            self._end(None)

    def _end(self, face_id):
        if self.ended:
            return
        self.ended = True
        for source in self.sources.values():
            self.GLib.source_remove(source)
        self.sources.clear()
        self.camera.close()
        for sock in (self.ours, self.theirs):
            if sock is not None:
                sock.close()
        self.on_end(face_id)
