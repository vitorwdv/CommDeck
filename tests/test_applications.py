"""Tests for Applications panel's reusable pure-Python behavior."""

from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from commdeck.applications import (
    ApplicationEntry,
    ApplicationIndex,
    ApplicationsPanel,
    ApplicationsRunner,
    ScreenBounds,
    WindowsApplicationSource,
    _decode_powershell_output,
    _open_shell_target,
    _powershell_error_detail,
    application_scrollbar_range,
    calculate_application_position,
    clamp_application_scroll_top,
    deduplicate_applications,
    filter_applications,
    is_application_entry,
    normalize_application_display_text,
    normalize_search_text,
    parse_application_data,
)


def make_application(name: str, app_id: str | None = None) -> ApplicationEntry:
    return ApplicationEntry(name, app_id or f"example.{name}")


class ApplicationMatchingTests(unittest.TestCase):
    def test_ranks_prefix_then_word_prefix_then_substring(self) -> None:
        applications = [
            make_application("Empower"),
            make_application("Microsoft PowerPoint"),
            make_application("PowerToys"),
            make_application("Power BI Desktop"),
        ]

        matches = filter_applications(applications, "power")

        self.assertEqual(
            [item.name for item in matches],
            [
                "Power BI Desktop",
                "PowerToys",
                "Microsoft PowerPoint",
                "Empower",
            ],
        )

    def test_matches_case_accents_whitespace_and_multiple_words(self) -> None:
        applications = [
            make_application("Áudio Power Studio"),
            make_application("Power BI Desktop"),
        ]

        self.assertEqual(
            normalize_search_text("  ÁUDIO   POWER "),
            "audio power",
        )
        self.assertEqual(
            [item.name for item in filter_applications(applications, "audio p")],
            ["Áudio Power Studio"],
        )
        self.assertEqual(
            [item.name for item in filter_applications(applications, "bi power")],
            ["Power BI Desktop"],
        )

    def test_empty_query_returns_alphabetical_inventory(self) -> None:
        applications = [
            make_application("Zulu"),
            make_application("Alpha"),
        ]

        self.assertEqual(
            [item.name for item in filter_applications(applications, "")],
            ["Alpha", "Zulu"],
        )


class WindowPositionTests(unittest.TestCase):
    def test_places_panel_top_48_pixels_below_offset_monitor(self) -> None:
        screen = ScreenBounds(left=1920, top=-100, width=2560, height=1440)

        position = calculate_application_position(452, 420, screen)

        self.assertEqual(position, (2974, -52))

    def test_uses_screen_origin_when_panel_is_larger(self) -> None:
        screen = ScreenBounds(left=-300, top=20, width=300, height=100)

        position = calculate_application_position(452, 420, screen)

        self.assertEqual(position, (-300, 20))


class ApplicationScrollingTests(unittest.TestCase):
    def test_clamps_the_visible_slice_without_expanding_rendered_rows(self) -> None:
        self.assertEqual(clamp_application_scroll_top(-4, 40, 15), 0)
        self.assertEqual(clamp_application_scroll_top(8, 40, 15), 8)
        self.assertEqual(clamp_application_scroll_top(40, 40, 15), 25)
        self.assertEqual(clamp_application_scroll_top(4, 10, 15), 0)

    def test_calculates_the_native_scrollbar_thumb_range(self) -> None:
        self.assertEqual(application_scrollbar_range(0, 0, 15), (0.0, 1.0))
        self.assertEqual(application_scrollbar_range(0, 30, 15), (0.0, 0.5))
        self.assertEqual(application_scrollbar_range(15, 30, 15), (0.5, 1.0))


class ApplicationInventoryTests(unittest.TestCase):
    def test_excludes_documents_and_websites_but_keeps_programs(self) -> None:
        self.assertFalse(
            is_application_entry(
                ApplicationEntry("Guide", r"C:\Start Menu\guide.pdf")
            )
        )
        self.assertFalse(
            is_application_entry(
                ApplicationEntry("Website", "https://example.com")
            )
        )
        self.assertTrue(
            is_application_entry(
                ApplicationEntry("Program", r"{GUID}\Program\program.exe")
            )
        )
        self.assertTrue(
            is_application_entry(
                ApplicationEntry("Packaged", "Example.Package!App")
            )
        )

    def test_collapses_only_the_same_name_and_application_id(self) -> None:
        applications = [
            ApplicationEntry("Power BI", "first"),
            ApplicationEntry(" power bi ", "FIRST"),
            ApplicationEntry("Power BI", "second"),
            ApplicationEntry("", "missing-name"),
            ApplicationEntry("Missing ID", ""),
        ]

        unique = deduplicate_applications(applications)

        self.assertEqual(
            [(item.name, item.app_id) for item in unique],
            [("Power BI", "first"), ("Power BI", "second")],
        )

    def test_duplicate_prefers_entry_with_a_filesystem_target(self) -> None:
        applications = [
            ApplicationEntry("Editor", "editor.id"),
            ApplicationEntry("Editor", "EDITOR.ID", r"C:\Apps\editor.exe"),
        ]

        self.assertEqual(
            deduplicate_applications(applications)[0].target_path,
            r"C:\Apps\editor.exe",
        )

    def test_parses_single_application_object_and_rejects_invalid_json(self) -> None:
        applications = parse_application_data(
            '{"name":"Calculator","app_id":"calculator.id"}'
        )

        self.assertEqual(
            applications,
            (ApplicationEntry("Calculator", "calculator.id"),),
        )
        with self.assertRaises(OSError):
            parse_application_data("{not json")

    def test_normalizes_only_canvas_unsupported_characters(self) -> None:
        self.assertEqual(
            normalize_application_display_text("Café 📦\u200b"),
            "Café   ",
        )


class WindowsApplicationSourceTests(unittest.TestCase):
    def test_uses_native_catalog_without_starting_powershell(self) -> None:
        applications = [
            ApplicationEntry("Calculator", "Example.Calculator!App"),
            ApplicationEntry("Calculator", "example.calculator!app"),
        ]
        with (
            mock.patch(
                "commdeck.applications._NativeApplicationCatalog"
            ) as catalog,
            mock.patch(
                "commdeck.applications._run_powershell"
            ) as powershell,
        ):
            catalog.return_value.query.return_value = applications

            result = WindowsApplicationSource().applications()

        self.assertEqual(result, applications[:1])
        powershell.assert_not_called()

    def test_falls_back_to_powershell_after_native_shell_failure(self) -> None:
        completed = mock.Mock(
            returncode=0,
            stdout=b'{"name":"Calculator","app_id":"Calculator!App"}',
            stderr=b"",
        )
        with (
            mock.patch(
                "commdeck.applications._NativeApplicationCatalog"
            ) as catalog,
            mock.patch(
                "commdeck.applications._run_powershell",
                return_value=completed,
            ) as powershell,
        ):
            catalog.return_value.query.side_effect = OSError("native unavailable")

            result = WindowsApplicationSource().applications()

        self.assertEqual(result, [ApplicationEntry("Calculator", "Calculator!App")])
        powershell.assert_called_once()

    def test_decodes_utf16_output_before_permissive_utf8(self) -> None:
        self.assertEqual(
            _decode_powershell_output("Aplicações".encode("utf-16-le")),
            "Aplicações",
        )

    def test_extracts_readable_error_from_powershell_clixml(self) -> None:
        output = (
            b'#< CLIXML\r\n<Objs xmlns="http://schemas.microsoft.com/'
            b'powershell/2004/04"><S S="Error">Cannot create type.'
            b'_x000D__x000A_At line:3 char:19</S></Objs>'
        )

        self.assertEqual(
            _powershell_error_detail(output),
            "Cannot create type.",
        )

    def test_native_shell_target_accepts_success_and_rejects_error(self) -> None:
        shell32 = mock.Mock()
        shell32.ShellExecuteW.return_value = 33
        with mock.patch(
            "commdeck.applications.ctypes.WinDLL",
            return_value=shell32,
        ):
            _open_shell_target(r"shell:AppsFolder\Calculator!App")

        shell32.ShellExecuteW.assert_called_once_with(
            None,
            "open",
            r"shell:AppsFolder\Calculator!App",
            None,
            None,
            1,
        )

        shell32.ShellExecuteW.reset_mock()
        shell32.ShellExecuteW.return_value = 31
        with (
            mock.patch(
                "commdeck.applications.ctypes.WinDLL",
                return_value=shell32,
            ),
            self.assertRaises(OSError),
        ):
            _open_shell_target(r"shell:AppsFolder\Missing!App")

    def test_runs_selected_id_through_apps_folder(self) -> None:
        desktop = mock.Mock()
        desktop.top_level_windows.return_value = []
        source = WindowsApplicationSource(desktop)
        application = ApplicationEntry("Calculator", "Example.Calculator!App")

        with mock.patch(
            "commdeck.applications._open_shell_target"
        ) as open_target:
            source.run(application)

        open_target.assert_called_once_with(
            r"shell:AppsFolder\Example.Calculator!App",
        )

    def test_launches_selected_id_without_checking_existing_windows(self) -> None:
        desktop = mock.Mock()
        source = WindowsApplicationSource(desktop)
        application = ApplicationEntry("Calculator", "Example.Calculator!App")

        with mock.patch(
            "commdeck.applications._open_shell_target"
        ) as open_target:
            source.launch(application)

        open_target.assert_called_once_with(
            r"shell:AppsFolder\Example.Calculator!App",
        )
        desktop.top_level_windows.assert_not_called()

    def test_activates_matching_existing_window_without_starting_another(self) -> None:
        from commdeck.taskbar_map import WindowInfo

        desktop = mock.Mock()
        desktop.top_level_windows.return_value = [
            WindowInfo(42, "Calculator", "CalculatorApp"),
        ]
        desktop.foreground_window.return_value = 42
        source = WindowsApplicationSource(desktop)

        with mock.patch(
            "commdeck.applications._open_shell_target"
        ) as open_target:
            result = source.run(
                ApplicationEntry("Calculator", "Example.CalculatorApp!App")
            )

        self.assertIsNone(result)
        desktop.focus_window.assert_called_once_with(42)
        open_target.assert_not_called()

    def test_retries_focus_without_launching_a_duplicate(self) -> None:
        from commdeck.taskbar_map import WindowInfo

        desktop = mock.Mock()
        desktop.top_level_windows.return_value = [
            WindowInfo(42, "Calculator", "CalculatorApp"),
        ]
        desktop.foreground_window.side_effect = [99, 42]
        source = WindowsApplicationSource(desktop)

        with (
            mock.patch(
                "commdeck.applications._open_shell_target"
            ) as open_target,
            mock.patch("commdeck.applications.time.sleep") as sleep,
        ):
            source.run(
                ApplicationEntry("Calculator", "Example.CalculatorApp!App")
            )

        self.assertEqual(desktop.focus_window.call_args_list, [mock.call(42)] * 2)
        sleep.assert_called_once_with(0.04)
        open_target.assert_not_called()

    def test_reports_failed_focus_without_launching_a_duplicate(self) -> None:
        from commdeck.taskbar_map import WindowInfo

        desktop = mock.Mock()
        desktop.top_level_windows.return_value = [
            WindowInfo(42, "Calculator", "CalculatorApp"),
        ]
        desktop.foreground_window.return_value = 99
        source = WindowsApplicationSource(desktop)

        with (
            mock.patch(
                "commdeck.applications._open_shell_target"
            ) as open_target,
            mock.patch("commdeck.applications.time.sleep"),
            self.assertRaisesRegex(OSError, "could not focus"),
        ):
            source.run(
                ApplicationEntry("Calculator", "Example.CalculatorApp!App")
            )

        self.assertEqual(desktop.focus_window.call_count, 4)
        open_target.assert_not_called()

    def test_does_not_treat_file_explorer_as_7_zip_file_manager(self) -> None:
        from commdeck.taskbar_map import WindowInfo

        desktop = mock.Mock()
        desktop.top_level_windows.return_value = [
            WindowInfo(42, "Downloads - File Explorer", "explorer"),
        ]
        source = WindowsApplicationSource(desktop)

        with mock.patch(
            "commdeck.applications._open_shell_target"
        ) as open_target:
            source.run(
                ApplicationEntry(
                    "7-Zip File Manager",
                    r"{GUID}\7-Zip\7zFM.exe",
                )
            )

        open_target.assert_called_once()
        desktop.focus_window.assert_not_called()

    def test_launches_when_live_window_enumeration_is_unavailable(self) -> None:
        desktop = mock.Mock()
        desktop.top_level_windows.side_effect = OSError("unavailable")
        source = WindowsApplicationSource(desktop)

        with mock.patch(
            "commdeck.applications._open_shell_target"
        ) as open_target:
            source.run(ApplicationEntry("Calculator", "Calculator!App"))

        open_target.assert_called_once()
        desktop.focus_window.assert_not_called()

    def test_propagates_an_immediate_shell_launch_error(self) -> None:
        desktop = mock.Mock()
        desktop.top_level_windows.return_value = []
        source = WindowsApplicationSource(desktop)

        with (
            mock.patch(
                "commdeck.applications._open_shell_target",
                side_effect=OSError("blocked"),
            ),
            self.assertRaisesRegex(OSError, "blocked"),
        ):
            source.run(ApplicationEntry("Calculator", "Calculator!App"))

    def test_opens_available_target_with_shared_explorer_actions(self) -> None:
        source = WindowsApplicationSource()
        with TemporaryDirectory() as directory:
            target = Path(directory) / "editor.exe"
            target.write_bytes(b"")
            application = ApplicationEntry("Editor", "editor.id", str(target))
            with mock.patch(
                "commdeck.files.WindowsFilesDesktop"
            ) as explorer:
                source.show_in_folder(application)
                source.show_in_new_tab(application)

        explorer.return_value.show_in_folder.assert_called_once_with(str(target))
        explorer.return_value.show_in_new_tab.assert_called_once_with(str(target))

    def test_rejects_packaged_application_without_filesystem_target(self) -> None:
        source = WindowsApplicationSource()
        application = ApplicationEntry("Calculator", "Calculator!App")

        with self.assertRaisesRegex(OSError, "does not expose"):
            source.show_in_folder(application)
        with self.assertRaisesRegex(OSError, "does not expose"):
            source.show_in_new_tab(application)

    def test_rejects_non_executable_start_target(self) -> None:
        source = WindowsApplicationSource()
        with TemporaryDirectory() as directory:
            target = Path(directory) / "manual.pdf"
            target.write_bytes(b"")
            application = ApplicationEntry("Manual", "manual.id", str(target))

            with self.assertRaisesRegex(OSError, "does not expose"):
                source.show_in_folder(application)


class ApplicationsPanelInteractionTests(unittest.TestCase):
    def test_focus_input_places_caret_and_reasserts_window_focus(self) -> None:
        panel = object.__new__(ApplicationsPanel)
        panel.entry = mock.Mock()
        panel._take_focus = mock.Mock()

        panel.focus_input()

        panel.entry.icursor.assert_called_once_with("end")
        panel._take_focus.assert_called_once_with()

    def test_launch_error_keeps_the_panel_available_for_reporting(self) -> None:
        panel = object.__new__(ApplicationsPanel)
        application = ApplicationEntry("Calculator", "Calculator!App")
        panel.panel = mock.Mock()
        panel.panel.selected_application.return_value = application
        panel._on_run = mock.Mock(side_effect=OSError("blocked"))
        panel.close = mock.Mock()

        with self.assertRaisesRegex(OSError, "blocked"):
            panel._handle_submit(object())

        panel.close.assert_not_called()

    def test_shift_enter_opens_selected_application_folder(self) -> None:
        panel = object.__new__(ApplicationsPanel)
        application = ApplicationEntry("Editor", "editor.id")
        panel.panel = mock.Mock()
        panel.panel.selected_application.return_value = application
        panel._on_show_in_folder = mock.Mock()
        panel.close = mock.Mock()

        self.assertEqual(panel._handle_show_in_folder(object()), "break")

        panel._on_show_in_folder.assert_called_once_with(application)
        panel.close.assert_called_once_with(restore_focus=False)

    def test_control_enter_opens_selected_application_in_new_tab(self) -> None:
        panel = object.__new__(ApplicationsPanel)
        application = ApplicationEntry("Editor", "editor.id")
        panel.panel = mock.Mock()
        panel.panel.selected_application.return_value = application
        panel._on_show_in_new_tab = mock.Mock()
        panel.close = mock.Mock()

        self.assertEqual(panel._handle_show_in_new_tab(object()), "break")

        panel._on_show_in_new_tab.assert_called_once_with(application)
        panel.close.assert_called_once_with(restore_focus=False)


class FakeApplicationSource:
    def __init__(self) -> None:
        self.calls = 0
        self.fail = False
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()
        self.items = [make_application("Calculator")]

    def applications(self) -> list[ApplicationEntry]:
        self.calls += 1
        self.started.set()
        if self.block:
            self.release.wait(timeout=1)
        if self.fail:
            raise OSError("scan failed")
        return self.items


def wait_for_index(index: ApplicationIndex) -> None:
    deadline = time.monotonic() + 1
    while index.snapshot().is_refreshing and time.monotonic() < deadline:
        time.sleep(0.005)
    if index.snapshot().is_refreshing:
        raise AssertionError("application index refresh did not finish")


class ApplicationIndexTests(unittest.TestCase):
    def test_rejects_overlapping_scans(self) -> None:
        source = FakeApplicationSource()
        source.block = True
        index = ApplicationIndex(source)

        self.assertTrue(index.request_refresh())
        self.assertTrue(source.started.wait(timeout=1))
        self.assertFalse(index.request_refresh())
        source.release.set()
        wait_for_index(index)

        self.assertEqual(source.calls, 1)

    def test_preserves_last_successful_inventory_after_failure(self) -> None:
        source = FakeApplicationSource()
        index = ApplicationIndex(source)
        index.request_refresh()
        wait_for_index(index)
        source.fail = True

        index.request_refresh()
        wait_for_index(index)
        snapshot = index.snapshot()

        self.assertEqual(snapshot.applications, tuple(source.items))
        self.assertEqual(snapshot.error, "scan failed")
        self.assertEqual(snapshot.revision, 2)


class ApplicationsRunnerTests(unittest.TestCase):
    def test_cache_observer_stops_after_refresh_finishes(self) -> None:
        runner = object.__new__(ApplicationsRunner)
        runner._revision = 0
        runner._manual_refresh_pending = False
        runner._index = mock.Mock()
        runner._index.snapshot.return_value = mock.Mock(
            revision=1,
            applications=(make_application("Calculator"),),
            error=None,
            is_refreshing=False,
        )
        runner.window = mock.Mock()
        runner.root = mock.Mock()

        runner._poll_index()

        runner.window.update_applications.assert_called_once()
        runner.root.after.assert_not_called()

    def test_cache_observer_continues_during_refresh(self) -> None:
        runner = object.__new__(ApplicationsRunner)
        runner._revision = 0
        runner._manual_refresh_pending = False
        runner._index = mock.Mock()
        runner._index.snapshot.return_value = mock.Mock(
            revision=0,
            is_refreshing=True,
        )
        runner.window = mock.Mock()
        runner.root = mock.Mock()

        runner._poll_index()

        runner.root.after.assert_called_once_with(
            runner._POLL_MS,
            runner._poll_index,
        )

    def test_manual_refresh_starts_one_cache_observer(self) -> None:
        runner = object.__new__(ApplicationsRunner)
        runner._manual_refresh_pending = False
        runner._index = mock.Mock()
        runner._index.request_refresh.side_effect = [True, False]
        runner.root = mock.Mock()

        runner._request_refresh()
        runner._request_refresh()

        self.assertTrue(runner._manual_refresh_pending)
        runner.root.after.assert_called_once_with(0, runner._poll_index)


if __name__ == "__main__":
    unittest.main()
