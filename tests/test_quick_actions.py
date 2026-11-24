"""Tests for configured application actions and the Windows boundary."""

from __future__ import annotations

import ctypes
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from commdeck.action_config import ActionApplication, load_action_config
from commdeck.applications import ApplicationEntry
from commdeck.quick_actions import (
    Input, QuickActionRunner, WindowsQuickActionDesktop, find_application_window,
)
from commdeck.taskbar_map import WindowInfo


CONFIG = load_action_config(Path(__file__).resolve().parents[1] / "config/actions.toml")


class WindowMatchingTests(unittest.TestCase):
    def test_matches_configured_process_and_title_case_insensitively(self) -> None:
        app = ActionApplication("Editor", "notepad", "Notes")
        windows = [WindowInfo(1, "Notes", "other"),
                   WindowInfo(2, "My NOTES", "Notepad")]
        self.assertEqual(find_application_window(windows, app), windows[1])
        self.assertIsNone(find_application_window(windows[:1], app))

    def test_default_app_matchers_exclude_ordinary_browser_windows(self) -> None:
        windows = [WindowInfo(1, "ChatGPT", "msedge"),
                   WindowInfo(2, "ChatGPT_Web - ChatGPT", "msedge")]
        self.assertEqual(
            find_application_window(windows, CONFIG.applications["chatgpt"]),
            windows[1],
        )


class WindowsQuickActionDesktopTests(unittest.TestCase):
    def test_input_structure_has_native_windows_size(self) -> None:
        self.assertEqual(ctypes.sizeof(Input), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)

    def test_sends_configured_chord_then_releases_in_reverse(self) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        desktop._user32 = mock.Mock()
        desktop._user32.SendInput.return_value = 6
        desktop.send_shortcut(("CTRL", "ALT", "K"))
        count, inputs, size = desktop._user32.SendInput.call_args.args
        self.assertEqual(size, ctypes.sizeof(Input))
        self.assertEqual(count, 6)
        self.assertEqual([event.keyboard.virtual_key for event in inputs],
                         [0x11, 0x12, 0x4B, 0x4B, 0x12, 0x11])
        self.assertEqual([event.keyboard.flags for event in inputs],
                         [0, 0, 0, 2, 2, 2])

    @mock.patch("commdeck.quick_actions.subprocess.Popen")
    def test_opens_any_valid_https_url_in_edge(self, popen: mock.Mock) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        with mock.patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}):
            desktop.open_edge_url("https://example.com/help?q=a&b=c")
        popen.assert_called_once_with(
            [r"C:\Windows\explorer.exe",
             "microsoft-edge:https://example.com/help?q=a&b=c"],
            creationflags=mock.ANY,
        )
        with self.assertRaisesRegex(ValueError, "HTTPS URLs only"):
            desktop.open_edge_url("file:///anything")

    @mock.patch("commdeck.quick_actions.subprocess.Popen")
    def test_pwa_launch_uses_configured_fields(self, popen: mock.Mock) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        app = ActionApplication("Example", "msedge", "Example", None,
                                "a" * 32, "Profile 2", "https://example.com/")
        with mock.patch.dict("os.environ", {"ProgramFiles(x86)": r"C:\Programs"}):
            desktop.launch_application(app)
        self.assertEqual(popen.call_args.args[0], [
            r"C:\Programs\Microsoft\Edge\Application\msedge.exe",
            "--profile-directory=Profile 2", "--app-id=" + "a" * 32,
            "--new-window", "https://example.com/",
        ])

    def test_launches_configured_windows_identity(self) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        desktop._application_source = mock.Mock()
        desktop.launch_application(ActionApplication("Editor", "editor", "Notes", "editor!App"))
        desktop._application_source.run.assert_called_once_with(
            ApplicationEntry("Editor", "editor!App"),
        )

    def test_resolves_installed_name_and_reports_missing_inventory(self) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        desktop._application_source = mock.Mock()
        desktop._application_index = mock.Mock()
        app = ApplicationEntry("Editor", "editor!App")
        desktop._application_index.snapshot.return_value = SimpleNamespace(
            applications=(app,), is_refreshing=False,
        )
        desktop.launch_application(ActionApplication("editor", "editor", "Notes"))
        desktop._application_source.launch.assert_called_once_with(app)
        desktop._application_index.snapshot.return_value = SimpleNamespace(
            applications=(), is_refreshing=True,
        )
        with self.assertRaisesRegex(OSError, "inventory is loading"):
            desktop.launch_installed_application("Editor")

    def test_focus_restores_window_before_flight_focus(self) -> None:
        desktop = object.__new__(WindowsQuickActionDesktop)
        desktop._window_source = mock.Mock()
        desktop._focus_desktop = mock.Mock()
        desktop.focus_window(42)
        desktop._window_source.focus_window.assert_called_once_with(42)
        desktop._focus_desktop.focus_window.assert_called_once_with(42)


class QuickActionRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.desktop = mock.Mock()
        self.scheduled: list[tuple[int, object]] = []
        self.clock_value = 100.0
        self.runner = QuickActionRunner(
            self.desktop,
            lambda delay, callback: self.scheduled.append((delay, callback)),
            clock=lambda: self.clock_value,
            config=load_action_config(
                Path(__file__).resolve().parents[1] / "config/actions.toml",
            ),
        )

    def fire_next(self) -> int:
        delay, callback = self.scheduled.pop(0)
        callback()
        return delay

    def arrange_current_chatgpt_window(self) -> WindowInfo:
        window = WindowInfo(42, "ChatGPT_Web - ChatGPT", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = window.handle
        return window

    def assert_current_chatgpt_window_focused(
        self,
        window: WindowInfo,
    ) -> None:
        self.desktop.launch_application.assert_not_called()
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)

    def test_c_reuses_current_chatgpt_window_without_shortcut(self) -> None:
        window = self.arrange_current_chatgpt_window()

        self.runner.run("chatgpt_web")

        self.assert_current_chatgpt_window_focused(window)
        self.desktop.send_shortcut.assert_not_called()
        self.assertFalse(self.runner.is_running)

    def test_cd_reuses_current_chatgpt_window_and_starts_dictation(self) -> None:
        window = self.arrange_current_chatgpt_window()

        self.runner.run("chatgpt_dictation")

        self.assert_current_chatgpt_window_focused(window)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(
            self.desktop.send_shortcut.call_args_list,
            [mock.call(("TAB",)), mock.call(("TAB",)), mock.call(("ENTER",))],
        )
        self.assertFalse(self.runner.is_running)

    def test_ci_reuses_current_chatgpt_window_and_opens_new_chat(self) -> None:
        window = self.arrange_current_chatgpt_window()

        self.runner.run("chatgpt_inbox")

        self.assert_current_chatgpt_window_focused(window)
        self.desktop.send_shortcut.assert_called_once_with(
            ("CTRL", "SHIFT", "O")
        )
        self.assertFalse(self.runner.is_running)

    def test_cdi_reuses_current_window_then_starts_dictation(self) -> None:
        window = self.arrange_current_chatgpt_window()

        self.runner.run("chatgpt_inbox_dictation")

        self.desktop.launch_application.assert_not_called()
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.assertEqual(
            self.fire_next(),
            3000,
        )
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(
            self.desktop.send_shortcut.call_args_list,
            [
                mock.call(("CTRL", "SHIFT", "O")),
                mock.call(("TAB",)),
                mock.call(("TAB",)),
                mock.call(("ENTER",)),
            ],
        )
        self.assertFalse(self.runner.is_running)

    def test_launches_pwa_when_no_chatgpt_window_exists(self) -> None:
        window = WindowInfo(42, "ChatGPT_Web - ChatGPT", "msedge")
        self.desktop.top_level_windows.side_effect = [[], [window]]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("chatgpt_inbox")

        self.desktop.launch_application.assert_called_once_with(
            CONFIG.applications["chatgpt"],
        )
        self.assertEqual(self.fire_next(), self.runner._POLL_MS)
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.desktop.send_shortcut.assert_called_once_with(
            ("CTRL", "SHIFT", "O")
        )
        self.assertFalse(self.runner.is_running)

    def test_opens_google_and_google_ai_in_edge(self) -> None:
        self.runner.run("google")
        self.runner.run("google_ai")

        self.assertEqual(
            self.desktop.open_edge_url.call_args_list,
            [mock.call(CONFIG.actions["google"].url),
             mock.call(CONFIG.actions["google_ai"].url)],
        )
        self.assertFalse(self.runner.is_running)

    def test_cop_reuses_current_copilot_web_window(self) -> None:
        window = WindowInfo(42, "Copilot_Web - Microsoft Copilot", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("copilot_web")

        self.desktop.launch_application.assert_not_called()
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.desktop.send_shortcut.assert_not_called()
        self.assertFalse(self.runner.is_running)

    def test_cop_launches_copilot_web_when_no_window_exists(self) -> None:
        window = WindowInfo(42, "Copilot_Web - Microsoft Copilot", "msedge")
        self.desktop.top_level_windows.side_effect = [[], [window]]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("copilot_web")

        self.desktop.launch_application.assert_called_once_with(
            CONFIG.applications["copilot"],
        )
        self.assertEqual(self.fire_next(), self.runner._POLL_MS)
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.assertFalse(self.runner.is_running)

    def test_copilot_web_dictation_activates_its_button(self) -> None:
        window = WindowInfo(42, "Copilot_Web - Microsoft Copilot", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("copilot_web_dictation")

        self.desktop.launch_application.assert_not_called()
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(
            self.fire_next(),
            1000,
        )
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(
            self.desktop.send_shortcut.call_args_list,
            [
                mock.call(("TAB",)),
                mock.call(("TAB",)),
                mock.call(("ENTER",)),
            ],
        )
        self.assertFalse(self.runner.is_running)

    def test_focuses_ticktick_then_opens_inbox_and_new_task(self) -> None:
        window = WindowInfo(42, "Inbox - TickTick", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("ticktick_new")

        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertTrue(self.runner.is_running)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(
            self.desktop.send_shortcut.call_args_list,
            [mock.call(("G",)), mock.call(("I",)), mock.call(("N",))],
        )
        self.assertFalse(self.runner.is_running)

    def test_focuses_ticktick_then_opens_search(self) -> None:
        window = WindowInfo(42, "TickTick", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("ticktick_search")

        self.desktop.launch_application.assert_not_called()
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.desktop.send_shortcut.assert_called_once_with(("/",))
        self.assertFalse(self.runner.is_running)

    def test_launches_ticktick_then_waits_for_its_window_and_focus(self) -> None:
        window = WindowInfo(42, "TickTick", "msedge")
        self.desktop.top_level_windows.side_effect = [[], [window]]
        self.desktop.foreground_window.return_value = window.handle

        self.runner.run("ticktick_new")

        self.desktop.launch_application.assert_called_once_with(
            CONFIG.applications["ticktick"],
        )
        self.assertEqual(self.fire_next(), self.runner._POLL_MS)
        self.desktop.focus_window.assert_called_once_with(window.handle)
        self.assertEqual(self.fire_next(), self.runner._FOCUS_SETTLE_MS)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(self.fire_next(), 200)
        self.assertEqual(
            self.desktop.send_shortcut.call_args_list,
            [mock.call(("G",)), mock.call(("I",)), mock.call(("N",))],
        )
        self.assertFalse(self.runner.is_running)

    def test_never_sends_n_when_ticktick_cannot_take_focus(self) -> None:
        window = WindowInfo(42, "TickTick", "msedge")
        self.desktop.top_level_windows.return_value = [window]
        self.desktop.foreground_window.return_value = 99
        self.runner.run("ticktick_new")
        self.clock_value = 106.0

        with self.assertRaisesRegex(OSError, "could not receive keyboard focus"):
            self.fire_next()

        self.desktop.send_shortcut.assert_not_called()
        self.assertFalse(self.runner.is_running)

    def test_uses_configured_window_matcher_and_installed_name(self) -> None:
        config = self.runner._config
        apps = dict(config.applications)
        apps["ticktick"] = replace(
            apps["ticktick"], installed_name="TickTick Work",
            title_contains="Work Tasks",
        )
        self.runner._config = replace(config, applications=apps)
        self.desktop.top_level_windows.return_value = []
        self.runner.run("ticktick_new")
        self.desktop.launch_application.assert_called_once_with(apps["ticktick"])
        self.desktop.top_level_windows.return_value = [
            WindowInfo(42, "TickTick", "msedge"),
            WindowInfo(43, "Work Tasks", "msedge"),
        ]
        self.fire_next()
        self.desktop.focus_window.assert_called_once_with(43)

    def test_configured_delays_apply_independently_between_steps(self) -> None:
        config = self.runner._config
        actions = dict(config.actions)
        action = actions["ticktick_new"]
        actions["ticktick_new"] = replace(
            action, focus_wait_ms=250,
            steps=tuple(replace(step, wait_after_ms=delay) for step, delay
                        in zip(action.steps, (350, 450, 550))),
        )
        self.runner._config = replace(config, actions=actions)
        self.desktop.top_level_windows.return_value = [
            WindowInfo(42, "TickTick", "msedge"),
        ]
        self.desktop.foreground_window.return_value = 42
        self.runner.run("ticktick_new")
        self.assertEqual([self.fire_next() for _ in range(3)], [250, 350, 450])
        self.assertFalse(self.scheduled)
        self.assertFalse(self.runner.is_running)

    def test_focus_loss_between_steps_blocks_injection(self) -> None:
        self.arrange_current_chatgpt_window()
        self.runner.run("chatgpt_inbox_dictation")
        self.fire_next()
        self.desktop.foreground_window.return_value = 99
        self.fire_next()
        self.desktop.send_shortcut.assert_called_once_with(
            ("CTRL", "SHIFT", "O"),
        )
        self.desktop.foreground_window.return_value = 42
        self.fire_next()
        self.assertEqual(self.desktop.send_shortcut.call_count, 2)

    def test_timeout_stops_steps_even_when_window_is_foreground(self) -> None:
        self.arrange_current_chatgpt_window()
        self.runner.run("chatgpt_inbox_dictation")
        self.fire_next()
        self.clock_value = 106.0
        with self.assertRaises(OSError):
            self.fire_next()
        self.desktop.send_shortcut.assert_called_once_with(
            ("CTRL", "SHIFT", "O"),
        )
        self.assertFalse(self.runner.is_running)
        self.assertFalse(self.scheduled)
        self.runner.run("chatgpt_web")
        self.fire_next()
        self.assertFalse(self.runner.is_running)

    def test_launch_timeout_and_cancel_clear_busy_state(self) -> None:
        self.desktop.top_level_windows.return_value = []
        self.runner.run("ticktick_new")
        self.clock_value = 106.0
        with self.assertRaises(OSError):
            self.fire_next()
        self.assertFalse(self.runner.is_running)
        self.arrange_current_chatgpt_window()
        self.runner.run("chatgpt_dictation")
        self.runner.cancel()
        self.fire_next()
        self.desktop.send_shortcut.assert_not_called()


if __name__ == "__main__":
    unittest.main()
