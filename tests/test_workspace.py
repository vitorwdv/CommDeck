"""Tests for Workspace's reusable pure-Python behavior."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from commdeck.workspace import (
    Bounds,
    Display,
    LiveWindow,
    LoadResult,
    SubprocessApplicationStarter,
    WorkspaceManager,
    WorkspaceSnapshot,
    WorkspaceStore,
    WorkspaceWindow,
    _is_ignored_workspace_executable,
    _package_family_from_path,
    calculate_workspace_position,
    choose_display,
    default_workspace_path,
    match_workspace_windows,
    move_workspace_selection,
    open_workspace_file,
    parse_snapshot,
    serialize_snapshot,
    workspace_action_for_keysym,
)


def make_window(
    executable: str = r"C:\Apps\Example\example.exe",
    *,
    device: str = r"\\.\DISPLAY1",
) -> WorkspaceWindow:
    return WorkspaceWindow(
        application=Path(executable).stem,
        executable=executable,
        display_device=device,
    )


class WorkspaceSerializationTests(unittest.TestCase):
    def test_round_trips_the_supported_snapshot_without_window_titles(self) -> None:
        snapshot = WorkspaceSnapshot(
            datetime(2026, 8, 31, 15, 30, tzinfo=UTC),
            (make_window(),),
        )

        serialized = serialize_snapshot(snapshot)
        parsed = parse_snapshot(serialized)

        self.assertEqual(parsed, snapshot)
        self.assertNotIn("window_title", serialized)
        self.assertNotIn("normal_bounds", serialized)
        self.assertNotIn("display_work_area", serialized)
        self.assertNotIn("show_state", serialized)
        self.assertIn('"version": 2', serialized)

    def test_round_trips_registered_application_id(self) -> None:
        window = replace(
            make_window(),
            application="TickTick",
            application_id="ticktick.example!App",
        )
        snapshot = WorkspaceSnapshot(datetime.now(UTC), (window,))

        self.assertEqual(parse_snapshot(serialize_snapshot(snapshot)), snapshot)

    def test_reads_version_one_and_rejects_unknown_versions(self) -> None:
        with self.assertRaises(OSError):
            parse_snapshot("not json")
        with self.assertRaises(OSError):
            parse_snapshot('{"version": 3, "windows": []}')

        snapshot = WorkspaceSnapshot(datetime.now(UTC), (make_window(),))
        legacy = serialize_snapshot(snapshot).replace(
            '"version": 2',
            '"version": 1',
            1,
        )
        self.assertEqual(parse_snapshot(legacy), snapshot)


class WorkspaceStoreTests(unittest.TestCase):
    def test_returns_none_when_missing_and_round_trips_after_save(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "nested" / "workspace.json"
            store = WorkspaceStore(path)
            snapshot = WorkspaceSnapshot(datetime.now(UTC), (make_window(),))

            self.assertIsNone(store.load())
            store.save(snapshot)

            self.assertEqual(store.load(), snapshot)
            self.assertFalse(path.with_suffix(".json.tmp").exists())


class DefaultWorkspacePathTests(unittest.TestCase):
    def test_defaults_to_checkout_state_directory(self) -> None:
        self.assertEqual(
            default_workspace_path(),
            Path(__file__).resolve().parents[1] / "state" / "workspace.json",
        )


class PackagedApplicationTests(unittest.TestCase):
    def test_extracts_family_from_windows_apps_path(self) -> None:
        executable = Path(
            "C:/Program Files/WindowsApps/"
            "OpenAI.Codex_26.901.6511.0_x64__2p2nqsd0c76g0/"
            "app/ChatGPT.exe"
        )

        self.assertEqual(
            _package_family_from_path(executable),
            "OpenAI.Codex_2p2nqsd0c76g0",
        )

    def test_starts_registered_application_instead_of_its_host_executable(
        self,
    ) -> None:
        placement = replace(
            make_window(r"C:\Program Files\Edge\msedge.exe"),
            application="TickTick",
            application_id="ticktick.example!App",
        )

        with mock.patch(
            "commdeck.workspace.subprocess.Popen"
        ) as popen:
            SubprocessApplicationStarter().run(placement)

        self.assertEqual(
            popen.call_args.args[0][1],
            r"shell:AppsFolder\ticktick.example!App",
        )


class WorkspacePlacementTests(unittest.TestCase):
    def test_places_ws_at_the_standard_48_pixel_top_inset(self) -> None:
        screen = Bounds(1920, -100, 4480, 1340)

        self.assertEqual(
            calculate_workspace_position(440, 140, screen),
            (2980, -52),
        )

    def test_chooses_named_display_then_primary_fallback(self) -> None:
        placement = make_window(device=r"\\.\DISPLAY2")
        displays = [
            Display(
                r"\\.\DISPLAY1",
                Bounds(0, 0, 1920, 1040),
                is_primary=True,
            ),
            Display(r"\\.\DISPLAY2", Bounds(1920, 0, 3840, 1040)),
        ]

        self.assertEqual(choose_display(placement, displays), displays[1])
        missing = make_window(device=r"\\.\MISSING")
        self.assertEqual(choose_display(missing, displays), displays[0])

    def test_primary_fallback_does_not_depend_on_enumeration_order(self) -> None:
        displays = [
            Display(r"\\.\DISPLAY2", Bounds(1920, 0, 3840, 1040)),
            Display(
                r"\\.\DISPLAY1",
                Bounds(0, 0, 1920, 1040),
                is_primary=True,
            ),
        ]

        self.assertEqual(
            choose_display(make_window(device=r"\\.\MISSING"), displays),
            displays[1],
        )

class WorkspaceSelectionTests(unittest.TestCase):
    def test_moves_between_three_actions_without_wrapping(self) -> None:
        self.assertEqual(move_workspace_selection(0, -1), 0)
        self.assertEqual(move_workspace_selection(0, 1), 1)
        self.assertEqual(move_workspace_selection(1, 1), 2)
        self.assertEqual(move_workspace_selection(2, 1), 2)

    def test_maps_direct_action_keys_case_insensitively(self) -> None:
        self.assertEqual(workspace_action_for_keysym("s"), "save")
        self.assertEqual(workspace_action_for_keysym("S"), "save")
        self.assertEqual(workspace_action_for_keysym("l"), "load")
        self.assertEqual(workspace_action_for_keysym("L"), "load")
        self.assertEqual(workspace_action_for_keysym("o"), "open")
        self.assertEqual(workspace_action_for_keysym("O"), "open")
        self.assertIsNone(workspace_action_for_keysym("Return"))


class WorkspaceFileOpeningTests(unittest.TestCase):
    def test_opens_existing_workspace_with_windows_default_application(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "workspace.json"
            path.write_text("{}\n", encoding="utf-8")

            with mock.patch(
                "commdeck.workspace.os.startfile"
            ) as startfile:
                open_workspace_file(path)

            startfile.assert_called_once_with(str(path))

    def test_rejects_open_when_workspace_has_not_been_saved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "workspace.json"

            with self.assertRaisesRegex(
                OSError,
                "no workspace has been saved yet",
            ):
                open_workspace_file(path)


class WorkspaceMatchingTests(unittest.TestCase):
    def test_matches_packaged_app_after_version_and_architecture_update(self) -> None:
        saved = make_window(
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_1.0.0.0_x64__publisher\olk.exe"
        )
        live = LiveWindow(
            10, 100,
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_2.0.0.0_arm64__publisher\olk.exe",
        )

        matches, missing = match_workspace_windows((saved,), (live,))

        self.assertEqual(matches, ((saved, live),))
        self.assertEqual(missing, ())

    def test_packaged_matching_preserves_publisher_and_executable_identity(self) -> None:
        saved = make_window(
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_1.0.0.0_x64__publisher\olk.exe"
        )
        for executable in (
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_2.0.0.0_x64__other\olk.exe",
            r"C:\Program Files\WindowsApps"
            r"\Other.Mail_2.0.0.0_x64__publisher\olk.exe",
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_2.0.0.0_x64__publisher\helper.exe",
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_2.0.0.0_x64__publisher\sub\olk.exe",
            r"C:\Apps\Example.Mail_2.0.0.0_x64__publisher\olk.exe",
        ):
            with self.subTest(executable=executable):
                live = LiveWindow(10, 100, executable)
                self.assertEqual(
                    match_workspace_windows((saved,), (live,)), ((), (saved,)),
                )

    def test_ignores_windows_powershell_and_windows_terminal(self) -> None:
        self.assertTrue(
            _is_ignored_workspace_executable(
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            )
        )
        self.assertTrue(
            _is_ignored_workspace_executable(r"C:\Apps\WindowsTerminal.exe")
        )
        self.assertFalse(_is_ignored_workspace_executable(r"C:\Apps\pwsh.exe"))
        self.assertFalse(_is_ignored_workspace_executable(r"C:\Windows\cmd.exe"))

    def test_uses_each_matching_live_window_only_once(self) -> None:
        saved = (make_window(), make_window())
        live = [LiveWindow(10, 100, r"c:\apps\example\EXAMPLE.exe")]

        matches, missing = match_workspace_windows(saved, live)

        self.assertEqual(len(matches), 1)
        self.assertEqual(len(missing), 1)
        self.assertEqual(matches[0][1].handle, 10)

    def test_distinguishes_edge_browser_from_edge_hosted_application(self) -> None:
        executable = r"C:\Program Files\Edge\msedge.exe"
        saved = (
            replace(
                make_window(executable),
                application="Microsoft Edge",
                application_id="MSEdge",
            ),
            replace(
                make_window(executable),
                application="TickTick",
                application_id="ticktick.example!App",
            ),
        )
        live = [
            LiveWindow(10, 100, executable, "TickTick - Work - TickTick"),
            LiveWindow(20, 200, executable, "Research - Microsoft Edge"),
        ]

        matches, missing = match_workspace_windows(saved, live)

        self.assertEqual([item[1].handle for item in matches], [20, 10])
        self.assertEqual(missing, ())

    def test_matches_file_explorer_without_requiring_folder_title_identity(
        self,
    ) -> None:
        executable = r"C:\Windows\explorer.exe"
        saved = (
            replace(
                make_window(executable),
                application="File Explorer",
                application_id="Microsoft.Windows.Explorer",
            ),
        )
        live = [LiveWindow(10, 100, executable, "Downloads")]

        matches, missing = match_workspace_windows(saved, live)

        self.assertEqual([item[1].handle for item in matches], [10])
        self.assertEqual(missing, ())


class FakeDesktop:
    def __init__(self, captured: tuple[WorkspaceWindow, ...]) -> None:
        self.captured = captured
        self.live: list[LiveWindow] = []
        self.placed: list[tuple[int, WorkspaceWindow]] = []

    def capture_windows(
        self,
        _excluded_process_id: int,
    ) -> tuple[tuple[WorkspaceWindow, ...], int]:
        return self.captured, 1

    def live_windows(self, _excluded_process_id: int) -> list[LiveWindow]:
        return list(self.live)

    def displays(self) -> list[Display]:
        return [Display(r"\\.\DISPLAY1", Bounds(0, 0, 1920, 1040))]

    def place_window(
        self,
        handle: int,
        placement: WorkspaceWindow,
        _displays: object,
    ) -> None:
        self.placed.append((handle, placement))


class FakeStarter:
    def __init__(self, desktop: FakeDesktop) -> None:
        self.desktop = desktop
        self.started: list[str] = []

    def run(self, placement: WorkspaceWindow) -> None:
        self.started.append(placement.executable)
        self.desktop.live.append(
            LiveWindow(
                20,
                200,
                placement.executable,
                placement.application,
            )
        )


class WorkspaceManagerTests(unittest.TestCase):
    def test_already_open_updated_package_does_not_launch_or_wait(self) -> None:
        saved = make_window(
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_1.0.0.0_x64__publisher\olk.exe"
        )
        desktop = FakeDesktop((saved,))
        desktop.live = [LiveWindow(
            10, 100,
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_2.0.0.0_x64__publisher\olk.exe",
        )]
        store = mock.Mock(spec=WorkspaceStore)
        store.load.return_value = WorkspaceSnapshot(datetime.now(UTC), (saved,))
        starter = mock.Mock()
        manager = WorkspaceManager(desktop, store, starter, process_id=999)

        with mock.patch("commdeck.workspace.time.sleep") as sleep:
            result = manager.load_saved()

        starter.run.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual(result, LoadResult(1, 0, 0))
        self.assertEqual([item[0] for item in desktop.placed], [10])

    def test_finishes_when_launched_package_appears_at_updated_path(self) -> None:
        saved = make_window(
            r"C:\Program Files\WindowsApps"
            r"\Example.Mail_1.0.0.0_x64__publisher\olk.exe"
        )
        desktop = FakeDesktop((saved,))
        store = mock.Mock(spec=WorkspaceStore)
        store.load.return_value = WorkspaceSnapshot(datetime.now(UTC), (saved,))
        starter = mock.Mock()
        manager = WorkspaceManager(desktop, store, starter, process_id=999)
        elapsed = 0.0

        def advance(seconds: float) -> None:
            nonlocal elapsed
            elapsed += seconds
            desktop.live = [LiveWindow(
                10, 100,
                r"C:\Program Files\WindowsApps"
                r"\Example.Mail_2.0.0.0_x64__publisher\olk.exe",
            )]

        with (
            mock.patch(
                "commdeck.workspace.time.monotonic", side_effect=lambda: elapsed,
            ),
            mock.patch("commdeck.workspace.time.sleep", side_effect=advance),
        ):
            result = manager.load_saved()

        starter.run.assert_called_once_with(saved)
        self.assertEqual(result, LoadResult(1, 1, 0))
        self.assertLess(elapsed, 1.3)

    def test_load_only_restores_without_creating_a_panel(self):
        from commdeck.workspace import main

        with (mock.patch("commdeck.workspace.WindowsWorkspaceDesktop") as desktop,
              mock.patch("commdeck.workspace.WorkspaceManager") as manager,
              mock.patch("commdeck.workspace.WorkspaceRunner") as panel):
            self.assertEqual(main(["--load-only"]), 0)
        desktop.return_value.enable_dpi_awareness.assert_called_once_with()
        manager.return_value.load_saved.assert_called_once_with()
        panel.assert_not_called()

    def test_load_only_failure_returns_nonzero(self):
        from commdeck.workspace import main

        with (mock.patch("commdeck.workspace.WindowsWorkspaceDesktop"),
              mock.patch("commdeck.workspace.WorkspaceManager") as manager,
              mock.patch("commdeck.workspace.sys.stderr")):
            manager.return_value.load_saved.side_effect = OSError("missing snapshot")
            self.assertEqual(main(["--load-only"]), 1)

    def test_waits_for_slow_windows_and_stops_after_one_minute(self) -> None:
        for appears_at in (30.0, 59.0, None):
            with self.subTest(appears_at=appears_at):
                window = make_window()
                desktop = FakeDesktop((window,))
                store = mock.Mock(spec=WorkspaceStore)
                store.load.return_value = WorkspaceSnapshot(
                    datetime.now(UTC), (window,)
                )
                starter = mock.Mock()
                manager = WorkspaceManager(desktop, store, starter, process_id=999)
                elapsed = 0.0

                def advance(seconds: float) -> None:
                    nonlocal elapsed
                    elapsed += seconds
                    if (
                        appears_at is not None
                        and elapsed >= appears_at
                        and not desktop.live
                    ):
                        desktop.live.append(LiveWindow(20, 200, window.executable))

                with (
                    mock.patch(
                        "commdeck.workspace.time.monotonic",
                        side_effect=lambda: elapsed,
                    ),
                    mock.patch("commdeck.workspace.time.sleep", side_effect=advance),
                ):
                    result = manager.load_saved()

                starter.run.assert_called_once_with(window)
                self.assertEqual(result.started_count, 1)
                if appears_at is None:
                    self.assertEqual(result.restored_count, 0)
                    self.assertEqual(result.missing_count, 1)
                    self.assertGreaterEqual(elapsed, 60.0)
                    self.assertLess(elapsed, 61.3)
                else:
                    self.assertEqual(result.restored_count, 1)
                    self.assertEqual(result.missing_count, 0)
                    self.assertEqual([item[0] for item in desktop.placed], [20, 20])
                    self.assertGreaterEqual(elapsed, appears_at)
                    self.assertLess(elapsed, appears_at + 1.3)

    def test_saves_current_capture_to_the_store(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            window = make_window()
            desktop = FakeDesktop((window,))
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            manager = WorkspaceManager(
                desktop,
                store,
                FakeStarter(desktop),
                process_id=999,
            )

            result = manager.save_current()

            self.assertEqual((result.saved_count, result.skipped_count), (1, 1))
            self.assertEqual(store.load().windows, (window,))

    def test_excludes_shell_hosts_when_saving(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            powershell = make_window(
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            )
            terminal = make_window(
                r"C:\Program Files\WindowsApps\Terminal\WindowsTerminal.exe"
            )
            application = make_window(r"C:\Apps\Example\example.exe")
            desktop = FakeDesktop((powershell, terminal, application))
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            manager = WorkspaceManager(
                desktop,
                store,
                FakeStarter(desktop),
                process_id=999,
            )

            result = manager.save_current()

            self.assertEqual(result.saved_count, 1)
            self.assertEqual(store.load().windows, (application,))

    def test_does_not_restore_shell_hosts_from_an_existing_snapshot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            powershell = make_window(
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            )
            terminal = make_window(
                r"C:\Program Files\WindowsApps\Terminal\WindowsTerminal.exe"
            )
            application = make_window(r"C:\Apps\Example\example.exe")
            desktop = FakeDesktop((powershell, terminal, application))
            starter = FakeStarter(desktop)
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            store.save(
                WorkspaceSnapshot(
                    datetime.now(UTC),
                    (powershell, terminal, application),
                )
            )
            manager = WorkspaceManager(
                desktop,
                store,
                starter,
                process_id=999,
            )

            with mock.patch("commdeck.workspace.time.sleep"):
                result = manager.load_saved()

            self.assertEqual(starter.started, [application.executable])
            self.assertEqual(result.restored_count, 1)
            self.assertEqual(result.started_count, 1)
            self.assertEqual(result.missing_count, 0)
            self.assertEqual([item[0] for item in desktop.placed], [20, 20])

    def test_reuses_open_window_runs_missing_and_places_both(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            first = make_window(r"C:\Apps\One\one.exe")
            second = make_window(r"C:\Apps\Two\two.exe")
            desktop = FakeDesktop((first, second))
            desktop.live.append(LiveWindow(10, 100, first.executable))
            starter = FakeStarter(desktop)
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            store.save(WorkspaceSnapshot(datetime.now(UTC), (first, second)))
            manager = WorkspaceManager(
                desktop,
                store,
                starter,
                process_id=999,
            )

            with mock.patch("commdeck.workspace.time.sleep"):
                result = manager.load_saved()

            self.assertEqual(starter.started, [second.executable])
            self.assertEqual(result.restored_count, 2)
            self.assertEqual(result.started_count, 1)
            self.assertEqual(result.missing_count, 0)
            self.assertEqual([item[0] for item in desktop.placed], [10, 20, 20])

    def test_does_not_start_another_window_when_application_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            first = make_window()
            second = make_window()
            desktop = FakeDesktop((first, second))
            desktop.live.append(LiveWindow(10, 100, first.executable))
            starter = FakeStarter(desktop)
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            store.save(WorkspaceSnapshot(datetime.now(UTC), (first, second)))
            manager = WorkspaceManager(
                desktop,
                store,
                starter,
                process_id=999,
            )

            with mock.patch("commdeck.workspace.time.sleep"):
                result = manager.load_saved()

            self.assertEqual(starter.started, [])
            self.assertEqual(result.restored_count, 1)
            self.assertEqual(result.started_count, 0)
            self.assertEqual(result.missing_count, 1)
            self.assertEqual([item[0] for item in desktop.placed], [10])

    def test_starts_one_instance_for_duplicate_missing_saved_windows(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            first = make_window()
            second = make_window()
            desktop = FakeDesktop((first, second))
            starter = FakeStarter(desktop)
            store = WorkspaceStore(Path(temporary_directory) / "workspace.json")
            store.save(WorkspaceSnapshot(datetime.now(UTC), (first, second)))
            manager = WorkspaceManager(
                desktop,
                store,
                starter,
                process_id=999,
            )

            with mock.patch("commdeck.workspace.time.sleep"):
                result = manager.load_saved()

            self.assertEqual(starter.started, [first.executable])
            self.assertEqual(result.restored_count, 1)
            self.assertEqual(result.started_count, 1)
            self.assertEqual(result.missing_count, 1)
            self.assertEqual([item[0] for item in desktop.placed], [20, 20])


if __name__ == "__main__":
    unittest.main()
