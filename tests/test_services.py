"""Tests for Service state transitions and Windows adapter boundaries."""

from __future__ import annotations

import ctypes
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from commdeck.configuration import ConfigurationError

from commdeck.services import (
    ES_CONTINUOUS,
    ES_DISPLAY_REQUIRED,
    ES_SYSTEM_REQUIRED,
    Input,
    MOUSEEVENTF_MOVE,
    ServiceController,
    KEEP_ACTIVE_INTERVAL_MS,
    WindowsServiceDesktop,
)


class ServiceControllerTests(unittest.TestCase):
    def test_workspace_startup_persists_on_off_and_survives_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.toml"
            path.write_text("startup_enabled = false\n", encoding="utf-8")
            services = ServiceController(
                mock.Mock(), mock.Mock(), mock.Mock(), workspace_config=path,
            )
            self.assertFalse(services.enabled("workspace_startup"))
            self.assertTrue(services.toggle("workspace_startup"))
            services.stop()
            restarted = ServiceController(
                mock.Mock(), mock.Mock(), mock.Mock(), workspace_config=path,
            )
            self.assertTrue(restarted.workspace_startup_enabled())
            self.assertFalse(restarted.toggle("workspace_startup"))
            self.assertFalse(services.enabled("workspace_startup"))

    def test_workspace_startup_rejects_invalid_data_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.toml"
            services = ServiceController(
                mock.Mock(), mock.Mock(), mock.Mock(), workspace_config=path,
            )
            for data in ('startup_enabled = "true"',
                         'startup_enabled = 1', 'other = true'):
                path.write_text(data, encoding="utf-8")
                with self.assertRaises(ConfigurationError):
                    services.toggle("workspace_startup")
                self.assertEqual(path.read_text(encoding="utf-8"), data)

    def test_workspace_startup_failed_write_preserves_previous_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.toml"
            path.write_text("startup_enabled = false\n", encoding="utf-8")
            services = ServiceController(
                mock.Mock(), mock.Mock(), mock.Mock(), workspace_config=path,
            )
            with mock.patch.object(Path, "replace", side_effect=OSError("denied")):
                with self.assertRaises(OSError):
                    services.toggle("workspace_startup")
            self.assertFalse(services.workspace_startup_enabled())

    def setUp(self) -> None:
        self.desktop = mock.Mock()
        self.desktop.startup_enabled.return_value = False
        self.callbacks: list[object] = []
        self.cancel = mock.Mock()

        def schedule(delay: int, callback: object) -> str:
            self.assertEqual(delay, KEEP_ACTIVE_INTERVAL_MS)
            self.callbacks.append(callback)
            return str(len(self.callbacks))

        self.services = ServiceController(self.desktop, schedule, self.cancel)

    def test_start_enables_configured_session_services(self) -> None:
        self.services.start(("keep_awake", "keep_active"))

        self.assertTrue(self.services.enabled("keep_awake"))
        self.assertTrue(self.services.enabled("keep_active"))
        self.desktop.set_keep_awake.assert_called_once_with(True)
        self.assertEqual(len(self.callbacks), 1)

        self.services.start(("keep_awake", "keep_active"))
        self.desktop.set_keep_awake.assert_called_once_with(True)
        self.assertEqual(len(self.callbacks), 1)

    def test_start_rejects_persistent_or_unknown_targets(self) -> None:
        for target in ("windows_startup", "microphone", "sound", "unknown"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "startup Service target"):
                    self.services.start((target,))

    def test_audio_state_is_live_and_on_means_unmuted(self):
        audio = mock.Mock()
        self.services._audio_desktop = audio
        for target, device in (("microphone", "microphone"), ("sound", "speakers")):
            with self.subTest(target=target):
                audio.get_mute.return_value = True
                self.assertFalse(self.services.enabled(target))
                audio.get_mute.return_value = False
                self.assertTrue(self.services.enabled(target))
                audio.get_mute.assert_called_with(device)
                audio.toggle_mute.return_value = True
                self.assertFalse(self.services.toggle(target))
                audio.toggle_mute.return_value = False
                self.assertTrue(self.services.toggle(target))
                audio.toggle_mute.assert_called_with(device)
        self.assertEqual(self.callbacks, [])
        self.services.stop()
        self.assertEqual(audio.toggle_mute.call_count, 4)
        audio.set_mute.assert_not_called()

    def test_audio_failure_preserves_other_services_and_reports_error(self):
        audio = mock.Mock()
        self.services._audio_desktop = audio
        audio.get_mute.side_effect = OSError("No default device")
        audio.toggle_mute.side_effect = OSError("No default device")
        with self.assertRaises(OSError):
            self.services.enabled("microphone")
        with self.assertRaises(OSError):
            self.services.toggle("sound")
        self.assertFalse(self.services.enabled("keep_awake"))
        self.assertEqual(self.callbacks, [])

    def test_keep_awake_balances_execution_state_on_toggle_and_stop(self) -> None:
        self.assertFalse(self.services.enabled("keep_awake"))
        self.assertTrue(self.services.toggle("keep_awake"))
        self.assertFalse(self.services.toggle("keep_awake"))
        self.assertTrue(self.services.toggle("keep_awake"))
        self.services.stop()

        self.assertEqual(
            self.desktop.set_keep_awake.call_args_list,
            [mock.call(True), mock.call(False), mock.call(True), mock.call(False)],
        )
        self.assertFalse(self.services.enabled("keep_awake"))

    def test_keep_active_waits_one_minute_alternates_and_cancels(self) -> None:
        self.assertTrue(self.services.toggle("keep_active"))
        self.desktop.send_mouse_move.assert_not_called()
        self.callbacks[0]()
        self.callbacks[1]()
        self.assertEqual(
            self.desktop.send_mouse_move.call_args_list,
            [mock.call(1), mock.call(-1)],
        )
        self.assertFalse(self.services.toggle("keep_active"))
        self.cancel.assert_called_once_with("3")

    def test_startup_toggle_reads_persisted_state(self) -> None:
        self.assertTrue(self.services.toggle("windows_startup"))
        self.desktop.set_startup.assert_called_once_with(True)
        self.desktop.startup_enabled.return_value = True
        self.assertFalse(self.services.toggle("windows_startup"))
        self.desktop.set_startup.assert_called_with(False)
        self.services.stop()
        self.assertEqual(self.desktop.set_startup.call_count, 2)

    def test_failed_awake_request_does_not_change_state(self) -> None:
        self.desktop.set_keep_awake.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.services.toggle("keep_awake")
        self.assertFalse(self.services.enabled("keep_awake"))


class WindowsServiceDesktopTests(unittest.TestCase):
    def test_keep_awake_requests_system_and_display(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict("os.environ", {"APPDATA": directory}),
            mock.patch("commdeck.services.ctypes.windll") as windll,
        ):
            windll.kernel32.SetThreadExecutionState.return_value = 1
            desktop = WindowsServiceDesktop(Path(directory) / "checkout")
            desktop.set_keep_awake(True)
            desktop.set_keep_awake(False)

        self.assertEqual(
            windll.kernel32.SetThreadExecutionState.call_args_list,
            [
                mock.call(
                    ES_CONTINUOUS
                    | ES_SYSTEM_REQUIRED
                    | ES_DISPLAY_REQUIRED
                ),
                mock.call(ES_CONTINUOUS),
            ],
        )

    def test_keep_active_injects_relative_mouse_motion(self) -> None:
        captured: dict[str, int] = {}

        def capture_input(count: int, pointer: object, size: int) -> int:
            event = ctypes.cast(pointer, ctypes.POINTER(Input)).contents
            captured.update(
                count=count,
                size=size,
                type=event.type,
                dx=event.mouse.dx,
                dy=event.mouse.dy,
                flags=event.mouse.flags,
            )
            return 1

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict("os.environ", {"APPDATA": directory}),
            mock.patch("commdeck.services.ctypes.windll") as windll,
        ):
            windll.user32.SendInput.side_effect = capture_input
            desktop = WindowsServiceDesktop(Path(directory) / "checkout")
            desktop.send_mouse_move(-1)

        self.assertEqual(captured["count"], 1)
        self.assertEqual(captured["size"], ctypes.sizeof(Input))
        self.assertEqual(captured["type"], 0)
        self.assertEqual(captured["dx"], -1)
        self.assertEqual(captured["dy"], 0)
        self.assertEqual(captured["flags"], MOUSEEVENTF_MOVE)

    def test_keep_active_reports_failed_mouse_injection(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict("os.environ", {"APPDATA": directory}),
            mock.patch("commdeck.services.ctypes.windll") as windll,
            mock.patch("commdeck.services.ctypes.get_last_error", return_value=5),
            mock.patch(
                "commdeck.services.ctypes.WinError",
                return_value=OSError("input blocked"),
            ),
        ):
            windll.user32.SendInput.return_value = 0
            desktop = WindowsServiceDesktop(Path(directory) / "checkout")
            with self.assertRaisesRegex(OSError, "input blocked"):
                desktop.send_mouse_move(1)

    def test_startup_creation_targets_official_launcher_in_user_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with (
                mock.patch.dict("os.environ", {
                    "APPDATA": directory,
                }),
                mock.patch("commdeck.services.ctypes.windll"),
                mock.patch("commdeck.services._create_shortcut") as create,
            ):
                desktop = WindowsServiceDesktop(Path(directory) / "checkout")
                desktop.set_startup(True)

        args = create.call_args.args
        self.assertEqual(args[0].name, "CommDeck.lnk")
        self.assertEqual(args[0].parent.name, "Startup")
        self.assertEqual(
            args[1], Path(directory) / "checkout" / "commdeck.pyw"
        )
        self.assertEqual(args[2], Path(directory) / "checkout")


if __name__ == "__main__":
    unittest.main()
