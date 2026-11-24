"""Tests for Taskbar Map's reusable pure-Python behavior."""

from __future__ import annotations

import subprocess
import unittest
import threading
import time
from unittest import mock

from commdeck.taskbar_map import (
    ScreenBounds,
    CommandTarget,
    TaskbarButton,
    TaskbarEntry,
    TaskbarIndex,
    TaskbarIndexSnapshot,
    WindowsTaskbarDesktop,
    WindowInfo,
    activate_command_target,
    build_display_lines,
    build_command_targets,
    build_taskbar_entries,
    calculate_map_position,
    calculate_taskbar_list_height,
    normalize_canvas_text,
    normalize_map_command,
    parse_taskbar_button_label,
    resolve_map_command,
    should_refresh_taskbar_index,
    variant_suffix,
)


def make_button(
    name: str,
    *,
    app_id: str | None = None,
    is_open: bool = False,
    count: int = 0,
) -> TaskbarButton:
    return TaskbarButton(
        automation_id=f"Appid: {app_id or name}",
        application_name=name,
        is_open=is_open,
        running_window_count=count,
    )


class TaskbarLabelTests(unittest.TestCase):
    def test_parses_running_and_pinned_labels(self) -> None:
        self.assertEqual(
            parse_taskbar_button_label(
                "Microsoft Edge - 2 running windows pinned"
            ),
            ("Microsoft Edge", True, 2),
        )
        self.assertEqual(
            parse_taskbar_button_label("Visual Studio Code pinned"),
            ("Visual Studio Code", False, 0),
        )

    def test_parses_unpinned_running_application(self) -> None:
        self.assertEqual(
            parse_taskbar_button_label("New App - 1 running window"),
            ("New App", True, 1),
        )

    def test_parses_running_application_with_group_count(self) -> None:
        self.assertEqual(
            parse_taskbar_button_label(
                "Notepad++ - 1 running window and 1 group"
            ),
            ("Notepad++", True, 1),
        )

    def test_normalizes_only_canvas_unsupported_characters(self) -> None:
        self.assertEqual(
            normalize_canvas_text(
                "Compras \U0001F4E6 \u00b7 caf\u00e9\u200b "
                "\u00b7 Notepad++"
            ),
            "Compras   \u00b7 caf\u00e9  \u00b7 Notepad++",
        )


class CommandTests(unittest.TestCase):
    def test_always_normalizes_letter_case(self) -> None:
        self.assertEqual(normalize_map_command(" 1a "), "1A")
        self.assertEqual(normalize_map_command("1A"), "1A")

    def test_number_and_a_variant_resolve_to_same_first_window(self) -> None:
        button = make_button(
            "Microsoft Edge",
            app_id="MSEdge",
            is_open=True,
            count=2,
        )
        first = WindowInfo(10, "Alpha - Microsoft Edge", "msedge")
        second = WindowInfo(20, "Beta - Microsoft Edge", "msedge")
        targets = build_command_targets(
            build_taskbar_entries([button], [second, first])
        )

        self.assertEqual(targets["1"].window, first)
        self.assertEqual(targets["1A"].window, first)
        self.assertEqual(targets["1B"].window, second)
        self.assertEqual(resolve_map_command("1a", targets), targets["1A"])
        self.assertEqual(resolve_map_command("1A", targets), targets["1A"])

    def test_variant_suffix_extends_beyond_z(self) -> None:
        self.assertEqual(variant_suffix(0), "A")
        self.assertEqual(variant_suffix(25), "Z")
        self.assertEqual(variant_suffix(26), "AA")

    def test_tenth_position_uses_zero_for_window_variants(self) -> None:
        button = make_button("Tenth App", is_open=True, count=2)
        first = WindowInfo(10, "First", "tenth")
        second = WindowInfo(20, "Second", "tenth")

        targets = build_command_targets(
            [TaskbarEntry(10, button, (first, second))]
        )

        self.assertEqual(set(targets), {"0", "0A", "0B"})
        self.assertEqual(targets["0"].window, first)
        self.assertEqual(targets["0A"].window, first)
        self.assertEqual(targets["0B"].window, second)


class EntryBuildingTests(unittest.TestCase):
    def test_preserves_taskbar_order_and_numbers_new_sixteenth_app(self) -> None:
        buttons = [make_button(f"App {index}") for index in range(1, 17)]

        entries = build_taskbar_entries(buttons, [])

        self.assertEqual(entries[0].command, "1")
        self.assertEqual(entries[-1].command, "16")
        self.assertEqual(entries[-1].button.application_name, "App 16")

    def test_uses_zero_only_for_the_tenth_taskbar_position(self) -> None:
        buttons = [make_button(f"App {index}") for index in range(1, 21)]

        entries = build_taskbar_entries(buttons, [])

        self.assertEqual(
            [entry.command for entry in entries[8:12]],
            ["9", "0", "11", "12"],
        )
        self.assertEqual(entries[-1].command, "20")

    def test_matches_browser_windows_to_specific_pwa_before_edge(self) -> None:
        buttons = [
            make_button(
                "Microsoft Edge",
                app_id="MSEdge",
                is_open=True,
                count=1,
            ),
            make_button(
                "YouTube Music",
                app_id="music.youtube.com-5929F88E",
                is_open=True,
                count=1,
            ),
        ]
        windows = [
            WindowInfo(10, "Article - Microsoft Edge", "msedge"),
            WindowInfo(20, "YouTube Music", "msedge"),
        ]

        entries = build_taskbar_entries(buttons, windows)

        self.assertEqual([item.handle for item in entries[0].windows], [10])
        self.assertEqual([item.handle for item in entries[1].windows], [20])

    def test_keeps_native_chatgpt_separate_from_edge_pwa(self) -> None:
        buttons = [
            make_button(
                "ChatGPT_Web",
                app_id="chatgpt.com-DFCB3CE4_ch69rtgtz055j!App",
                is_open=True,
                count=1,
            ),
            make_button(
                "ChatGPT",
                app_id="OpenAI.Codex_2p2nqsd0c76g0!App",
                is_open=True,
                count=1,
            ),
        ]
        native = WindowInfo(10, "ChatGPT", "ChatGPT")
        edge_pwa = WindowInfo(20, "ChatGPT_Web - ChatGPT", "msedge")

        entries = build_taskbar_entries(buttons, [native, edge_pwa])

        self.assertEqual(entries[0].windows, (edge_pwa,))
        self.assertEqual(entries[1].windows, (native,))
        self.assertEqual(
            [line.command for line in build_display_lines(entries)],
            ["1", "2"],
        )

    def test_adds_variants_only_for_multiple_identifiable_windows(self) -> None:
        buttons = [
            make_button(
                "Microsoft Edge",
                app_id="MSEdge",
                is_open=True,
                count=2,
            ),
            make_button("TickTick", is_open=True, count=1),
        ]
        windows = [
            WindowInfo(10, "Alpha - Microsoft Edge", "msedge"),
            WindowInfo(20, "Beta - Microsoft Edge", "msedge"),
            WindowInfo(30, "TickTick", "TickTick"),
        ]

        lines = build_display_lines(build_taskbar_entries(buttons, windows))

        self.assertEqual(
            [line.command for line in lines],
            ["1", "1A", "1B", "2"],
        )

    def test_keeps_application_and_window_in_separate_fields(self) -> None:
        button = make_button(
            "Microsoft Edge",
            app_id="MSEdge",
            is_open=True,
            count=1,
        )
        window = WindowInfo(
            10,
            "My First Time Hearing - Microsoft Edge",
            "msedge",
        )

        line = build_display_lines(
            build_taskbar_entries([button], [window])
        )[0]

        self.assertEqual(line.application_name, "Microsoft Edge")
        self.assertEqual(
            line.window_title,
            "My First Time Hearing - Microsoft Edge",
        )


class WindowsTaskbarDiscoveryTests(unittest.TestCase):
    _RAW_BUTTON = {
        "name": "Example - 2 running windows pinned",
        "automation_id": "Appid: Example",
        "x": 10,
        "y": 20,
        "width": 44,
        "height": 48,
    }

    def test_uses_native_automation_without_starting_powershell(self) -> None:
        desktop = object.__new__(WindowsTaskbarDesktop)
        with (
            mock.patch(
                "commdeck.taskbar_map._NativeTaskbarAutomation"
            ) as automation,
            mock.patch(
                "commdeck.taskbar_map._run_powershell"
            ) as powershell,
        ):
            automation.return_value.query.return_value = [self._RAW_BUTTON]

            buttons = desktop.taskbar_buttons()

        powershell.assert_not_called()
        self.assertEqual(
            buttons,
            [
                TaskbarButton(
                    "Appid: Example",
                    "Example",
                    True,
                    2,
                    10,
                    20,
                    44,
                    48,
                )
            ],
        )

    def test_falls_back_to_powershell_after_native_com_failure(self) -> None:
        desktop = object.__new__(WindowsTaskbarDesktop)
        output = (
            b'[{"name":"Example pinned","automation_id":"Appid: Example",'
            b'"x":10,"y":20,"width":44,"height":48}]'
        )
        completed = subprocess.CompletedProcess([], 0, output, b"")
        with (
            mock.patch(
                "commdeck.taskbar_map._NativeTaskbarAutomation"
            ) as automation,
            mock.patch(
                "commdeck.taskbar_map._run_powershell",
                return_value=completed,
            ) as powershell,
        ):
            automation.return_value.query.side_effect = OSError("COM failed")

            buttons = desktop.taskbar_buttons()

        powershell.assert_called_once()
        self.assertEqual(buttons[0].application_name, "Example")
        self.assertFalse(buttons[0].is_open)


class PositionTests(unittest.TestCase):
    def test_places_map_top_48_pixels_below_and_keeps_it_on_screen(self) -> None:
        screen = ScreenBounds(left=1920, top=-100, width=1920, height=1080)

        self.assertEqual(calculate_map_position(700, 500, screen), (2530, -52))
        self.assertEqual(calculate_map_position(700, 900, screen), (2530, -52))

    def test_taskbar_list_fits_twenty_rows_before_scrolling(self) -> None:
        self.assertEqual(calculate_taskbar_list_height(0), 34)
        self.assertEqual(calculate_taskbar_list_height(20), 526)
        self.assertEqual(calculate_taskbar_list_height(21), 526)


class FakeUser32:
    def __init__(self, *, iconic: bool) -> None:
        self.iconic = iconic
        self.restored: list[tuple[int, int]] = []
        self.foreground: list[int] = []

    def IsIconic(self, window_handle: int) -> bool:
        return self.iconic

    def ShowWindowAsync(self, window_handle: int, command: int) -> bool:
        self.restored.append((window_handle, command))
        return True

    def SetForegroundWindow(self, window_handle: int) -> bool:
        self.foreground.append(window_handle)
        return True


class WindowActivationTests(unittest.TestCase):
    def make_desktop(
        self,
        *,
        iconic: bool,
    ) -> tuple[WindowsTaskbarDesktop, FakeUser32]:
        desktop = object.__new__(WindowsTaskbarDesktop)
        user32 = FakeUser32(iconic=iconic)
        desktop._user32 = user32
        return desktop, user32

    def test_preserves_size_when_window_is_not_minimized(self) -> None:
        desktop, user32 = self.make_desktop(iconic=False)

        desktop.focus_window(42)

        self.assertEqual(user32.restored, [])
        self.assertEqual(user32.foreground, [42])

    def test_restores_window_when_it_is_minimized(self) -> None:
        desktop, user32 = self.make_desktop(iconic=True)

        desktop.focus_window(42)

        self.assertEqual(
            user32.restored,
            [(42, WindowsTaskbarDesktop._SW_RESTORE)],
        )
        self.assertEqual(user32.foreground, [42])


class FakeTaskbarIndexDesktop:
    def __init__(self) -> None:
        self.button_calls = 0
        self.window_calls = 0
        self.block_refresh = False
        self.started = threading.Event()
        self.release = threading.Event()
        self.focused: list[int] = []
        self.invoked: list[TaskbarButton] = []
        self.buttons = [
            make_button(
                "TickTick",
                app_id="TickTick",
                is_open=True,
                count=1,
            )
        ]
        self.windows = [WindowInfo(42, "TickTick", "TickTick")]

    def taskbar_buttons(self) -> list[TaskbarButton]:
        self.button_calls += 1
        self.started.set()
        if self.block_refresh:
            self.release.wait(timeout=1)
        return self.buttons

    def top_level_windows(self) -> list[WindowInfo]:
        self.window_calls += 1
        return self.windows

    def focus_window(self, window_handle: int) -> None:
        self.focused.append(window_handle)

    def invoke_taskbar_button(self, button: TaskbarButton) -> None:
        self.invoked.append(button)


def wait_for_index(index: TaskbarIndex) -> None:
    deadline = time.monotonic() + 1
    while index.snapshot().is_refreshing and time.monotonic() < deadline:
        time.sleep(0.005)
    if index.snapshot().is_refreshing:
        raise AssertionError("taskbar index refresh did not finish")


class TaskbarIndexTests(unittest.TestCase):
    def test_requests_refresh_only_for_missing_or_old_cache(self) -> None:
        missing = TaskbarIndexSnapshot(0, (), None, False, None)
        fresh = TaskbarIndexSnapshot(1, (), None, False, 95.0)
        refreshing = TaskbarIndexSnapshot(1, (), None, True, 0.0)

        self.assertTrue(should_refresh_taskbar_index(missing, 100.0, 10.0))
        self.assertFalse(should_refresh_taskbar_index(fresh, 100.0, 10.0))
        self.assertFalse(
            should_refresh_taskbar_index(refreshing, 100.0, 10.0)
        )

    def test_refreshes_buttons_off_thread_and_combines_live_windows(self) -> None:
        desktop = FakeTaskbarIndexDesktop()
        index = TaskbarIndex(desktop)

        self.assertTrue(index.request_refresh())
        wait_for_index(index)
        entries = index.current_entries()

        self.assertEqual(index.snapshot().revision, 1)
        self.assertEqual(desktop.button_calls, 1)
        self.assertEqual(desktop.window_calls, 1)
        self.assertEqual(entries[0].windows[0].handle, 42)

    def test_rejects_overlapping_scan_without_starting_another(self) -> None:
        desktop = FakeTaskbarIndexDesktop()
        desktop.block_refresh = True
        index = TaskbarIndex(desktop)

        self.assertTrue(index.request_refresh())
        self.assertTrue(desktop.started.wait(timeout=1))
        self.assertFalse(index.request_refresh())
        desktop.release.set()
        wait_for_index(index)

        self.assertEqual(desktop.button_calls, 1)

    def test_activates_cached_target_without_visible_map(self) -> None:
        desktop = FakeTaskbarIndexDesktop()
        target = CommandTarget(desktop.buttons[0], desktop.windows[0])

        activate_command_target(desktop, target)

        self.assertEqual(desktop.focused, [42])
        self.assertEqual(desktop.invoked, [])


if __name__ == "__main__":
    unittest.main()
