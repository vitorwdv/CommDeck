"""Display a keyboard-driven Windows color picker.

The topmost panel magnifies the 9 by 9 pixel area centered on the pointer and
shows the center pixel as HEX and RGB. Press 1 to copy HEX, 2 to copy RGB, or
Escape to close. Clicking another application also closes the picker. When the
pointer remains over the panel for half a second, the panel moves between its
centered and upper-left positions so the covered pixels can be sampled.

The panel uses the active theme from ``state/config/themes.toml``. Tk renders
the interface; Windows APIs accessed through ``ctypes`` provide monitor, GDI
screen capture, focus, movement, and clipboard behavior. Sampling uses one
reusable bitmap and exact nearest-neighbor enlargement. The module installs no
global keyboard hook, records no input, and restores the previous application
when it closes. Sampled pixels stay in memory and are not saved. Copied values
may be retained or synced by Windows or other clipboard tools.

Run ``uv run --locked python scripts/run_color_picker.py``. The ``--sample``
option prints the current pixel's HEX and RGB values without opening the panel.

The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Sequence

from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
)


@dataclass(frozen=True, slots=True)
class RgbColor:
    """Represent an eight-bit RGB color and its display formats."""

    red: int
    green: int
    blue: int

    def __post_init__(self) -> None:
        for channel_name, channel_value in (
            ("red", self.red),
            ("green", self.green),
            ("blue", self.blue),
        ):
            if not 0 <= channel_value <= 255:
                raise ValueError(f"{channel_name} must be between 0 and 255")

    @classmethod
    def from_colorref(cls, colorref: int) -> RgbColor:
        """Create a color from the BGR-packed COLORREF returned by Win32."""

        return cls(
            red=colorref & 0xFF,
            green=(colorref >> 8) & 0xFF,
            blue=(colorref >> 16) & 0xFF,
        )

    @property
    def hex_code(self) -> str:
        """Return the color as an uppercase hexadecimal value."""

        return f"#{self.red:02X}{self.green:02X}{self.blue:02X}"

    @property
    def rgb_code(self) -> str:
        """Return the color as an RGB function."""

        return f"rgb({self.red}, {self.green}, {self.blue})"


@dataclass(frozen=True, slots=True)
class ScreenBounds:
    """Describe the rectangular bounds of the Windows virtual screen."""

    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        """Return the exclusive right edge."""

        return self.left + self.width

    @property
    def bottom(self) -> int:
        """Return the exclusive bottom edge."""

        return self.top + self.height


def calculate_primary_overlay_position(
    overlay_width: int,
    overlay_height: int,
    screen: ScreenBounds,
) -> tuple[int, int]:
    """Center an overlay with its top 48 pixels inside the usable work area."""

    vertical_space = max(0, screen.height - overlay_height)
    target_top = PANEL_TOP_MARGIN
    return (
        screen.left + max(0, (screen.width - overlay_width) // 2),
        screen.top + min(vertical_space, max(0, target_top)),
    )


def calculate_upper_left_overlay_position(
    overlay_width: int,
    overlay_height: int,
    screen: ScreenBounds,
    margin: int = 32,
) -> tuple[int, int]:
    """Place an overlay slightly inward from a screen's upper-left corner."""

    if overlay_width + margin <= screen.width:
        left_position = screen.left + margin
    else:
        left_position = screen.left
    if overlay_height + PANEL_TOP_MARGIN <= screen.height:
        top_position = screen.top + PANEL_TOP_MARGIN
    else:
        top_position = screen.top
    return left_position, top_position


def point_is_inside_overlay(
    point_x: int,
    point_y: int,
    overlay_x: int,
    overlay_y: int,
    overlay_width: int,
    overlay_height: int,
) -> bool:
    """Return whether a point lies within the overlay rectangle."""

    return (
        overlay_x <= point_x < overlay_x + overlay_width
        and overlay_y <= point_y < overlay_y + overlay_height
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


class BitmapInfoHeader(ctypes.Structure):
    """Win32 BITMAPINFOHEADER structure."""

    _fields_ = [
        ("size", ctypes.c_uint32),
        ("width", ctypes.c_long),
        ("height", ctypes.c_long),
        ("planes", ctypes.c_uint16),
        ("bit_count", ctypes.c_uint16),
        ("compression", ctypes.c_uint32),
        ("size_image", ctypes.c_uint32),
        ("x_pixels_per_meter", ctypes.c_long),
        ("y_pixels_per_meter", ctypes.c_long),
        ("colors_used", ctypes.c_uint32),
        ("colors_important", ctypes.c_uint32),
    ]


class BitmapInfo(ctypes.Structure):
    """Win32 BITMAPINFO structure for a 32-bit RGB device-independent bitmap."""

    _fields_ = [
        ("header", BitmapInfoHeader),
        ("colors", ctypes.c_uint32 * 3),
    ]


@dataclass(frozen=True, slots=True)
class CaptureRegion:
    """Describe the visible part of a requested virtual-screen capture."""

    destination_x: int
    destination_y: int
    source_x: int
    source_y: int
    width: int
    height: int


def calculate_capture_region(
    left: int,
    top: int,
    width: int,
    height: int,
    virtual_screen: ScreenBounds,
) -> CaptureRegion | None:
    """Clip a requested capture to the Windows virtual screen."""

    source_left = max(left, virtual_screen.left)
    source_top = max(top, virtual_screen.top)
    source_right = min(left + width, virtual_screen.right)
    source_bottom = min(top + height, virtual_screen.bottom)
    if source_left >= source_right or source_top >= source_bottom:
        return None
    return CaptureRegion(
        destination_x=source_left - left,
        destination_y=source_top - top,
        source_x=source_left,
        source_y=source_top,
        width=source_right - source_left,
        height=source_bottom - source_top,
    )


def colors_from_bgra(
    pixel_data: bytes,
    width: int,
    height: int,
) -> list[list[RgbColor]]:
    """Convert top-down 32-bit GDI pixel bytes into rows of RGB colors."""

    expected_size = width * height * 4
    if len(pixel_data) != expected_size:
        raise ValueError(
            f"expected {expected_size} BGRA bytes, received {len(pixel_data)}"
        )
    rows: list[list[RgbColor]] = []
    for row_index in range(height):
        row: list[RgbColor] = []
        row_start = row_index * width * 4
        for column_index in range(width):
            offset = row_start + column_index * 4
            row.append(
                RgbColor(
                    red=pixel_data[offset + 2],
                    green=pixel_data[offset + 1],
                    blue=pixel_data[offset],
                )
            )
        rows.append(row)
    return rows


def color_grid_to_photo_rows(
    pixel_grid: Sequence[Sequence[RgbColor]],
    side_length: int,
) -> tuple[tuple[str, ...], ...]:
    """Return an exact square of Tk-compatible RGB color strings."""

    rows = tuple(
        tuple(color.hex_code for color in row)
        for row in pixel_grid
    )
    if len(rows) != side_length or any(
        len(row) != side_length for row in rows
    ):
        raise ValueError(f"expected a {side_length} by {side_length} color grid")
    return rows


class _GdiScreenSampler:
    """Reuse GDI resources for one fixed-size screen capture."""

    _BI_RGB = 0
    _DIB_RGB_COLORS = 0
    _SRCCOPY = 0x00CC0020
    _CAPTUREBLT = 0x40000000

    def __init__(
        self,
        user32: object,
        gdi32: object,
        width: int,
        height: int,
    ) -> None:
        self._user32 = user32
        self._gdi32 = gdi32
        self.width = width
        self.height = height
        self._byte_count = width * height * 4
        self._screen_dc: int | None = None
        self._memory_dc: int | None = None
        self._bitmap: int | None = None
        self._previous_bitmap: int | None = None
        self._bits = ctypes.c_void_p()

        try:
            self._screen_dc = self._user32.GetDC(None)
            if not self._screen_dc:
                raise ctypes.WinError(ctypes.get_last_error())
            self._memory_dc = self._gdi32.CreateCompatibleDC(self._screen_dc)
            if not self._memory_dc:
                raise ctypes.WinError(ctypes.get_last_error())

            bitmap_info = BitmapInfo()
            bitmap_info.header.size = ctypes.sizeof(BitmapInfoHeader)
            bitmap_info.header.width = width
            bitmap_info.header.height = -height
            bitmap_info.header.planes = 1
            bitmap_info.header.bit_count = 32
            bitmap_info.header.compression = self._BI_RGB
            self._bitmap = self._gdi32.CreateDIBSection(
                self._screen_dc,
                ctypes.byref(bitmap_info),
                self._DIB_RGB_COLORS,
                ctypes.byref(self._bits),
                None,
                0,
            )
            if not self._bitmap or not self._bits.value:
                raise ctypes.WinError(ctypes.get_last_error())
            self._previous_bitmap = self._gdi32.SelectObject(
                self._memory_dc,
                self._bitmap,
            )
            if not self._previous_bitmap:
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise

    def capture(
        self,
        left: int,
        top: int,
        virtual_screen: ScreenBounds,
    ) -> bytes:
        """Capture the requested area, leaving off-screen pixels black."""

        if self._memory_dc is None or self._screen_dc is None or not self._bits.value:
            raise OSError("screen sampler is closed")
        ctypes.memset(self._bits, 0, self._byte_count)
        region = calculate_capture_region(
            left,
            top,
            self.width,
            self.height,
            virtual_screen,
        )
        if region is not None and not self._gdi32.BitBlt(
            self._memory_dc,
            region.destination_x,
            region.destination_y,
            region.width,
            region.height,
            self._screen_dc,
            region.source_x,
            region.source_y,
            self._SRCCOPY | self._CAPTUREBLT,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(self._bits, self._byte_count)

    def close(self) -> None:
        """Release the reusable native capture resources."""

        if self._memory_dc and self._previous_bitmap:
            self._gdi32.SelectObject(self._memory_dc, self._previous_bitmap)
        self._previous_bitmap = None
        if self._bitmap:
            self._gdi32.DeleteObject(self._bitmap)
            self._bitmap = None
        if self._memory_dc:
            self._gdi32.DeleteDC(self._memory_dc)
            self._memory_dc = None
        if self._screen_dc:
            self._user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None
        self._bits = ctypes.c_void_p()


def picker_action_for_keysym(keysym: str) -> str | None:
    """Return the picker action associated with a Tk key symbol."""

    return {
        "1": "hex",
        "KP_1": "hex",
        "2": "rgb",
        "KP_2": "rgb",
        "Escape": "close",
    }.get(keysym)


def should_retry_picker_focus(
    attempt: int,
    is_foreground: bool,
    has_tk_focus: bool,
    maximum_attempts: int = 4,
) -> bool:
    """Return whether the picker should make another bounded focus attempt."""

    return (
        attempt < maximum_attempts
        and (not is_foreground or not has_tk_focus)
    )


def picker_hover_state(
    cursor_is_inside: bool,
    current_time: float,
    hover_started_at: float | None,
    delay_seconds: float = 0.5,
) -> tuple[float | None, bool]:
    """Return the updated hover start and whether relocation is due."""

    if not cursor_is_inside:
        return None, False
    if hover_started_at is None:
        return current_time, False
    return hover_started_at, current_time - hover_started_at >= delay_seconds


class WindowsDesktop:
    """Read cursor pixels and write text using documented Windows APIs."""

    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002
    _GA_ROOT = 2
    _HWND_TOPMOST = -1
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040
    _MONITOR_DEFAULTTONEAREST = 2
    _SM_XVIRTUALSCREEN = 76
    _SM_YVIRTUALSCREEN = 77
    _SM_CXVIRTUALSCREEN = 78
    _SM_CYVIRTUALSCREEN = 79

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("The color picker currently supports Windows only")

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._samplers: dict[tuple[int, int], _GdiScreenSampler] = {}
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(Point)]
        self._user32.GetCursorPos.restype = ctypes.c_bool
        self._user32.GetDC.argtypes = [ctypes.c_void_p]
        self._user32.GetDC.restype = ctypes.c_void_p
        self._user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._user32.ReleaseDC.restype = ctypes.c_int
        self._user32.MonitorFromPoint.argtypes = [Point, ctypes.c_uint32]
        self._user32.MonitorFromPoint.restype = ctypes.c_void_p
        self._user32.GetMonitorInfoW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(MonitorInfo),
        ]
        self._user32.GetMonitorInfoW.restype = ctypes.c_bool
        self._user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self._user32.GetSystemMetrics.restype = ctypes.c_int
        self._user32.SetProcessDPIAware.argtypes = []
        self._user32.SetProcessDPIAware.restype = ctypes.c_bool
        self._user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self._user32.GetAncestor.restype = ctypes.c_void_p
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = ctypes.c_void_p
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
            ctypes.c_uint,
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

        self._gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        self._gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        self._gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(BitmapInfo),
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        self._gdi32.CreateDIBSection.restype = ctypes.c_void_p
        self._gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._gdi32.SelectObject.restype = ctypes.c_void_p
        self._gdi32.BitBlt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        self._gdi32.BitBlt.restype = ctypes.c_bool
        self._gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        self._gdi32.DeleteObject.restype = ctypes.c_bool
        self._gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        self._gdi32.DeleteDC.restype = ctypes.c_bool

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

    def cursor_position(self) -> tuple[int, int]:
        """Return the current cursor position in virtual-screen coordinates."""

        point = Point()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 cursor coordinates aligned on scaled displays."""

        self._user32.SetProcessDPIAware()

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return the usable bounds of the screen containing one point."""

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

    def virtual_screen_bounds(self) -> ScreenBounds:
        """Return the complete Windows virtual-screen rectangle."""

        return ScreenBounds(
            left=self._user32.GetSystemMetrics(self._SM_XVIRTUALSCREEN),
            top=self._user32.GetSystemMetrics(self._SM_YVIRTUALSCREEN),
            width=self._user32.GetSystemMetrics(self._SM_CXVIRTUALSCREEN),
            height=self._user32.GetSystemMetrics(self._SM_CYVIRTUALSCREEN),
        )

    def move_window(
        self,
        window_handle: int,
        x_position: int,
        y_position: int,
        width: int,
        height: int,
    ) -> None:
        """Move a native window without changing its activation state."""

        root_window_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_window_handle:
            window_handle = root_window_handle

        if not self._user32.SetWindowPos(
            window_handle,
            None,
            x_position,
            y_position,
            width,
            height,
            self._SWP_NOACTIVATE,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        self.keep_window_topmost(window_handle)

    def sample_square(
        self,
        center_x: int,
        center_y: int,
        radius: int,
    ) -> list[list[RgbColor]]:
        """Return a square grid of screen pixels centered on one coordinate."""

        if radius < 0:
            raise ValueError("radius cannot be negative")
        side_length = radius * 2 + 1
        sampler_key = (side_length, side_length)
        sampler = self._samplers.get(sampler_key)
        if sampler is None:
            sampler = _GdiScreenSampler(
                self._user32,
                self._gdi32,
                side_length,
                side_length,
            )
            self._samplers[sampler_key] = sampler
        pixel_data = sampler.capture(
            center_x - radius,
            center_y - radius,
            self.virtual_screen_bounds(),
        )
        return colors_from_bgra(pixel_data, side_length, side_length)

    def close(self) -> None:
        """Release reusable screen-capture resources."""

        for sampler in self._samplers.values():
            sampler.close()
        self._samplers.clear()

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle, if one exists."""

        window_handle = self._user32.GetForegroundWindow()
        return int(window_handle) if window_handle else None

    def focus_window(self, window_handle: int) -> None:
        """Bring a native window to the foreground."""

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

    def copy_text(self, text: str) -> None:
        """Put Unicode text on the Windows clipboard with brief busy retries."""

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


class ColorPickerPanel:
    """Show a stationary compact magnifier with focused copy shortcuts."""

    _GRID_RADIUS = 4
    _CELL_SIZE = 16
    _INFORMATION_HEIGHT = 144
    _REFRESH_MS = 33
    _HOVER_MOVE_DELAY_SECONDS = 0.5

    def __init__(self, desktop: WindowsDesktop) -> None:
        import tkinter as tk

        apply_theme(self)
        self._tk = tk
        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        initial_cursor_x, initial_cursor_y = desktop.cursor_position()
        self._screen = desktop.screen_bounds_at(
            initial_cursor_x,
            initial_cursor_y,
        )
        self._current_color = RgbColor(0, 0, 0)
        self._previous_foreground_window = desktop.foreground_window()
        self._closed = False
        self._focus_loss_close_armed = False
        self._hover_started_at: float | None = None

        self.root = tk.Tk()
        self.root.title("CommDeck - Color Picker")
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.configure(background=self._BACKGROUND)
        self.root.attributes("-topmost", True)
        self.root.report_callback_exception = self._report_callback_exception
        self.root.bind_all("<KeyPress>", self._handle_keypress)
        self.root.bind("<FocusOut>", self._handle_focus_out)

        body = tk.Frame(
            self.root,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.grid(row=0, column=0)

        grid_width = (self._GRID_RADIUS * 2 + 1) * self._CELL_SIZE
        information = tk.Frame(
            body,
            background=self._BACKGROUND,
            width=190,
            height=self._INFORMATION_HEIGHT,
        )
        information.grid(row=0, column=1, sticky="nsew", padx=14, pady=10)
        information.pack_propagate(False)

        tk.Label(
            information,
            text="COLOR PICKER",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x", pady=(2, 5))

        self.hex_value = tk.StringVar(value="#000000")
        self.rgb_value = tk.StringVar(value="rgb(0, 0, 0)")

        tk.Label(
            information,
            textvariable=self.hex_value,
            background=self._BACKGROUND,
            foreground=self._TEXT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            information,
            textvariable=self.rgb_value,
            background=self._BACKGROUND,
            foreground=self._TEXT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x", pady=(1, 9))

        self._add_shortcut(information, "1", "Copy HEX + close")
        self._add_shortcut(information, "2", "Copy RGB + close")
        self._add_shortcut(information, "Esc", "Close without copying")

        self.canvas = tk.Canvas(
            body,
            width=grid_width,
            height=grid_width,
            background=self._PANEL,
            borderwidth=0,
            highlightthickness=0,
        )
        self.canvas.grid(row=0, column=0, padx=(10, 0), pady=10)
        grid_side = self._GRID_RADIUS * 2 + 1
        self._source_image = tk.PhotoImage(width=grid_side, height=grid_side)
        self._magnified_image = tk.PhotoImage(
            width=grid_width,
            height=grid_width,
        )
        self._image_item = self.canvas.create_image(
            0,
            0,
            anchor="nw",
            image=self._magnified_image,
        )
        self._pixel_grid: tuple[tuple[str, ...], ...] | None = None

        center_start = self._GRID_RADIUS * self._CELL_SIZE
        center_end = center_start + self._CELL_SIZE
        self.canvas.create_rectangle(
            center_start,
            center_start,
            center_end,
            center_end,
            outline=self._LIGHT_OUTLINE,
            width=3,
        )
        self.canvas.create_rectangle(
            center_start + 3,
            center_start + 3,
            center_end - 3,
            center_end - 3,
            outline=self._DARK_OUTLINE,
            width=1,
        )

        self.root.update_idletasks()
        self._overlay_width = body.winfo_reqwidth()
        self._overlay_height = body.winfo_reqheight()
        self.root.geometry(f"{self._overlay_width}x{self._overlay_height}+0+0")
        apply_panel_window_opacity(self.root, self._OPACITY)
        self.root.update_idletasks()
        self._primary_position = calculate_primary_overlay_position(
            self._overlay_width,
            self._overlay_height,
            self._screen,
        )
        self._upper_left_position = calculate_upper_left_overlay_position(
            self._overlay_width,
            self._overlay_height,
            self._screen,
        )
        self._overlay_is_at_primary_position = True
        self._move_overlay(*self._primary_position)

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "Color Picker Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )
        self.close()

    def _add_shortcut(self, parent: object, key: str, description: str) -> None:
        line = self._tk.Frame(
            parent,
            background=self._BACKGROUND,
            height=22,
        )
        line.pack(fill="x", pady=1)
        line.pack_propagate(False)
        self._tk.Label(
            line,
            text=key,
            width=4,
            background=self._PANEL,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")
        self._tk.Label(
            line,
            text=description,
            background=self._BACKGROUND,
            foreground=self._MUTED,
            font=UI_FONT,
        ).pack(side="left", padx=(7, 0))

    def _show_color(self, color: RgbColor) -> None:
        self.hex_value.set(color.hex_code)
        self.rgb_value.set(color.rgb_code)

    def _copy_and_close(self, value: str) -> None:
        self._desktop.copy_text(value)
        self.close()

    def _handle_keypress(self, event: object) -> str:
        action = picker_action_for_keysym(str(getattr(event, "keysym", "")))
        if action == "hex":
            self._copy_and_close(self._current_color.hex_code)
        elif action == "rgb":
            self._copy_and_close(self._current_color.rgb_code)
        elif action == "close":
            self.close()
        return "break"

    def _handle_focus_out(self, _event: object) -> None:
        if self._focus_loss_close_armed and not self._closed:
            self.root.after_idle(self._close_if_focus_lost)

    def _close_if_focus_lost(self) -> None:
        if (
            self._focus_loss_close_armed
            and not self._closed
            and not self._desktop.window_is_foreground(self.root.winfo_id())
        ):
            self.close()

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.root.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.root.winfo_id())
        self.root.lift()
        self._desktop.focus_window(self.root.winfo_id())
        self.root.focus_force()
        is_foreground = self._desktop.window_is_foreground(
            self.root.winfo_id()
        )
        has_tk_focus = self.root.focus_get() == self.root
        if is_foreground and has_tk_focus:
            self._focus_loss_close_armed = True
        if should_retry_picker_focus(
            attempt,
            is_foreground,
            has_tk_focus,
        ):
            retry_delays = (40, 90, 180, 320)
            self.root.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def _move_overlay(self, x_position: int, y_position: int) -> None:
        self._overlay_x = x_position
        self._overlay_y = y_position
        self._desktop.move_window(
            self.root.winfo_id(),
            x_position,
            y_position,
            self._overlay_width,
            self._overlay_height,
        )

    def _refresh(self) -> None:
        if self._closed:
            return
        if (
            self._focus_loss_close_armed
            and not self._desktop.window_is_foreground(self.root.winfo_id())
        ):
            self.close()
            return
        refresh_started = time.perf_counter()
        cursor_x, cursor_y = self._desktop.cursor_position()
        pixel_grid = self._desktop.sample_square(
            cursor_x,
            cursor_y,
            self._GRID_RADIUS,
        )
        grid_side = self._GRID_RADIUS * 2 + 1
        photo_rows = color_grid_to_photo_rows(pixel_grid, grid_side)
        if photo_rows != self._pixel_grid:
            self._source_image.put(photo_rows)
            self._magnified_image.tk.call(
                str(self._magnified_image),
                "copy",
                str(self._source_image),
                "-zoom",
                self._CELL_SIZE,
                self._CELL_SIZE,
            )
            self._pixel_grid = photo_rows

        current_color = pixel_grid[self._GRID_RADIUS][self._GRID_RADIUS]
        if current_color != self._current_color:
            self._current_color = current_color
            self._show_color(current_color)

        cursor_is_inside = point_is_inside_overlay(
            cursor_x,
            cursor_y,
            self._overlay_x,
            self._overlay_y,
            self._overlay_width,
            self._overlay_height,
        )
        self._hover_started_at, relocation_is_due = picker_hover_state(
            cursor_is_inside,
            refresh_started,
            self._hover_started_at,
            self._HOVER_MOVE_DELAY_SECONDS,
        )
        if relocation_is_due:
            target_position = (
                self._upper_left_position
                if self._overlay_is_at_primary_position
                else self._primary_position
            )
            self._overlay_is_at_primary_position = (
                not self._overlay_is_at_primary_position
            )
            self._move_overlay(*target_position)
            self._hover_started_at = None

        if not self._closed:
            elapsed_ms = round((time.perf_counter() - refresh_started) * 1000)
            self.root.after(
                max(1, self._REFRESH_MS - elapsed_ms),
                self._refresh,
            )

    def close(self) -> None:
        """Close the picker overlay."""

        if self._closed:
            return
        self._closed = True
        self.root.destroy()
        if self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)

    def run(self) -> None:
        """Start the picker refresh cycle and Tk event loop."""

        self.root.after_idle(self._take_focus)
        self.root.after_idle(self._refresh)
        try:
            self.root.mainloop()
        finally:
            if not self._closed:
                self._closed = True
                if self._previous_foreground_window is not None:
                    self._desktop.focus_window(self._previous_foreground_window)


def sample_current_color(desktop: WindowsDesktop) -> RgbColor:
    """Return the screen color currently beneath the mouse pointer."""

    cursor_x, cursor_y = desktop.cursor_position()
    return desktop.sample_square(cursor_x, cursor_y, radius=0)[0][0]


def build_argument_parser() -> argparse.ArgumentParser:
    """Build the small command-line interface for the color picker."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Print the current cursor color without opening the picker window.",
    )
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the color picker or its non-interactive sample command."""

    parsed_arguments = build_argument_parser().parse_args(arguments)
    desktop: WindowsDesktop | None = None
    try:
        desktop = WindowsDesktop()
        if parsed_arguments.sample:
            color = sample_current_color(desktop)
            print(color.hex_code)
            print(color.rgb_code)
            return 0

        ColorPickerPanel(desktop).run()
        return 0
    except OSError as error:
        print(f"Color picker error: {error}", file=sys.stderr)
        return 1
    finally:
        if desktop is not None:
            desktop.close()


if __name__ == "__main__":
    raise SystemExit(main())
