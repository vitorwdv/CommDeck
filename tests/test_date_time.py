"""Tests for Date & Time panel's reusable pure-Python behavior."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from commdeck.date_time import (
    DateTimePanel,
    DateTimeOption,
    ScreenBounds,
    calculate_panel_position,
    format_date_time_options,
    move_selection,
    option_index_for_keysym,
)


class DateTimeFormattingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.moment = datetime(
            2026,
            8,
            31,
            14,
            5,
            9,
            tzinfo=timezone(timedelta(hours=-3)),
        )

    def test_compact_two_digit_date_is_first(self) -> None:
        options = format_date_time_options(self.moment)

        self.assertEqual(
            options[0],
            DateTimeOption("Compact date · YYMMDD", "260831"),
        )

    def test_formats_all_date_and_time_options_from_one_instant(self) -> None:
        values = [
            option.value for option in format_date_time_options(self.moment)
        ]

        self.assertEqual(
            values,
            [
                "260831",
                "2026-08-31",
                "31/08/2026",
                "2026-08-31 14:05",
                "2026-08-31T14:05:09-03:00",
                "14:05",
            ],
        )


class SelectionTests(unittest.TestCase):
    def test_moves_selection_without_wrapping(self) -> None:
        self.assertEqual(move_selection(2, 1, 6), 3)
        self.assertEqual(move_selection(0, -1, 6), 0)
        self.assertEqual(move_selection(5, 1, 6), 5)

    def test_empty_lists_keep_zero_selection(self) -> None:
        self.assertEqual(move_selection(3, 1, 0), 0)

    def test_number_keys_select_the_corresponding_option(self) -> None:
        self.assertEqual(option_index_for_keysym("1", 6), 0)
        self.assertEqual(option_index_for_keysym("6", 6), 5)

    def test_numpad_keys_select_the_corresponding_option(self) -> None:
        self.assertEqual(option_index_for_keysym("KP_3", 6), 2)

    def test_rejects_unmapped_number_and_non_number_keys(self) -> None:
        self.assertIsNone(option_index_for_keysym("0", 6))
        self.assertIsNone(option_index_for_keysym("7", 6))
        self.assertIsNone(option_index_for_keysym("A", 6))


class WindowPositionTests(unittest.TestCase):
    def test_places_panel_top_48_pixels_below_offset_monitor(self) -> None:
        screen = ScreenBounds(left=1920, top=-100, width=2560, height=1440)

        position = calculate_panel_position(530, 330, screen)

        self.assertEqual(position, (2935, -52))

    def test_uses_screen_origin_when_panel_is_larger(self) -> None:
        screen = ScreenBounds(left=-300, top=20, width=300, height=100)

        position = calculate_panel_position(530, 330, screen)

        self.assertEqual(position, (-300, 20))


class DateTimePanelOwnershipTests(unittest.TestCase):
    def test_owned_panel_does_not_start_a_second_event_loop(self) -> None:
        panel = DateTimePanel.__new__(DateTimePanel)
        panel._owns_root = False
        panel.root = mock.Mock()

        with self.assertRaisesRegex(RuntimeError, "Flight's event loop"):
            panel.run()

        panel.root.mainloop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
