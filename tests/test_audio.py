"""Exercise mute logic, native argument shapes, errors, and COM cleanup."""

import ctypes
import unittest
from unittest import mock

from commdeck.audio import WindowsAudioDesktop, _Guid, main


class AudioDesktopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.desktop = object.__new__(WindowsAudioDesktop)
        self.ole = self.desktop._ole32 = mock.Mock()
        self.ole.CoInitializeEx.return_value = 0
        self.ole.CoCreateInstance.side_effect = self.create
        self.muted = False
        self.flow = None
        self.released = []
        self.errors = {}
        self.writes = []
        patch = mock.patch("commdeck.audio._method", side_effect=self.method)
        patch.start()
        self.addCleanup(patch.stop)

    def create(self, clsid, outer, context, iid, output):
        result = self.errors.get("create", 0)
        if result >= 0:
            output._obj.value = 10
        return result

    def method(self, interface, index, *types):
        def call(pointer, *arguments):
            result = self.errors.get((pointer.value, index), 0)
            if index == 2:
                self.released.append(pointer.value)
            elif pointer.value == 10 and index == 4:
                self.flow = arguments[:2]
                if result >= 0:
                    arguments[2]._obj.value = 20
            elif pointer.value == 20 and index == 3:
                if result >= 0:
                    arguments[3]._obj.value = 30
            elif pointer.value == 30 and index == 15:
                self.assertIsInstance(arguments[0]._obj, ctypes.c_int32)
                arguments[0]._obj.value = int(self.muted)
            elif pointer.value == 30 and index == 14:
                self.assertIsNone(arguments[1])
                self.writes.append(arguments[0])
                if result >= 0:
                    self.muted = bool(arguments[0])
            else:
                self.fail(f"Unexpected COM call: {pointer.value}, {index}")
            return result
        return call

    def test_toggles_both_directions_and_balances_com(self) -> None:
        self.assertTrue(self.desktop.toggle_mute("microphone"))
        self.assertEqual(self.flow, (1, 0))
        self.assertFalse(self.desktop.toggle_mute("microphone"))
        self.assertEqual(self.writes, [1, 0])
        self.assertEqual(self.released, [30, 20, 10] * 2)
        self.assertEqual(self.ole.CoUninitialize.call_count, 2)

    def test_reads_speakers_without_writing(self) -> None:
        self.muted = True
        self.assertTrue(self.desktop.get_mute("speakers"))
        self.assertEqual(self.flow, (0, 0))
        self.assertEqual(self.writes, [])
        self.assertEqual(self.released, [30, 20, 10])

    def test_invalid_device_is_rejected_before_com(self) -> None:
        for device in ("all", "volume70", "Microphone", None):
            with self.subTest(device=device), self.assertRaises(ValueError):
                self.desktop.toggle_mute(device)
        self.ole.CoInitializeEx.assert_not_called()

    def test_errors_release_every_acquired_interface(self) -> None:
        cases = (
            ("create", []),
            ((10, 4), [10]),
            ((20, 3), [20, 10]),
            ((30, 15), [30, 20, 10]),
            ((30, 14), [30, 20, 10]),
        )
        for stage, releases in cases:
            with self.subTest(stage=stage):
                self.errors = {stage: -2147467259}
                self.released.clear()
                self.ole.CoUninitialize.reset_mock()
                with self.assertRaisesRegex(OSError, "Windows sound settings"):
                    self.desktop.toggle_mute("microphone")
                self.assertEqual(self.released, releases)
                self.ole.CoUninitialize.assert_called_once_with()

    def test_missing_device_has_useful_error_and_cleanup(self) -> None:
        self.errors[(10, 4)] = -2147023728  # E_NOTFOUND
        with self.assertRaisesRegex(OSError, "No default microphone"):
            self.desktop.toggle_mute("microphone")
        self.assertEqual(self.released, [10])

    def test_existing_different_com_apartment_is_not_uninitialized(self):
        self.ole.CoInitializeEx.return_value = -2147417850
        self.desktop.get_mute("speakers")
        self.ole.CoUninitialize.assert_not_called()
        self.assertEqual(self.released, [30, 20, 10])

    def test_repeated_successful_initialization_is_balanced(self):
        self.ole.CoInitializeEx.return_value = 1  # S_FALSE still owns one count
        self.desktop.get_mute("speakers")
        self.ole.CoUninitialize.assert_called_once_with()

    def test_failed_initialization_is_not_uninitialized(self):
        self.ole.CoInitializeEx.return_value = -2147467259
        with self.assertRaises(OSError):
            self.desktop.get_mute("speakers")
        self.ole.CoUninitialize.assert_not_called()
        self.ole.CoCreateInstance.assert_not_called()

    def test_explicit_state_is_boolean_only(self):
        with self.assertRaises(ValueError):
            self.desktop.set_mute("speakers", 1)
        self.desktop.set_mute("speakers", True)
        self.assertEqual(self.writes, [1])

    def test_guid_has_windows_layout(self):
        self.assertEqual(ctypes.sizeof(_Guid), 16)
        self.assertEqual(ctypes.alignment(_Guid), 4)
        self.assertEqual(
            bytes(_Guid.parse("5CDF2C82-841E-4546-9722-0CF74078229A")),
            bytes.fromhex("822cdf5c1e84464597220cf74078229a"),
        )

    def test_unchanged_endpoint_reports_failure_and_releases_com(self):
        with mock.patch.object(self.desktop, "_write_mute"):
            with self.assertRaisesRegex(OSError, "did not change"):
                self.desktop.toggle_mute("microphone")
        self.assertEqual(self.released, [30, 20, 10])
        self.ole.CoUninitialize.assert_called_once_with()


class AudioDiagnosticTests(unittest.TestCase):
    @mock.patch("commdeck.audio.WindowsAudioDesktop")
    def test_diagnostic_is_read_only_by_default(self, cls):
        with mock.patch("builtins.print"):
            self.assertEqual(main(["microphone"]), 0)
        cls.return_value.get_mute.assert_called_once_with("microphone")
        cls.return_value.toggle_mute.assert_not_called()

    @mock.patch("commdeck.audio.WindowsAudioDesktop")
    def test_explicit_toggle_and_errors(self, cls):
        with mock.patch("builtins.print"):
            self.assertEqual(main(["speakers", "--toggle"]), 0)
            cls.return_value.toggle_mute.side_effect = OSError("No device")
            self.assertEqual(main(["speakers", "--toggle"]), 1)
        cls.return_value.get_mute.assert_not_called()
