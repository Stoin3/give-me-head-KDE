"""Configuratie in KDE-formaat: ~/.config/gmhrc, groep [General].

De Systeeminstellingen-module schrijft dit bestand (via KConfigXT) en vraagt de
dienst daarna over D-Bus om het opnieuw te lezen. De grenzen komen uit
data/gmh.kcfg, hetzelfde schema dat de module gebruikt. Een ongeldige waarde
laat de dienst niet stoppen (dan zou er niets meer bewaakt worden): hij wordt
begrensd en er komt een waarschuwing in de log.
"""

import logging
import os
import re
import tomllib
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, fields
from pathlib import Path

log = logging.getLogger("gmh")

PROJECT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT / "data/gmh.kcfg"
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
CONFIG_PATH = CONFIG_HOME / "gmhrc"
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
FACES_DIR = DATA_HOME / "gmh/faces"
# Van voor de naamswijziging (FaceID/facelock): wordt eenmalig overgenomen.
LEGACY_CONFIG_PATH = CONFIG_HOME / "facelockrc"
LEGACY_DATA_DIR = DATA_HOME / "facelock"
OLD_CONFIG_PATH = CONFIG_HOME / "facelock/config.toml"
GROUP = "General"
OVERLAY_STYLES = ("blur", "opaque")
LOG_LEVELS = ("INFO", "DEBUG")


@dataclass
class Config:
    enabled: bool = True
    # Controle-intervallen (seconden)
    active_interval: float = 5.0
    idle_interval: float = 1.0
    idle_after: float = 3.0
    no_face_interval: float = 0.5
    unknown_interval: float = 0.8
    reverify_interval: float = 5.0
    # Locken
    no_face_lock_after: float = 5.0
    lock_on_unknown: bool = True
    unknown_misses_to_lock: int = 2
    min_miss_spacing: float = 0.4
    unlock_grace: float = 5.0
    # Blijf ontgrendeld zolang je in beeld bent (weggedraaid gezicht of lichaam)
    stay_while_in_view: bool = True
    in_view_max_time: float = 600.0
    lock_retry: float = 3.0
    locked_poll: float = 30.0
    # Zachte lock ("eerst vervagen", standaard uit)
    soft_lock: bool = False
    soft_lock_timeout: float = 60.0
    soft_unlock_hits: int = 2
    near_face_width: int = 45
    unknown_lock_after: float = 2.0
    overlay_style: str = "blur"
    overlay_tint: float = 0.55
    overlay_fade: float = 0.8
    # Waarschuwingsrand: rood knipperende rand met aftelklok zolang je uit beeld bent
    warning_border: bool = False
    warning_delay: float = 1.0
    # Herkenning. Pixelmaten gelden voor het detectiebeeld (320 breed).
    detect_threshold: float = 0.8
    match_threshold: float = 0.36
    min_face_width: int = 30
    jump_distance: float = 0.5
    jump_scale: float = 1.5
    # Camera
    camera: str = "/dev/video0"
    width: int = 640
    height: int = 480
    camera_warmup: float = 0.8
    camera_retry: float = 5.0
    # Logging: "INFO" of "DEBUG" (DEBUG logt elke controle)
    log_level: str = "INFO"


def snake(name):
    """KConfigXT-naam naar Python-naam: NoFaceLockAfter -> no_face_lock_after."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def camel(name):
    return "".join(part.capitalize() for part in name.split("_"))


def schema(path=SCHEMA_PATH):
    """{python_naam: (type, standaard, min, max)} uit het kcfg-bestand."""
    namespace = "{http://www.kde.org/standards/kcfg/1.0}"
    entries = {}
    for entry in ElementTree.parse(path).getroot().iter(f"{namespace}entry"):

        def text(tag, entry=entry):
            node = entry.find(f"{namespace}{tag}")
            return None if node is None else node.text

        entries[snake(entry.get("name"))] = (
            entry.get("type"), text("default"), text("min"), text("max"))
    return entries


def parse_value(kind, raw):
    if kind is bool:
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
        raise ValueError(f"geen ja/nee: {raw!r}")
    if kind is int:
        return int(float(raw))
    if kind is float:
        return float(raw)
    return raw.replace("\\s", " ").replace("\\t", "\t").replace("\\n", "\n").replace("\\\\", "\\")


def format_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def read_group(path, group=GROUP):
    """Eén groep uit een KConfig-bestand. Sleutels met [$..]-vlaggen worden ontdaan daarvan."""
    values, current = {}, None
    for line in Path(path).read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            continue
        if current == group and "=" in line:
            key, value = line.split("=", 1)
            values[re.sub(r"\[.*\]$", "", key.strip())] = value
    return values


def migrate_legacy(config_path=CONFIG_PATH, legacy_config=LEGACY_CONFIG_PATH,
                   data_dir=FACES_DIR.parent, legacy_data=LEGACY_DATA_DIR):
    """Eenmalig: instellingen en gezichten van 'facelock' overnemen naar 'gmh'."""
    try:
        if not Path(config_path).exists() and Path(legacy_config).is_file():
            write_atomic(config_path, Path(legacy_config).read_text(errors="replace"))
            log.info("instellingen overgenomen van %s", legacy_config)
        if not Path(data_dir).exists() and Path(legacy_data).is_dir():
            Path(data_dir).parent.mkdir(parents=True, exist_ok=True)
            os.rename(legacy_data, data_dir)
            log.info("gezichten verplaatst van %s naar %s", legacy_data, data_dir)
    except OSError as error:
        log.warning("oude gegevens van facelock niet over te nemen: %s", error)


def load(path=CONFIG_PATH, schema_path=SCHEMA_PATH):
    if path == CONFIG_PATH:
        migrate_legacy()
    if not Path(path).exists() and OLD_CONFIG_PATH.exists() and path == CONFIG_PATH:
        migrate_toml(OLD_CONFIG_PATH, path)
    config = Config()
    if not Path(path).exists():
        return config
    limits = schema(schema_path) if Path(schema_path).exists() else {}
    types = {f.name: f.type for f in fields(Config)}
    for key, raw in read_group(path).items():
        name = snake(key)
        if name not in types:
            log.warning("%s: onbekende optie '%s' genegeerd", path, key)
            continue
        try:
            value = parse_value(types[name], raw)
        except ValueError:
            log.warning("%s: '%s' heeft een ongeldige waarde (%r), standaard gebruikt", path, key, raw)
            continue
        _kind, _default, low, high = limits.get(name, (None, None, None, None))
        if types[name] in (int, float):
            bounded = value
            if low is not None:
                bounded = max(bounded, types[name](float(low)))
            if high is not None:
                bounded = min(bounded, types[name](float(high)))
            if bounded != value:
                log.warning("%s: '%s' = %s valt buiten %s-%s, %s gebruikt", path, key, value, low, high, bounded)
                value = bounded
        setattr(config, name, value)
    if config.overlay_style not in OVERLAY_STYLES:
        log.warning("%s: OverlayStyle moet blur of opaque zijn, blur gebruikt", path)
        config.overlay_style = "blur"
    if config.log_level.upper() not in LOG_LEVELS:
        config.log_level = "INFO"
    return config


def migrate_toml(old, new):
    """Eenmalig: waarden uit de oude config.toml die afwijken van de standaard overnemen.

    Breedte, hoogte en drempel horen bij de oude camera-instelling en het oude model
    en worden bewust niet overgenomen.
    """
    try:
        with open(old, "rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        log.warning("oude configuratie %s niet te lezen: %s", old, error)
        return
    defaults = Config()
    skip = {"width", "height", "match_threshold"}
    lines = [f"[{GROUP}]"]
    for key, value in data.items():
        if key in skip or not hasattr(defaults, key) or getattr(defaults, key) == value:
            continue
        lines.append(f"{camel(key)}={format_value(value)}")
    write_atomic(new, "\n".join(lines) + "\n")
    log.info("configuratie overgenomen van %s naar %s", old, new)


def write_atomic(path, text):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text)
    os.replace(temporary, path)
