"""Tests for Flight's lifecycle, activation, and bounded background work."""

from __future__ import annotations

import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from commdeck.configuration import ConfigurationError
from commdeck.flight import (
    FlightRuntime,
    _show_configuration_error,
    WindowsFlightDesktop,
    WindowsSingleInstance,
    run_color_picker,
    run_date_time,
    run_files,
    run_workspace,
    main,
    should_open_prompt,
)


class FilesDispatchTests(unittest.TestCase):
    def test_audio_service_status_reads_only_enabled_commands_and_marks_failure(self):
        runtime = object.__new__(FlightRuntime)
        runtime._services = mock.Mock()
        runtime._command_config = SimpleNamespace(active_commands=(
            SimpleNamespace(operation="service", target="microphone"),
        ))

        def enabled(target):
            if target == "microphone":
                raise OSError("No device")
            return False

        runtime._services.enabled.side_effect = enabled
        self.assertEqual(runtime._service_states(), {
            "keep_awake": False, "keep_active": False,
            "windows_startup": False, "microphone": None,
        })
        self.assertNotIn(mock.call("sound"), runtime._services.enabled.call_args_list)

    def test_runs_through_the_source_checkout_script(self) -> None:
        with mock.patch(
            "commdeck.flight.subprocess.Popen"
        ) as popen:
            run_files()

        arguments = popen.call_args.args[0]
        self.assertEqual(Path(arguments[1]).name, "run_files.py")
        self.assertEqual(Path(arguments[1]).parent.name, "scripts")

class DateTimeDispatchTests(unittest.TestCase):
    def test_runs_through_the_source_checkout_script(self) -> None:
        with mock.patch(
            "commdeck.flight.subprocess.Popen"
        ) as popen:
            run_date_time()

        arguments = popen.call_args.args[0]
        self.assertEqual(Path(arguments[1]).name, "run_date_time.py")
        self.assertEqual(Path(arguments[1]).parent.name, "scripts")


class WorkspaceDispatchTests(unittest.TestCase):
    def test_runs_through_the_source_checkout_script(self) -> None:
        with mock.patch(
            "commdeck.flight.subprocess.Popen"
        ) as popen:
            run_workspace()

        arguments = popen.call_args.args[0]
        self.assertEqual(Path(arguments[1]).name, "run_workspace.py")
        self.assertEqual(Path(arguments[1]).parent.name, "scripts")


class ActivationTests(unittest.TestCase):
    def test_opens_only_on_a_new_liftoff_press(self) -> None:
        self.assertTrue(should_open_prompt(False, True, False, False))
        self.assertFalse(should_open_prompt(True, True, False, False))
        self.assertFalse(should_open_prompt(False, False, False, False))

    def test_does_not_open_over_a_prompt_or_running_utility(self) -> None:
        self.assertFalse(should_open_prompt(False, True, True, False))
        self.assertFalse(should_open_prompt(False, True, False, True))

class FakeRoot:
    """Run selected timer callbacks without opening a desktop window."""

    def __init__(self) -> None:
        self.callbacks: dict[str, tuple[int, object]] = {}
        self.sequence = 0
        self.destroyed = False
        self.report_callback_exception = None
        self.bindings: dict[str, object] = {}
        self.iconified = False
        self.title_text = ""
        self.geometry_text = ""
        self.icon_path = ""
        self.protocols: dict[str, object] = {}

    def after(self, delay: int, callback: object) -> str:
        self.sequence += 1
        timer_id = str(self.sequence)
        self.callbacks[timer_id] = (delay, callback)
        return timer_id

    def after_cancel(self, timer_id: str) -> None:
        self.callbacks.pop(timer_id, None)

    def fire(self, delay: int) -> None:
        for timer_id, (scheduled_delay, callback) in tuple(self.callbacks.items()):
            if scheduled_delay == delay:
                del self.callbacks[timer_id]
                callback()
                return
        raise AssertionError(f"No callback scheduled for {delay} ms")

    def withdraw(self) -> None:
        pass

    def title(self, text: str) -> None:
        self.title_text = text

    def geometry(self, text: str) -> None:
        self.geometry_text = text

    def iconbitmap(self, *, default: str) -> None:
        self.icon_path = default

    def protocol(self, name: str, callback: object) -> None:
        self.protocols[name] = callback

    def iconify(self) -> None:
        self.iconified = True

    def update_idletasks(self) -> None:
        pass

    def wm_frame(self) -> str:
        return "0x42"

    def winfo_id(self) -> int:
        return 42

    def bind(self, event: str, callback: object) -> None:
        self.bindings[event] = callback

    def event_generate(self, event: str, **_kwargs: object) -> None:
        self.bindings[event](object())

    def destroy(self) -> None:
        self.destroyed = True

    def mainloop(self) -> None:
        pass


def application_snapshot(
    revision: int = 1, *, refreshing: bool = False, error: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        revision=revision,
        applications=(),
        error=error,
        is_refreshing=refreshing,
        completed_at=time.monotonic(),
    )


def taskbar_snapshot(
    revision: int = 1, *, refreshing: bool = False, error: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        revision=revision,
        buttons=(),
        error=error,
        is_refreshing=refreshing,
        completed_at=time.monotonic(),
    )


class TaskbarIconTests(unittest.TestCase):
    def test_loads_exact_native_sizes_and_releases_each_handle_once(self) -> None:
        from commdeck.flight import WindowsTaskbarIcons

        user32 = mock.Mock()
        user32.GetSystemMetrics.side_effect = [16, 16, 32, 32]
        user32.LoadImageW.side_effect = [101, 102]
        path = Path("icon.ico")
        with mock.patch("commdeck.flight.ctypes.WinDLL", return_value=user32):
            icons = WindowsTaskbarIcons(42, path)
        self.assertEqual(user32.LoadImageW.call_args_list, [
            mock.call(None, str(path), 1, 16, 16, 0x10),
            mock.call(None, str(path), 1, 32, 32, 0x10),
        ])
        self.assertEqual(user32.SendMessageW.call_args_list, [
            mock.call(42, 0x80, 0, 101), mock.call(42, 0x80, 1, 102),
        ])
        icons.close()
        icons.close()
        self.assertEqual(user32.DestroyIcon.call_args_list, [
            mock.call(101), mock.call(102),
        ])

    def test_partial_load_failure_releases_icons_without_attaching_them(self) -> None:
        from commdeck.flight import WindowsTaskbarIcons

        user32 = mock.Mock()
        user32.GetSystemMetrics.side_effect = [16, 16, 32, 32]
        user32.LoadImageW.side_effect = [101, None]
        with mock.patch("commdeck.flight.ctypes.WinDLL", return_value=user32):
            with self.assertRaises(OSError):
                WindowsTaskbarIcons(42, Path("icon.ico"))
        user32.DestroyIcon.assert_called_once_with(101)
        user32.SendMessageW.assert_not_called()

    def test_icon_has_native_small_and_scaled_windows_sizes(self) -> None:
        import struct
        from commdeck.flight import TASKBAR_ICON_PATH

        data = TASKBAR_ICON_PATH.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = set()
        for index in range(count):
            width, height, _colors, _reserved, planes, depth, length, offset = (
                struct.unpack_from("<BBBBHHII", data, 6 + index * 16)
            )
            width, height = width or 256, height or 256
            sizes.add(width)
            self.assertEqual((height, planes, depth), (width, 1, 32))
            self.assertLessEqual(offset + length, len(data))
            self.assertEqual(
                struct.unpack_from("<Iii", data, offset),
                (40, width, height * 2),
            )
        self.assertEqual(sizes, {16, 20, 24, 32, 40, 48, 64, 128, 256})


class FlightLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = FakeRoot()
        self.desktop = mock.Mock()
        self.desktop.key_is_pressed.return_value = False
        self.action = mock.Mock()
        for name, kwargs in (
            ("commdeck.services.ServiceController.workspace_startup_enabled",
             {"return_value": False}),
            ("tkinter.Tk", {"return_value": self.root}),
            ("commdeck.flight.WindowsTaskbarIcons", {}),
            ("commdeck.flight.WindowsApplicationSource", {}),
            ("commdeck.flight.ApplicationIndex", {}),
            ("commdeck.flight.WindowsTaskbarDesktop", {}),
            ("commdeck.flight.WindowsQuickActionDesktop", {}),
            ("commdeck.flight.TaskbarIndex", {}),
        ):
            patcher = mock.patch(name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        hook_patcher = mock.patch(
            "commdeck.flight.WindowsLiftoffHook"
        )
        self.liftoff_hook = hook_patcher.start()
        self.addCleanup(hook_patcher.stop)
        self.app = FlightRuntime(
            self.desktop,
            actions={"example": self.action},
        )
        self.application_index = self.app._application_index
        self.taskbar_index = self.app._taskbar_index
        self.quick_action_desktop = self.app._quick_action_desktop
        self.application_index.snapshot.return_value = application_snapshot()
        self.taskbar_index.snapshot.return_value = taskbar_snapshot()
        self.taskbar_index.current_entries.return_value = ()
        self.addCleanup(self.app.stop)

    def test_idle_activation_never_reads_inventories_or_creates_windows(self) -> None:
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._poll_activation()
            for _ in range(2000):
                self.root.fire(self.app._POLL_MS)

        self.application_index.snapshot.assert_not_called()
        self.taskbar_index.snapshot.assert_not_called()
        self.taskbar_index.current_entries.assert_not_called()
        prompt.assert_not_called()
        self.assertIsNone(self.app._print_key)
        self.assertEqual(len(self.root.callbacks), 1)

    def test_restart_cleans_up_once_and_marks_request(self) -> None:
        self.app._liftoff_hook = mock.Mock()
        hook = self.app._liftoff_hook
        self.app._services = mock.Mock()
        self.app._schedule(100, mock.Mock())
        self.assertFalse(self.app.restart_requested)

        self.app._run_command("restart_flight")
        self.app._run_command("restart_flight")

        self.assertTrue(self.app.restart_requested)
        self.assertTrue(self.app._stopped)
        self.assertTrue(self.root.destroyed)
        self.assertEqual(self.root.callbacks, {})
        hook.stop.assert_called_once_with()
        self.app._services.stop.assert_called_once_with()

    def test_stopping_does_not_request_restart(self) -> None:
        self.app.stop()
        self.app._run_command("restart_flight")
        self.assertFalse(self.app.restart_requested)

    def test_workspace_startup_off_opens_prompt_without_launching(self):
        self.app._services = mock.Mock()
        self.app._services.workspace_startup_enabled.return_value = False
        with (mock.patch.object(self.app, "_open_prompt") as prompt,
              mock.patch("commdeck.flight._run_script") as run_script):
            self.app._start_workspace_or_prompt()
        prompt.assert_called_once_with()
        run_script.assert_not_called()

    def test_workspace_startup_runs_once_and_releases_flight_after_completion(self):
        self.app._services = mock.Mock()
        self.app._services.workspace_startup_enabled.return_value = True
        child = mock.Mock(pid=42)
        child.poll.return_value = None
        self.app._activation_mode = "hook"
        with mock.patch("commdeck.flight._run_script", return_value=child) as run:
            self.app._start_workspace_or_prompt()
        run.assert_called_once_with("run_workspace.py", "--load-only")
        self.assertTrue(self.app._utility_is_busy())
        self.app._handle_liftoff()
        self.desktop.focus_process_window.assert_not_called()
        child.poll.return_value = child.returncode = 0
        with mock.patch.object(self.app, "_open_prompt") as prompt:
            self.root.fire(self.app._POLL_MS)
            self.root.fire(0)
        prompt.assert_called_once_with()
        self.assertFalse(self.app._workspace_starting)
        self.assertIsNone(self.app._active_process)

    def test_workspace_startup_failure_reports_and_releases_flight(self):
        self.app._workspace_starting = True
        self.app._active_process = mock.Mock(returncode=1)
        self.app._active_process.poll.return_value = 1
        with mock.patch("tkinter.messagebox.showerror") as error:
            self.app._reap_finished_child()
        error.assert_called_once()
        self.assertFalse(self.app._workspace_starting)
        self.assertIsNone(self.app._active_process)

    def test_hook_delivery_opens_on_the_tk_event_loop(self) -> None:
        self.app._start_activation()
        on_liftoff = self.liftoff_hook.call_args.args[1]
        with mock.patch.object(self.app, "_open_prompt") as open_prompt:
            on_liftoff()

        open_prompt.assert_called_once_with()
        self.assertEqual(self.app._activation_mode, "hook")
        self.desktop.key_is_pressed.assert_called_once_with(0xA1)

    def test_liftoff_refocuses_visible_deck_input(self) -> None:
        prompt = self.app._prompt = mock.Mock()

        self.app._handle_liftoff()

        prompt.focus_input.assert_called_once_with()

    def test_liftoff_refocuses_visible_applications_input(self) -> None:
        panel = self.app._applications_panel = mock.Mock()

        self.app._handle_liftoff()

        panel.focus_input.assert_called_once_with()

    def test_liftoff_refocuses_active_child_process_window(self) -> None:
        child = self.app._active_process = mock.Mock(pid=42)
        child.poll.return_value = None

        self.app._handle_liftoff()

        self.desktop.focus_process_window.assert_called_once_with(42)

    def test_polling_fallback_refocuses_visible_applications_input(self) -> None:
        panel = self.app._applications_panel = mock.Mock()
        self.app._liftoff_was_pressed = False
        self.desktop.key_is_pressed.return_value = True

        self.app._poll_activation()

        panel.focus_input.assert_called_once_with()

    def test_explicit_taskbar_activation_opens_deck(self) -> None:
        with (
            mock.patch("tkinter.Tk", return_value=self.root),
            mock.patch("commdeck.flight.DeckPrompt") as prompt,
        ):
            app = FlightRuntime(
                self.desktop,
                actions={"example": self.action},
                show_taskbar=True,
            )
            self.addCleanup(app.stop)
            self.root.event_generate("<Map>")

        icon_owner = app._taskbar_icons
        self.assertIsNotNone(icon_owner)
        self.assertTrue(self.root.iconified)
        self.assertEqual(self.root.title_text, "CommDeck")
        self.assertTrue(
            self.root.icon_path.endswith(
                str(Path("assets") / "icon.ico"),
            ),
        )
        self.assertEqual(self.root.geometry_text, "1x1+-32000+-32000")
        prompt.assert_called_once()

        prompt.return_value.close.side_effect = app._prompt_closed
        self.root.event_generate("<Map>")
        prompt.return_value.close.assert_called_once_with()
        self.assertIsNone(app._prompt)

        self.root.protocols["WM_DELETE_WINDOW"]()
        self.assertTrue(app._stopped)
        self.assertTrue(self.root.destroyed)
        self.assertIsNone(app._taskbar_icons)
        icon_owner.close.assert_called_once_with()

    def test_taskbar_activation_closes_visible_in_process_panels(self) -> None:
        with mock.patch("tkinter.Tk", return_value=self.root):
            app = FlightRuntime(
                self.desktop,
                actions={"example": self.action},
                show_taskbar=True,
            )
            self.addCleanup(app.stop)
            panels = [mock.Mock(), mock.Mock(), mock.Mock()]
            app._applications_panel = panels[0]
            app._date_time_panel = panels[1]
            app._theme_panel = panels[2]

            self.root.event_generate("<Map>")

        for panel in panels:
            panel.close.assert_called_once_with()

    def test_hook_installation_failure_uses_polling_fallback(self) -> None:
        self.liftoff_hook.return_value.start.side_effect = OSError(
            "Hook unavailable"
        )

        with mock.patch("sys.stderr"):
            self.app._start_activation()

        self.assertEqual(self.app._activation_mode, "poll")
        self.root.fire(0)
        self.assertEqual(
            [delay for delay, _callback in self.root.callbacks.values()],
            [self.app._POLL_MS],
        )

    def test_hook_mode_polls_child_only_while_it_is_running(self) -> None:
        child = self.app._active_process = mock.Mock()
        child.poll.side_effect = [None, 0]
        self.app._activation_mode = "hook"

        self.app._watch_active_process()
        self.root.fire(self.app._POLL_MS)
        self.assertIs(self.app._active_process, child)
        self.root.fire(self.app._POLL_MS)

        self.assertIsNone(self.app._active_process)
        self.assertFalse(self.root.callbacks)

    def test_held_key_opens_once_and_escape_allows_a_fresh_press(self) -> None:
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.desktop.key_is_pressed.return_value = True
            self.app._poll_activation()
            self.root.fire(self.app._POLL_MS)
            self.assertEqual(prompt.call_count, 1)

            self.app._prompt_closed()
            self.assertFalse(self.root.destroyed)
            self.root.fire(self.app._POLL_MS)
            self.assertEqual(prompt.call_count, 1)

            self.desktop.key_is_pressed.return_value = False
            self.root.fire(self.app._POLL_MS)
            self.desktop.key_is_pressed.return_value = True
            self.root.fire(self.app._POLL_MS)
            self.assertEqual(prompt.call_count, 1)
            prompt.return_value.show.assert_called_once()

    def test_reopen_reuses_prompt_with_current_dynamic_state(self) -> None:
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._open_prompt()
            self.app._prompt_closed()
            self.app._taskbar_map_toggled(True)
            self.taskbar_index.current_entries.return_value = (
                mock.sentinel.entry,
            )
            self.taskbar_index.snapshot.return_value = taskbar_snapshot(
                2, refreshing=True,
            )

            self.app._open_prompt()

        prompt.assert_called_once()
        prompt.return_value.show.assert_called_once_with(
            taskbar_entries=(mock.sentinel.entry,),
            taskbar_loading=True,
            taskbar_map_enabled=True,
            command_map_enabled=False,
        )

    def test_failed_prompt_open_keeps_activation_alive_without_repeating(self) -> None:
        self.desktop.key_is_pressed.return_value = True
        with mock.patch.object(
            self.app, "_open_prompt", side_effect=OSError("Display unavailable"),
        ) as open_prompt:
            with self.assertRaisesRegex(OSError, "Display unavailable"):
                self.app._poll_activation()
            self.root.fire(self.app._POLL_MS)

        open_prompt.assert_called_once_with()
        self.assertEqual(len(self.root.callbacks), 1)

    def test_open_uses_cache_and_remembers_panel_choices(self) -> None:
        self.app._taskbar_map_toggled(True)
        self.app._command_map_toggled(True)
        with (
            mock.patch("commdeck.flight.DeckPrompt") as prompt,
            mock.patch("commdeck.flight.load_command_config") as load,
        ):
            self.app._open_prompt()

        load.assert_not_called()
        self.taskbar_index.request_refresh.assert_not_called()
        self.taskbar_index.current_entries.assert_called_once_with()
        self.assertIs(
            prompt.call_args.kwargs["command_config"],
            self.app._command_config,
        )
        self.assertTrue(prompt.call_args.kwargs["taskbar_map_enabled"])
        self.assertTrue(prompt.call_args.kwargs["command_map_enabled"])
        self.assertFalse(prompt.call_args.kwargs["taskbar_loading"])

    def test_startup_warmup_builds_one_hidden_prompt(self) -> None:
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._warm_prompt()
            self.app._warm_prompt()

        prompt.assert_called_once()
        self.assertFalse(prompt.call_args.kwargs["show_on_create"])
        self.assertIs(self.app._cached_prompt, prompt.return_value)
        self.assertIsNone(self.app._prompt)

    def test_first_open_stays_available_while_taskbar_scan_is_pending(self) -> None:
        self.taskbar_index.snapshot.return_value = taskbar_snapshot(
            0, refreshing=True,
        )
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._open_prompt()
            self.assertTrue(prompt.call_args.kwargs["taskbar_loading"])
            self.root.fire(self.app._RESULT_POLL_MS)
            prompt.return_value.update_taskbar_entries.assert_not_called()

            self.taskbar_index.snapshot.return_value = taskbar_snapshot(1)
            self.root.fire(self.app._RESULT_POLL_MS)

        prompt.return_value.update_taskbar_entries.assert_called_once_with(
            (), announce=False,
        )
        self.assertIsNone(self.app._index_poll_id)
        self.assertFalse(self.root.callbacks)

    def test_stale_cache_requests_refresh_without_waiting_for_it(self) -> None:
        snapshot = taskbar_snapshot()
        snapshot.completed_at = time.monotonic() - 120
        self.taskbar_index.snapshot.return_value = snapshot
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._open_prompt()
        self.taskbar_index.request_refresh.assert_called_once_with()
        prompt.assert_called_once()

    def test_hidden_periodic_refresh_does_not_enumerate_live_windows(self) -> None:
        self.app._periodic_taskbar_refresh()

        self.taskbar_index.request_refresh.assert_called_once_with()
        self.taskbar_index.snapshot.assert_not_called()
        self.taskbar_index.current_entries.assert_not_called()
        self.application_index.snapshot.assert_not_called()
        self.assertEqual(
            [delay for delay, _ in self.root.callbacks.values()],
            [self.app._TASKBAR_REFRESH_MS],
        )

    def test_manual_refresh_updates_only_its_visible_window(self) -> None:
        self.app._prompt = mock.Mock()
        self.app._taskbar_revision = 1
        self.taskbar_index.snapshot.return_value = taskbar_snapshot(
            1, refreshing=True,
        )
        self.app._request_taskbar_refresh()
        self.app._watch_visible_indexes()
        self.assertEqual(len(self.root.callbacks), 1)
        self.root.fire(self.app._RESULT_POLL_MS)
        self.assertEqual(len(self.root.callbacks), 1)

        self.taskbar_index.snapshot.return_value = taskbar_snapshot(2)
        self.root.fire(self.app._RESULT_POLL_MS)

        self.app._prompt.update_taskbar_entries.assert_called_once_with(
            (), announce=True,
        )
        self.application_index.snapshot.assert_not_called()
        self.assertFalse(self.root.callbacks)

    def test_failed_manual_refresh_keeps_existing_taskbar_entries(self) -> None:
        self.app._prompt = mock.Mock()
        self.app._taskbar_revision = 1
        self.app._request_taskbar_refresh()
        self.taskbar_index.snapshot.return_value = taskbar_snapshot(
            2, error="Scan failed",
        )
        self.root.fire(self.app._RESULT_POLL_MS)

        self.app._prompt.report_taskbar_refresh_error.assert_called_once_with(
            "Scan failed",
        )
        self.app._prompt.update_taskbar_entries.assert_not_called()
        self.taskbar_index.current_entries.assert_not_called()
        self.assertFalse(self.root.callbacks)

    def test_dismissal_cancels_pending_inventory_observation(self) -> None:
        self.app._prompt = mock.Mock()
        self.app._request_taskbar_refresh()
        self.app._prompt_closed()

        self.assertFalse(self.root.callbacks)
        self.assertFalse(self.app._manual_taskbar_refresh_pending)
        self.assertFalse(self.root.destroyed)

    def test_applications_update_after_scan_and_then_stop_polling(self) -> None:
        self.application_index.snapshot.return_value = application_snapshot(
            1, refreshing=True,
        )
        with mock.patch(
            "commdeck.flight.ApplicationsPanel",
        ) as window:
            self.app._open_applications()
            self.assertTrue(window.call_args.kwargs["loading"])
            self.assertIn("on_show_in_folder", window.call_args.kwargs)
            self.assertIn("on_show_in_new_tab", window.call_args.kwargs)
            self.app._request_application_refresh()
            self.root.fire(self.app._RESULT_POLL_MS)
            self.application_index.snapshot.return_value = application_snapshot(
                2, error="Inventory unavailable",
            )
            self.root.fire(self.app._RESULT_POLL_MS)

        window.return_value.update_applications.assert_called_once_with(
            (), error="Inventory unavailable", announce=True,
        )
        self.taskbar_index.snapshot.assert_not_called()
        self.assertFalse(self.root.callbacks)

    def test_delayed_dispatch_blocks_activation_and_duplicate_commands(self) -> None:
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._schedule_command("example")
            self.app._schedule_command("example")
            self.desktop.key_is_pressed.return_value = True
            self.app._poll_activation()
            prompt.assert_not_called()
            self.action.assert_not_called()
            self.root.fire(self.app._RUN_DELAY_MS)

        self.action.assert_called_once_with()
        self.assertIs(self.app._active_process, self.action.return_value)
        self.assertFalse(self.app._command_pending)

    def test_activation_poll_releases_finished_child(self) -> None:
        self.action.return_value.poll.side_effect = [None, 0]
        self.app._schedule_command("example")
        self.root.fire(self.app._RUN_DELAY_MS)

        self.app._poll_activation()
        self.assertTrue(self.app._utility_is_busy())
        self.root.fire(self.app._POLL_MS)

        self.assertFalse(self.app._utility_is_busy())
        self.assertEqual(
            [delay for delay, _callback in self.root.callbacks.values()],
            [self.app._POLL_MS],
        )
        self.application_index.snapshot.assert_not_called()
        self.taskbar_index.snapshot.assert_not_called()

    def test_finished_child_does_not_consume_next_shift_activation(self) -> None:
        self.action.return_value.poll.return_value = 0
        self.app._schedule_command("example")
        self.root.fire(self.app._RUN_DELAY_MS)
        self.desktop.key_is_pressed.return_value = True

        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._poll_activation()

        prompt.assert_called_once()
        self.assertFalse(self.app._utility_is_busy())

    def test_failed_dispatch_releases_activation_for_retry(self) -> None:
        self.action.side_effect = OSError("Unable to start")
        self.app._schedule_command("example")
        with self.assertRaisesRegex(OSError, "Unable to start"):
            self.root.fire(self.app._RUN_DELAY_MS)

        self.assertFalse(self.app._utility_is_busy())
        self.assertFalse(self.root.callbacks)

    def test_polls_only_the_configured_liftoff_virtual_keys(self) -> None:
        self.app._liftoff_virtual_keys = (0x11, 0x20)
        self.app._liftoff_was_pressed = True
        self.desktop.key_is_pressed.reset_mock()
        self.desktop.key_is_pressed.return_value = True

        self.app._poll_activation()

        self.assertEqual(
            self.desktop.key_is_pressed.call_args_list,
            [mock.call(0x11), mock.call(0x20)],
        )

    def test_liftoff_chord_opens_only_when_every_key_is_pressed(self) -> None:
        self.app._liftoff_virtual_keys = (0x11, 0x20)
        self.app._liftoff_was_pressed = False
        self.desktop.key_is_pressed.side_effect = lambda key: key == 0x11
        with mock.patch("commdeck.flight.DeckPrompt") as prompt:
            self.app._poll_activation()
            prompt.assert_not_called()

            self.desktop.key_is_pressed.side_effect = None
            self.desktop.key_is_pressed.return_value = True
            self.root.fire(self.app._POLL_MS)

        prompt.assert_called_once()

    def test_unknown_command_does_not_run_or_keep_runner_busy(self) -> None:
        self.app._schedule_command("unmapped")
        self.root.fire(self.app._RUN_DELAY_MS)

        self.action.assert_not_called()
        self.assertFalse(self.app._utility_is_busy())
        self.assertFalse(self.root.callbacks)

    def test_application_dispatch_uses_same_process_window(self) -> None:
        with mock.patch(
            "commdeck.flight.ApplicationsPanel",
        ) as window:
            self.app._schedule_command("applications")
            self.root.fire(0)

        window.assert_called_once()
        self.assertTrue(self.app._utility_is_busy())
        self.action.assert_not_called()
        self.app._applications_closed()
        self.assertFalse(self.app._utility_is_busy())
        self.assertFalse(self.root.callbacks)

    def test_theme_dispatch_uses_same_process_window(self) -> None:
        with mock.patch("commdeck.flight.ThemePanel") as panel:
            self.app._schedule_command("theme")
            self.root.fire(0)

        panel.assert_called_once()
        self.assertTrue(self.app._utility_is_busy())
        self.app._theme_closed()
        self.assertFalse(self.app._utility_is_busy())

    def test_theme_selection_invalidates_the_cached_prompt(self) -> None:
        prompt = self.app._cached_prompt = mock.Mock()
        numbers = self.app._taskbar_numbers = mock.Mock()

        self.app._theme_selected(mock.sentinel.theme)

        prompt.destroy.assert_called_once_with()
        numbers.set_theme.assert_called_once_with(mock.sentinel.theme)
        self.assertIsNone(self.app._cached_prompt)
        self.assertEqual(
            [delay for delay, _callback in self.root.callbacks.values()],
            [0],
        )

    def test_date_time_dispatch_uses_same_process_window(self) -> None:
        with (
            mock.patch("commdeck.date_time.DateTimePanel") as panel,
            mock.patch("commdeck.date_time.WindowsDateTimeDesktop"),
        ):
            self.app._schedule_command("date_time")
            self.root.fire(0)

        panel.assert_called_once()
        self.assertIs(self.app._date_time_panel, panel.return_value)
        self.assertTrue(self.app._utility_is_busy())
        self.app._date_time_closed()
        self.assertFalse(self.app._utility_is_busy())

    def test_quick_action_dispatch_uses_same_process_runner(self) -> None:
        self.app._schedule_command("google")
        self.root.fire(self.app._RUN_DELAY_MS)

        self.quick_action_desktop.open_edge_url.assert_called_once_with(
            "https://www.google.com/"
        )
        self.assertFalse(self.app._utility_is_busy())

    def test_application_run_delay_blocks_activation_and_recovers_on_error(self) -> None:
        entry = object()
        self.app._application_source.run.side_effect = OSError("Run failed")
        self.app._schedule_application_run(entry)
        self.assertTrue(self.app._utility_is_busy())

        with self.assertRaisesRegex(OSError, "Run failed"):
            self.root.fire(self.app._RUN_DELAY_MS)

        self.app._application_source.run.assert_called_once_with(entry)
        self.assertFalse(self.app._utility_is_busy())

    def test_unavailable_application_location_fails_before_panel_closes(self) -> None:
        entry = object()
        self.app._application_source.executable_path.side_effect = OSError(
            "Location unavailable"
        )

        with self.assertRaisesRegex(OSError, "Location unavailable"):
            self.app._schedule_application_show_in_folder(entry)

        self.assertFalse(self.app._utility_is_busy())
        self.assertFalse(self.root.callbacks)

    def test_print_key_is_created_only_on_first_toggle_and_reused(self) -> None:
        self.assertIsNone(self.app._print_key)
        with mock.patch(
            "commdeck.print_key.KeyPressController",
        ) as controller:
            controller.return_value.toggle.side_effect = [True, False]
            self.assertTrue(self.app._toggle_print_key())
            self.assertFalse(self.app._toggle_print_key())
            controller.assert_called_once_with(self.root, self.desktop)

    def test_stop_cancels_dispatch_and_cleans_owned_resources_once(self) -> None:
        self.app._schedule_command("example")
        callback = next(iter(self.root.callbacks.values()))[1]
        prompt = self.app._prompt = mock.Mock()
        self.app._cached_prompt = prompt
        application_window = self.app._applications_panel = mock.Mock()
        controller = self.app._print_key = mock.Mock()
        child = self.app._active_process = mock.Mock()

        self.app.stop()
        self.app.stop()
        callback()

        self.assertTrue(self.root.destroyed)
        self.assertFalse(self.root.callbacks)
        self.action.assert_not_called()
        prompt.destroy.assert_called_once_with()
        application_window.close.assert_called_once_with()
        controller.stop.assert_called_once_with()
        child.terminate.assert_not_called()

    def test_stop_removes_liftoff_hook_once(self) -> None:
        self.app._start_activation()
        hook = self.liftoff_hook.return_value

        self.app.stop()
        self.app.stop()

        hook.stop.assert_called_once_with()

    def test_run_starts_configured_services_and_stops_them(self) -> None:
        services = mock.Mock()
        self.app._services = services
        self.app._startup_services = ("keep_awake", "keep_active")

        self.app.run()

        services.start.assert_called_once_with(("keep_awake", "keep_active"))
        services.stop.assert_called_once_with()

    def test_taskbar_numbers_are_lazy_reused_and_stopped_with_flight(self):
        with mock.patch(
            "commdeck.taskbar_numbers.TaskbarNumbersController",
        ) as controller_type:
            controller = controller_type.return_value
            controller.toggle.side_effect = [True, False]
            self.assertIsNone(self.app._taskbar_numbers)
            self.assertTrue(self.app._toggle_service("taskbar_numbers"))
            self.assertFalse(self.app._toggle_service("taskbar_numbers"))
            controller_type.assert_called_once_with(
                self.root, self.taskbar_index,
                self.app._schedule, self.app._cancel_timer,
            )
            controller.enabled = True
            self.assertTrue(self.app._service_states()["taskbar_numbers"])
            self.app.stop()
            controller.stop.assert_called_once_with()

    def test_run_warms_desktop_caches_and_cleans_up_on_interrupt(self) -> None:
        with mock.patch.object(
            self.root, "mainloop", side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.app.run()

        self.application_index.request_refresh.assert_called_once_with()
        self.taskbar_index.request_refresh.assert_called_once_with()
        self.assertTrue(self.root.destroyed)
        self.assertFalse(self.root.callbacks)

    def test_run_opens_deck_on_first_event_loop_turn(self) -> None:
        def run_first_callback() -> None:
            self.root.fire(0)
            raise KeyboardInterrupt

        with (
            mock.patch.object(self.app, "_open_prompt") as open_prompt,
            mock.patch.object(
                self.root,
                "mainloop",
                side_effect=run_first_callback,
            ),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.app.run()

        open_prompt.assert_called_once_with()

    def test_run_prints_current_liftoff_guidance(self) -> None:
        self.app._command_config = SimpleNamespace(
            liftoff_shortcut="CTRL+SPACE",
        )

        with mock.patch("builtins.print") as output:
            self.app.run()

        output.assert_called_once_with(
            "CommDeck Flight running in the background. "
            "Press CTRL+SPACE to open the deck.",
            flush=True,
        )


class FakeWindowEnumerator:
    def __init__(self) -> None:
        self.process_ids = {11: 7, 22: 42}
        self.visible = {11: True, 22: True}

    def EnumWindows(self, callback: object, _context: object) -> None:
        for handle in self.process_ids:
            if not callback(handle, None):
                break

    def GetWindowThreadProcessId(self, handle: int, process_id: object) -> int:
        process_id._obj.value = self.process_ids[handle]
        return 1

    def IsWindowVisible(self, handle: int) -> bool:
        return self.visible[handle]


class WindowsFlightDesktopTests(unittest.TestCase):
    def test_focuses_visible_window_owned_by_child_process(self) -> None:
        desktop = object.__new__(WindowsFlightDesktop)
        desktop._user32 = FakeWindowEnumerator()
        desktop.focus_window = mock.Mock()

        self.assertTrue(desktop.focus_process_window(42))

        desktop.focus_window.assert_called_once_with(22)

    def test_reports_when_child_process_has_no_visible_window(self) -> None:
        desktop = object.__new__(WindowsFlightDesktop)
        desktop._user32 = FakeWindowEnumerator()
        desktop._user32.visible[22] = False
        desktop.focus_window = mock.Mock()

        self.assertFalse(desktop.focus_process_window(42))

        desktop.focus_window.assert_not_called()


class FlightEntryPointTests(unittest.TestCase):
    def test_restart_releases_lock_before_launch_and_preserves_mode(self):
        import sys

        for taskbar in (False, True):
            with (
                self.subTest(taskbar=taskbar),
                mock.patch("commdeck.flight.WindowsSingleInstance") as singleton,
                mock.patch("commdeck.flight.WindowsFlightDesktop"),
                mock.patch("commdeck.flight.FlightRuntime") as app,
                mock.patch("commdeck.flight.subprocess.Popen") as launch,
            ):
                events = []
                app.return_value.run.side_effect = lambda: events.append("run")
                app.return_value.restart_requested = True
                singleton.return_value.close.side_effect = (
                    lambda: events.append("release")
                )
                launch.side_effect = lambda *a, **kw: events.append("launch")
                self.assertEqual(main(show_taskbar=taskbar), 0)
                self.assertEqual(events, ["run", "release", "launch"])
                root = Path(__file__).resolve().parents[1]
                script = root / (
                    "commdeck.pyw" if taskbar else "scripts/run_flight.py"
                )
                launch.assert_called_once_with(
                    [sys.executable, str(script)], cwd=root,
                )

    def test_restart_launch_failure_returns_error(self):
        with (
            mock.patch("commdeck.flight.WindowsSingleInstance") as singleton,
            mock.patch("commdeck.flight.WindowsFlightDesktop"),
            mock.patch("commdeck.flight.FlightRuntime") as app,
            mock.patch("commdeck.flight.subprocess.Popen", side_effect=OSError(
                "Cannot start replacement",
            )),
            mock.patch("sys.stderr") as stderr,
        ):
            app.return_value.restart_requested = True
            self.assertEqual(main(), 1)
        singleton.return_value.close.assert_called_once_with()
        self.assertIn("Cannot start replacement", str(stderr.write.call_args_list))

    def test_duplicate_start_does_not_construct_another_runner(self) -> None:
        with (
            mock.patch(
                "commdeck.flight.WindowsSingleInstance",
            ) as singleton,
            mock.patch("commdeck.flight.FlightRuntime") as app,
        ):
            singleton.return_value.acquired = False
            self.assertEqual(main(), 0)
            app.assert_not_called()
            singleton.return_value.close.assert_called_once_with()

    def test_start_runs_coordinator_and_always_releases_singleton(self) -> None:
        with (
            mock.patch(
                "commdeck.flight.WindowsSingleInstance",
            ) as singleton,
            mock.patch(
                "commdeck.flight.WindowsFlightDesktop",
            ) as desktop,
            mock.patch("commdeck.flight.FlightRuntime") as app,
            mock.patch("commdeck.flight.subprocess.Popen") as launch,
        ):
            singleton.return_value.acquired = True
            app.return_value.restart_requested = False
            self.assertEqual(main(), 0)
            app.assert_called_once_with(
                desktop.return_value,
                show_taskbar=False,
            )
            desktop.return_value.set_taskbar_identity.assert_not_called()
            app.return_value.run.assert_called_once_with()
            singleton.return_value.close.assert_called_once_with()
            launch.assert_not_called()

    def test_start_forwards_explicit_taskbar_mode(self) -> None:
        with (
            mock.patch(
                "commdeck.flight.WindowsSingleInstance",
            ) as singleton,
            mock.patch(
                "commdeck.flight.WindowsFlightDesktop",
            ) as desktop,
            mock.patch("commdeck.flight.FlightRuntime") as app,
        ):
            singleton.return_value.acquired = True
            app.return_value.restart_requested = False
            self.assertEqual(main(show_taskbar=True), 0)

        desktop.return_value.set_taskbar_identity.assert_called_once_with()
        app.assert_called_once_with(desktop.return_value, show_taskbar=True)
        app.return_value.run.assert_called_once_with()

    def test_configuration_error_message_explains_required_update(self) -> None:
        error = ConfigurationError(
            "commands.toml is incompatible; replace it with the current "
            "defaults or update it to version = 5"
        )
        with mock.patch("tkinter.messagebox.showerror") as show_error:
            _show_configuration_error(error)

        title, message = show_error.call_args.args
        self.assertEqual(title, "CommDeck Configuration Error")
        self.assertIn("state/config/commands.toml", message)
        self.assertIn("version = 5", message)

    def test_incompatible_configuration_shows_startup_error(self) -> None:
        error = ConfigurationError(
            "commands.toml is incompatible; replace it with the current "
            "defaults or update it to version = 5"
        )
        with (
            mock.patch(
                "commdeck.flight.WindowsSingleInstance",
            ) as singleton,
            mock.patch("commdeck.flight.WindowsFlightDesktop"),
            mock.patch("commdeck.flight.FlightRuntime", side_effect=error),
            mock.patch("commdeck.flight._show_configuration_error") as show_error,
            mock.patch("sys.stderr"),
        ):
            singleton.return_value.acquired = True
            self.assertEqual(main(), 1)

        show_error.assert_called_once_with(error)
        singleton.return_value.close.assert_called_once_with()

    def test_startup_failure_reports_error_and_releases_singleton(self) -> None:
        with (
            mock.patch(
                "commdeck.flight.WindowsSingleInstance",
            ) as singleton,
            mock.patch(
                "commdeck.flight.WindowsFlightDesktop",
                side_effect=OSError("Desktop unavailable"),
            ),
            mock.patch("sys.stderr"),
        ):
            self.assertEqual(main(), 1)
            singleton.return_value.close.assert_called_once_with()

    def test_singleton_close_is_idempotent(self) -> None:
        instance = WindowsSingleInstance.__new__(WindowsSingleInstance)
        instance._handle = 42
        instance._kernel32 = mock.Mock()
        self.assertTrue(instance.acquired)

        instance.close()
        instance.close()

        instance._kernel32.CloseHandle.assert_called_once_with(42)
        self.assertFalse(instance.acquired)

    def test_color_picker_run_uses_source_script_and_hides_console(self) -> None:
        with mock.patch("commdeck.flight.subprocess.Popen") as popen:
            run_color_picker()

        self.assertEqual(
            Path(popen.call_args.args[0][1]).name, "run_color_picker.py",
        )
        self.assertIn("creationflags", popen.call_args.kwargs)

if __name__ == "__main__":
    unittest.main()
