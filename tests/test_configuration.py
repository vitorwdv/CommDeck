"""Tests for private configuration initialization."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from commdeck.configuration import (
    ConfigurationError,
    initialize_config_directory,
)


class ConfigurationInitializationTests(unittest.TestCase):
    def test_copies_every_default_toml_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "defaults"
            destination = root / "state" / "config"
            defaults.mkdir()
            (defaults / "commands.toml").write_text(
                "version = 1\n", encoding="utf-8"
            )
            (defaults / "themes.toml").write_text(
                "active = 'dark'\n", encoding="utf-8"
            )

            initialized = initialize_config_directory(defaults, destination)

            self.assertEqual(initialized, destination)
            self.assertEqual(
                (destination / "commands.toml").read_text(encoding="utf-8"),
                "version = 1\n",
            )
            self.assertEqual(
                (destination / "themes.toml").read_text(encoding="utf-8"),
                "active = 'dark'\n",
            )

    def test_preserves_existing_private_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            defaults = root / "defaults"
            destination = root / "state" / "config"
            defaults.mkdir()
            destination.mkdir(parents=True)
            (defaults / "themes.toml").write_text(
                "active = 'default'\n", encoding="utf-8"
            )
            private = destination / "themes.toml"
            private.write_text("active = 'personal'\n", encoding="utf-8")

            initialize_config_directory(defaults, destination)

            self.assertEqual(
                private.read_text(encoding="utf-8"),
                "active = 'personal'\n",
            )

    def test_rejects_a_missing_default_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(
                ConfigurationError, "No default TOML configuration"
            ):
                initialize_config_directory(
                    root / "missing", root / "state" / "config"
                )


if __name__ == "__main__":
    unittest.main()
