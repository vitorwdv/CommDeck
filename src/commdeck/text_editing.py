"""Provide focused word deletion for CommDeck's Tk entry fields.

Ctrl+Backspace deletes to the previous word boundary; Ctrl+Delete deletes to
the next, using the same boundaries as Tk's Ctrl+Left/Right navigation. Either
shortcut deletes selected text first. Plain Backspace and Delete keep their
normal behavior. Bindings act only on the focused entry and store no input.
"""

from __future__ import annotations

import tkinter as tk


def bind_entry_word_deletion(entry: tk.Entry) -> None:
    """Enable Ctrl+Backspace and Ctrl+Delete on one entry."""

    def delete_word(event: tk.Event, *, backwards: bool) -> str:
        if entry.selection_present():
            entry.delete("sel.first", "sel.last")
        else:
            boundary = entry.tk.call(
                "tk::EntryPreviousWord" if backwards else "tk::EntryNextWord",
                entry._w,
                "insert",
            )
            if backwards:
                entry.delete(boundary, "insert")
            else:
                entry.delete("insert", boundary)
        entry.xview("insert")
        return "break"

    entry.bind(
        "<Control-BackSpace>", lambda event: delete_word(event, backwards=True)
    )
    entry.bind(
        "<Control-Delete>", lambda event: delete_word(event, backwards=False)
    )
