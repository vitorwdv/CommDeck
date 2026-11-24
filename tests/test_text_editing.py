"""Regression checks for entry word deletion using real Tk bindings."""

import tkinter as tk
import unittest

from commdeck.text_editing import bind_entry_word_deletion


class EntryWordDeletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.root = tk.Tk()
        except tk.TclError as error:
            raise unittest.SkipTest(f"Tk display unavailable: {error}") from error
        cls.root.geometry("200x40+30000+30000")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.destroy()

    def setUp(self) -> None:
        self.entry = tk.Entry(self.root)
        self.entry.pack()
        self.root.update()
        self.entry.focus_force()
        bind_entry_word_deletion(self.entry)
        self.addCleanup(self.entry.destroy)

    def check_deletion(self, text, cursor, key, expected, selection=None):
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.entry.icursor(cursor)
        if selection is not None:
            self.entry.selection_range(*selection)
        self.entry.event_generate(key)
        self.assertEqual(self.entry.get(), expected)

    def test_backward_deletion(self):
        for text, cursor, expected in (
            ("one two three", 7, "one  three"),
            ("one two", "end", "one "),
            ("one   ", "end", ""),
            ("one two", 5, "one wo"),
            ("", 0, ""),
            ("one", 0, "one"),
            ("café ação", "end", "café "),
        ):
            with self.subTest(text=text, cursor=cursor):
                self.check_deletion(text, cursor, "<Control-BackSpace>", expected)

    def test_forward_deletion(self):
        for text, cursor, expected in (
            ("one two three", 4, "one three"),
            ("one two", 5, "one t"),
            ("one   two", 0, "two"),
            ("one", "end", "one"),
            ("", 0, ""),
            ("café ação", 0, "ação"),
        ):
            with self.subTest(text=text, cursor=cursor):
                self.check_deletion(text, cursor, "<Control-Delete>", expected)

    def test_selection_takes_priority_in_both_directions(self):
        for key in ("<Control-BackSpace>", "<Control-Delete>"):
            with self.subTest(key=key):
                self.check_deletion("one two three", 0, key, "one tthree", (5, 8))

    def test_disabled_entry_is_unchanged(self):
        self.entry.insert(0, "one two")
        self.entry.configure(state="disabled")
        self.entry.event_generate("<Control-Delete>")
        self.assertEqual(self.entry.get(), "one two")

    def test_plain_keys_still_delete_one_character(self):
        self.check_deletion("one two", "end", "<BackSpace>", "one tw")
        self.check_deletion("one two", 4, "<Delete>", "one wo")

    def test_word_deletion_notifies_query_variable_once(self):
        variable = tk.StringVar(self.root, "one two")
        self.entry.configure(textvariable=variable)
        self.entry.icursor("end")
        updates = []
        variable.trace_add("write", lambda *_args: updates.append(variable.get()))
        self.entry.event_generate("<Control-BackSpace>")
        self.assertEqual(updates, ["one "])
