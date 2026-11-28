"""Display Flight's transient command interface.

The configured Liftoff shortcut opens Deck. Enter runs an enabled command
from ``state/config/commands.toml``; surrounding whitespace and letter case are
ignored. The checked-in module commands open Applications (A), File Search
(F), Date & Time (D), Color Picker (CP), Workspace (WS), and Theme (THEME).
Recognized commands hand focus directly to their destination instead of
briefly restoring the previously active application. Pressing Liftoff while
Deck is visible returns the insertion cursor to its command entry.

The checked-in actions focus or open ChatGPT (C, CD, CI, CID), the Copilot_Web
Edge application (COP, COPD), Google (G), Google AI Mode (GAI), and TickTick Inbox
(TI) and Search (TS). TBM and CM toggle the two docked maps, PRINTKEY toggles
the key-name overlay, and TBN toggles passive taskbar shortcut numbers.
F5 refreshes taskbar data and visible Service labels. AWAKE,
ACTIVE, STARTUP, WSSTARTUP (Workspace Startup), M (Microphone), and S (Sound)
toggle Services while Deck stays
open. Audio #on means unmuted and #off means muted, preserving volume; a
missing device shows #unavailable. Command Map reads current Service state
when opened or when Deck reopens, and after a toggle or F5. Escape
dismisses Deck, CLOSE stops Flight, and RESTART restarts Flight in a fresh
process after normal cleanup. The command file is the
authoritative list because commands may be disabled or changed. Application
identities, action steps, HTTPS destinations, and timing come from
``state/config/actions.toml``. Restart Flight after editing either file.

Ctrl+Backspace and Ctrl+Delete remove the previous or next word in the entry;
selected text is deleted first.

Deck input is neither logged nor persisted. Appearance comes from
``state/config/themes.toml``. Flight owns activation, inventories, dispatch,
and lifetime while Deck owns its prompt and docked panels. Windows and Tk
are required. Deck and its docked panel group stay within the active monitor's
usable work area, including when a Windows taskbar occupies its top or either
side. Run ``uv run --locked pythonw commdeck.pyw`` for normal use;
``scripts/run_flight.py`` and ``scripts/run_deck.py`` start the same runtime
directly for console diagnostics.

The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable, Mapping
from typing import Protocol

from commdeck.applications import ScreenBounds
from commdeck.command_map import CommandMapPanel
from commdeck.commands import CommandConfig, load_command_config
from commdeck.taskbar_map import (
    TaskbarDesktop,
    TaskbarEntry,
    activate_command_target,
    build_command_targets,
    resolve_map_command,
)
from commdeck.text_editing import bind_entry_word_deletion
from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    create_command_text,
)


DEFAULT_STATUS = "Enter command  ·  Esc close  ·  CM command map"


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


def resolve_command(
    entered_text: str,
    command_bindings: Mapping[str, str] | None = None,
) -> str | None:
    """Return the command bound to user-entered command text, if any."""

    normalized_text = entered_text.strip().upper()
    bindings = (
        load_command_config().command_bindings
        if command_bindings is None
        else command_bindings
    )
    return bindings.get(normalized_text)


def calculate_primary_position(
    window_width: int,
    window_height: int,
    screen: ScreenBounds,
) -> tuple[int, int]:
    """Center a window with a 48-pixel top inset in the usable work area."""

    horizontal_space = max(0, screen.width - window_width)
    vertical_space = max(0, screen.height - window_height)
    target_top = PANEL_TOP_MARGIN
    return (
        screen.left + horizontal_space // 2,
        screen.top + min(vertical_space, max(0, target_top)),
    )


class DeckDesktop(Protocol):
    """Describe the small desktop interface used by Deck."""

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the cursor position in virtual-screen coordinates."""

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable bounds for the monitor containing one point."""

    def foreground_window(self) -> int | None:
        """Return the foreground window handle, if one exists."""

    def focus_window(self, window_handle: int) -> None:
        """Bring a native window to the foreground."""

    def window_is_foreground(self, window_handle: int) -> bool:
        """Return whether a native window owns the foreground."""

    def keep_window_topmost(self, window_handle: int) -> None:
        """Keep a native window above ordinary application windows."""


class WindowsDeckDesktop:
    """Provide Deck's narrow desktop operations through Win32 APIs."""

    _MONITOR_DEFAULTTONEAREST = 2
    _GA_ROOT = 2
    _HWND_TOPMOST = -1
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Deck currently supports Windows only")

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
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = ctypes.c_uint32

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned on scaled displays."""

        self._user32.SetProcessDPIAware()

    def cursor_position(self) -> tuple[int, int]:
        """Return the current cursor position in virtual-screen coordinates."""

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

        root_window_handle = self._user32.GetAncestor(
            window_handle,
            self._GA_ROOT,
        )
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

        root_window_handle = self._user32.GetAncestor(
            window_handle,
            self._GA_ROOT,
        )
        if root_window_handle:
            window_handle = int(root_window_handle)
        foreground_handle = self._user32.GetForegroundWindow()
        return bool(foreground_handle) and int(foreground_handle) == window_handle

    def keep_window_topmost(self, window_handle: int) -> None:
        """Place a native window in the topmost band without activating it."""

        root_window_handle = self._user32.GetAncestor(
            window_handle,
            self._GA_ROOT,
        )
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


class DockedPanelWindow:
    """Own a tightly sized passive panel positioned beneath Deck."""

    def __init__(self, owner: object, desktop: DeckDesktop) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self._requested_size: tuple[int, int] | None = None
        self.window = tk.Toplevel(owner)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND, takefocus=False)
        self.window.transient(owner)

    def prepare_at(self, x_position: int, y_position: int) -> int:
        """Position the hidden panel and return its realized height."""

        window_width, window_height = self.requested_size()
        self.window.geometry(
            f"{window_width}x{window_height}+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.attributes("-topmost", True)
        return window_height

    def reveal(self) -> None:
        """Reveal a panel only after its final geometry is ready."""

        self.window.deiconify()
        self.window.lift()
        self._desktop.keep_window_topmost(self.window.winfo_id())

    def hide(self) -> None:
        """Withdraw an enabled panel for later reuse."""

        self.window.withdraw()

    def requested_size(self) -> tuple[int, int]:
        """Return and cache the content's requested width and height."""

        if self._requested_size is None:
            self.window.update_idletasks()
            self._requested_size = (
                self.window.winfo_reqwidth(),
                self.window.winfo_reqheight(),
            )
        return self._requested_size

    def invalidate_requested_size(self) -> None:
        """Recalculate geometry after dynamic panel content changes."""

        self._requested_size = None

    def close(self) -> None:
        """Destroy the passive panel window."""

        self.window.withdraw()
        self.window.destroy()


class DeckPrompt:
    """Display Deck's focused command-entry overlay."""

    def __init__(
        self,
        owner: object,
        desktop: DeckDesktop,
        on_command: Callable[[str], None],
        on_exit: Callable[[], None],
        on_close: Callable[[], None],
        taskbar_desktop: TaskbarDesktop,
        taskbar_entries: tuple[TaskbarEntry, ...],
        taskbar_loading: bool,
        on_taskbar_refresh_requested: Callable[[], None],
        taskbar_map_enabled: bool,
        on_taskbar_map_toggled: Callable[[bool], None],
        command_map_enabled: bool,
        on_command_map_toggled: Callable[[bool], None],
        on_print_key_toggled: Callable[[], bool],
        on_service_toggled: Callable[[str], bool] | None = None,
        service_states: Callable[[], Mapping[str, bool | None]] | None = None,
        command_config: CommandConfig | None = None,
        show_on_create: bool = True,
    ) -> None:
        import tkinter as tk

        apply_theme(self)
        self._command_config = command_config or load_command_config()
        self._command_bindings = self._command_config.command_bindings
        self._desktop = desktop
        self._on_command = on_command
        self._on_exit = on_exit
        self._on_close = on_close
        self._taskbar_desktop = taskbar_desktop
        self._taskbar_entries = taskbar_entries
        self._taskbar_commands = build_command_targets(taskbar_entries)
        self._taskbar_loading = taskbar_loading
        self._on_taskbar_refresh_requested = on_taskbar_refresh_requested
        self._on_taskbar_map_toggled = on_taskbar_map_toggled
        self._on_command_map_toggled = on_command_map_toggled
        self._on_print_key_toggled = on_print_key_toggled
        self._on_service_toggled = on_service_toggled
        self._service_states = service_states
        self._closed = True
        self._previous_foreground_window: int | None = None
        self._taskbar_map_panel: object | None = None
        self._taskbar_map_window: DockedPanelWindow | None = None
        self._command_map_panel: object | None = None
        self._command_map_window: DockedPanelWindow | None = None

        self.window = tk.Toplevel(owner)
        self.window.withdraw()
        self.window.title("CommDeck - Deck")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", self._handle_escape)
        self.window.bind("<F5>", self._handle_refresh)

        self.body = tk.Frame(
            self.window,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        self.body.pack()

        header = tk.Frame(self.body, background=self._BACKGROUND)
        header.pack(fill="x", padx=14, pady=(11, 6))
        tk.Label(
            header,
            text="DECK",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")
        tk.Label(
            header,
            text=self._command_config.liftoff_shortcut,
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="right")

        entry_frame = tk.Frame(
            self.body,
            background=self._PANEL,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        entry_frame.pack(fill="x", padx=14)
        self.entry = tk.Entry(
            entry_frame,
            width=38,
            background=self._PANEL,
            foreground=self._TEXT,
            insertbackground=self._TEXT,
            selectbackground=self._SELECTION_BACKGROUND,
            selectforeground=self._SELECTION_TEXT,
            relief="flat",
            borderwidth=0,
            font=UI_FONT,
        )
        bind_entry_word_deletion(self.entry)
        self.entry.pack(fill="x", padx=9, pady=7)
        self.entry.bind("<Return>", self._handle_submit)
        self.entry.bind("<KP_Enter>", self._handle_submit)

        self.status = tk.StringVar(value=DEFAULT_STATUS)
        create_command_text(
            self.body,
            textvariable=self.status,
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(6, 11))

        self.window.update_idletasks()
        deck_height = self.body.winfo_reqheight()
        self.body.configure(
            width=CommandMapPanel.PANEL_WIDTH,
            height=deck_height,
        )
        self.body.pack_propagate(False)
        self.window.update_idletasks()
        if show_on_create:
            self.show(
                taskbar_entries=taskbar_entries,
                taskbar_loading=taskbar_loading,
                taskbar_map_enabled=taskbar_map_enabled,
                command_map_enabled=command_map_enabled,
            )

    def show(
        self,
        *,
        taskbar_entries: tuple[TaskbarEntry, ...],
        taskbar_loading: bool,
        taskbar_map_enabled: bool,
        command_map_enabled: bool,
    ) -> None:
        """Reset, position, and reveal the reusable prompt."""

        if not self._closed:
            return
        self._closed = False
        self._previous_foreground_window = self._desktop.foreground_window()
        taskbar_entries_changed = taskbar_entries != self._taskbar_entries
        self._taskbar_entries = taskbar_entries
        self._taskbar_commands = build_command_targets(taskbar_entries)
        self._taskbar_loading = taskbar_loading
        if self._taskbar_map_panel is not None and taskbar_entries_changed:
            self._taskbar_map_panel.set_entries(taskbar_entries)
            self._taskbar_map_window.invalidate_requested_size()
        if self._command_map_panel is not None and self._service_states:
            self._command_map_panel.update_service_states(
                self._service_states()
            )
        self.status.set(DEFAULT_STATUS)
        self.entry.delete(0, "end")

        cursor_x, cursor_y = self._desktop.cursor_position()
        self._screen = self._desktop.screen_bounds_at(cursor_x, cursor_y)
        deck_width = self.body.winfo_reqwidth()
        deck_height = self.body.winfo_reqheight()
        _x_position, self._deck_y = calculate_primary_position(
            deck_width,
            deck_height,
            self._screen,
        )
        if taskbar_map_enabled:
            self._set_taskbar_map_visible(
                True,
                notify=False,
                reveal=False,
            )
        elif command_map_enabled:
            self._set_command_map_visible(
                True,
                notify=False,
                reveal=False,
            )
        self._resize_window()
        self.window.deiconify()
        self._reveal_panel_windows()
        self.window.after_idle(self._take_focus)

    def _resize_window(self) -> None:
        self.window.update_idletasks()
        window_width = self.body.winfo_reqwidth()
        window_height = self.body.winfo_reqheight()
        self._deck_height = window_height
        if self._command_map_window is not None:
            if self._command_map_panel.limit_height(
                self._screen.height - window_height - 6
            ):
                self._command_map_window.invalidate_requested_size()
        panel_windows = (
            self._taskbar_map_window,
            self._command_map_window,
        )
        group_height = window_height + sum(
            panel_window.requested_size()[1] + 6
            for panel_window in panel_windows
            if panel_window is not None
        )
        x_position, self._deck_y = calculate_primary_position(
            window_width,
            group_height,
            self._screen,
        )
        self.window.geometry(
            f"{window_width}x{window_height}+{x_position}+{self._deck_y}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self._reposition_panel_windows()

    def _reposition_panel_windows(self) -> None:
        next_y = self._deck_y + self._deck_height + 6
        for panel_window in (
            self._taskbar_map_window,
            self._command_map_window,
        ):
            if panel_window is None:
                continue
            window_width, _window_height = panel_window.requested_size()
            x_position = (
                self._screen.left
                + max(0, self._screen.width - window_width) // 2
            )
            window_height = panel_window.prepare_at(x_position, next_y)
            next_y += window_height + 6

    def _reveal_panel_windows(self) -> None:
        for panel_window in (
            self._taskbar_map_window,
            self._command_map_window,
        ):
            if panel_window is not None:
                panel_window.reveal()

    def _set_taskbar_map_visible(
        self,
        visible: bool,
        *,
        notify: bool = True,
        reveal: bool = True,
    ) -> None:
        if visible == (self._taskbar_map_panel is not None):
            if visible and reveal:
                self._taskbar_map_window.reveal()
            return
        if visible:
            from commdeck.taskbar_map import TaskbarMapPanel

            panel_window = DockedPanelWindow(self.window, self._desktop)
            panel = TaskbarMapPanel(
                panel_window.window,
                self._taskbar_desktop,
                self._taskbar_entries,
            )
            panel.frame.pack()
            self._taskbar_map_panel = panel
            self._taskbar_map_window = panel_window
            panel_window.window.bind(
                "<ButtonRelease-1>", lambda event: self._take_focus()
            )
        else:
            panel_window = self._taskbar_map_window
            panel_window.close()
            self._taskbar_map_panel = None
            self._taskbar_map_window = None
        self.status.set(DEFAULT_STATUS)
        self.entry.delete(0, "end")
        self._resize_window()
        if visible and reveal:
            panel_window.reveal()
        self.entry.focus_force()
        if notify:
            self._on_taskbar_map_toggled(visible)

    def _toggle_taskbar_map(self) -> None:
        opening = self._taskbar_map_panel is None
        if opening and self._command_map_panel is not None:
            self._set_command_map_visible(False)
        self._set_taskbar_map_visible(opening)

    def update_taskbar_entries(
        self,
        entries: tuple[TaskbarEntry, ...],
        *,
        announce: bool = False,
    ) -> None:
        """Update hidden commands and the visible map from a completed scan."""

        if self._closed:
            return
        self._taskbar_entries = entries
        self._taskbar_commands = build_command_targets(entries)
        self._taskbar_loading = False
        panel = self._taskbar_map_panel
        if panel is not None:
            panel.set_entries(entries)
            self._taskbar_map_window.invalidate_requested_size()
            self._resize_window()
        if announce:
            self.status.set(DEFAULT_STATUS)

    def report_taskbar_refresh_error(self, message: str) -> None:
        """Report a manual background refresh failure without closing Deck."""

        if not self._closed:
            self._taskbar_loading = False
            self.status.set(f"Taskbar refresh failed · {message}")

    def _set_command_map_visible(
        self,
        visible: bool,
        *,
        notify: bool = True,
        reveal: bool = True,
    ) -> None:
        if visible == (self._command_map_panel is not None):
            if visible and reveal:
                self._command_map_window.reveal()
            return
        if visible:
            panel_window = DockedPanelWindow(self.window, self._desktop)
            panel = CommandMapPanel(
                panel_window.window,
                self._command_config,
                service_states=(
                    self._service_states() if self._service_states else None
                ),
            )
            panel.frame.pack()
            self._command_map_panel = panel
            self._command_map_window = panel_window
            panel_window.window.bind(
                "<ButtonRelease-1>", lambda event: self._take_focus()
            )
        else:
            panel_window = self._command_map_window
            panel_window.close()
            self._command_map_panel = None
            self._command_map_window = None
        self.status.set(DEFAULT_STATUS)
        self.entry.delete(0, "end")
        self._resize_window()
        if visible and reveal:
            panel_window.reveal()
        self.entry.focus_force()
        if notify:
            self._on_command_map_toggled(visible)

    def _toggle_command_map(self) -> None:
        opening = self._command_map_panel is None
        if opening and self._taskbar_map_panel is not None:
            self._set_taskbar_map_visible(False)
        self._set_command_map_visible(opening)

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.window.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.window.winfo_id())
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.entry.icursor("end")
        self.entry.focus_force()
        self._reposition_panel_windows()
        self.entry.focus_force()
        has_entry_focus = self.window.focus_get() == self.entry
        if (
            attempt < 4
            and (
                not self._desktop.window_is_foreground(self.window.winfo_id())
                or not has_entry_focus
            )
        ):
            retry_delays = (40, 90, 180, 320)
            self.window.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def focus_input(self) -> None:
        """Bring Deck forward and place the caret in its command entry."""

        self.entry.icursor("end")
        self._take_focus()

    def _handle_submit(self, _event: object) -> str:
        entered_text = self.entry.get()
        command = resolve_command(entered_text, self._command_bindings)
        if command == "taskbar_map":
            self._toggle_taskbar_map()
            return "break"
        if command == "command_map":
            self._toggle_command_map()
            return "break"
        if command == "print_key":
            self._on_print_key_toggled()
            self.status.set(DEFAULT_STATUS)
            self.entry.delete(0, "end")
            self.entry.focus_force()
            return "break"
        if command in {
            "keep_awake", "keep_active", "windows_startup", "microphone", "sound",
            "workspace_startup",
            "taskbar_numbers",
        }:
            if self._on_service_toggled is None:
                return "break"
            try:
                self._on_service_toggled(command)
            finally:
                if self._command_map_panel is not None and self._service_states:
                    self._command_map_panel.update_service_states(
                        self._service_states()
                    )
                self.entry.focus_force()
            self.status.set(DEFAULT_STATUS)
            self.entry.delete(0, "end")
            self.entry.focus_force()
            return "break"
        if command == "exit_flight":
            self.close(restore_focus=False)
            self._on_exit()
            return "break"
        if command is not None:
            self.close(restore_focus=False)
            self._on_command(command)
            return "break"

        target = resolve_map_command(entered_text, self._taskbar_commands)
        if target is not None:
            self.close(restore_focus=False)
            activate_command_target(self._taskbar_desktop, target)
            return "break"

        panel = self._taskbar_map_panel
        normalized_text = entered_text.strip()
        if normalized_text[:1].isdigit() and self._taskbar_loading:
            self.status.set("Taskbar commands are still loading · try again")
        elif panel is None:
            self.status.set("Unknown command · type CM to view configured commands")
        else:
            self.status.set("Unknown command · use CM or a Taskbar Map command")
        self.entry.selection_range(0, "end")
        return "break"

    def _handle_escape(self, _event: object) -> str:
        self.close()
        return "break"

    def _handle_refresh(self, _event: object) -> str:
        self._taskbar_loading = True
        self._on_taskbar_refresh_requested()
        if self._command_map_panel is not None and self._service_states:
            self._command_map_panel.update_service_states(self._service_states())
        self.status.set("Taskbar commands refreshing in background")
        self.entry.focus_force()
        return "break"

    def _close_panel_windows(self) -> None:
        for panel_window in (
            self._taskbar_map_window,
            self._command_map_window,
        ):
            if panel_window is not None:
                panel_window.close()
        self._taskbar_map_panel = None
        self._taskbar_map_window = None
        self._command_map_panel = None
        self._command_map_window = None

    def _hide_panel_windows(self) -> None:
        for panel_window in (
            self._taskbar_map_window,
            self._command_map_window,
        ):
            if panel_window is not None:
                panel_window.hide()

    def close(self, *, restore_focus: bool = True) -> None:
        """Hide the prompt and restore the previously focused application."""

        if self._closed:
            return
        self._closed = True
        self._hide_panel_windows()
        self.window.withdraw()
        if restore_focus and self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)
        self._on_close()

    def destroy(self) -> None:
        """Destroy the reusable prompt during Flight shutdown or invalidation."""

        self._closed = True
        self._close_panel_windows()
        self.window.withdraw()
        self.window.destroy()


def main() -> int:
    """Run Flight through the compatible Deck entry point."""

    from commdeck.flight import main as run_flight

    return run_flight()


if __name__ == "__main__":
    raise SystemExit(main())
