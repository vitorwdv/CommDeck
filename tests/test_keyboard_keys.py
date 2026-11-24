"""Checks for the shared action-chord translation boundary."""

import unittest

from commdeck.keyboard_keys import virtual_keys_for_action


class ActionKeysTests(unittest.TestCase):
    def test_translates_named_keys_letters_digits_and_function_keys(self) -> None:
        for keys, expected in [
            (("ctrl", "alt", "K"), (0x11, 0x12, 0x4B)),
            (("F12",), (0x7B,)),
            (("SPACE",), (0x20,)),
            (("7",), (0x37,)),
            (("LEFT CTRL", "DELETE"), (0xA2, 0x2E)),
            (("CTRL", "+"), (0x11, 0x10, 0xBB)),
            (("SHIFT", "!"), (0x10, 0x31)),
            ((";",), (0xBF,)),
        ]:
            with self.subTest(keys=keys):
                self.assertEqual(virtual_keys_for_action(keys), expected)

    def test_rejects_unsupported_or_ambiguous_chords(self) -> None:
        for keys in [
            (), ("CTRL",), ("G", "I"), ("CTRL", "CONTROL", "K"),
            ("WIN", "R"), ("SLEEP",), ("LAUNCH MAIL",),
            ("unknown",), ("CTRL+K",), ("F25",),
            ("CTRL", "ALT", "SHIFT", "LEFT SHIFT", "RIGHT SHIFT", "K"),
        ]:
            with self.subTest(keys=keys):
                self.assertIsNone(virtual_keys_for_action(keys))


if __name__ == "__main__":
    unittest.main()
