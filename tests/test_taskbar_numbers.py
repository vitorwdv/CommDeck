"""Tests for taskbar numbering, bounded refresh, and overlay cleanup."""

from dataclasses import replace
import unittest
from unittest import mock

from commdeck.taskbar_map import ScreenBounds, TaskbarButton, TaskbarIndexSnapshot
from commdeck.taskbar_numbers import (
    NumberLabel, TaskbarNumberOverlay, TaskbarNumbersController,
    _attach_number_window, _show_number_window,
    build_number_labels, calculate_number_position,
)


BUTTON = TaskbarButton("Appid:test", "Example", True, 1, 100, 900, 40, 48)


class NumberLabelTests(unittest.TestCase):
    def test_matches_tbm_codes_including_tenth_and_later_positions(self):
        labels = build_number_labels([BUTTON] * 12)
        self.assertEqual([label.command for label in labels],
                         ["1", "2", "3", "4", "5", "6", "7", "8", "9",
                          "0", "11", "12"])
        self.assertEqual(labels[0], NumberLabel("1", 120, 924))

    def test_invalid_bounds_do_not_shift_following_codes(self):
        labels = build_number_labels([
            replace(BUTTON, width=0), replace(BUTTON, height=-1),
            replace(BUTTON, x_position=-400, is_open=False),
        ])
        self.assertEqual(labels, (NumberLabel("3", -380, 924),))

    def test_empty_taskbar_has_no_labels(self):
        self.assertEqual(build_number_labels([]), ())


class NumberOverlayTests(unittest.TestCase):
    def test_sparse_overlay_combines_color_key_with_nonactivating_opacity(self):
        user32 = mock.Mock()
        user32.GetAncestor.return_value = 123
        user32.GetWindowLongW.return_value = 1
        user32.SetWindowLongW.return_value = 1
        with (
            mock.patch("ctypes.WinDLL", return_value=user32),
            mock.patch("commdeck.taskbar_numbers._attach_number_window") as attach,
        ):
            _show_number_window(10, -20, 30, 12, 400, 0.8,
                                transparent_color=0x030201)
        attach.assert_called_once_with(123)
        user32.SetLayeredWindowAttributes.assert_called_once_with(
            123, 0x030201, 204, 3,
        )
        self.assertEqual(user32.SetWindowPos.call_args.args[-1],
                         0x0010 | 0x0040 | 0x0200)

    def test_native_label_is_owned_by_taskbar_before_activation(self):
        user32 = mock.Mock()
        user32.FindWindowW.return_value = 456
        user32.GetWindow.return_value = 111
        user32.SetWindowLongPtrW.return_value = 111
        with mock.patch("ctypes.WinDLL", return_value=user32):
            _attach_number_window(123)
        user32.SetWindowLongPtrW.assert_called_once_with(123, -8, 456)
        user32.SetWindowPos.assert_not_called()

    def test_unchanged_native_owner_does_not_repeat_setup(self):
        user32 = mock.Mock()
        user32.FindWindowW.return_value = 456
        user32.GetWindow.return_value = 456
        with mock.patch("ctypes.WinDLL", return_value=user32):
            _attach_number_window(123)
        user32.SetWindowLongPtrW.assert_not_called()

    def test_missing_taskbar_keeps_existing_owner(self):
        user32 = mock.Mock()
        user32.FindWindowW.return_value = None
        with mock.patch("ctypes.WinDLL", return_value=user32):
            _attach_number_window(123)
        user32.SetWindowLongPtrW.assert_not_called()

    def test_shell_destroyed_widgets_are_rebuilt_for_unchanged_labels(self):
        overlay = TaskbarNumberOverlay(object())
        old_window = mock.Mock()
        old_window.winfo_exists.return_value = False
        overlay._windows = [old_window]
        labels = (NumberLabel("1", 120, 924),)
        overlay._labels = labels
        with (
            mock.patch("commdeck.taskbar_numbers._show_number_window"),
            mock.patch("commdeck.taskbar_numbers._taskbar_bounds", return_value=None),
            mock.patch("tkinter.Toplevel") as create,
            mock.patch("tkinter.Label"),
        ):
            overlay.show(labels)
        create.assert_called_once()
        old_window.destroy.assert_not_called()
        self.assertEqual(overlay._labels, labels)

    def test_native_destruction_is_detected_before_tk_knows(self):
        overlay = TaskbarNumberOverlay(object())
        old_window = mock.Mock()
        old_window.winfo_exists.return_value = True
        labels = (NumberLabel("1", 120, 924),)
        overlay._labels = labels
        overlay._windows = [old_window]
        with (
            mock.patch("commdeck.taskbar_numbers._number_window_exists",
                       return_value=False),
            mock.patch("commdeck.taskbar_numbers._show_number_window"),
            mock.patch("commdeck.taskbar_numbers._taskbar_bounds", return_value=None),
            mock.patch("tkinter.Toplevel") as create,
            mock.patch("tkinter.Label"),
        ):
            overlay.show(labels)
        create.assert_called_once()
        old_window.destroy.assert_called_once_with()

    def test_unchanged_labels_restore_visibility_without_recreating_widgets(self):
        overlay = object.__new__(TaskbarNumberOverlay)
        overlay._labels = (NumberLabel("1", 120, 924),)
        window = mock.Mock()
        window.winfo_reqwidth.return_value = 10
        window.winfo_reqheight.return_value = 14
        window.winfo_id.return_value = 123
        overlay._windows = [window]
        overlay._texts = [window]
        overlay._transparent_color = 0x030201
        overlay._OPACITY = 1.0
        with (
            mock.patch("commdeck.taskbar_numbers._number_window_exists",
                       return_value=True),
            mock.patch("commdeck.taskbar_numbers._show_number_window") as reveal,
            mock.patch("commdeck.taskbar_numbers._taskbar_bounds", return_value=None),
            mock.patch("tkinter.Toplevel") as create,
        ):
            overlay.show(overlay._labels)
        reveal.assert_called_once_with(
            123, 115, 917, 10, 14, 1.0, configure=False,
            transparent_color=0x030201,
        )
        create.assert_not_called()
        window.destroy.assert_not_called()

    def test_many_labels_share_one_sparse_transparent_window(self):
        with (
            mock.patch("commdeck.taskbar_numbers._show_number_window") as reveal,
            mock.patch("commdeck.taskbar_numbers._taskbar_bounds", return_value=None),
            mock.patch("tkinter.Toplevel") as window,
            mock.patch("tkinter.Label") as text,
        ):
            text.return_value.winfo_reqwidth.return_value = 10
            text.return_value.winfo_reqheight.return_value = 14
            overlay = TaskbarNumberOverlay(object())
            overlay.show((NumberLabel("1", -100, 100),
                          NumberLabel("2", -100, 150)))
        window.assert_called_once()
        self.assertEqual(text.call_count, 2)
        self.assertEqual(reveal.call_args.args[1:5], (-105, 93, 10, 64))
        self.assertEqual(reveal.call_args.kwargs["transparent_color"], 0x030201)

    def test_labels_use_seven_point_text_and_theme_colors(self):
        def theme(overlay, selected=None):
            overlay._ACCENT = "#58a6ff" if selected is None else "#0055aa"
            overlay._BACKGROUND = "#0d1117" if selected is None else "#ffffff"
            overlay._OPACITY = 1.0 if selected is None else 0.8

        with (
            mock.patch("commdeck.taskbar_numbers.apply_theme", side_effect=theme),
            mock.patch("commdeck.taskbar_numbers._show_number_window") as reveal,
            mock.patch("commdeck.taskbar_numbers._taskbar_bounds", return_value=None),
            mock.patch("tkinter.Toplevel") as window,
            mock.patch("tkinter.Label") as text,
        ):
            text.return_value.winfo_reqwidth.return_value = 10
            text.return_value.winfo_reqheight.return_value = 14
            window.return_value.winfo_reqwidth.return_value = 10
            window.return_value.winfo_reqheight.return_value = 14
            overlay = TaskbarNumberOverlay(object())
            overlay.show((NumberLabel("1", 120, 924),))
            self.assertEqual(text.call_args.kwargs["foreground"], "#58a6ff")
            self.assertEqual(text.call_args.kwargs["background"], "#0d1117")
            self.assertEqual(text.call_args.kwargs["font"], ("Segoe UI", 7))
            overlay.set_theme(mock.sentinel.theme)
            self.assertEqual(text.call_args.kwargs["text"], "1")
            self.assertEqual(text.call_args.kwargs["foreground"], "#0055aa")
            self.assertEqual(text.call_args.kwargs["background"], "#ffffff")
            self.assertEqual(reveal.call_args.args[-1], 0.8)
            self.assertTrue(reveal.call_args.kwargs["configure"])


class NumberPositionTests(unittest.TestCase):
    def test_places_labels_inside_each_application_facing_edge(self):
        monitor = ScreenBounds(0, 0, 1920, 1080)
        for bar, label, expected in (
            (ScreenBounds(0, 0, 60, 1080), NumberLabel("1", 30, 400), (48, 393)),
            (ScreenBounds(1860, 0, 60, 1080), NumberLabel("1", 1890, 400),
             (1862, 393)),
            (ScreenBounds(0, 1032, 1920, 48), NumberLabel("1", 500, 1056),
             (495, 1034)),
            (ScreenBounds(0, 0, 1920, 48), NumberLabel("1", 500, 24), (495, 32)),
        ):
            with self.subTest(bar=bar):
                self.assertEqual(
                    calculate_number_position(label, 10, 14, (bar, monitor)),
                    expected,
                )

    def test_handles_negative_monitor_coordinates_and_wider_codes(self):
        self.assertEqual(calculate_number_position(
            NumberLabel("11", -1890, 400), 18, 14,
            (ScreenBounds(-1920, 0, 60, 1080), ScreenBounds(-1920, 0, 1920, 1080)),
        ), (-1880, 393))

    def test_missing_bounds_keeps_icon_center_alignment(self):
        self.assertEqual(calculate_number_position(
            NumberLabel("1", 120, 924), 10, 14, None,
        ), (115, 917))


class NumbersControllerTests(unittest.TestCase):
    def setUp(self):
        self.index = mock.Mock()
        self.snapshot = TaskbarIndexSnapshot(1, (BUTTON,), None, False, 1.0)
        self.index.snapshot.return_value = self.snapshot
        self.schedule = mock.Mock(return_value="timer")
        self.cancel = mock.Mock()
        self.overlay = mock.Mock()
        self.factory = mock.Mock(return_value=self.overlay)
        self.controller = TaskbarNumbersController(
            object(), self.index, self.schedule, self.cancel,
            overlay_factory=self.factory,
        )

    def test_disabled_has_no_windows_scans_or_timers(self):
        self.assertFalse(self.controller.enabled)
        self.factory.assert_not_called()
        self.index.request_refresh.assert_not_called()
        self.schedule.assert_not_called()

    def test_toggle_shows_shared_codes_and_cancels_on_disable(self):
        self.assertTrue(self.controller.toggle())
        self.index.request_refresh.assert_called_once_with()
        self.overlay.show.assert_called_once_with((NumberLabel("1", 120, 924),))
        self.assertEqual(self.schedule.call_args_list[0].args[0], 2000)
        self.assertFalse(self.controller.toggle())
        self.assertEqual(self.cancel.call_args_list,
                         [mock.call("timer")])
        self.overlay.close.assert_called_once_with()
        self.controller.stop()
        self.overlay.close.assert_called_once_with()

    def test_pending_scan_is_observed_without_starting_more_workers(self):
        self.index.snapshot.return_value = replace(self.snapshot, is_refreshing=True)
        self.controller.toggle()
        delay, callback = self.schedule.call_args_list[0].args
        self.assertEqual(delay, 100)
        self.index.snapshot.return_value = replace(self.snapshot, buttons=())
        callback()
        self.index.request_refresh.assert_called_once_with()
        self.overlay.show.assert_called_with(())
        self.assertEqual(self.schedule.call_args.args[0], 2000)

    def test_failed_scan_hides_stale_labels_and_recovers(self):
        self.index.snapshot.return_value = replace(self.snapshot, error="Explorer lost")
        self.controller.toggle()
        self.overlay.show.assert_called_with(())
        self.index.snapshot.return_value = self.snapshot
        self.schedule.call_args_list[0].args[1]()
        self.overlay.show.assert_called_with((NumberLabel("1", 120, 924),))

    def test_render_failure_stops_and_cleans_up(self):
        self.overlay.show.side_effect = OSError("Cannot create window")
        with self.assertRaises(OSError):
            self.controller.toggle()
        self.assertFalse(self.controller.enabled)
        self.overlay.close.assert_called_once_with()
        self.schedule.assert_not_called()

    def test_late_callback_after_stop_does_no_work(self):
        self.controller.toggle()
        callbacks = [call.args[1] for call in self.schedule.call_args_list]
        self.controller.stop()
        self.index.reset_mock()
        self.overlay.reset_mock()
        for callback in callbacks:
            callback()
        self.index.request_refresh.assert_not_called()



if __name__ == "__main__":
    unittest.main()
