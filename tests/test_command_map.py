"""Tests for Command Map's pure binding presentation."""

from __future__ import annotations

import unittest
from unittest import mock

from commdeck.command_map import (
    CommandMapPanel,
    build_command_lines,
)
from commdeck.commands import Command, CommandConfig, LiftoffShortcut
from commdeck.taskbar_map import TaskbarMapPanel


class CommandLineTests(unittest.TestCase):
    def test_workspace_startup_shows_persisted_service_state(self):
        for enabled in (True, False):
            lines = build_command_lines(
                {"WSSTARTUP": "workspace_startup"},
                service_states={"workspace_startup": enabled},
            )
            self.assertEqual(lines[0].operation, "Service")
            self.assertEqual(
                lines[0].name,
                f"Workspace Startup #{'on' if enabled else 'off'}",
            )

    def test_audio_services_show_unmuted_muted_and_unavailable_labels(self):
        config = CommandConfig(LiftoffShortcut("RIGHT SHIFT"), (
            Command("M", "Microphone", "service", "microphone"),
            Command("S", "Sound", "service", "sound"),
        ))
        lines = build_command_lines(
            config, service_states={"microphone": False, "sound": True},
        )
        self.assertEqual(
            [(line.name, line.operation) for line in lines],
            [("Microphone #off", "Service"), ("Sound #on", "Service")],
        )
        self.assertEqual(
            build_command_lines(config, service_states={"microphone": None})[0].name,
            "Microphone #unavailable",
        )
    def test_defines_shared_deck_width(self) -> None:
        self.assertEqual(CommandMapPanel.PANEL_WIDTH, 530)

    def test_column_spacing_matches_taskbar_map(self) -> None:
        self.assertEqual(
            CommandMapPanel._COMMAND_WIDTH,
            TaskbarMapPanel._COMMAND_WIDTH,
        )
        self.assertEqual(
            CommandMapPanel._NAME_WIDTH,
            TaskbarMapPanel._APPLICATION_WIDTH,
        )

    def test_sorts_live_bindings_in_requested_operation_order(self) -> None:
        bindings = {
            "TBM": "taskbar_map",
            "CP": "color_picker",
            "A": "applications",
            "CM": "command_map",
            "CLOSE": "exit_flight",
            "G": "google",
        }

        lines = build_command_lines(bindings, action_targets=frozenset({"google"}))

        self.assertEqual(
            [
                (line.command, line.name, line.operation)
                for line in lines
            ],
            [
                ("CM", "Command map", "Panel"),
                ("TBM", "Taskbar map", "Panel"),
                ("A", "Applications", "Module"),
                ("CP", "Color picker", "Module"),
                ("G", "Google", "Action"),
                ("CLOSE", "Stop Flight", "Service"),
            ],
        )

    def test_service_names_show_live_toggle_states(self) -> None:
        config = CommandConfig(
            LiftoffShortcut("RIGHT SHIFT"),
            (
                Command("AWAKE", "Keep Awake", "service", "keep_awake"),
                Command("ACTIVE", "Keep Active", "service", "keep_active"),
                Command("CLOSE", "Stop Flight", "service", "exit_flight"),
            ),
        )

        lines = build_command_lines(
            config,
            service_states={"keep_awake": True, "keep_active": False},
        )

        self.assertEqual(
            [(line.name, line.operation) for line in lines],
            [
                ("Keep Active #off", "Service"),
                ("Keep Awake #on", "Service"),
                ("Stop Flight", "Service"),
            ],
        )

    def test_canvas_text_keeps_accents_and_marks_truncation(self) -> None:
        panel = object.__new__(CommandMapPanel)
        panel._row_font = mock.Mock()
        panel._row_font.measure.side_effect = lambda text: len(text) * 7

        rendered = panel._canvas_text(
            "Café\x00" + "x" * 50 + "\U0001F600",
            CommandMapPanel._NAME_WIDTH,
        )

        self.assertTrue(rendered.startswith("Café "))
        self.assertTrue(rendered.endswith("…"))
        self.assertNotIn("\x00", rendered)
        self.assertNotIn("\U0001F600", rendered)
        self.assertLessEqual(
            panel._row_font.measure(rendered),
            CommandMapPanel._NAME_WIDTH - 8,
        )

    def test_canvas_updates_only_changed_service_label(self) -> None:
        panel = object.__new__(CommandMapPanel)
        panel._bindings = CommandConfig(
            LiftoffShortcut("RIGHT SHIFT"),
            (Command("ACTIVE", "Keep Active", "service", "keep_active"),),
        )
        panel._name_items = {"ACTIVE": 7}
        panel._displayed_names = {"ACTIVE": "Keep Active #off"}
        panel._row_font = mock.Mock()
        panel._row_font.measure.side_effect = lambda text: len(text) * 7
        panel.canvas = mock.Mock()

        panel.update_service_states({"keep_active": False})
        panel.canvas.itemconfigure.assert_not_called()

        panel.update_service_states({"keep_active": True})
        panel.canvas.itemconfigure.assert_called_once_with(
            7, text="Keep Active #on"
        )

    def test_normalizes_command_case_and_describes_unknown_action(self) -> None:
        lines = build_command_lines({" custom ": "custom_action"})

        self.assertEqual(lines[0].command, "CUSTOM")
        self.assertEqual(lines[0].name, "Custom Action")
        self.assertEqual(lines[0].operation, "Unknown")

    def test_viewport_shrinks_and_grows_without_rebuilding_rows(self) -> None:
        panel = object.__new__(CommandMapPanel)
        panel._content_height = 26 * 30
        panel._viewport_height = 26 * 12
        panel._chrome_height = None
        panel.frame = mock.Mock()
        panel.frame.winfo_reqheight.return_value = 382
        panel.canvas = mock.Mock()
        panel.canvas.winfo_reqheight.return_value = 312
        panel.scrollbar = mock.Mock()

        self.assertTrue(panel.limit_height(200))
        panel.canvas.configure.assert_called_once_with(height=130)
        panel.canvas.delete.assert_not_called()
        self.assertFalse(panel.limit_height(200))
        self.assertTrue(panel.limit_height(1000))
        self.assertEqual(panel._viewport_height, 780)

    def test_short_list_does_not_show_scrollbar(self) -> None:
        panel = object.__new__(CommandMapPanel)
        panel._content_height = 52
        panel._viewport_height = 52
        panel.scrollbar = mock.Mock()

        panel._update_scrollbar()

        panel.scrollbar.place_forget.assert_called_once_with()
        panel.scrollbar.place.assert_not_called()

    def test_wheel_handles_both_directions_and_small_deltas(self) -> None:
        panel = object.__new__(CommandMapPanel)
        panel.canvas = mock.Mock()
        for delta, units in ((120, -1), (-240, 2), (30, -1), (-30, 1)):
            with self.subTest(delta=delta):
                result = panel._handle_mouse_wheel(mock.Mock(delta=delta))
                self.assertEqual(result, "break")
                panel.canvas.yview_scroll.assert_called_with(units, "units")

    def test_displays_and_sorts_name_and_operation_from_toml_model(self) -> None:
        config = CommandConfig(
            LiftoffShortcut("RIGHT SHIFT"),
            (
                Command(
                    "THEME",
                    "Theme",
                    "module",
                    "theme",
                ),
                Command(
                    "F",
                    "Files",
                    "module",
                    "files",
                    enabled=False,
                ),
                Command(
                    "C",
                    "New ChatGPT Chat",
                    "action",
                    "chatgpt_web",
                ),
            )
        )

        lines = build_command_lines(config)

        self.assertEqual(
            [(line.command, line.name, line.operation) for line in lines],
            [
                ("THEME", "Theme", "Module"),
                ("C", "New ChatGPT Chat", "Action"),
            ],
        )


class CommandMapScrollingTests(unittest.TestCase):
    def test_last_row_remains_reachable_after_viewport_resize(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.withdraw()
        panel = CommandMapPanel(root, {f"C{i:02}": "theme" for i in range(40)})
        panel.frame.pack()
        root.update_idletasks()
        self.assertEqual(panel.frame.winfo_reqwidth(), 530)
        self.assertTrue(panel.limit_height(220))
        root.update_idletasks()
        self.assertLessEqual(panel.frame.winfo_reqheight(), 220)
        self.assertEqual(panel.scrollbar.winfo_manager(), "place")
        panel.canvas.yview_moveto(1)
        root.update_idletasks()
        self.assertAlmostEqual(panel.canvas.yview()[1], 1, places=2)
        self.assertEqual(len(panel.canvas.find_all()), 120)
        self.assertTrue(panel.limit_height(2000))
        root.update_idletasks()
        self.assertEqual(panel.canvas.winfo_reqheight(), 1040)
        self.assertEqual(panel.scrollbar.winfo_manager(), "")


if __name__ == "__main__":
    unittest.main()
