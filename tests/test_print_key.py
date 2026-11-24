"""Tests for Print Key's reusable state, labels, and placement."""

from __future__ import annotations

import unittest

from commdeck.applications import ScreenBounds
from commdeck.print_key import (
    PRINT_KEY_FONT,
    KeyDisplayState,
    calculate_overlay_position,
    friendly_key_name,
)
from commdeck.theme import UI_FONT


class KeyDisplayStateTests(unittest.TestCase):
    def test_uses_three_times_the_standard_font_size(self) -> None:
        self.assertEqual(PRINT_KEY_FONT, (UI_FONT[0], UI_FONT[1] * 3))

    def test_keeps_quick_press_visible_for_500_milliseconds(self) -> None:
        state = KeyDisplayState()

        state.press(65, "A", 10.0)
        state.release(65)

        self.assertEqual(state.visible_labels(10.499), ("A",))
        self.assertEqual(state.visible_labels(10.500), ())

    def test_keeps_held_key_visible_past_minimum_duration(self) -> None:
        state = KeyDisplayState()

        state.press(65, "A", 10.0)

        self.assertEqual(state.visible_labels(15.0), ("A",))
        state.release(65)
        self.assertEqual(state.visible_labels(15.0), ())

    def test_ignores_auto_repeat_without_extending_visibility(self) -> None:
        state = KeyDisplayState()

        self.assertTrue(state.press(65, "A", 10.0))
        self.assertFalse(state.press(65, "A", 10.2))
        state.release(65)

        self.assertEqual(state.visible_labels(10.501), ())

    def test_shows_overlapping_keys_in_press_order(self) -> None:
        state = KeyDisplayState()

        state.press(0xA2, "Left Ctrl", 1.0)
        state.press(67, "C", 1.1)

        self.assertEqual(state.visible_labels(1.2), ("Left Ctrl", "C"))

    def test_reports_only_released_key_expirations(self) -> None:
        state = KeyDisplayState()
        state.press(65, "A", 1.0)
        self.assertIsNone(state.next_expiration(1.1))

        state.release(65)

        self.assertAlmostEqual(state.next_expiration(1.1), 0.4)


class KeyNameTests(unittest.TestCase):
    def test_names_letters_function_keys_and_modifiers(self) -> None:
        self.assertEqual(friendly_key_name(65), "A")
        self.assertEqual(friendly_key_name(0x73), "F4")
        self.assertEqual(friendly_key_name(0xA3), "Right Ctrl")

    def test_uses_native_name_then_hex_fallback(self) -> None:
        self.assertEqual(friendly_key_name(0xBA, "Semicolon"), "Semicolon")
        self.assertEqual(friendly_key_name(0xFF), "Key 0xFF")


class OverlayPositionTests(unittest.TestCase):
    def test_places_overlay_at_lower_right_of_offset_work_area(self) -> None:
        screen = ScreenBounds(left=1920, top=-100, width=2560, height=1400)

        position = calculate_overlay_position(300, 60, screen)

        self.assertEqual(position, (4156, 1216))

    def test_keeps_oversized_overlay_inside_screen_origin(self) -> None:
        screen = ScreenBounds(left=-500, top=20, width=300, height=100)

        position = calculate_overlay_position(400, 150, screen)

        self.assertEqual(position, (-500, 20))


if __name__ == "__main__":
    unittest.main()
