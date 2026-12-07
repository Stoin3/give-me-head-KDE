"""Opslag van gezichten: per gezicht een map met uitsneden van 112x112 en meta.json.

    ~/.local/share/facelock/faces/            700
        3fa9c2d1/                              700
            meta.json   {"name": ..., "created": ...}   600
            0001.png ...                       400 (alleen lezen)

Beelden uit de oude, platte indeling worden bij de eerste keer verhuisd naar één
gezicht. Andere bestanden dan deze worden nooit aangemaakt.
"""

import json
import os
import pwd
import re
import secrets
import shutil
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from .config import FACES_DIR

ID_PATTERN = re.compile(r"^[0-9a-f]{8}$")


@dataclass
class Face:
    id: str
    name: str
    created: float
    samples: list = field(default_factory=list)

    @property
    def thumbnail(self):
        # Opnamen worden in volgorde van kwaliteit opgeslagen: 0001 is recht van voren.
        return str(self.samples[0]) if self.samples else ""

    def to_json(self):
        return {"id": self.id, "name": self.name, "created": int(self.created),
                "samples": len(self.samples), "thumbnail": self.thumbnail}


def default_name():
    """De volledige naam van de gebruiker, zoals Plasma die ook toont."""
    try:
        gecos = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except KeyError:
        gecos = ""
    return gecos or "Mijn gezicht"


class FaceStore:
    def __init__(self, root=FACES_DIR):
        self.root = Path(root)

    # --- veiligheid ---

    def _check_owner(self, path):
        info = path.stat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError(f"{path} moet van jou zijn met rechten 700")

    def ensure(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.root.parent.chmod(0o700)
        self.migrate()

    # --- lezen ---

    def faces(self):
        if not self.root.is_dir():
            return []
        self._check_owner(self.root)
        self.migrate()
        result = []
        for directory in sorted(self.root.iterdir()):
            if not (directory.is_dir() and ID_PATTERN.match(directory.name)):
                continue
            meta = self._read_meta(directory)
            samples = sorted(directory.glob("*.png"))
            result.append(Face(directory.name, meta.get("name") or default_name(),
                               float(meta.get("created", directory.stat().st_mtime)), samples))
        result.sort(key=lambda face: face.created)
        return result

    def get(self, face_id):
        for face in self.faces():
            if face.id == face_id:
                return face
        raise KeyError(face_id)

    def _read_meta(self, directory):
        try:
            return json.loads((directory / "meta.json").read_text())
        except (OSError, ValueError):
            return {}

    # --- schrijven ---

    def _write_meta(self, directory, meta):
        temporary = directory / ".meta.json.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            json.dump(meta, handle, ensure_ascii=False)
        os.replace(temporary, directory / "meta.json")

    def _save_crop(self, directory, name, crop):
        ok, png = cv2.imencode(".png", crop)
        if not ok:
            raise RuntimeError("coderen van het beeld mislukt")
        descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(png.tobytes())

    def create(self, name, crops):
        self.ensure()
        face_id = secrets.token_hex(4)
        directory = self.root / face_id
        # Eerst in een tijdelijke map: een half opgeslagen gezicht telt nooit mee.
        staging = self.root / f".new-{face_id}"
        staging.mkdir(mode=0o700)
        try:
            for number, crop in enumerate(crops, 1):
                self._save_crop(staging, f"{number:04d}.png", crop)
            self._write_meta(staging, {"name": name.strip() or default_name(), "created": time.time()})
            staging.rename(directory)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return face_id

    def add(self, face_id, crops):
        directory = self._directory(face_id)
        start = len(list(directory.glob("*.png")))
        stamp = time.strftime("%Y%m%d%H%M%S")
        for number, crop in enumerate(crops, start + 1):
            self._save_crop(directory, f"{number:04d}-{stamp}.png", crop)

    def rename(self, face_id, name):
        name = " ".join(name.split())[:64]
        if not name:
            raise ValueError("de naam mag niet leeg zijn")
        directory = self._directory(face_id)
        meta = self._read_meta(directory)
        meta["name"] = name
        meta.setdefault("created", directory.stat().st_mtime)
        self._write_meta(directory, meta)

    def remove(self, face_id):
        directory = self._directory(face_id)
        for path in directory.iterdir():
            path.chmod(0o600)
        shutil.rmtree(directory)

    def _directory(self, face_id):
        if not ID_PATTERN.match(face_id or ""):
            raise KeyError(face_id)
        directory = self.root / face_id
        if not directory.is_dir():
            raise KeyError(face_id)
        return directory

    # --- oude indeling ---

    def migrate(self):
        """Losse PNG's direct in faces/ (oude 'facelock enroll') worden één gezicht."""
        if not self.root.is_dir():
            return
        loose = sorted(self.root.glob("*.png"))
        if not loose:
            return
        created = loose[0].stat().st_mtime
        face_id = secrets.token_hex(4)
        directory = self.root / face_id
        directory.mkdir(mode=0o700)
        for number, path in enumerate(loose, 1):
            path.rename(directory / f"{number:04d}.png")
        self._write_meta(directory, {"name": default_name(), "created": created})
