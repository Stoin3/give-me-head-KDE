"""Configuratie: kcfg-schema, KConfig-bestand en migratie van de oude TOML."""

import tempfile
import unittest
from dataclasses import fields
from pathlib import Path
from unittest import mock

from gmh import config as configuration
from gmh.config import Config, camel, load, schema, snake


class SchemaTest(unittest.TestCase):
    def test_every_option_is_in_the_schema_with_the_same_default(self):
        entries = schema()
        defaults = Config()
        for field in fields(Config):
            with self.subTest(field.name):
                self.assertIn(field.name, entries, "ontbreekt in data/gmh.kcfg")
                kind, default, _low, _high = entries[field.name]
                expected = getattr(defaults, field.name)
                self.assertEqual(configuration.parse_value(field.type, default), expected)
                self.assertEqual(kind, {bool: "Bool", int: "Int", float: "Double", str: "String"}[field.type])
        self.assertEqual(set(entries), {f.name for f in fields(Config)})

    def test_defaults_are_within_bounds(self):
        for name, (kind, default, low, high) in schema().items():
            if kind in ("Int", "Double"):
                with self.subTest(name):
                    if low is not None:
                        self.assertGreaterEqual(float(default), float(low))
                    if high is not None:
                        self.assertLessEqual(float(default), float(high))

    def test_names_round_trip(self):
        for field in fields(Config):
            self.assertEqual(snake(camel(field.name)), field.name)


class LoadTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "gmhrc"

    def load(self, text):
        self.path.write_text(text)
        with self.assertLogs("gmh", "WARNING") if "#warn" in text else _quiet():
            return load(self.path)

    def test_reads_kconfig_values(self):
        config = self.load("[General]\nSoftLock=true\nSoftLockTimeout=90\nNoFaceLockAfter=4.5\n"
                           "Camera=/dev/video2\n[Other]\nSoftLock=false\n")
        self.assertTrue(config.soft_lock)
        self.assertEqual(config.soft_lock_timeout, 90.0)
        self.assertEqual(config.no_face_lock_after, 4.5)
        self.assertEqual(config.camera, "/dev/video2")

    def test_out_of_range_is_clamped_not_fatal(self):
        config = self.load("#warn\n[General]\nSoftLockTimeout=2\nSoftUnlockHits=1\n")
        self.assertEqual(config.soft_lock_timeout, 5.0)
        self.assertEqual(config.soft_unlock_hits, 2)

    def test_garbage_and_unknown_keys_are_ignored(self):
        config = self.load("#warn\n[General]\nSoftLock=misschien\nFoo=1\nOverlayStyle=paars\n")
        self.assertFalse(config.soft_lock)
        self.assertEqual(config.overlay_style, "blur")

    def test_missing_file_gives_defaults(self):
        self.assertEqual(load(self.path), Config())

    def test_old_toml_is_migrated_once(self):
        old = self.path.with_name("config.toml")
        old.write_text("soft_lock = true\nsoft_lock_timeout = 120\nwidth = 320\nmatch_threshold = 0.4\n")
        with mock.patch.object(configuration, "OLD_CONFIG_PATH", old), \
                mock.patch.object(configuration, "CONFIG_PATH", self.path), _quiet():
            config = load(self.path)
        self.assertTrue(config.soft_lock)
        self.assertEqual(config.soft_lock_timeout, 120.0)
        # Camera-resolutie en drempel horen bij het oude model.
        self.assertEqual(config.width, 640)
        self.assertEqual(config.match_threshold, Config().match_threshold)
        self.assertIn("SoftLock=true", self.path.read_text())


class LegacyMigrationTest(unittest.TestCase):
    """Van voor de naamswijziging: facelockrc en ~/.local/share/facelock."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_moves_config_and_faces_once(self):
        legacy_config = self.root / "facelockrc"
        legacy_config.write_text("[General]\nNoFaceLockAfter=9\n")
        legacy_data = self.root / "facelock"
        (legacy_data / "faces/0123abcd").mkdir(parents=True)
        new_config, new_data = self.root / "gmhrc", self.root / "share/gmh"
        configuration.migrate_legacy(new_config, legacy_config, new_data, legacy_data)
        self.assertIn("NoFaceLockAfter=9", new_config.read_text())
        self.assertTrue((new_data / "faces/0123abcd").is_dir())
        self.assertFalse(legacy_data.exists())

    def test_never_overwrites_new_files(self):
        legacy_config = self.root / "facelockrc"
        legacy_config.write_text("[General]\nNoFaceLockAfter=9\n")
        new_config = self.root / "gmhrc"
        new_config.write_text("[General]\nNoFaceLockAfter=4\n")
        configuration.migrate_legacy(new_config, legacy_config, self.root / "gmh", self.root / "nope")
        self.assertIn("NoFaceLockAfter=4", new_config.read_text())


class _quiet:
    def __enter__(self):
        self.patch = mock.patch.object(configuration.log, "disabled", True)
        self.patch.start()

    def __exit__(self, *_):
        self.patch.stop()


if __name__ == "__main__":
    unittest.main()
