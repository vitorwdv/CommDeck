"""Copy a selected date or time representation to the Windows clipboard.

The panel captures one instant and displays six compact, ISO, local, and
time-only formats. Press 1–6 or select with Up/Down and Enter to copy and close;
Home and End jump to the first or last row, and Escape closes without copying.
Mouse selection and double-click are also supported.

Appearance comes from ``state/config/themes.toml``. Tk provides the interface
and Windows APIs provide focus and Unicode clipboard access. Copied values and
clipboard history are not persisted by CommDeck; Windows or other clipboard
tools may retain or sync them.

Open Date & Time with ``D`` or run
``uv run --locked python scripts/run_date_time.py``. ``--list`` prints the
current values without opening the Windows panel.

The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    create_command_text,
)


@dataclass(frozen=True, slots=True)
class DateTimeOption:
    """Describe one labeled clipboard value."""

    label: str
    value: str


@dataclass(frozen=True, slots=True)
class ScreenBounds:
    """Describe the usable rectangular bounds of a Windows monitor."""

    left: int
    top: int
    width: int
    height: int


def format_date_time_options(moment: datetime) -> tuple[DateTimeOption, ...]:
    """Return the panel's ordered values for one captured instant."""

    return (
        DateTimeOption("Compact date · YYMMDD", moment.strftime("%y%m%d")),
        DateTimeOption("ISO date · YYYY-MM-DD", moment.strftime("%Y-%m-%d")),
        DateTimeOption("Local date · DD/MM/YYYY", moment.strftime("%d/%m/%Y")),
        DateTimeOption(
            "Date and time · YYYY-MM-DD HH:MM",
            moment.strftime("%Y-%m-%d %H:%M"),
        ),
        DateTimeOption(
            "ISO 8601 · local time",
            moment.isoformat(timespec="seconds"),
        ),
        DateTimeOption("Time · HH:MM", moment.strftime("%H:%M")),
    )


def move_selection(current_index: int, amount: int, item_count: int) -> int:
    """Move a selection within the available rows without wrapping."""

    if item_count <= 0:
        return 0
    return min(item_count - 1, max(0, current_index + amount))


def option_index_for_keysym(keysym: str, item_count: int) -> int | None:
    """Return the zero-based option selected by a number key symbol."""

    key_text = keysym.removeprefix("KP_")
    if len(key_text) != 1 or not key_text.isdigit():
        return None
    option_index = int(key_text) - 1
    if 0 <= option_index < item_count:
        return option_index
    return None


def calculate_panel_position(
    window_width: int,
    window_height: int,
    screen: ScreenBounds,
) -> tuple[int, int]:
    """Center the panel with its top 48 pixels inside the usable work area."""

    horizontal_space = max(0, screen.width - window_width)
    vertical_space = max(0, screen.height - window_height)
    target_top = PANEL_TOP_MARGIN
    return (
        screen.left + horizontal_space // 2,
        screen.top + min(vertical_space, max(0, target_top)),
    )


class Point(ctypes.Structure):
    """Win32 POINT structure."""

    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class Rect(ctypes.Structure):
    """Win32 RECT structure."""

    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MonitorInfo(ctypes.Structure):
    """Win32 MONITORINFO structure."""

    _fields_ = [
        ("size", ctypes.c_uint32),
        ("monitor", Rect),
        ("work_area", Rect),
        ("flags", ctypes.c_uint32),
    ]


class DateTimeDesktop(Protocol):
    """Describe desktop operations used by the transient panel."""

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the pointer position in virtual-screen coordinates."""

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable monitor bounds for one point."""

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle, if available."""

    def focus_window(self, window_handle: int) -> None:
        """Bring a native window to the foreground."""

    def window_is_foreground(self, window_handle: int) -> bool:
        """Return whether a native window owns the foreground."""

    def keep_window_topmost(self, window_handle: int) -> None:
        """Keep a native window above ordinary windows."""

    def copy_text(self, text: str) -> None:
        """Put Unicode text on the Windows clipboard."""


class WindowsDateTimeDesktop:
    """Provide focus, placement, and clipboard operations through Win32."""

    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002
    _GA_ROOT = 2
    _HWND_TOPMOST = -1
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040
    _MONITOR_DEFAULTTONEAREST = 2

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Date & Time panel currently supports Windows only")

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(Point)]
        self._user32.GetCursorPos.restype = ctypes.c_bool
        self._user32.MonitorFromPoint.argtypes = [Point, ctypes.c_uint32]
        self._user32.MonitorFromPoint.restype = ctypes.c_void_p
        self._user32.GetMonitorInfoW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(MonitorInfo),
        ]
        self._user32.GetMonitorInfoW.restype = ctypes.c_bool
        self._user32.SetProcessDPIAware.argtypes = []
        self._user32.SetProcessDPIAware.restype = ctypes.c_bool
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = ctypes.c_void_p
        self._user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self._user32.GetAncestor.restype = ctypes.c_void_p
        self._user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self._user32.SetForegroundWindow.restype = ctypes.c_bool
        self._user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        self._user32.BringWindowToTop.restype = ctypes.c_bool
        self._user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        self._user32.AttachThreadInput.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_bool,
        ]
        self._user32.AttachThreadInput.restype = ctypes.c_bool
        self._user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        self._user32.SetWindowPos.restype = ctypes.c_bool
        self._user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        self._user32.OpenClipboard.restype = ctypes.c_bool
        self._user32.CloseClipboard.argtypes = []
        self._user32.CloseClipboard.restype = ctypes.c_bool
        self._user32.EmptyClipboard.argtypes = []
        self._user32.EmptyClipboard.restype = ctypes.c_bool
        self._user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        self._user32.SetClipboardData.restype = ctypes.c_void_p

        self._kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        self._kernel32.GlobalAlloc.restype = ctypes.c_void_p
        self._kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalLock.restype = ctypes.c_void_p
        self._kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalUnlock.restype = ctypes.c_bool
        self._kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalFree.restype = ctypes.c_void_p
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = ctypes.c_uint32

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned on scaled displays."""

        self._user32.SetProcessDPIAware()

    def cursor_position(self) -> tuple[int, int]:
        """Return the pointer position in virtual-screen coordinates."""

        point = Point()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable bounds for the monitor containing one point."""

        monitor_handle = self._user32.MonitorFromPoint(
            Point(x_position, y_position),
            self._MONITOR_DEFAULTTONEAREST,
        )
        if not monitor_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        monitor_info = MonitorInfo()
        monitor_info.size = ctypes.sizeof(MonitorInfo)
        if not self._user32.GetMonitorInfoW(
            monitor_handle,
            ctypes.byref(monitor_info),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        work_area = monitor_info.work_area
        return ScreenBounds(
            left=work_area.left,
            top=work_area.top,
            width=work_area.right - work_area.left,
            height=work_area.bottom - work_area.top,
        )

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle, if one exists."""

        window_handle = self._user32.GetForegroundWindow()
        return int(window_handle) if window_handle else None

    def focus_window(self, window_handle: int) -> None:
        """Bring a native window's root owner to the foreground."""

        root_window_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_window_handle:
            window_handle = int(root_window_handle)
        self._user32.BringWindowToTop(window_handle)
        self._user32.SetForegroundWindow(window_handle)
        if self.window_is_foreground(window_handle):
            return
        foreground_handle = self._user32.GetForegroundWindow()
        if not foreground_handle:
            return
        foreground_thread = self._user32.GetWindowThreadProcessId(
            foreground_handle,
            None,
        )
        current_thread = self._kernel32.GetCurrentThreadId()
        if not foreground_thread or foreground_thread == current_thread:
            return
        attached = self._user32.AttachThreadInput(
            current_thread,
            foreground_thread,
            True,
        )
        if not attached:
            return
        try:
            self._user32.BringWindowToTop(window_handle)
            self._user32.SetForegroundWindow(window_handle)
        finally:
            self._user32.AttachThreadInput(
                current_thread,
                foreground_thread,
                False,
            )

    def window_is_foreground(self, window_handle: int) -> bool:
        """Return whether a native window's root owns the foreground."""

        root_window_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_window_handle:
            window_handle = int(root_window_handle)
        foreground_handle = self._user32.GetForegroundWindow()
        return bool(foreground_handle) and int(foreground_handle) == window_handle

    def keep_window_topmost(self, window_handle: int) -> None:
        """Place a native window in the topmost band without activating it."""

        root_window_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_window_handle:
            window_handle = int(root_window_handle)
        flags = (
            self._SWP_NOSIZE
            | self._SWP_NOMOVE
            | self._SWP_NOACTIVATE
            | self._SWP_SHOWWINDOW
        )
        self._user32.SetWindowPos(
            window_handle,
            ctypes.c_void_p(self._HWND_TOPMOST),
            0,
            0,
            0,
            0,
            flags,
        )

    def copy_text(self, text: str) -> None:
        """Put Unicode text on the clipboard with brief busy retries."""

        encoded_text = text.encode("utf-16-le") + b"\x00\x00"
        global_handle = self._kernel32.GlobalAlloc(
            self._GMEM_MOVEABLE,
            len(encoded_text),
        )
        if not global_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        clipboard_owns_handle = False
        try:
            locked_memory = self._kernel32.GlobalLock(global_handle)
            if not locked_memory:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                ctypes.memmove(locked_memory, encoded_text, len(encoded_text))
            finally:
                self._kernel32.GlobalUnlock(global_handle)

            for attempt in range(6):
                if self._user32.OpenClipboard(None):
                    break
                if attempt == 5:
                    raise ctypes.WinError(ctypes.get_last_error())
                time.sleep(0.025)
            try:
                if not self._user32.EmptyClipboard():
                    raise ctypes.WinError(ctypes.get_last_error())
                if not self._user32.SetClipboardData(
                    self._CF_UNICODETEXT,
                    global_handle,
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                clipboard_owns_handle = True
            finally:
                self._user32.CloseClipboard()
        finally:
            if not clipboard_owns_handle:
                self._kernel32.GlobalFree(global_handle)


class DateTimePanel:
    """Show a focused list and copy the selected date or time value."""

    _ROW_HEIGHT = 42
    _CANVAS_WIDTH = 500

    def __init__(
        self,
        desktop: DateTimeDesktop,
        moment: datetime | None = None,
        *,
        owner: object | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        self._previous_foreground_window = desktop.foreground_window()
        self._options = format_date_time_options(
            moment if moment is not None else datetime.now().astimezone()
        )
        self._selected_index = 0
        self._closed = False
        self._owns_root = owner is None
        self._on_close = on_close

        self.root = tk.Tk() if owner is None else tk.Toplevel(owner)
        self.root.title("CommDeck - Date & Time")
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.configure(background=self._BACKGROUND)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.report_callback_exception = self._report_callback_exception

        body = tk.Frame(
            self.root,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.pack()
        tk.Label(
            body,
            text="DATE & TIME",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x", padx=15, pady=(11, 7))

        self._canvas = tk.Canvas(
            body,
            width=self._CANVAS_WIDTH,
            height=self._ROW_HEIGHT * len(self._options),
            background=self._PANEL,
            borderwidth=0,
            highlightbackground=self._BORDER,
            highlightcolor=self._BORDER,
            highlightthickness=1,
            takefocus=False,
        )
        self._canvas.pack(padx=14)
        self._canvas.bind("<Button-1>", self._handle_click)
        self._canvas.bind("<Double-Button-1>", self._handle_double_click)
        create_command_text(
            body,
            text="1–6 copy  ·  ↑↓ select  ·  Enter copy  ·  Esc close",
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(7, 11))

        for key, handler in (
            ("<Up>", self._handle_up),
            ("<Down>", self._handle_down),
            ("<Home>", self._handle_home),
            ("<End>", self._handle_end),
            ("<Return>", self._handle_copy),
            ("<KP_Enter>", self._handle_copy),
            ("<Escape>", self._handle_close),
        ):
            self.root.bind(key, handler)
        self.root.bind("<KeyPress>", self._handle_number_key)

        self._draw_options()
        self.root.update_idletasks()
        cursor_x, cursor_y = desktop.cursor_position()
        screen = desktop.screen_bounds_at(cursor_x, cursor_y)
        window_width = body.winfo_reqwidth()
        window_height = body.winfo_reqheight()
        x_position, y_position = calculate_panel_position(
            window_width,
            window_height,
            screen,
        )
        self.root.geometry(
            f"{window_width}x{window_height}+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.root, self._OPACITY)
        self.root.after_idle(self._take_focus)

    def _draw_options(self) -> None:
        self._canvas.delete("all")
        for index, option in enumerate(self._options):
            row_top = index * self._ROW_HEIGHT
            selected = index == self._selected_index
            background = (
                self._SELECTION_BACKGROUND if selected else self._PANEL
            )
            value_color = self._SELECTION_TEXT if selected else self._TEXT
            self._canvas.create_rectangle(
                0,
                row_top,
                self._CANVAS_WIDTH,
                row_top + self._ROW_HEIGHT,
                fill=background,
                outline=background,
            )
            self._canvas.create_text(
                12,
                row_top + self._ROW_HEIGHT // 2,
                text=str(index + 1),
                fill=self._SELECTION_TEXT if selected else self._ACCENT,
                font=UI_FONT,
                anchor="w",
            )
            self._canvas.create_text(
                38,
                row_top + self._ROW_HEIGHT // 2,
                text=option.label,
                fill=self._SELECTION_TEXT if selected else self._MUTED,
                font=UI_FONT,
                anchor="w",
            )
            self._canvas.create_text(
                self._CANVAS_WIDTH - 12,
                row_top + self._ROW_HEIGHT // 2,
                text=option.value,
                fill=value_color,
                font=UI_FONT,
                anchor="e",
            )

    def _set_selected_index(self, index: int) -> None:
        self._selected_index = move_selection(index, 0, len(self._options))
        self._draw_options()

    def _handle_up(self, _event: object) -> str:
        self._set_selected_index(
            move_selection(self._selected_index, -1, len(self._options))
        )
        return "break"

    def _handle_down(self, _event: object) -> str:
        self._set_selected_index(
            move_selection(self._selected_index, 1, len(self._options))
        )
        return "break"

    def _handle_home(self, _event: object) -> str:
        self._set_selected_index(0)
        return "break"

    def _handle_end(self, _event: object) -> str:
        self._set_selected_index(len(self._options) - 1)
        return "break"

    def _index_at(self, y_position: int) -> int:
        return move_selection(y_position // self._ROW_HEIGHT, 0, len(self._options))

    def _handle_click(self, event: object) -> str:
        self._set_selected_index(self._index_at(int(getattr(event, "y", 0))))
        return "break"

    def _handle_double_click(self, event: object) -> str:
        self._set_selected_index(self._index_at(int(getattr(event, "y", 0))))
        return self._copy_selected()

    def _handle_copy(self, _event: object) -> str:
        return self._copy_selected()

    def _handle_number_key(self, event: object) -> str | None:
        option_index = option_index_for_keysym(
            str(getattr(event, "keysym", "")),
            len(self._options),
        )
        if option_index is None:
            return None
        self._set_selected_index(option_index)
        return self._copy_selected()

    def _copy_selected(self) -> str:
        self._desktop.copy_text(self._options[self._selected_index].value)
        self.close()
        return "break"

    def _handle_close(self, _event: object) -> str:
        self.close()
        return "break"

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.root.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.root.winfo_id())
        self.root.lift()
        self._desktop.focus_window(self.root.winfo_id())
        self.root.focus_force()
        if attempt < 4 and not self._desktop.window_is_foreground(
            self.root.winfo_id()
        ):
            retry_delays = (40, 90, 180, 320)
            self.root.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def focus(self) -> None:
        """Bring the active Date & Time panel back to the foreground."""

        self._take_focus()

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "Date & Time Panel Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )

    def close(self) -> None:
        """Close the panel and restore the previously focused window."""

        if self._closed:
            return
        self._closed = True
        self.root.withdraw()
        self.root.destroy()
        if self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)
        if self._on_close is not None:
            self._on_close()

    def run(self) -> None:
        """Run the panel until a value is copied or the window closes."""

        if not self._owns_root:
            raise RuntimeError("an owned Date & Time panel uses Flight's event loop")
        self.root.mainloop()


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the panel's command-line parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list",
        action="store_true",
        help="print current date and time representations without opening Tk",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Date & Time panel or print its current values."""

    arguments = build_argument_parser().parse_args(argv)
    moment = datetime.now().astimezone()
    if arguments.list:
        for option in format_date_time_options(moment):
            print(f"{option.label}: {option.value}")
        return 0
    try:
        DateTimePanel(
            WindowsDateTimeDesktop(),
            moment,
        ).run()
        return 0
    except KeyboardInterrupt:
        return 0
    except OSError as error:
        print(f"Date & Time panel error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
