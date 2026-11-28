"""Tests for Deck's reusable pure-Python behavior."""

from __future__ import annotations

import unittest
from unittest import mock

from commdeck.deck import (
    DEFAULT_STATUS,
    DeckPrompt,
    DockedPanelWindow,
    ScreenBounds,
    calculate_primary_position,
    resolve_command,
)


class DeckPresentationTests(unittest.TestCase):
    def test_f5_refreshes_visible_service_states(self):
        prompt = mock.Mock()
        prompt._service_states.return_value = {"microphone": False, "sound": True}
        self.assertEqual(DeckPrompt._handle_refresh(prompt, None), "break")
        prompt._command_map_panel.update_service_states.assert_called_once_with(
            {"microphone": False, "sound": True}
        )

    def test_audio_service_toggle_keeps_deck_open_and_updates_map(self):
        for command, target in (
            ("M", "microphone"), ("S", "sound"), ("TBN", "taskbar_numbers"),
            ("WSSTARTUP", "workspace_startup"),
        ):
            with self.subTest(command=command):
                prompt = mock.Mock()
                prompt.entry.get.return_value = command
                prompt._command_bindings = {command: target}
                prompt._service_states.return_value = {target: True}
                self.assertEqual(DeckPrompt._handle_submit(prompt, None), "break")
                prompt._on_service_toggled.assert_called_once_with(target)
                prompt._command_map_panel.update_service_states.assert_called_once_with(
                    {target: True}
                )
                prompt.close.assert_not_called()
                prompt._on_command.assert_not_called()
                prompt.entry.delete.assert_called_once_with(0, "end")

    def test_failed_audio_toggle_refreshes_unavailable_label_without_closing(self):
        prompt = mock.Mock()
        prompt.entry.get.return_value = "M"
        prompt._command_bindings = {"M": "microphone"}
        prompt._on_service_toggled.side_effect = OSError("No microphone")
        prompt._service_states.return_value = {"microphone": None}
        with self.assertRaises(OSError):
            DeckPrompt._handle_submit(prompt, None)
        prompt._command_map_panel.update_service_states.assert_called_once_with(
            {"microphone": None}
        )
        prompt.close.assert_not_called()
        prompt.entry.focus_force.assert_called()

    def test_uses_standard_command_prompt(self) -> None:
        self.assertEqual(
            DEFAULT_STATUS,
            "Enter command  ·  Esc close  ·  CM command map",
        )


class CommandResolutionTests(unittest.TestCase):
    def test_resolves_applications_binding(self) -> None:
        self.assertEqual(resolve_command("a"), "applications")

    def test_resolves_files_binding(self) -> None:
        self.assertEqual(resolve_command("f"), "files")

    def test_resolves_date_time_binding(self) -> None:
        self.assertEqual(resolve_command("d"), "date_time")

    def test_resolves_color_picker_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("cp"), "color_picker")

    def test_resolves_taskbar_map_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("tbm"), "taskbar_map")
        self.assertEqual(resolve_command("TBM"), "taskbar_map")

    def test_resolves_command_map_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("cm"), "command_map")
        self.assertEqual(resolve_command("CM"), "command_map")

    def test_resolves_workspace_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("ws"), "workspace")
        self.assertEqual(resolve_command("WS"), "workspace")

    def test_resolves_theme_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("theme"), "theme")
        self.assertEqual(resolve_command("THEME"), "theme")

    def test_resolves_quick_action_bindings_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("c"), "chatgpt_web")
        self.assertEqual(resolve_command("cd"), "chatgpt_dictation")
        self.assertEqual(resolve_command("ci"), "chatgpt_inbox")
        self.assertEqual(resolve_command("cid"), "chatgpt_inbox_dictation")
        self.assertEqual(resolve_command("g"), "google")
        self.assertEqual(resolve_command("gai"), "google_ai")
        self.assertEqual(resolve_command("cop"), "copilot_web")
        self.assertEqual(
            resolve_command("copd"),
            "copilot_web_dictation",
        )
        self.assertEqual(resolve_command("ti"), "ticktick_new")
        self.assertEqual(resolve_command("ts"), "ticktick_search")
        self.assertIsNone(resolve_command("t"))

    def test_resolves_print_key_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("printkey"), "print_key")
        self.assertEqual(resolve_command("PRINTKEY"), "print_key")

    def test_resolves_exit_binding_case_insensitively(self) -> None:
        self.assertEqual(resolve_command("close"), "exit_flight")
        self.assertEqual(resolve_command("CLOSE"), "exit_flight")

    def test_ignores_surrounding_whitespace(self) -> None:
        self.assertEqual(resolve_command("  CP  "), "color_picker")

    def test_rejects_unknown_and_internal_whitespace(self) -> None:
        self.assertIsNone(resolve_command("unknown"))
        self.assertIsNone(resolve_command("C P"))


class WindowPositionTests(unittest.TestCase):
    def test_primary_panels_share_top_inset_and_clamp_to_work_area(self) -> None:
        from commdeck.applications import calculate_application_position
        from commdeck.color_picker import calculate_primary_overlay_position
        from commdeck.date_time import calculate_panel_position
        from commdeck.taskbar_map import calculate_map_position
        from commdeck.workspace import Bounds, calculate_workspace_position

        calculators = (
            calculate_primary_position, calculate_application_position,
            calculate_primary_overlay_position, calculate_panel_position,
            calculate_map_position, calculate_workspace_position,
        )
        for calculate in calculators:
            for height, expected_y in ((500, 96), (1000, 80), (1100, 48)):
                with self.subTest(panel=calculate.__name__, height=height):
                    screen = (
                        Bounds(80, 48, 1920, 1080)
                        if calculate is calculate_workspace_position
                        else ScreenBounds(80, 48, 1840, 1032)
                    )
                    self.assertEqual(
                        calculate(440, height, screen), (780, expected_y),
                    )

    def test_places_window_top_48_pixels_below_offset_monitor(self) -> None:
        screen = ScreenBounds(left=1920, top=-100, width=2560, height=1440)

        position = calculate_primary_position(440, 120, screen)

        self.assertEqual(position, (2980, -52))

    def test_uses_screen_origin_when_window_is_larger(self) -> None:
        screen = ScreenBounds(left=-300, top=20, width=300, height=100)

        position = calculate_primary_position(440, 120, screen)

        self.assertEqual(position, (-300, 20))


class DeckBoundaryTests(unittest.TestCase):
    def test_restart_dismisses_deck_and_dispatches_without_restoring_focus(self):
        prompt = mock.Mock()
        prompt.entry.get.return_value = "RESTART"
        prompt._command_bindings = {"RESTART": "restart_flight"}

        self.assertEqual(DeckPrompt._handle_submit(prompt, None), "break")

        prompt.close.assert_called_once_with(restore_focus=False)
        prompt._on_command.assert_called_once_with("restart_flight")
        prompt._on_exit.assert_not_called()

    def test_deck_entry_point_starts_flight(self) -> None:
        from commdeck.deck import main

        with mock.patch("commdeck.flight.main", return_value=7):
            self.assertEqual(main(), 7)

    def test_close_command_requests_flight_shutdown(self) -> None:
        prompt = mock.Mock()
        prompt.entry.get.return_value = "CLOSE"
        prompt._command_bindings = {"CLOSE": "exit_flight"}

        self.assertEqual(DeckPrompt._handle_submit(prompt, None), "break")

        prompt.close.assert_called_once_with(restore_focus=False)
        prompt._on_exit.assert_called_once_with()
        prompt._on_command.assert_not_called()

    def test_service_toggle_keeps_deck_open_and_refreshes_map(self) -> None:
        prompt = mock.Mock()
        prompt.entry.get.return_value = "AWAKE"
        prompt._command_bindings = {"AWAKE": "keep_awake"}
        prompt._service_states.return_value = {"keep_awake": True}

        self.assertEqual(DeckPrompt._handle_submit(prompt, None), "break")

        prompt._on_service_toggled.assert_called_once_with("keep_awake")
        prompt._command_map_panel.update_service_states.assert_called_once_with(
            {"keep_awake": True}
        )
        prompt.close.assert_not_called()

    def test_module_command_does_not_restore_focus_before_dispatch(self) -> None:
        prompt = mock.Mock()
        prompt.entry.get.return_value = "A"
        prompt._command_bindings = {"A": "applications"}

        self.assertEqual(DeckPrompt._handle_submit(prompt, None), "break")

        prompt.close.assert_called_once_with(restore_focus=False)
        prompt._on_command.assert_called_once_with("applications")

    def test_focus_input_places_caret_and_reasserts_window_focus(self) -> None:
        prompt = object.__new__(DeckPrompt)
        prompt.entry = mock.Mock()
        prompt._take_focus = mock.Mock()

        prompt.focus_input()

        prompt.entry.icursor.assert_called_once_with("end")
        prompt._take_focus.assert_called_once_with()

    def test_opening_taskbar_map_closes_command_map(self) -> None:
        prompt = mock.Mock()
        prompt._taskbar_map_panel = None
        prompt._command_map_panel = object()

        DeckPrompt._toggle_taskbar_map(prompt)

        prompt._set_command_map_visible.assert_called_once_with(False)
        prompt._set_taskbar_map_visible.assert_called_once_with(True)

    def test_opening_command_map_closes_taskbar_map(self) -> None:
        prompt = mock.Mock()
        prompt._command_map_panel = None
        prompt._taskbar_map_panel = object()

        DeckPrompt._toggle_command_map(prompt)

        prompt._set_taskbar_map_visible.assert_called_once_with(False)
        prompt._set_command_map_visible.assert_called_once_with(True)

    def test_escape_only_dismisses_the_prompt(self) -> None:
        prompt = mock.Mock()

        self.assertEqual(DeckPrompt._handle_escape(prompt, None), "break")

        prompt.close.assert_called_once_with()
        prompt._on_exit.assert_not_called()

    def test_docked_panel_is_positioned_before_it_is_revealed(self) -> None:
        panel = DockedPanelWindow.__new__(DockedPanelWindow)
        panel.window = mock.Mock()
        panel.window.winfo_reqwidth.return_value = 440
        panel.window.winfo_reqheight.return_value = 120
        panel.window.winfo_id.return_value = 17
        panel._desktop = mock.Mock()
        panel._OPACITY = 1.0
        panel._requested_size = None

        self.assertEqual(panel.prepare_at(100, 200), 120)

        panel.window.deiconify.assert_not_called()
        panel.window.geometry.assert_called_once_with("440x120+100+200")
        panel.reveal()
        panel.window.deiconify.assert_called_once_with()
        panel._desktop.keep_window_topmost.assert_called_once_with(17)

    def test_docked_panel_reuses_requested_size_until_invalidated(self) -> None:
        panel = DockedPanelWindow.__new__(DockedPanelWindow)
        panel.window = mock.Mock()
        panel.window.winfo_reqwidth.return_value = 440
        panel.window.winfo_reqheight.return_value = 120
        panel._requested_size = None

        self.assertEqual(panel.requested_size(), (440, 120))
        self.assertEqual(panel.requested_size(), (440, 120))
        panel.window.update_idletasks.assert_called_once_with()

        panel.invalidate_requested_size()
        self.assertEqual(panel.requested_size(), (440, 120))
        self.assertEqual(panel.window.update_idletasks.call_count, 2)

    def test_docked_group_stays_inside_offset_work_area(self) -> None:
        prompt = DeckPrompt.__new__(DeckPrompt)
        prompt.window = mock.Mock()
        prompt.body = mock.Mock()
        prompt.body.winfo_reqwidth.return_value = 440
        prompt.body.winfo_reqheight.return_value = 120
        prompt._screen = ScreenBounds(
            left=80,
            top=48,
            width=1840,
            height=1032,
        )
        prompt._taskbar_map_window = mock.Mock()
        prompt._taskbar_map_window.requested_size.return_value = (440, 900)
        prompt._command_map_window = None
        prompt._reposition_panel_windows = mock.Mock()
        prompt._OPACITY = 1.0

        with mock.patch("commdeck.deck.apply_panel_window_opacity"):
            prompt._resize_window()

        prompt.window.geometry.assert_called_once_with("440x120+780+54")
        prompt._reposition_panel_windows.assert_called_once_with()

    def test_closing_deck_hides_enabled_panel_for_reuse(self) -> None:
        prompt = DeckPrompt.__new__(DeckPrompt)
        prompt._closed = False
        prompt._taskbar_map_window = mock.Mock()
        prompt._command_map_window = None
        prompt.window = mock.Mock()
        prompt._previous_foreground_window = None
        prompt._desktop = mock.Mock()
        prompt._on_close = mock.Mock()

        prompt.close()

        prompt._taskbar_map_window.hide.assert_called_once_with()
        prompt._taskbar_map_window.close.assert_not_called()
        self.assertIsNotNone(prompt._taskbar_map_window)
        prompt.window.withdraw.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
