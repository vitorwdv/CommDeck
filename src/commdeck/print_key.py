"""Show pressed key names in a short-lived Windows overlay.

PRINTKEY in Deck toggles the passive overlay. Physical key names appear near
the pointer's monitor and remain visible for at least 500 ms or while held;
overlapping keys form readable chords. The overlay takes neither focus nor
mouse input.

A low-level keyboard hook supplies physical events without idle polling.
Injected input is ignored, and names exist only in memory: typed text is not
reconstructed, logged, or persisted. Visible key names can still reveal private
typing to someone watching or recording the screen; disable the overlay before
entering sensitive text. Flight removes the hook when Print Key or
the runtime stops. Appearance comes from ``state/config/themes.toml``.

Run Flight through ``uv run --locked pythonw commdeck.pyw`` and use the
``PRINTKEY`` command. Use ``scripts/run_flight.py`` only when console
diagnostics are needed.
"""

from __future__ import annotations

import ctypes
import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from commdeck.applications import ScreenBounds
from commdeck.theme import (
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
)


DISPLAY_SECONDS = 0.500
PRINT_KEY_FONT = (UI_FONT[0], UI_FONT[1] * 3)


@dataclass(slots=True)
class _VisibleKey:
    label: str
    pressed_at: float
    is_pressed: bool = True


class KeyDisplayState:
    """Track held and briefly retained key labels without polling."""

    def __init__(self, display_seconds: float = DISPLAY_SECONDS) -> None:
        self._display_seconds = display_seconds
        self._keys: dict[int, _VisibleKey] = {}

    def press(self, key_code: int, label: str, now: float) -> bool:
        """Record a new press, returning false for an auto-repeat event."""

        current = self._keys.get(key_code)
        if current is not None and current.is_pressed:
            return False
        self._keys.pop(key_code, None)
        self._keys[key_code] = _VisibleKey(label=label, pressed_at=now)
        return True

    def release(self, key_code: int) -> bool:
        """Mark one known key as released."""

        current = self._keys.get(key_code)
        if current is None or not current.is_pressed:
            return False
        current.is_pressed = False
        return True

    def visible_labels(self, now: float) -> tuple[str, ...]:
        """Return visible labels after discarding expired released keys."""

        expired = [
            key_code
            for key_code, key in self._keys.items()
            if not key.is_pressed
            and now >= key.pressed_at + self._display_seconds
        ]
        for key_code in expired:
            del self._keys[key_code]
        return tuple(key.label for key in self._keys.values())

    def next_expiration(self, now: float) -> float | None:
        """Return seconds until the next released key expires, if any."""

        deadlines = [
            key.pressed_at + self._display_seconds
            for key in self._keys.values()
            if not key.is_pressed
        ]
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - now)

    def clear(self) -> None:
        """Forget every in-memory key state."""

        self._keys.clear()


def calculate_overlay_position(
    window_width: int,
    window_height: int,
    screen: ScreenBounds,
    margin: int = 24,
) -> tuple[int, int]:
    """Place an overlay inside the lower-right of one usable screen area."""

    return (
        max(screen.left, screen.left + screen.width - window_width - margin),
        max(screen.top, screen.top + screen.height - window_height - margin),
    )


_SPECIAL_KEY_NAMES: dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x13: "Pause",
    0x14: "Caps Lock",
    0x1B: "Esc",
    0x20: "Space",
    0x21: "Page Up",
    0x22: "Page Down",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2C: "Print Screen",
    0x2D: "Insert",
    0x2E: "Delete",
    0x5B: "Left Win",
    0x5C: "Right Win",
    0x5D: "Menu",
    0x6A: "Numpad *",
    0x6B: "Numpad +",
    0x6D: "Numpad -",
    0x6E: "Numpad .",
    0x6F: "Numpad /",
    0x90: "Num Lock",
    0x91: "Scroll Lock",
    0xA0: "Left Shift",
    0xA1: "Right Shift",
    0xA2: "Left Ctrl",
    0xA3: "Right Ctrl",
    0xA4: "Left Alt",
    0xA5: "Right Alt",
}


def friendly_key_name(key_code: int, native_name: str = "") -> str:
    """Return a concise key label, preferring stable names for special keys."""

    special_name = _SPECIAL_KEY_NAMES.get(key_code)
    if special_name is not None:
        return special_name
    if 0x30 <= key_code <= 0x39 or 0x41 <= key_code <= 0x5A:
        return chr(key_code)
    if 0x60 <= key_code <= 0x69:
        return f"Numpad {key_code - 0x60}"
    if 0x70 <= key_code <= 0x87:
        return f"F{key_code - 0x6F}"
    return native_name.strip() or f"Key 0x{key_code:02X}"


class KeyboardHookData(ctypes.Structure):
    """Win32 KBDLLHOOKSTRUCT data delivered to a low-level hook."""

    _fields_ = [
        ("virtual_key", ctypes.c_uint32),
        ("scan_code", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class WindowsKeyboardHook:
    """Deliver global physical key transitions from a native Windows hook."""

    _WH_KEYBOARD_LL = 13
    _WM_KEYDOWN = 0x0100
    _WM_KEYUP = 0x0101
    _WM_SYSKEYDOWN = 0x0104
    _WM_SYSKEYUP = 0x0105
    _LLKHF_EXTENDED = 0x01
    _LLKHF_INJECTED = 0x10

    def __init__(
        self,
        on_event: Callable[[int, str, bool], None],
    ) -> None:
        if sys.platform != "win32":
            raise OSError("Print Key currently supports Windows only")
        self._on_event = on_event
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        callback_factory = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        )
        self._callback = callback_factory(self._hook_callback)
        self._callback_type = callback_factory
        self._handle: int | None = None
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int,
            self._callback_type,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        self._user32.SetWindowsHookExW.restype = ctypes.c_void_p
        self._user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        self._user32.CallNextHookEx.restype = ctypes.c_ssize_t
        self._user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        self._user32.UnhookWindowsHookEx.restype = ctypes.c_bool
        self._user32.GetKeyNameTextW.argtypes = [
            ctypes.c_long,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        self._user32.GetKeyNameTextW.restype = ctypes.c_int
        self._kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        self._kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    def _native_key_name(self, scan_code: int, extended: bool) -> str:
        key_data = scan_code << 16
        if extended:
            key_data |= 1 << 24
        buffer = ctypes.create_unicode_buffer(64)
        length = self._user32.GetKeyNameTextW(key_data, buffer, len(buffer))
        return buffer.value[:length] if length > 0 else ""

    def _hook_callback(
        self,
        code: int,
        message: int,
        data_address: int,
    ) -> int:
        if code >= 0:
            data = ctypes.cast(
                data_address,
                ctypes.POINTER(KeyboardHookData),
            ).contents
            if not data.flags & self._LLKHF_INJECTED:
                pressed = message in (self._WM_KEYDOWN, self._WM_SYSKEYDOWN)
                released = message in (self._WM_KEYUP, self._WM_SYSKEYUP)
                if pressed or released:
                    native_name = self._native_key_name(
                        data.scan_code,
                        bool(data.flags & self._LLKHF_EXTENDED),
                    )
                    label = friendly_key_name(data.virtual_key, native_name)
                    try:
                        self._on_event(data.virtual_key, label, pressed)
                    except Exception:
                        # Hook callbacks must return quickly and must never leak an
                        # exception into the Windows message dispatcher.
                        pass
        return int(
            self._user32.CallNextHookEx(
                self._handle,
                code,
                message,
                data_address,
            )
        )

    def start(self) -> None:
        """Install the hook for the current desktop session."""

        if self._handle is not None:
            return
        module_handle = self._kernel32.GetModuleHandleW(None)
        hook_handle = self._user32.SetWindowsHookExW(
            self._WH_KEYBOARD_LL,
            self._callback,
            module_handle,
            0,
        )
        if not hook_handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = int(hook_handle)

    def stop(self) -> None:
        """Remove the installed hook."""

        if self._handle is None:
            return
        self._user32.UnhookWindowsHookEx(self._handle)
        self._handle = None


class OverlayDesktop(Protocol):
    """Describe desktop operations needed to position the passive overlay."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the pointer position in virtual-screen coordinates."""

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable bounds for the monitor containing one point."""

    def keep_window_topmost(self, window_handle: int) -> None:
        """Place a window in the topmost band without activating it."""


def _geometry_coordinate(value: int) -> str:
    return f"+{value}" if value >= 0 else str(value)


class KeyPressOverlay:
    """Render key labels without taking focus or accepting mouse input."""

    def __init__(self, owner: object, desktop: OverlayDesktop) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self.window = tk.Toplevel(owner)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND, takefocus=False)
        self.window.attributes("-topmost", True)
        self._frame = tk.Frame(
            self.window,
            background=self._PANEL,
            highlightbackground=self._BORDER,
            highlightthickness=1,
            takefocus=False,
        )
        self._frame.pack()
        self._label = tk.Label(
            self._frame,
            background=self._PANEL,
            foreground=self._TEXT,
            font=PRINT_KEY_FONT,
            padx=14,
            pady=8,
            takefocus=False,
        )
        self._label.pack()
        self.window.update_idletasks()
        self._make_passive(self.window.winfo_id())

    @staticmethod
    def _make_passive(window_handle: int) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_ancestor = user32.GetAncestor
        get_window_long = user32.GetWindowLongW
        set_window_long = user32.SetWindowLongW
        get_ancestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        get_ancestor.restype = ctypes.c_void_p
        get_window_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_window_long.restype = ctypes.c_long
        set_window_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        set_window_long.restype = ctypes.c_long
        root_handle = get_ancestor(window_handle, 2)  # GA_ROOT
        if root_handle:
            window_handle = int(root_handle)
        extended_style = get_window_long(window_handle, -20)
        extended_style |= 0x00000020  # WS_EX_TRANSPARENT
        extended_style |= 0x00000080  # WS_EX_TOOLWINDOW
        extended_style |= 0x08000000  # WS_EX_NOACTIVATE
        set_window_long(window_handle, -20, extended_style)

    def show(self, labels: tuple[str, ...]) -> None:
        """Show current key labels at the pointer monitor's lower-right."""

        self._label.configure(text="  +  ".join(labels))
        self.window.update_idletasks()
        width = self._frame.winfo_reqwidth()
        height = self._frame.winfo_reqheight()
        cursor_x, cursor_y = self._desktop.cursor_position()
        screen = self._desktop.screen_bounds_at(cursor_x, cursor_y)
        x_position, y_position = calculate_overlay_position(
            width,
            height,
            screen,
        )
        self.window.geometry(
            f"{width}x{height}"
            f"{_geometry_coordinate(x_position)}"
            f"{_geometry_coordinate(y_position)}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.deiconify()
        self.window.lift()
        self._desktop.keep_window_topmost(self.window.winfo_id())

    def hide(self) -> None:
        """Hide the overlay without changing keyboard focus."""

        self.window.withdraw()

    def close(self) -> None:
        """Destroy the overlay window."""

        self.window.withdraw()
        self.window.destroy()


class KeyPressController:
    """Own Print Key's event hook, transient state, and passive overlay."""

    def __init__(
        self,
        root: object,
        desktop: OverlayDesktop,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._root = root
        self._desktop = desktop
        self._clock = clock
        self._state = KeyDisplayState()
        self._overlay: KeyPressOverlay | None = None
        self._hook: WindowsKeyboardHook | None = None
        self._expiration_callback: object | None = None

    @property
    def enabled(self) -> bool:
        """Return whether Print Key is currently listening."""

        return self._hook is not None

    def toggle(self) -> bool:
        """Toggle Print Key and return its new enabled state."""

        self.set_enabled(not self.enabled)
        return self.enabled

    def set_enabled(self, enabled: bool) -> None:
        """Start or stop Print Key immediately."""

        if enabled == self.enabled:
            return
        if enabled:
            overlay = KeyPressOverlay(self._root, self._desktop)
            hook = WindowsKeyboardHook(self._handle_key_event)
            try:
                hook.start()
            except OSError:
                overlay.close()
                raise
            self._overlay = overlay
            self._hook = hook
            return
        self.stop()

    def _handle_key_event(self, key_code: int, label: str, pressed: bool) -> None:
        now = self._clock()
        changed = (
            self._state.press(key_code, label, now)
            if pressed
            else self._state.release(key_code)
        )
        if changed:
            self._refresh(now)

    def _refresh(self, now: float | None = None) -> None:
        if now is None:
            now = self._clock()
        labels = self._state.visible_labels(now)
        if self._overlay is not None:
            if labels:
                self._overlay.show(labels)
            else:
                self._overlay.hide()
        self._cancel_expiration()
        delay = self._state.next_expiration(now)
        if delay is not None:
            milliseconds = max(1, math.ceil(delay * 1000))
            self._expiration_callback = self._root.after(
                milliseconds,
                self._refresh,
            )

    def _cancel_expiration(self) -> None:
        if self._expiration_callback is None:
            return
        try:
            self._root.after_cancel(self._expiration_callback)
        except Exception:
            pass
        self._expiration_callback = None

    def stop(self) -> None:
        """Remove all Print Key resources and forget transient key state."""

        self._cancel_expiration()
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
        self._state.clear()
        if self._overlay is not None:
            self._overlay.close()
            self._overlay = None
