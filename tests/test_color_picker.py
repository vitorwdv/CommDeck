"""Tests for pure color-picker behavior."""

from __future__ import annotations

import unittest
from unittest import mock

from commdeck.color_picker import (
    CaptureRegion,
    ColorPickerPanel,
    RgbColor,
    ScreenBounds,
    calculate_capture_region,
    calculate_primary_overlay_position,
    calculate_upper_left_overlay_position,
    color_grid_to_photo_rows,
    colors_from_bgra,
    picker_hover_state,
    picker_action_for_keysym,
    point_is_inside_overlay,
    should_retry_picker_focus,
)


class RgbColorTests(unittest.TestCase):
    def test_compact_information_column_matches_magnifier_height(self) -> None:
        grid_width = (
            (ColorPickerPanel._GRID_RADIUS * 2 + 1)
            * ColorPickerPanel._CELL_SIZE
        )
        self.assertEqual(ColorPickerPanel._INFORMATION_HEIGHT, grid_width)

    def test_colorref_uses_windows_bgr_channel_order(self) -> None:
        color = RgbColor.from_colorref(0x00332211)

        self.assertEqual(color, RgbColor(red=0x11, green=0x22, blue=0x33))

    def test_hex_and_rgb_formats(self) -> None:
        color = RgbColor(12, 128, 255)

        self.assertEqual(color.hex_code, "#0C80FF")
        self.assertEqual(color.rgb_code, "rgb(12, 128, 255)")

    def test_rejects_invalid_channels(self) -> None:
        with self.assertRaises(ValueError):
            RgbColor(256, 0, 0)

    def test_converts_top_down_bgra_rows_to_rgb(self) -> None:
        colors = colors_from_bgra(
            bytes(
                (
                    0x33,
                    0x22,
                    0x11,
                    0x00,
                    0x66,
                    0x55,
                    0x44,
                    0x00,
                )
            ),
            width=2,
            height=1,
        )

        self.assertEqual(
            colors,
            [[RgbColor(0x11, 0x22, 0x33), RgbColor(0x44, 0x55, 0x66)]],
        )

    def test_rejects_an_incomplete_bgra_buffer(self) -> None:
        with self.assertRaises(ValueError):
            colors_from_bgra(b"\x00\x00\x00", width=1, height=1)

    def test_builds_photo_rows_without_changing_rgb_values_or_order(self) -> None:
        grid = (
            (RgbColor(0, 1, 2), RgbColor(3, 4, 5)),
            (RgbColor(250, 251, 252), RgbColor(253, 254, 255)),
        )

        self.assertEqual(
            color_grid_to_photo_rows(grid, 2),
            (("#000102", "#030405"), ("#FAFBFC", "#FDFEFF")),
        )

    def test_rejects_a_non_square_or_incomplete_photo_grid(self) -> None:
        with self.assertRaisesRegex(ValueError, "2 by 2"):
            color_grid_to_photo_rows(((RgbColor(0, 0, 0),),), 2)


class OverlayPositionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.screen = ScreenBounds(left=0, top=0, width=1920, height=1080)

    def test_places_overlay_top_48_pixels_below_screen(self) -> None:
        position = calculate_primary_overlay_position(
            overlay_width=350,
            overlay_height=170,
            screen=self.screen,
        )

        self.assertEqual(position, (785, 48))

    def test_uses_inset_upper_left_position(self) -> None:
        position = calculate_upper_left_overlay_position(
            overlay_width=350,
            overlay_height=170,
            screen=self.screen,
        )
        self.assertEqual(position, (32, 48))

    def test_uses_screen_origin_when_overlay_is_larger(self) -> None:
        screen = ScreenBounds(left=-200, top=-100, width=300, height=120)
        primary = calculate_primary_overlay_position(
            overlay_width=350,
            overlay_height=170,
            screen=screen,
        )
        corner = calculate_upper_left_overlay_position(
            overlay_width=350,
            overlay_height=170,
            screen=screen,
        )

        self.assertEqual(primary, (-200, -100))
        self.assertEqual(corner, (-200, -100))

    def test_detects_cursor_inside_overlay(self) -> None:
        self.assertTrue(point_is_inside_overlay(100, 100, 50, 50, 100, 100))
        self.assertFalse(point_is_inside_overlay(150, 100, 50, 50, 100, 100))


class CaptureRegionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.virtual_screen = ScreenBounds(left=-100, top=0, width=300, height=200)

    def test_preserves_a_capture_inside_the_virtual_screen(self) -> None:
        self.assertEqual(
            calculate_capture_region(-5, 10, 9, 9, self.virtual_screen),
            CaptureRegion(0, 0, -5, 10, 9, 9),
        )

    def test_offsets_a_capture_clipped_at_the_screen_edges(self) -> None:
        self.assertEqual(
            calculate_capture_region(-103, -2, 9, 9, self.virtual_screen),
            CaptureRegion(3, 2, -100, 0, 6, 7),
        )

    def test_returns_none_for_a_capture_outside_the_virtual_screen(self) -> None:
        self.assertIsNone(
            calculate_capture_region(300, 300, 9, 9, self.virtual_screen)
        )


class PickerActionTests(unittest.TestCase):
    def test_number_keys_select_copy_formats(self) -> None:
        self.assertEqual(picker_action_for_keysym("1"), "hex")
        self.assertEqual(picker_action_for_keysym("2"), "rgb")

    def test_numpad_keys_select_copy_formats(self) -> None:
        self.assertEqual(picker_action_for_keysym("KP_1"), "hex")
        self.assertEqual(picker_action_for_keysym("KP_2"), "rgb")

    def test_escape_closes_and_other_keys_have_no_action(self) -> None:
        self.assertEqual(picker_action_for_keysym("Escape"), "close")
        self.assertIsNone(picker_action_for_keysym("A"))


class PickerFocusTests(unittest.TestCase):
    def test_retries_when_native_or_tk_focus_is_missing(self) -> None:
        self.assertTrue(should_retry_picker_focus(0, False, True))
        self.assertTrue(should_retry_picker_focus(0, True, False))

    def test_stops_when_focused_or_attempt_limit_is_reached(self) -> None:
        self.assertFalse(should_retry_picker_focus(0, True, True))
        self.assertFalse(should_retry_picker_focus(4, False, False))

    def test_closes_only_after_armed_picker_loses_foreground(self) -> None:
        panel = ColorPickerPanel.__new__(ColorPickerPanel)
        panel._closed = False
        panel._focus_loss_close_armed = True
        panel._desktop = mock.Mock()
        panel._desktop.window_is_foreground.return_value = False
        panel.root = mock.Mock()
        panel.root.winfo_id.return_value = 42
        panel.close = mock.Mock()

        panel._close_if_focus_lost()

        panel.close.assert_called_once_with()

    def test_keeps_picker_open_while_it_remains_foreground(self) -> None:
        panel = ColorPickerPanel.__new__(ColorPickerPanel)
        panel._closed = False
        panel._focus_loss_close_armed = True
        panel._desktop = mock.Mock()
        panel._desktop.window_is_foreground.return_value = True
        panel.root = mock.Mock()
        panel.close = mock.Mock()

        panel._close_if_focus_lost()

        panel.close.assert_not_called()


class PickerHoverTests(unittest.TestCase):
    def test_requires_half_second_of_continuous_hover(self) -> None:
        started_at, should_move = picker_hover_state(True, 10.0, None)
        self.assertEqual(started_at, 10.0)
        self.assertFalse(should_move)

        started_at, should_move = picker_hover_state(True, 10.49, started_at)
        self.assertEqual(started_at, 10.0)
        self.assertFalse(should_move)

        self.assertEqual(
            picker_hover_state(True, 10.5, started_at),
            (10.0, True),
        )

    def test_leaving_picker_resets_hover_delay(self) -> None:
        self.assertEqual(
            picker_hover_state(False, 10.2, 10.0),
            (None, False),
        )


class PickerRenderingTests(unittest.TestCase):
    def test_refresh_closes_before_sampling_after_focus_is_lost(self) -> None:
        panel = ColorPickerPanel.__new__(ColorPickerPanel)
        panel._closed = False
        panel._focus_loss_close_armed = True
        panel._desktop = mock.Mock()
        panel._desktop.window_is_foreground.return_value = False
        panel.root = mock.Mock()
        panel.close = mock.Mock()

        panel._refresh()

        panel.close.assert_called_once_with()
        panel._desktop.sample_square.assert_not_called()

    def test_refresh_updates_one_image_and_skips_an_identical_grid(self) -> None:
        panel = ColorPickerPanel.__new__(ColorPickerPanel)
        panel._closed = False
        panel._focus_loss_close_armed = False
        panel._desktop = mock.Mock()
        panel._desktop.cursor_position.return_value = (500, 500)
        black = RgbColor(0, 0, 0)
        red = RgbColor(255, 0, 0)
        grid = [[black for _column in range(9)] for _row in range(9)]
        grid[4][4] = red
        panel._desktop.sample_square.return_value = grid
        panel._source_image = mock.Mock()
        panel._magnified_image = mock.Mock()
        panel._magnified_image.__str__ = mock.Mock(return_value="magnified")
        panel._source_image.__str__ = mock.Mock(return_value="source")
        panel._pixel_grid = None
        panel._current_color = black
        panel._show_color = mock.Mock()
        panel._overlay_x = 0
        panel._overlay_y = 0
        panel._overlay_width = 100
        panel._overlay_height = 100
        panel._overlay_is_at_primary_position = True
        panel._hover_started_at = None
        panel._primary_position = (0, 0)
        panel._upper_left_position = (0, 0)
        panel.root = mock.Mock()

        panel._refresh()
        panel._refresh()

        panel._source_image.put.assert_called_once()
        panel._magnified_image.tk.call.assert_called_once_with(
            "magnified",
            "copy",
            "source",
            "-zoom",
            16,
            16,
        )
        panel._show_color.assert_called_once_with(red)
        self.assertEqual(panel._current_color, red)


if __name__ == "__main__":
    unittest.main()
