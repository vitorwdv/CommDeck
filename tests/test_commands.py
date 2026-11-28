"""Tests for declarative Deck commands and the Liftoff shortcut."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from commdeck.action_config import load_action_config
from commdeck.commands import (
    load_command_config,
    virtual_key_for_shortcut,
    virtual_keys_for_shortcut,
)
from commdeck.configuration import ConfigurationError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _config_text(
    *commands: str,
    liftoff: str = "]",
    version: int = 5,
) -> str:
    command_tables = "\n".join(commands)
    return f'''version = {version}
[liftoff]
shortcut = "{liftoff}"
{command_tables}
'''


class CommandConfigTests(unittest.TestCase):
    def test_project_config_contains_current_commands_and_liftoff(self) -> None:
        config = load_command_config(
            PROJECT_ROOT / "config" / "commands.toml",
            action_config=load_action_config(PROJECT_ROOT / "config/actions.toml"),
        )

        self.assertEqual(config.liftoff.shortcut, "RIGHT SHIFT")
        self.assertEqual(config.liftoff_shortcut, "RIGHT SHIFT")
        self.assertEqual(config.liftoff_virtual_keys, (0xA1,))
        self.assertNotIn("RIGHT SHIFT", config.command_bindings)
        self.assertEqual(config.command_bindings["A"], "applications")
        self.assertEqual(config.command_bindings["THEME"], "theme")
        self.assertEqual(config.command_bindings["CM"], "command_map")
        self.assertEqual(config.command_bindings["C"], "chatgpt_web")
        self.assertEqual(config.command_bindings["CD"], "chatgpt_dictation")
        self.assertEqual(config.command_bindings["CI"], "chatgpt_inbox")
        self.assertEqual(config.command_bindings["CID"], "chatgpt_inbox_dictation")
        self.assertEqual(config.command_bindings["G"], "google")
        self.assertEqual(config.command_bindings["GAI"], "google_ai")
        self.assertEqual(config.command_bindings["COP"], "copilot_web")
        self.assertEqual(
            config.command_bindings["COPD"],
            "copilot_web_dictation",
        )
        self.assertEqual(config.command_bindings["TI"], "ticktick_new")
        self.assertEqual(config.command_bindings["TS"], "ticktick_search")
        self.assertNotIn("T", config.command_bindings)
        self.assertEqual(config.command_bindings["M"], "microphone")
        self.assertEqual(config.command_bindings["S"], "sound")
        self.assertEqual(config.command_bindings["CLOSE"], "exit_flight")
        self.assertEqual(config.command_bindings["RESTART"], "restart_flight")
        self.assertEqual(config.command_bindings["AWAKE"], "keep_awake")
        self.assertEqual(config.command_bindings["ACTIVE"], "keep_active")
        self.assertEqual(config.command_bindings["TBN"], "taskbar_numbers")
        self.assertEqual(config.command_bindings["STARTUP"], "windows_startup")
        self.assertEqual(config.command_bindings["WSSTARTUP"], "workspace_startup")
        self.assertEqual(
            next(
                item.operation
                for item in config.commands
                if item.target == "exit_flight"
            ),
            "service",
        )
        theme = next(item for item in config.commands if item.target == "theme")
        self.assertEqual(theme.name, "Theme")
        google = next(item for item in config.commands if item.target == "google")
        self.assertEqual(google.operation, "action")
        self.assertTrue(all(command.enabled for command in config.commands))
        self.assertEqual(
            [command.command for command in config.commands[:4]],
            ["C", "CD", "CI", "CID"],
        )
        self.assertEqual(config.commands[-1].command, "CLOSE")

    def test_maps_supported_physical_key_names(self) -> None:
        self.assertEqual(virtual_key_for_shortcut("right shift"), 0xA1)
        self.assertEqual(virtual_key_for_shortcut("LEFT_CTRL"), 0xA2)
        self.assertEqual(virtual_key_for_shortcut("F12"), 0x7B)
        self.assertEqual(virtual_key_for_shortcut("a"), 0x41)
        self.assertIsNone(virtual_key_for_shortcut("two keys"))

    def test_maps_punctuation_keypad_media_and_windows_keys(self) -> None:
        self.assertEqual(virtual_key_for_shortcut("]"), 0xDC)
        self.assertEqual(virtual_key_for_shortcut("right bracket"), 0xDC)
        self.assertEqual(virtual_key_for_shortcut("["), 0xDD)
        self.assertEqual(virtual_key_for_shortcut("/"), 0xC1)
        self.assertEqual(virtual_key_for_shortcut("ç"), 0xBA)
        self.assertEqual(virtual_key_for_shortcut("NUMPAD 7"), 0x67)
        self.assertEqual(virtual_key_for_shortcut("volume_up"), 0xAF)
        self.assertEqual(virtual_key_for_shortcut("LEFT WIN"), 0x5B)
        self.assertEqual(virtual_key_for_shortcut("WIN"), 0x5B)

    def test_maps_bounded_liftoff_chords(self) -> None:
        self.assertEqual(virtual_keys_for_shortcut("ctrl+space"), (0x11, 0x20))
        self.assertEqual(virtual_keys_for_shortcut("CTRL + ]"), (0x11, 0xDC))
        self.assertEqual(virtual_keys_for_shortcut("?"), (0x10, 0xC1))
        self.assertEqual(virtual_keys_for_shortcut("+"), (0x10, 0xBB))
        self.assertIsNone(virtual_keys_for_shortcut("CTRL+CONTROL"))
        self.assertIsNone(virtual_keys_for_shortcut("CTRL+"))
        self.assertIsNone(virtual_keys_for_shortcut("A+B+C+D+E+F"))

    def test_rejects_unknown_schema_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "A"
name = "Applications"
operation = "module"
target = "applications"''', version=4),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ConfigurationError, "incompatible; replace it with the current"
            ):
                load_command_config(path)

    def test_rejects_unsupported_liftoff_shortcut(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text(liftoff="two keys"), encoding="utf-8"
            )
            with self.assertRaisesRegex(
                ConfigurationError, "Unsupported Liftoff shortcut"
            ):
                load_command_config(path)

    def test_accepts_liftoff_chord_in_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text(
                    '''[[commands]]
command = "A"
name = "Applications"
operation = "module"
target = "applications"''',
                    liftoff="CTRL+]",
                ),
                encoding="utf-8",
            )
            config = load_command_config(path)

        self.assertEqual(config.liftoff_shortcut, "CTRL+]")
        self.assertEqual(config.liftoff_virtual_keys, (0x11, 0xDC))

    def test_normalizes_custom_command_and_preserves_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "  launch  "
name = "Applications"
operation = "module"
target = "applications"'''),
                encoding="utf-8",
            )
            config = load_command_config(path)

        self.assertEqual(config.command_bindings, {"LAUNCH": "applications"})
        self.assertEqual(config.commands[0].name, "Applications")
        self.assertEqual(config.commands[0].operation, "module")
        self.assertTrue(config.commands[0].enabled)

    def test_disabled_command_is_valid_but_not_active(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text(
                    '''[[commands]]
command = "A"
name = "Applications"
operation = "module"
target = "applications"
enabled = true''',
                    '''[[commands]]
command = "F"
name = "Files"
operation = "module"
target = "files"
enabled = false''',
                ),
                encoding="utf-8",
            )
            config = load_command_config(path)

        self.assertEqual(len(config.commands), 2)
        self.assertEqual(config.command_bindings, {"A": "applications"})
        self.assertEqual(config.names, {"applications": "Applications"})
        self.assertEqual(
            [command.command for command in config.active_commands], ["A"]
        )

    def test_rejects_non_boolean_enabled_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "A"
name = "Applications"
operation = "module"
target = "applications"
enabled = "yes"'''),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ConfigurationError, "boolean 'enabled'"):
                load_command_config(path)

    def test_start_enabled_selects_session_service(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "AWAKE"
name = "Keep Awake"
operation = "service"
target = "keep_awake"
enabled = true
start_enabled = true'''),
                encoding="utf-8",
            )
            config = load_command_config(path)

        self.assertEqual(config.start_enabled_services, ("keep_awake",))
        self.assertTrue(config.commands[0].start_enabled)

    def test_start_enabled_defaults_false(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "ACTIVE"
name = "Keep Active"
operation = "service"
target = "keep_active"'''),
                encoding="utf-8",
            )
            config = load_command_config(path)

        self.assertEqual(config.start_enabled_services, ())
        self.assertFalse(config.commands[0].start_enabled)

    def test_rejects_start_enabled_for_non_session_service(self) -> None:
        for operation, target in (
            ("module", "applications"),
            ("service", "windows_startup"),
            ("service", "microphone"),
            ("service", "sound"),
            ("service", "exit_flight"),
        ):
            with self.subTest(target=target):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "commands.toml"
                    path.write_text(
                        _config_text(f'''[[commands]]
command = "X"
name = "Invalid"
operation = "{operation}"
target = "{target}"
start_enabled = false'''),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        ConfigurationError, "cannot use 'start_enabled'"
                    ):
                        load_command_config(path)

    def test_rejects_start_enabled_when_command_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "AWAKE"
name = "Keep Awake"
operation = "service"
target = "keep_awake"
enabled = false
start_enabled = true'''),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ConfigurationError, "cannot start when disabled"
            ):
                load_command_config(path)

    def test_rejects_non_boolean_start_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "ACTIVE"
name = "Keep Active"
operation = "service"
target = "keep_active"
start_enabled = "yes"'''),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ConfigurationError, "boolean 'start_enabled'"
            ):
                load_command_config(path)

    def test_rejects_duplicate_commands(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text(
                    '''[[commands]]
command = "x"
name = "First"
operation = "module"
target = "applications"''',
                    '''[[commands]]
command = "X"
name = "Second"
operation = "module"
target = "files"''',
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ConfigurationError, "Duplicate command"):
                load_command_config(path)

    def test_rejects_executable_operation_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "commands.toml"
            path.write_text(
                _config_text('''[[commands]]
command = "X"
name = "Unsafe"
operation = "run_python"
target = "print('no')"'''),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ConfigurationError, "unsupported operation"):
                load_command_config(path)


if __name__ == "__main__":
    unittest.main()
