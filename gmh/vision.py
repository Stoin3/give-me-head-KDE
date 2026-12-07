"""Camera, gezichtsdetectie (YuNet) en herkenning (MobileFaceNet/ArcFace). Alleen CPU.

Detectie draait op een verkleind beeld van 320 breed (net zo goedkoop als
vroeger); het gezicht wordt uitgesneden uit het volle camerabeeld, zodat de
herkenner een scherpere uitsnede krijgt. Alle pixelmaten in de configuratie
(min_face_width, near_face_width) gelden voor het detectiebeeld.

Een gezicht dat niet herkend wordt, is pas "iemand anders" als de waarneming
zeker is (doubt). Een gezicht dat half buiten beeld valt, wordt door YuNet vaak nog
gevonden, maar met geschatte punten: de uitsnede klopt dan niet en de score zakt,
ook als jij het bent.
"""

import time

import cv2
import numpy as np

from .config import PROJECT
from .policy import DOUBT_MARGIN

cv2.setNumThreads(1)
cv2.ocl.setUseOpenCL(False)
cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)

DETECT_MODEL = PROJECT / "models/face_detection_yunet_2023mar.onnx"
RECOGNIZE_MODEL = PROJECT / "models/w600k_mbf.onnx"
BODY_MODEL = PROJECT / "models/object_detection_nanodet_2022nov.onnx"
DETECT_WIDTH = 320
CROP_SIZE = 112


class CameraError(Exception):
    pass


class Camera:
    """Houdt de stream open en levert alleen frames die na de aanvraag zijn gemaakt."""

    def __init__(self, config):
        self.config = config
        self.capture = None

    @property
    def is_open(self):
        return self.capture is not None

    def open(self):
        capture = cv2.VideoCapture(
            self.config.camera,
            cv2.CAP_V4L2,
            [
                cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"),
                cv2.CAP_PROP_FRAME_WIDTH, self.config.width,
                cv2.CAP_PROP_FRAME_HEIGHT, self.config.height,
            ],
        )
        if not capture.isOpened():
            capture.release()
            raise CameraError("kan niet openen (in gebruik of niet aanwezig)")
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 2)
        self.capture = capture
        # De eerste frames zijn te donker: de belichting moet zich instellen.
        end = time.monotonic() + self.config.camera_warmup
        while time.monotonic() < end:
            if not capture.grab():
                self.close()
                raise CameraError("geen beeld tijdens opstarten (in gebruik?)")

    def read(self):
        """Geef een vers frame. De buffer bevat anders beelden van seconden oud."""
        if self.capture is None:
            self.open()
        requested = time.monotonic()
        for _ in range(10):
            if not self.capture.grab():
                break
            # V4L2: tijdstempel van de kernel, op dezelfde klok als monotonic().
            if self.capture.get(cv2.CAP_PROP_POS_MSEC) / 1000 >= requested:
                ok, frame = self.capture.retrieve()
                if ok:
                    return frame
                break
        self.close()
        raise CameraError("geen vers frame ontvangen")

    def next_frame(self):
        """Het volgende frame van de stream (voor de live preview bij het inscannen)."""
        if self.capture is None:
            self.open()
        ok, frame = self.capture.read()
        if not ok:
            self.close()
            raise CameraError("geen beeld meer van de camera")
        return frame

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


def list_cameras():
    """[(pad, naam)] van videoapparaten die beeld leveren (geen metadata-knooppunten)."""
    cameras = []
    base = "/sys/class/video4linux"
    try:
        import os

        names = sorted(os.listdir(base), key=lambda n: (len(n), n))
    except OSError:
        return cameras
    for node in names:
        try:
            with open(f"{base}/{node}/name") as handle:
                name = handle.read().strip()
            with open(f"{base}/{node}/index") as handle:
                index = int(handle.read().strip())
        except (OSError, ValueError):
            continue
        # Index 0 is per fysieke camera het beeldknooppunt; de rest is metadata.
        if index == 0:
            cameras.append((f"/dev/{node}", name.split(":")[0].strip()))
    return cameras


class Faces:
    def __init__(self, config):
        self.config = config
        for model in (DETECT_MODEL, RECOGNIZE_MODEL):
            if not model.exists():
                raise SystemExit(f"model ontbreekt: {model} (draai ./install.sh)")
        self.detector = cv2.FaceDetectorYN.create(
            str(DETECT_MODEL), "", (DETECT_WIDTH, DETECT_WIDTH * 3 // 4), config.detect_threshold
        )
        # Alleen voor alignCrop: dezelfde 5-punts-uitlijning als ArcFace (112x112).
        self.aligner = None
        self.network = cv2.dnn.readNetFromONNX(str(RECOGNIZE_MODEL))
        self.references = np.zeros((0, 512), np.float32)
        self.owners = []  # face-id per referentie

    def set_config(self, config):
        self.config = config
        self.detector.setScoreThreshold(config.detect_threshold)

    def _small(self, frame):
        height, width = frame.shape[:2]
        if width == DETECT_WIDTH:
            return frame, 1.0
        scale = width / DETECT_WIDTH
        size = (DETECT_WIDTH, max(1, round(height / scale)))
        return cv2.resize(frame, size, interpolation=cv2.INTER_AREA), scale

    def detect(self, frame):
        """Alle gezichten als YuNet-rijen in detectiepixels, groot naar klein, en de schaal."""
        small, scale = self._small(frame)
        self.size = (small.shape[1], small.shape[0])  # detectiebeeld (breedte, hoogte)
        self.detector.setInputSize(self.size)
        _, faces = self.detector.detect(small)
        if faces is None:
            return [], scale
        faces = sorted(faces, key=lambda row: row[2] * row[3], reverse=True)
        return faces, scale

    def largest(self, frame):
        """Het grootste gezicht als YuNet-rij (detectiepixels), of None."""
        faces, scale = self.detect(frame)
        self.scale = scale
        if not faces:
            return None
        face = faces[0]
        return face if face[2] >= self.config.min_face_width else None

    def crop(self, frame, face, scale=None):
        """Uitgelijnde 112x112-uitsnede uit het volle frame."""
        scale = getattr(self, "scale", 1.0) if scale is None else scale
        full = np.array(face, np.float32).copy()
        full[:14] *= scale
        return align(frame, full)

    def embed(self, crop):
        blob = cv2.dnn.blobFromImage(crop, 1 / 127.5, (CROP_SIZE, CROP_SIZE),
                                     (127.5, 127.5, 127.5), swapRB=True)
        self.network.setInput(blob)
        vector = self.network.forward().reshape(-1).astype(np.float32)
        return vector / max(float(np.linalg.norm(vector)), 1e-6)

    def score(self, embedding):
        """Hoogste cosine-overeenkomst met de referentiebeelden."""
        if not len(self.references):
            return -1.0
        return float(np.max(self.references @ embedding))

    def best_match(self, embedding):
        """(score, face_id) van de beste referentie."""
        if not len(self.references):
            return -1.0, None
        similarities = self.references @ embedding
        index = int(np.argmax(similarities))
        return float(similarities[index]), self.owners[index]

    def load_references(self, store=None):
        from .store import FaceStore

        store = store or FaceStore()
        vectors, owners = [], []
        for face in store.faces():
            for path in face.samples:
                crop = cv2.imread(str(path))
                if crop is not None and crop.shape[:2] == (CROP_SIZE, CROP_SIZE):
                    vectors.append(self.embed(crop))
                    owners.append(face.id)
        self.references = np.array(vectors, np.float32).reshape(-1, 512)
        self.owners = owners
        return len(owners)


def turned(face):
    """Kijkt dit gezicht opzij, omhoog of omlaag? Uit de 5 YuNet-punten.

    Opzij: de neus ligt niet midden tussen de ogen (gemeten langs de ooglijn, dus
    ook goed bij een scheef hoofd). Omhoog/omlaag: de neus schuift naar de ogen of
    naar de mond. Recht vooruit is de verhouding ongeveer 0,5.
    """
    right_eye, left_eye, nose, right_mouth, left_mouth = np.array(face[4:14], np.float32).reshape(5, 2)
    axis = left_eye - right_eye
    eyes = float(np.linalg.norm(axis))
    if eyes < 1e-3:
        return True
    axis /= eyes
    normal = np.array([-axis[1], axis[0]], np.float32)
    middle = (left_eye + right_eye) / 2
    yaw = float(np.dot(nose - middle, axis)) / eyes
    mouth = float(np.dot((left_mouth + right_mouth) / 2 - middle, normal))
    if mouth < 1e-3:
        return True
    pitch = float(np.dot(nose - middle, normal)) / mouth
    return abs(yaw) > TURNED_YAW or not PITCH_RANGE[0] <= pitch <= PITCH_RANGE[1]


TURNED_YAW = 0.22        # recht vooruit ~0, 30 graden opzij ~0,3
PITCH_RANGE = (0.3, 0.68)  # recht vooruit ~0,5

# Wanneer is een niet-herkend gezicht zeker iemand anders? Detectiepixels (320 breed).
EDGE_MARGIN = 6          # kader en punten minstens zo ver van de rand
SURE_DETECTION = 0.9     # YuNet-score (half afgesneden of bewogen: lager)
SURE_WIDTH = 40          # kleiner: te weinig detail voor een betrouwbare score
SURE_SHARPNESS = 8.0     # Laplaciaan-variantie van de uitsnede (zelfde ondergrens als inscannen)


def doubt(face, score, size, config, sharp=None):
    """Waarom dit niet-herkende gezicht geen zekere vreemde is, of None als het dat wel is.

    face: YuNet-rij (x, y, b, h, 5 punten, score) in detectiepixels; size: (breedte,
    hoogte) van het detectiebeeld; sharp: scherpte van de uitsnede (None: niet gemeten).
    """
    width, height = size
    x, y, w, h = (float(v) for v in face[:4])
    points = np.array(face[4:14], np.float32).reshape(5, 2)
    xs = np.append(points[:, 0], (x, x + w))
    ys = np.append(points[:, 1], (y, y + h))
    if (xs.min() < EDGE_MARGIN or xs.max() > width - EDGE_MARGIN
            or ys.min() < EDGE_MARGIN or ys.max() > height - EDGE_MARGIN):
        return "aan de rand"
    if len(face) > 14 and float(face[14]) < SURE_DETECTION:
        return f"detectie {float(face[14]):.2f}"
    if w < SURE_WIDTH:
        return "klein"
    if turned(face):
        return "weggedraaid"
    if sharp is not None and sharp < SURE_SHARPNESS:
        return "onscherp"
    if score >= config.match_threshold - DOUBT_MARGIN:
        return "twijfelscore"
    return None


class Bodies:
    """Personen in beeld (NanoDet-Plus, COCO-klasse 'persoon'), ook gedeeltelijk:
    alleen schouders, een arm of een achterhoofd. Kost ~0,2 s CPU per beeld en
    draait daarom alleen als je gezicht niet herkend wordt."""

    SIZE = 416
    STRIDES = (8, 16, 32)
    REG_MAX = 7
    MEAN = np.array([103.53, 116.28, 123.675], np.float32)
    STD = np.array([57.375, 57.12, 58.395], np.float32)
    THRESHOLD = 0.4

    def __init__(self):
        if not BODY_MODEL.exists():
            raise FileNotFoundError(f"model ontbreekt: {BODY_MODEL} (draai ./install.sh)")
        self.network = cv2.dnn.readNet(str(BODY_MODEL))
        self.outputs = self.network.getUnconnectedOutLayersNames()
        self.anchors = []
        for stride in self.STRIDES:
            cells = self.SIZE // stride
            x, y = np.meshgrid(np.arange(cells) * stride, np.arange(cells) * stride)
            centre = 0.5 * (stride - 1)
            self.anchors.append(np.column_stack((x.ravel() + centre, y.ravel() + centre)))

    def detect(self, frame):
        """[(x, y, w, h)] in detectiepixels (320 breed, net als de gezichten), groot naar klein."""
        height, width = frame.shape[:2]
        ratio = self.SIZE / max(height, width)
        small = cv2.resize(frame, (round(width * ratio), round(height * ratio)), interpolation=cv2.INTER_AREA)
        canvas = np.zeros((self.SIZE, self.SIZE, 3), np.float32)
        canvas[:small.shape[0], :small.shape[1]] = small
        self.network.setInput(cv2.dnn.blobFromImage((canvas - self.MEAN) / self.STD))
        outputs = self.network.forward(self.outputs)
        boxes, scores = [], []
        to_detect = DETECT_WIDTH / width / ratio
        for stride, classes, distances, anchors in zip(self.STRIDES, outputs[0::2], outputs[1::2], self.anchors):
            person = classes[0][:, 0]
            keep = person >= self.THRESHOLD
            if not keep.any():
                continue
            bins = distances[0][keep].reshape(-1, self.REG_MAX + 1)
            bins = np.exp(bins - bins.max(axis=1, keepdims=True))
            bins /= bins.sum(axis=1, keepdims=True)
            left, top, right, bottom = ((bins @ np.arange(self.REG_MAX + 1)).reshape(-1, 4) * stride).T
            cx, cy = anchors[keep].T
            for box in np.column_stack((cx - left, cy - top, left + right, top + bottom)) * to_detect:
                boxes.append([float(v) for v in box])
            scores.extend(float(v) for v in person[keep])
        kept = cv2.dnn.NMSBoxes(boxes, scores, self.THRESHOLD, 0.6) if boxes else []
        found = [tuple(boxes[i]) for i in np.array(kept, int).ravel()]
        return sorted(found, key=lambda box: box[2] * box[3], reverse=True)


THUMB_SIZE = (64, 48)
BODY_CACHE_TIME = 3.0    # zo lang na NanoDet mag de uitkomst hergebruikt worden
BODY_CACHE_DIFF = 5.0    # gemiddeld grijsverschil (0-255) dat nog "zelfde beeld" is


def thumbnail(frame):
    """Klein grijs plaatje om beelden goedkoop te vergelijken, of None."""
    if not isinstance(frame, np.ndarray) or frame.ndim < 2 or not frame.size:
        return None
    small = cv2.resize(frame, THUMB_SIZE, interpolation=cv2.INTER_AREA)
    if small.ndim == 3:
        small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return small.astype(np.int16)


class BodyCache:
    """Het laatst gevonden lichaam, met een miniatuur van dat beeld.

    Is het beeld sindsdien nauwelijks veranderd, dan zit je er nog net zo en hoeft
    NanoDet (~0,2 s) niet opnieuw. Alleen binnen BODY_CACHE_TIME na de echte detectie
    (vergeleken met het beeld van toen, dus langzaam verschuiven telt op) en alleen
    binnen hetzelfde spoor: een geëindigd spoor komt hiermee nooit terug.
    """

    def __init__(self):
        self.clear()

    def clear(self):
        self.thumb = self.box = self.at = self.track = None

    def put(self, thumb, box, now, track):
        if thumb is None or box is None:
            self.clear()
            return
        self.thumb, self.box, self.at, self.track = thumb, box, now, track

    def get(self, thumb, now, track):
        """Het bewaarde lichaam als het nog geldt, anders None."""
        if self.box is None or thumb is None or track != self.track:
            return None
        if not 0 <= now - self.at <= BODY_CACHE_TIME or thumb.shape != self.thumb.shape:
            return None
        if float(np.mean(np.abs(thumb - self.thumb))) >= BODY_CACHE_DIFF:
            return None
        return self.box


# ArcFace-referentiepunten voor een uitsnede van 112x112.
ARCFACE_POINTS = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
     [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)


def align(frame, face):
    """Gelijkvormigheidstransformatie van de 5 YuNet-punten naar de ArcFace-punten."""
    points = np.array(face[4:14], np.float32).reshape(5, 2)
    matrix, _ = cv2.estimateAffinePartial2D(points, ARCFACE_POINTS, method=cv2.LMEDS)
    if matrix is None:
        raise ValueError("uitlijnen mislukt")
    return cv2.warpAffine(frame, matrix, (CROP_SIZE, CROP_SIZE), borderValue=0)


def sharpness(crop):
    """Variantie van de Laplaciaan: laag bij bewegingsonscherpte."""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def brightness(frame, face, scale):
    x, y, w, h = (np.array(face[:4]) * scale).astype(int)
    x, y = max(x, 0), max(y, 0)
    region = frame[y:y + max(h, 1), x:x + max(w, 1)]
    if region.size == 0:
        return 0.0
    return float(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).mean())
