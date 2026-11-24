"""Tests for declarative action validation and private-file initialization."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from commdeck.action_config import (
    load_action_config,
)
from commdeck.configuration import (
    ConfigurationError, initialize_config_directory,
)
from commdeck.keyboard_keys import virtual_keys_for_action
from commdeck.commands import load_command_config
from commdeck.command_map import build_command_lines
from commdeck.flight import FlightRuntime
from commdeck.quick_actions import QuickActionRunner
from commdeck.taskbar_map import WindowInfo


DEFAULTS = Path(__file__).resolve().parents[1] / "config/actions.toml"


class ActionConfigTests(unittest.TestCase):
    def test_new_toml_action_reaches_command_map_and_flight_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            actions_path = Path(directory) / "actions.toml"
            commands_path = Path(directory) / "commands.toml"
            actions_path.write_text('''
[applications.editor]
installed_name = "Editor"
process = "notepad"
title_contains = "Notes"
[actions.editor_find]
application = "editor"
steps = [{ keys = ["CTRL", "F"] }]
[actions.help_site]
browser = "edge"
url = "https://example.org/help"
''', encoding="utf-8")
            commands_path.write_text('''version = 5
[liftoff]
shortcut = "RIGHT SHIFT"
[[commands]]
command = "EF"
name = "Find in editor"
operation = "action"
target = "editor_find"
''', encoding="utf-8")
            config = load_action_config(actions_path)
            commands = load_command_config(
                commands_path, action_config=config,
            )
            self.assertEqual(commands.command_bindings["EF"], "editor_find")
            self.assertEqual(build_command_lines(commands)[0].operation, "Action")
            desktop = mock.Mock()
            desktop.top_level_windows.return_value = [
                WindowInfo(42, "Notes", "notepad"),
            ]
            desktop.foreground_window.return_value = 42
            scheduled = []
            runtime = object.__new__(FlightRuntime)
            runtime._action_config = config
            runtime._quick_actions = QuickActionRunner(
                desktop, lambda delay, callback: scheduled.append(callback),
                config=config,
            )
            runtime._run_command("editor_find")
            scheduled.pop(0)()
            desktop.send_shortcut.assert_called_once_with(("CTRL", "F"))
            self.assertFalse(runtime._command_pending)
            runtime._run_command("help_site")
            desktop.open_edge_url.assert_called_once_with("https://example.org/help")
            # The command-file cache must not bypass changed action references.
            actions_path.write_text("[actions]\n", encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                load_command_config(
                    commands_path, action_config=load_action_config(actions_path),
                )

    def test_rejects_builtin_target_collision(self) -> None:
        config = self.load_changed("[actions.google]", "[actions.applications]")
        with self.assertRaisesRegex(ConfigurationError, "conflict"):
            load_command_config(action_config=config)

    def load_changed(self, old: str, new: str):
        source = DEFAULTS.read_text(encoding="utf-8")
        self.assertIn(old, source)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "actions.toml"
            path.write_text(source.replace(old, new, 1), encoding="utf-8")
            return load_action_config(path)

    def test_defaults_cover_every_approved_command_target(self) -> None:
        config = load_action_config(DEFAULTS)
        self.assertEqual(len(config.actions), 10)
        action = config.actions["chatgpt_inbox_dictation"]
        self.assertEqual(action.steps[0].wait_after_ms, 3000)
        self.assertEqual(
            [step.keys for step in action.steps[1:]],
            [("TAB",), ("TAB",), ("ENTER",)],
        )
        self.assertEqual(action.timeout_ms, 5000)
        self.assertEqual(config.actions["copilot_web_dictation"].focus_wait_ms, 1000)

    def test_key_translation_supports_keys_beyond_default_actions(self) -> None:
        self.assertEqual(virtual_keys_for_action(("CTRL", "ALT", "K")),
                         (0x11, 0x12, 0x4B))

    def test_per_action_and_per_step_overrides(self) -> None:
        config = self.load_changed(
            '[actions.ticktick_new]\napplication = "ticktick"',
            '[actions.ticktick_new]\napplication = "ticktick"\n'
            'step_wait_ms = 350\ntimeout_ms = 7000\nfocus_wait_ms = 250',
        )
        action = config.actions["ticktick_new"]
        self.assertEqual([step.wait_after_ms for step in action.steps], [350] * 3)
        self.assertEqual((action.timeout_ms, action.focus_wait_ms), (7000, 250))

    def test_rejects_unsafe_or_mistyped_configuration(self) -> None:
        cases = [
            ('timeout_ms = 5000', 'timeout_ms = true'),
            ('timeout_ms = 5000', 'timeout_ms = 30001'),
            ('focus_wait_ms = 150', 'focus_wait_ms = 0'),
            ('step_wait_ms = 200', 'step_wait_ms = -1'),
            ('step_wait_ms = 200', 'step_wait_ms = 1.5'),
            ('step_wait_ms = 200', 'step_wait_ms = "200"'),
            ('step_wait_ms = 200', 'step_wait_ms = 3000'),
            ('title_contains = "TickTick"', 'title_contains = ""'),
            ('application = "ticktick"', 'application = "missing"'),
            ('keys = ["G"]', 'keys = ["WIN", "R"]'),
            ('keys = ["G"]', 'keys = ["G", "I"]'),
            ('keys = ["G"]', 'keys = ["CTRL", "CTRL", "G"]'),
            ('keys = ["G"]', 'keys = ["CTRL"]'),
            ('keys = ["G"]', 'keys = []'),
            ('keys = ["G"]', 'keys = [1]'),
            ('keys = ["G"]', 'keys = "G"'),
            ('wait_after_ms = 3000', 'wait_after_ms = false'),
            ('browser = "edge"', 'browser = "shell"'),
            ('https://www.google.com/', 'https://['),
            ('https://www.google.com/', 'http://example.org/'),
            ('https://www.google.com/', 'https://user:secret@example.org/'),
            ('https://www.google.com/', 'https://example.org:99999/'),
            ('https://www.google.com/', 'https://example.org/a b'),
            ('[actions.google]', '[actions."invalid-name"]'),
            ('edge_profile = "Default"', 'edge_profile = "../Other"'),
            ('edge_app_id = "cadlkienfkclaiaibeoongdcgmdikeeg"',
             'edge_app_id = "invalid"'),
            ('edge_profile = "Default"', 'app_id = "other!App"'),
            ('app_id = "ticktick.com-7D75CB3F_k6295w85s2cwe!App"',
             'app_id = "C:/anything.exe"'),
            ('[actions.google]', '[actions.google]\ncommand = "anything"'),
            ('[applications.chatgpt]', '[applications.chatgpt]\npath = "anything"'),
        ]
        for old, new in cases:
            with self.subTest(new=new), self.assertRaises(ConfigurationError):
                self.load_changed(old, new)

    def test_rejects_missing_action_and_excessive_steps(self) -> None:
        config = self.load_changed(
            '[actions.google_ai]\nurl = "https://www.google.com/ai"\nbrowser = "edge"',
            '',
        )
        self.assertNotIn("google_ai", config.actions)
        with self.assertRaises(ConfigurationError):
            self.load_changed(
                'steps = [{ keys = ["G"] }, { keys = ["I"] }, { keys = ["N"] }]',
                'steps = [' + ', '.join(['{ keys = ["N"] }'] * 17) + ']',
            )

    def test_errors_are_configuration_errors_for_missing_and_malformed_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "actions.toml"
            with self.assertRaises(ConfigurationError):
                load_action_config(path)
            path.write_text("[broken", encoding="utf-8")
            with self.assertRaises(ConfigurationError):
                load_action_config(path)

    def test_default_path_uses_private_configuration(self) -> None:
        with mock.patch("commdeck.action_config.config_path", return_value=DEFAULTS) as resolve:
            load_action_config()
        resolve.assert_called_once_with("actions.toml")

    def test_initialization_copies_missing_actions_and_preserves_edits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "private"
            initialize_config_directory(DEFAULTS.parent, destination)
            path = destination / "actions.toml"
            self.assertEqual(path.read_bytes(), DEFAULTS.read_bytes())
            path.write_text("# Private settings", encoding="utf-8")
            initialize_config_directory(DEFAULTS.parent, destination)
            self.assertEqual(path.read_text(encoding="utf-8"), "# Private settings")


if __name__ == "__main__":
    unittest.main()
