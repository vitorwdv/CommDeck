"""Tests for Liftoff chord state used by the Windows hook."""

from __future__ import annotations

import unittest

from commdeck.liftoff import LiftoffChordState


class LiftoffChordStateTests(unittest.TestCase):
    def test_single_key_triggers_only_on_new_press(self) -> None:
        state = LiftoffChordState((0xA1,))

        self.assertTrue(state.update(0xA1, True))
        self.assertFalse(state.update(0xA1, True))
        self.assertFalse(state.update(0xA1, False))
        self.assertTrue(state.update(0xA1, True))

    def test_chord_triggers_when_last_required_key_arrives(self) -> None:
        state = LiftoffChordState((0x11, 0x20))

        self.assertFalse(state.update(0x11, True))
        self.assertTrue(state.update(0x20, True))
        self.assertFalse(state.update(0x20, True))
        self.assertFalse(state.update(0x11, False))
        self.assertTrue(state.update(0x11, True))

    def test_ignores_unconfigured_keys(self) -> None:
        state = LiftoffChordState((0xA1,))

        self.assertFalse(state.update(0x41, True))
        self.assertFalse(state.update(0x41, False))

    def test_initially_held_chord_waits_for_release_and_repress(self) -> None:
        state = LiftoffChordState((0xA1,), initially_pressed=(0xA1,))

        self.assertFalse(state.update(0xA1, True))
        self.assertFalse(state.update(0xA1, False))
        self.assertTrue(state.update(0xA1, True))

    def test_rejects_empty_chord(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least one"):
            LiftoffChordState(())


if __name__ == "__main__":
    unittest.main()
