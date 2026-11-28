"""Display TBM shortcut numbers along the primary taskbar's inner edge.

TBN toggles this Flight-owned Service, initially off. Labels use TBM's shared
UI Automation inventory and exact base codes (1–9, 0, then 11 onwards), including
pinned applications. They remain visible with Deck hidden and accept neither
focus nor mouse input. No keys are observed or injected. Bounds and labels stay
in memory; no window titles, screenshots, or taskbar data are saved.

While enabled, request a shared background scan every two seconds and observe
pending scans every 100 ms. Unchanged labels reuse their widgets, styles, and
opacity; refresh only restores placement and visibility. Reordering,
Explorer restart, and taskbar auto-hide can take one refresh to appear; failed
scans hide labels until discovery recovers. Only the primary taskbar supported
by TBM is labeled. Disabling or exiting cancels callbacks and destroys labels.
Numbers use regular 7-point Segoe UI and the selected theme's accent,
background, and opacity. Visible labels update when a theme is selected in
Flight. Each number lines up with its icon along the inner taskbar
edge: right for a left-docked bar, top for a bottom bar, and similarly for
right or top docking. Labels sit two pixels inside that edge. If Windows cannot
report taskbar bounds, labels fall back to icon centers.
One transparent native overlay groups all labels and is owned by the primary
taskbar, so Windows keeps it above
the taskbar during activation rather than correcting stacking after a timer.
There is no foreground polling or input hook. Windows secure desktops are
excluded. If Explorer destroys the labels, the next inventory refresh rebuilds
them.

Run ``uv run --locked python scripts/run_taskbar_numbers.py`` for a standalone
diagnostic; Ctrl+C stops it.
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from commdeck.taskbar_map import (
    MonitorInfo, Rect, ScreenBounds, TaskbarButton, TaskbarEntry, TaskbarIndex,
)
from commdeck.theme import UI_FONT, ThemeDefinition, apply_theme


TASKBAR_NUMBER_FONT = (UI_FONT[0], 7)


@dataclass(frozen=True, slots=True)
class NumberLabel:
    """Describe a taskbar command and its icon's center."""

    command: str
    x: int
    y: int


def build_number_labels(buttons: Sequence[TaskbarButton]) -> tuple[NumberLabel, ...]:
    """Preserve TBM numbering while skipping buttons without usable bounds."""

    return tuple(
        NumberLabel(
            TaskbarEntry(number, button, ()).command,
            button.x_position + button.width // 2,
            button.y_position + button.height // 2,
        )
        for number, button in enumerate(buttons, 1)
        if button.width > 0 and button.height > 0
    )


def calculate_number_position(
    label: NumberLabel, width: int, height: int,
    taskbar_bounds: tuple[ScreenBounds, ScreenBounds] | None,
) -> tuple[int, int]:
    """Align a number with its icon and the taskbar edge facing applications."""
    x, y = label.x - width // 2, label.y - height // 2
    if taskbar_bounds is None:
        return x, y
    bar, monitor = taskbar_bounds
    if bar.width < bar.height:
        left_docked = bar.left + bar.width // 2 < monitor.left + monitor.width // 2
        x = bar.left + bar.width - width - 2 if left_docked else bar.left + 2
    else:
        top_docked = bar.top + bar.height // 2 < monitor.top + monitor.height // 2
        y = bar.top + bar.height - height - 2 if top_docked else bar.top + 2
    return x, y


def _taskbar_bounds() -> tuple[ScreenBounds, ScreenBounds] | None:
    """Read primary-taskbar and full monitor bounds without scanning icons."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(Rect)]
    user32.GetWindowRect.restype = ctypes.c_bool
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MonitorInfo)]
    user32.GetMonitorInfoW.restype = ctypes.c_bool
    handle = user32.FindWindowW("Shell_TrayWnd", None)
    rectangle = Rect()
    if not handle or not user32.GetWindowRect(handle, ctypes.byref(rectangle)):
        return None
    monitor = user32.MonitorFromWindow(handle, 2)  # DEFAULTTONEAREST
    info = MonitorInfo()
    info.size = ctypes.sizeof(MonitorInfo)
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    return (
        ScreenBounds(rectangle.left, rectangle.top,
                     rectangle.right - rectangle.left,
                     rectangle.bottom - rectangle.top),
        ScreenBounds(info.monitor.left, info.monitor.top,
                     info.monitor.right - info.monitor.left,
                     info.monitor.bottom - info.monitor.top),
    )


def _show_number_window(
    window_handle: int, x: int, y: int, width: int, height: int, opacity: float,
    *, configure: bool = True, transparent_color: int | None = None,
) -> None:
    """Place and reveal a layered Windows label without activating it."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetAncestor.restype = ctypes.c_void_p
    user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_long,
    ]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = ctypes.c_bool
    handle = user32.GetAncestor(window_handle, 2)
    _attach_number_window(handle)
    if configure:
        # https://learn.microsoft.com/windows/win32/winmsg/window-features
        # Layered windows with TRANSPARENT pass mouse input through.
        style = user32.GetWindowLongW(handle, -20)
        ctypes.set_last_error(0)
        previous = user32.SetWindowLongW(
            handle, -20,
            style | 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000,
            # LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE
        )
        if not previous and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        user32.SetLayeredWindowAttributes.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_ubyte,
            ctypes.c_uint32,
        ]
        user32.SetLayeredWindowAttributes.restype = ctypes.c_bool
        if not user32.SetLayeredWindowAttributes(
            handle, transparent_color or 0, round(opacity * 255),
            2 if transparent_color is None else 3,  # ALPHA | optional COLORKEY
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    if not user32.SetWindowPos(
        handle, ctypes.c_void_p(-1), x, y, width, height,
        0x0010 | 0x0040 | 0x0200,  # NOACTIVATE | SHOWWINDOW | NOOWNERZORDER
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def _attach_number_window(window_handle: int) -> None:
    """Keep a native label above its taskbar owner throughout activation."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetWindow.restype = ctypes.c_void_p
    taskbar = user32.FindWindowW("Shell_TrayWnd", None)
    if not taskbar or user32.GetWindow(window_handle, 4) == taskbar:  # OWNER
        return
    # GWLP_HWNDPARENT changes a top-level window's owner, not its parent.
    # Ownership keeps labels above the taskbar as one native stacking group.
    set_owner = (user32.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8
                 else user32.SetWindowLongW)
    set_owner.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_owner.restype = ctypes.c_ssize_t
    ctypes.set_last_error(0)
    previous = set_owner(window_handle, -8, taskbar)
    if not previous and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())


def _number_window_exists(window_handle: int) -> bool:
    """Detect native destruction even before Tk updates its widget state."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.IsWindow.restype = ctypes.c_bool
    return bool(user32.IsWindow(window_handle))


class TaskbarNumberOverlay:
    """Group labels in one click-through, nonactivating native overlay."""

    def __init__(self, owner: object) -> None:
        apply_theme(self)
        self._owner = owner
        self._windows: list[object] = []
        self._texts: list[object] = []
        self._labels: tuple[NumberLabel, ...] = ()

    def set_theme(self, theme: ThemeDefinition) -> None:
        """Apply the selected palette to the current labels."""
        previous = self._BACKGROUND, self._ACCENT, self._OPACITY
        apply_theme(self, theme)
        if previous != (self._BACKGROUND, self._ACCENT, self._OPACITY):
            labels = self._labels
            self.close()
            self.show(labels)

    def _reveal(self, *, configure: bool = False) -> None:
        """Position sparse labels in one transparent, taskbar-owned window."""
        if not self._windows:
            return
        bounds = _taskbar_bounds()
        sizes = [(text.winfo_reqwidth(), text.winfo_reqheight())
                 for text in self._texts]
        positions = [calculate_number_position(label, width, height, bounds)
                     for label, (width, height) in zip(self._labels, sizes)]
        left = min(x for x, y in positions)
        top = min(y for x, y in positions)
        right = max(x + width for (x, y), (width, height)
                    in zip(positions, sizes))
        bottom = max(y + height for (x, y), (width, height)
                     in zip(positions, sizes))
        for text, (x, y) in zip(self._texts, positions):
            text.place(x=x - left, y=y - top)
        window = self._windows[0]
        if configure:
            window.geometry(f"{right - left}x{bottom - top}+0+0")
            window.update_idletasks()
        _show_number_window(
            window.winfo_id(), left, top, right - left, bottom - top,
            self._OPACITY, configure=configure,
            transparent_color=self._transparent_color,
        )

    def show(self, labels: tuple[NumberLabel, ...]) -> None:
        """Update changed labels and recover shell-destroyed native windows."""
        import tkinter as tk

        if labels == self._labels and all(
            window.winfo_exists() and _number_window_exists(window.winfo_id())
            for window in self._windows
        ):
            self._reveal()
            return
        self.close()
        if not labels:
            return
        try:
            # Reserve a color absent from the visible palette for empty space.
            key = next(color for color in ("#010203", "#030201", "#020301")
                       if color not in (self._BACKGROUND.lower(),
                                        self._ACCENT.lower()))
            self._transparent_color = (int(key[1:3], 16)
                                       | int(key[3:5], 16) << 8
                                       | int(key[5:7], 16) << 16)
            window = tk.Toplevel(self._owner)
            self._windows.append(window)
            window.withdraw()
            window.overrideredirect(True)
            window.configure(background=key, takefocus=False)
            for label in labels:
                text = tk.Label(
                    window, text=label.command, font=TASKBAR_NUMBER_FONT,
                    background=self._BACKGROUND, foreground=self._ACCENT,
                    padx=1, pady=0, borderwidth=0, takefocus=False,
                )
                self._texts.append(text)
            window.update_idletasks()
            self._labels = labels
            self._reveal(configure=True)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """Remove all number windows immediately."""
        for window in self._windows:
            if window.winfo_exists():
                window.destroy()
        self._windows.clear()
        self._texts.clear()
        self._labels = ()


class TaskbarNumbersController:
    """Refresh the shared taskbar inventory only while labels are enabled."""

    def __init__(
        self, owner: object, index: TaskbarIndex,
        schedule: Callable[[int, Callable[[], None]], str],
        cancel: Callable[[str], None],
        *,
        overlay_factory: Callable[
            [object], TaskbarNumberOverlay
        ] = TaskbarNumberOverlay,
    ) -> None:
        self._owner = owner
        self._index = index
        self._schedule = schedule
        self._cancel = cancel
        self._factory = overlay_factory
        self._overlay: TaskbarNumberOverlay | None = None
        self._timer: str | None = None

    @property
    def enabled(self) -> bool:
        """Return whether taskbar numbers are enabled."""
        return self._overlay is not None

    def toggle(self) -> bool:
        """Toggle number labels and return the resulting state."""
        if self.enabled:
            self.stop()
        else:
            self._overlay = self._factory(self._owner)
            try:
                self._refresh()
            except Exception:
                self.stop()
                raise
        return self.enabled

    def set_theme(self, theme: ThemeDefinition) -> None:
        """Update the overlay if taskbar numbers are enabled."""
        if self._overlay is not None:
            try:
                self._overlay.set_theme(theme)
            except Exception:
                self.stop()
                raise

    def _refresh(self) -> None:
        self._timer = None
        if not self.enabled:
            return
        self._index.request_refresh()
        self._observe()

    def _observe(self) -> None:
        self._timer = None
        if self._overlay is None:
            return
        try:
            snapshot = self._index.snapshot()
            labels = () if snapshot.error else build_number_labels(snapshot.buttons)
            self._overlay.show(labels)
            self._timer = self._schedule(
                100 if snapshot.is_refreshing else 2000,
                self._observe if snapshot.is_refreshing else self._refresh,
            )
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        """Cancel refresh observation and destroy the overlay."""
        if self._timer is not None:
            self._cancel(self._timer)
            self._timer = None
        if self._overlay is not None:
            self._overlay.close()
            self._overlay = None


def main() -> int:
    """Run a standalone taskbar-number diagnostic on Windows."""
    import tkinter as tk

    from commdeck.flight import WindowsFlightDesktop
    from commdeck.taskbar_map import WindowsTaskbarDesktop

    WindowsFlightDesktop().enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    controller = TaskbarNumbersController(
        root, TaskbarIndex(WindowsTaskbarDesktop()), root.after, root.after_cancel,
    )
    try:
        controller.toggle()
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()
        root.destroy()
    return 0
