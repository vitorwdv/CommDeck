"""Show and activate Windows taskbar applications with short commands.

Taskbar Map lists applications in taskbar order. Positions 1–9 use their usual
digits, position 10 uses ``0``, and later positions use their full number.
Multiple windows receive letter variants such as ``1A`` or ``0B``; the base
command activates the first window. Activation preserves window arrangement
and restores only minimized windows.

TBM toggles the map below Deck, although its generated commands also work
while hidden. F5 requests an asynchronous refresh. Flight caches taskbar order
but reads current top-level windows when needed. Appearance comes from
``state/config/themes.toml``. No window titles or keyboard input are persisted.
The row viewport retains its twenty-row limit; longer lists use a vertical
scrollbar in the shared CommDeck style and support mouse-wheel scrolling.

Run ``uv run --locked python scripts/run_taskbar_map.py`` for the independent
Windows reference panel.

The standalone panel starts 48 pixels below the usable monitor top, excluding
the taskbar, moving upward only when needed to fit. Docked placement stays
below Deck.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    configure_scrollbar_styles,
)


_RUNNING_SUFFIX = re.compile(
    r"\s+-\s+(?P<count>\d+)\s+running\s+windows?"
    r"(?:\s+and\s+\d+\s+groups?)?(?:\s+pinned)?$",
    re.IGNORECASE,
)
_PINNED_SUFFIX = re.compile(r"\s+pinned$", re.IGNORECASE)
_NON_IDENTITY_WORDS = {
    "application",
    "desktop",
    "microsoft",
    "openai",
    "windows",
}

TASKBAR_MAP_ROW_HEIGHT = 26
TASKBAR_MAP_MAX_VISIBLE_ROWS = 20
TASKBAR_MAP_MIN_LIST_HEIGHT = 34


def calculate_taskbar_list_height(line_count: int) -> int:
    """Return a list viewport height showing at most twenty complete rows."""

    content_height = max(
        TASKBAR_MAP_MIN_LIST_HEIGHT,
        line_count * TASKBAR_MAP_ROW_HEIGHT + 6,
    )
    maximum_height = (
        TASKBAR_MAP_MAX_VISIBLE_ROWS * TASKBAR_MAP_ROW_HEIGHT + 6
    )
    return min(maximum_height, content_height)


@dataclass(frozen=True, slots=True)
class ScreenBounds:
    """Describe the usable rectangular bounds of a Windows monitor."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class TaskbarButton:
    """Describe one application button exposed by the Windows taskbar."""

    automation_id: str
    application_name: str
    is_open: bool
    running_window_count: int
    x_position: int = 0
    y_position: int = 0
    width: int = 0
    height: int = 0


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Describe one visible top-level application window."""

    handle: int
    title: str
    process_name: str


@dataclass(frozen=True, slots=True)
class TaskbarEntry:
    """Combine one ordered taskbar app with its identifiable windows."""

    number: int
    button: TaskbarButton
    windows: tuple[WindowInfo, ...]

    @property
    def command(self) -> str:
        """Return the number-only command for this taskbar entry."""

        return "0" if self.number == 10 else str(self.number)


@dataclass(frozen=True, slots=True)
class CommandTarget:
    """Describe the taskbar button or native window selected by a code."""

    button: TaskbarButton
    window: WindowInfo | None = None


@dataclass(frozen=True, slots=True)
class DisplayLine:
    """Describe one rendered command line in the TBM window."""

    command: str
    application_name: str
    window_title: str
    is_open: bool
    is_variant: bool


@dataclass(frozen=True, slots=True)
class TaskbarIndexSnapshot:
    """Describe the current state of Deck's taskbar-button cache."""

    revision: int
    buttons: tuple[TaskbarButton, ...]
    error: str | None
    is_refreshing: bool
    completed_at: float | None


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


class MouseInput(ctypes.Structure):
    """Win32 MOUSEINPUT structure."""

    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouse_data", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class InputValue(ctypes.Union):
    """Win32 INPUT union limited to mouse input."""

    _fields_ = [("mouse", MouseInput)]


class Input(ctypes.Structure):
    """Win32 INPUT structure limited to mouse input."""

    _anonymous_ = ("value",)
    _fields_ = [("type", ctypes.c_uint32), ("value", InputValue)]


def parse_taskbar_button_label(label: str) -> tuple[str, bool, int]:
    """Return an app name, open state, and count from a taskbar UIA label."""

    cleaned_label = " ".join(label.split())
    running_match = _RUNNING_SUFFIX.search(cleaned_label)
    if running_match is not None:
        return (
            cleaned_label[: running_match.start()].strip(),
            True,
            int(running_match.group("count")),
        )
    return _PINNED_SUFFIX.sub("", cleaned_label).strip(), False, 0


def normalize_map_command(entered_text: str) -> str:
    """Normalize TBM input so letter variants are case-insensitive."""

    return entered_text.strip().upper()


def normalize_canvas_text(value: str) -> str:
    """Remove unsupported controls and supplementary display glyphs."""

    return "".join(
        " "
        if ord(character) > 0xFFFF
        or unicodedata.category(character).startswith("C")
        else character
        for character in value
    )


def variant_suffix(zero_based_index: int) -> str:
    """Return Excel-style letters for a zero-based window variant index."""

    if zero_based_index < 0:
        raise ValueError("variant index cannot be negative")
    suffix = ""
    value = zero_based_index + 1
    while value:
        value, remainder = divmod(value - 1, 26)
        suffix = chr(ord("A") + remainder) + suffix
    return suffix


def calculate_map_position(
    window_width: int,
    window_height: int,
    screen: ScreenBounds,
) -> tuple[int, int]:
    """Center standalone TBM with its top 48 pixels inside the usable work area."""

    horizontal_space = max(0, screen.width - window_width)
    vertical_space = max(0, screen.height - window_height)
    target_top = PANEL_TOP_MARGIN
    return (
        screen.left + horizontal_space // 2,
        screen.top + min(vertical_space, max(0, target_top)),
    )


def _normalized_identity(value: str) -> str:
    return "".join(char for char in value.casefold() if char.isalnum())


def _identity_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.casefold())
        if len(token) >= 3 and token not in _NON_IDENTITY_WORDS
    }


def window_match_score(button: TaskbarButton, window: WindowInfo) -> int:
    """Score how likely one native window belongs to one taskbar button."""

    app_identity = _normalized_identity(button.application_name)
    app_id_identity = _normalized_identity(
        button.automation_id.removeprefix("Appid:")
    )
    title_identity = _normalized_identity(window.title)
    process_identity = _normalized_identity(window.process_name)
    score = 0
    if process_identity and process_identity == app_identity:
        score = max(score, 200)
    if app_identity and title_identity == app_identity:
        score = max(score, 180)
    elif (
        app_identity
        and len(app_identity) >= 4
        and title_identity.startswith(app_identity)
    ):
        score = max(score, 150 + min(len(app_identity), 30))
    elif app_identity and len(app_identity) >= 4 and app_identity in title_identity:
        score = max(score, 130 + min(len(app_identity), 30))
    if (
        process_identity
        and len(process_identity) >= 3
        and process_identity in app_id_identity
    ):
        score = max(score, 95)
    button_tokens = _identity_tokens(
        f"{button.application_name} {button.automation_id}"
    )
    window_tokens = _identity_tokens(f"{window.title} {window.process_name}")
    shared_tokens = button_tokens & window_tokens
    if shared_tokens:
        score = max(score, 70 + max(len(token) for token in shared_tokens))
    return score


def build_taskbar_entries(
    buttons: Sequence[TaskbarButton],
    windows: Sequence[WindowInfo],
) -> list[TaskbarEntry]:
    """Preserve taskbar order and associate each window with its best app."""

    assigned_windows: list[list[WindowInfo]] = [[] for _button in buttons]
    for window in windows:
        scored_buttons = [
            (window_match_score(button, window), index)
            for index, button in enumerate(buttons)
        ]
        if not scored_buttons:
            continue
        best_score, best_index = max(scored_buttons)
        if best_score >= 70:
            assigned_windows[best_index].append(window)

    entries: list[TaskbarEntry] = []
    for index, (button, matching_windows) in enumerate(
        zip(buttons, assigned_windows),
        start=1,
    ):
        matching_windows.sort(key=lambda item: (item.title.casefold(), item.handle))
        entries.append(TaskbarEntry(index, button, tuple(matching_windows)))
    return entries


def build_command_targets(
    entries: Sequence[TaskbarEntry],
) -> dict[str, CommandTarget]:
    """Build number and letter-variant targets for current taskbar entries."""

    targets: dict[str, CommandTarget] = {}
    for entry in entries:
        first_window = entry.windows[0] if entry.windows else None
        targets[entry.command] = CommandTarget(entry.button, first_window)
        if len(entry.windows) > 1:
            for index, window in enumerate(entry.windows):
                command = f"{entry.command}{variant_suffix(index)}"
                targets[command] = CommandTarget(entry.button, window)
    return targets


def resolve_map_command(
    entered_text: str,
    targets: Mapping[str, CommandTarget],
) -> CommandTarget | None:
    """Resolve a number or case-insensitive letter variant to its target."""

    return targets.get(normalize_map_command(entered_text))


def should_refresh_taskbar_index(
    snapshot: TaskbarIndexSnapshot,
    current_time: float,
    maximum_age_seconds: float,
) -> bool:
    """Return whether a non-running taskbar cache is absent or old."""

    if snapshot.is_refreshing:
        return False
    if snapshot.completed_at is None:
        return True
    return current_time - snapshot.completed_at >= maximum_age_seconds


def activate_command_target(
    desktop: TaskbarDesktop,
    target: CommandTarget,
) -> None:
    """Activate a resolved taskbar target without requiring a visible map."""

    if target.window is not None:
        desktop.focus_window(target.window.handle)
    else:
        desktop.invoke_taskbar_button(target.button)


def build_display_lines(entries: Sequence[TaskbarEntry]) -> list[DisplayLine]:
    """Return base app lines followed by variants for multi-window apps."""

    lines: list[DisplayLine] = []
    for entry in entries:
        first_title = entry.windows[0].title if entry.windows else ""
        lines.append(
            DisplayLine(
                entry.command,
                entry.button.application_name,
                first_title,
                entry.button.is_open or bool(entry.windows),
                False,
            )
        )
        if len(entry.windows) > 1:
            for index, window in enumerate(entry.windows):
                lines.append(
                    DisplayLine(
                        f"{entry.command}{variant_suffix(index)}",
                        entry.button.application_name,
                        window.title,
                        True,
                        True,
                    )
                )
    return lines


def _decode_powershell_output(output: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16-le", "mbcs"):
        try:
            return output.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return output.decode("utf-8", errors="replace").strip()


def _run_powershell(
    script: str,
    *,
    environment: Mapping[str, str] | None = None,
    timeout_seconds: float = 10,
) -> subprocess.CompletedProcess[bytes]:
    encoded_script = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = (
        system_root
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    return subprocess.run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            encoded_script,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=dict(environment) if environment is not None else None,
        check=False,
        timeout=timeout_seconds,
    )

_TASKBAR_QUERY_SCRIPT = r"""
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class CommDeckTaskbarNative {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr FindWindow(string className, string windowName);
}
'@
$handle = [CommDeckTaskbarNative]::FindWindow('Shell_TrayWnd', $null)
if ($handle -eq [IntPtr]::Zero) {
    [Console]::Out.Write('[]')
    exit 0
}
$root = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
$descendants = $root.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition
)
$items = foreach ($item in $descendants) {
    $current = $item.Current
    if (
        $current.ClassName -eq 'Taskbar.TaskListButtonAutomationPeer' -and
        $current.AutomationId.StartsWith('Appid:')
    ) {
        $rectangle = $current.BoundingRectangle
        [pscustomobject]@{
            name = $current.Name
            automation_id = $current.AutomationId
            x = [int]$rectangle.X
            y = [int]$rectangle.Y
            width = [int]$rectangle.Width
            height = [int]$rectangle.Height
        }
    }
}
[Console]::Out.Write((ConvertTo-Json -InputObject @($items) -Compress))
"""


class _Guid(ctypes.Structure):
    """Represent one COM GUID without an additional runtime dependency."""

    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, value: str) -> _Guid:
        """Create a GUID from its standard textual representation."""

        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class _VariantValue(ctypes.Union):
    _fields_ = [
        ("integer", ctypes.c_long),
        ("boolean", ctypes.c_short),
        ("string", ctypes.c_void_p),
        ("array", ctypes.c_void_p),
        ("pointer", ctypes.c_void_p),
    ]


class _Variant(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [
        ("type", ctypes.c_uint16),
        ("reserved1", ctypes.c_uint16),
        ("reserved2", ctypes.c_uint16),
        ("reserved3", ctypes.c_uint16),
        ("value", _VariantValue),
    ]


def _com_method(
    interface: ctypes.c_void_p,
    index: int,
    return_type: object,
    *argument_types: object,
) -> object:
    """Return one callable from a COM interface's documented vtable."""

    table = ctypes.cast(
        interface,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
    ).contents
    prototype = ctypes.WINFUNCTYPE(
        return_type,
        ctypes.c_void_p,
        *argument_types,
    )
    return prototype(table[index])


def _check_hresult(result: int) -> None:
    """Raise an OSError for a failing COM HRESULT."""

    if result < 0:
        code = result & 0xFFFFFFFF
        raise OSError(f"Windows UI Automation failed (0x{code:08X})")


def _release_com_interface(interface: ctypes.c_void_p | None) -> None:
    """Release one COM interface when it was returned successfully."""

    if interface and interface.value:
        release = _com_method(interface, 2, ctypes.c_ulong)
        release(interface)


class _NativeTaskbarAutomation:
    """Read taskbar elements through the dependency-free UI Automation COM API."""

    _CLSID_CUI_AUTOMATION = "FF48DBA4-60EF-4201-AA87-54103EEF594E"
    _IID_IUI_AUTOMATION = "30CBE57D-D9D0-452A-AB13-7AC5AC4825EE"
    _CLSCTX_INPROC_SERVER = 1
    _COINIT_MULTITHREADED = 0
    _RPC_E_CHANGED_MODE = -2147417850
    _TREE_SCOPE_DESCENDANTS = 4
    _VT_BSTR = 8
    _VT_R8_ARRAY = 0x2000 | 5
    _UIA_BOUNDING_RECTANGLE_PROPERTY_ID = 30001
    _UIA_NAME_PROPERTY_ID = 30005
    _UIA_AUTOMATION_ID_PROPERTY_ID = 30011
    _UIA_CLASS_NAME_PROPERTY_ID = 30012
    _TASKBAR_BUTTON_CLASS = "Taskbar.TaskListButtonAutomationPeer"

    def __init__(self) -> None:
        self._ole32 = ctypes.OleDLL("ole32")
        self._oleaut32 = ctypes.OleDLL("oleaut32")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._ole32.CoInitializeEx.restype = ctypes.c_long
        self._ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_Guid),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_Guid),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ole32.CoCreateInstance.restype = ctypes.c_long
        self._ole32.CoUninitialize.argtypes = []
        self._oleaut32.VariantClear.argtypes = [ctypes.POINTER(_Variant)]
        self._oleaut32.VariantClear.restype = ctypes.c_long
        array_bound_arguments = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_long),
        ]
        self._oleaut32.SafeArrayGetLBound.argtypes = array_bound_arguments
        self._oleaut32.SafeArrayGetLBound.restype = ctypes.c_long
        self._oleaut32.SafeArrayGetUBound.argtypes = array_bound_arguments
        self._oleaut32.SafeArrayGetUBound.restype = ctypes.c_long
        self._oleaut32.SafeArrayAccessData.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._oleaut32.SafeArrayAccessData.restype = ctypes.c_long
        self._oleaut32.SafeArrayUnaccessData.argtypes = [ctypes.c_void_p]
        self._oleaut32.SafeArrayUnaccessData.restype = ctypes.c_long
        self._user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        self._user32.FindWindowW.restype = ctypes.c_void_p

    def _property(self, element: ctypes.c_void_p, property_id: int) -> object:
        value = _Variant()
        get_property = _com_method(
            element,
            10,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.POINTER(_Variant),
        )
        _check_hresult(get_property(element, property_id, ctypes.byref(value)))
        try:
            if value.type == self._VT_BSTR:
                return ctypes.wstring_at(value.string) if value.string else ""
            if value.type == self._VT_R8_ARRAY:
                return self._double_array(value.array)
            return None
        finally:
            self._oleaut32.VariantClear(ctypes.byref(value))

    def _double_array(self, array: ctypes.c_void_p) -> tuple[float, ...]:
        lower = ctypes.c_long()
        upper = ctypes.c_long()
        data = ctypes.c_void_p()
        _check_hresult(
            self._oleaut32.SafeArrayGetLBound(array, 1, ctypes.byref(lower))
        )
        _check_hresult(
            self._oleaut32.SafeArrayGetUBound(array, 1, ctypes.byref(upper))
        )
        _check_hresult(
            self._oleaut32.SafeArrayAccessData(array, ctypes.byref(data))
        )
        try:
            values = ctypes.cast(data, ctypes.POINTER(ctypes.c_double))
            length = upper.value - lower.value + 1
            return tuple(values[index] for index in range(length))
        finally:
            self._oleaut32.SafeArrayUnaccessData(array)

    def query(self) -> list[dict[str, object]]:
        """Return raw taskbar fields in one initialized COM apartment."""

        initialized = self._ole32.CoInitializeEx(None, self._COINIT_MULTITHREADED)
        if initialized != self._RPC_E_CHANGED_MODE:
            _check_hresult(initialized)
        should_uninitialize = initialized in (0, 1)
        automation = ctypes.c_void_p()
        root = ctypes.c_void_p()
        condition = ctypes.c_void_p()
        elements = ctypes.c_void_p()
        try:
            class_id = _Guid.parse(self._CLSID_CUI_AUTOMATION)
            interface_id = _Guid.parse(self._IID_IUI_AUTOMATION)
            _check_hresult(
                self._ole32.CoCreateInstance(
                    ctypes.byref(class_id),
                    None,
                    self._CLSCTX_INPROC_SERVER,
                    ctypes.byref(interface_id),
                    ctypes.byref(automation),
                )
            )
            taskbar = self._user32.FindWindowW("Shell_TrayWnd", None)
            if not taskbar:
                return []
            element_from_handle = _com_method(
                automation,
                6,
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            _check_hresult(
                element_from_handle(
                    automation,
                    taskbar,
                    ctypes.byref(root),
                )
            )
            create_true_condition = _com_method(
                automation,
                21,
                ctypes.c_long,
                ctypes.POINTER(ctypes.c_void_p),
            )
            _check_hresult(
                create_true_condition(automation, ctypes.byref(condition))
            )
            find_all = _com_method(
                root,
                6,
                ctypes.c_long,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            _check_hresult(
                find_all(
                    root,
                    self._TREE_SCOPE_DESCENDANTS,
                    condition,
                    ctypes.byref(elements),
                )
            )
            return self._read_elements(elements)
        finally:
            _release_com_interface(elements)
            _release_com_interface(condition)
            _release_com_interface(root)
            _release_com_interface(automation)
            if should_uninitialize:
                self._ole32.CoUninitialize()

    def _read_elements(
        self,
        elements: ctypes.c_void_p,
    ) -> list[dict[str, object]]:
        get_length = _com_method(
            elements,
            3,
            ctypes.c_long,
            ctypes.POINTER(ctypes.c_int),
        )
        get_element = _com_method(
            elements,
            4,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )
        length = ctypes.c_int()
        _check_hresult(get_length(elements, ctypes.byref(length)))
        items: list[dict[str, object]] = []
        for index in range(length.value):
            element = ctypes.c_void_p()
            _check_hresult(
                get_element(elements, index, ctypes.byref(element))
            )
            try:
                class_name = self._property(
                    element,
                    self._UIA_CLASS_NAME_PROPERTY_ID,
                )
                automation_id = self._property(
                    element,
                    self._UIA_AUTOMATION_ID_PROPERTY_ID,
                )
                if (
                    class_name != self._TASKBAR_BUTTON_CLASS
                    or not str(automation_id).startswith("Appid:")
                ):
                    continue
                rectangle = self._property(
                    element,
                    self._UIA_BOUNDING_RECTANGLE_PROPERTY_ID,
                )
                if not isinstance(rectangle, tuple) or len(rectangle) != 4:
                    continue
                items.append(
                    {
                        "name": self._property(
                            element,
                            self._UIA_NAME_PROPERTY_ID,
                        ),
                        "automation_id": automation_id,
                        "x": int(rectangle[0]),
                        "y": int(rectangle[1]),
                        "width": int(rectangle[2]),
                        "height": int(rectangle[3]),
                    }
                )
            finally:
                _release_com_interface(element)
        return items


class TaskbarDesktop(Protocol):
    """Describe the narrow Windows operations used by the TBM window."""

    def enable_dpi_awareness(self) -> None:
        """Keep UI and native coordinates aligned."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the current pointer position."""

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable screen bounds for one point."""

    def foreground_window(self) -> int | None:
        """Return the current foreground window, if available."""

    def focus_window(self, window_handle: int) -> None:
        """Restore and focus a native window."""

    def taskbar_buttons(self) -> list[TaskbarButton]:
        """Return taskbar application buttons in visual order."""

    def top_level_windows(self) -> list[WindowInfo]:
        """Return visible taskbar-candidate windows."""

    def invoke_taskbar_button(self, button: TaskbarButton) -> None:
        """Activate one taskbar application button."""


class WindowsTaskbarDesktop:
    """Read the taskbar with UI Automation and windows with Win32 APIs."""

    _MONITOR_DEFAULTTONEAREST = 2
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _GWL_EXSTYLE = -20
    _GW_OWNER = 4
    _WS_EX_APPWINDOW = 0x00040000
    _WS_EX_TOOLWINDOW = 0x00000080
    _SW_RESTORE = 9
    _DWMWA_CLOAKED = 14
    _INPUT_MOUSE = 0
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Taskbar Map currently supports Windows only")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._user32.SetProcessDPIAware.argtypes = []
        self._user32.SetProcessDPIAware.restype = ctypes.c_bool
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(Point)]
        self._user32.GetCursorPos.restype = ctypes.c_bool
        self._user32.MonitorFromPoint.argtypes = [Point, ctypes.c_uint32]
        self._user32.MonitorFromPoint.restype = ctypes.c_void_p
        self._user32.GetMonitorInfoW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(MonitorInfo),
        ]
        self._user32.GetMonitorInfoW.restype = ctypes.c_bool
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = ctypes.c_void_p
        self._user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self._user32.SetForegroundWindow.restype = ctypes.c_bool
        self._user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self._user32.SetCursorPos.restype = ctypes.c_bool
        self._user32.SendInput.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(Input),
            ctypes.c_int,
        ]
        self._user32.SendInput.restype = ctypes.c_uint32
        self._user32.ShowWindowAsync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._user32.ShowWindowAsync.restype = ctypes.c_bool
        self._user32.IsIconic.argtypes = [ctypes.c_void_p]
        self._user32.IsIconic.restype = ctypes.c_bool
        self._user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._user32.EnumWindows.restype = ctypes.c_bool
        self._user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        self._user32.IsWindowVisible.restype = ctypes.c_bool
        self._user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        self._user32.GetWindowTextLengthW.restype = ctypes.c_int
        self._user32.GetWindowTextW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        self._user32.GetWindowTextW.restype = ctypes.c_int
        self._user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        self._user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self._user32.GetWindow.restype = ctypes.c_void_p
        self._user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        self._kernel32.OpenProcess.argtypes = [
            ctypes.c_uint32,
            ctypes.c_bool,
            ctypes.c_uint32,
        ]
        self._kernel32.OpenProcess.restype = ctypes.c_void_p
        self._kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
        self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel32.CloseHandle.restype = ctypes.c_bool
        self._dwmapi.DwmGetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and UI Automation coordinates aligned on scaled screens."""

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
            work_area.left,
            work_area.top,
            work_area.right - work_area.left,
            work_area.bottom - work_area.top,
        )

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle, if available."""

        window_handle = self._user32.GetForegroundWindow()
        return int(window_handle) if window_handle else None

    def focus_window(self, window_handle: int) -> None:
        """Activate a window, restoring it only when it is minimized."""

        if self._user32.IsIconic(window_handle):
            self._user32.ShowWindowAsync(window_handle, self._SW_RESTORE)
        self._user32.SetForegroundWindow(window_handle)

    def taskbar_buttons(self) -> list[TaskbarButton]:
        """Return application buttons in the taskbar's visual order."""

        try:
            raw_items = _NativeTaskbarAutomation().query()
        except OSError:
            try:
                result = _run_powershell(_TASKBAR_QUERY_SCRIPT)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise OSError(
                    f"could not read the Windows taskbar: {error}"
                ) from error
            if result.returncode != 0:
                detail = _decode_powershell_output(result.stderr)
                raise OSError(detail or "Windows taskbar query failed")
            output = _decode_powershell_output(result.stdout)
            try:
                raw_items = json.loads(output or "[]")
            except json.JSONDecodeError as error:
                raise OSError("Windows returned unreadable taskbar data") from error
            if isinstance(raw_items, dict):
                raw_items = [raw_items]

        buttons: list[TaskbarButton] = []
        for raw_item in raw_items:
            name, is_open, count = parse_taskbar_button_label(
                str(raw_item.get("name", ""))
            )
            if not name:
                continue
            buttons.append(
                TaskbarButton(
                    automation_id=str(raw_item.get("automation_id", "")),
                    application_name=name,
                    is_open=is_open,
                    running_window_count=count,
                    x_position=int(raw_item.get("x", 0)),
                    y_position=int(raw_item.get("y", 0)),
                    width=int(raw_item.get("width", 0)),
                    height=int(raw_item.get("height", 0)),
                )
            )
        if len({item.x_position for item in buttons}) >= len(
            {item.y_position for item in buttons}
        ):
            buttons.sort(key=lambda item: (item.x_position, item.y_position))
        else:
            buttons.sort(key=lambda item: (item.y_position, item.x_position))
        return buttons

    def _window_is_cloaked(self, window_handle: int) -> bool:
        cloaked = ctypes.c_uint32()
        result = self._dwmapi.DwmGetWindowAttribute(
            window_handle,
            self._DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return result == 0 and bool(cloaked.value)

    def _process_name(self, process_id: int) -> str:
        process_handle = self._kernel32.OpenProcess(
            self._PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            process_id,
        )
        if not process_handle:
            return ""
        try:
            buffer_size = ctypes.c_uint32(32768)
            buffer = ctypes.create_unicode_buffer(buffer_size.value)
            if not self._kernel32.QueryFullProcessImageNameW(
                process_handle,
                0,
                buffer,
                ctypes.byref(buffer_size),
            ):
                return ""
            return Path(buffer.value).stem
        finally:
            self._kernel32.CloseHandle(process_handle)

    def top_level_windows(self) -> list[WindowInfo]:
        """Return visible, uncloaked windows that normally appear on taskbar."""

        windows: list[WindowInfo] = []
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )

        def collect_window(window_handle: int, _parameter: int) -> bool:
            if not self._user32.IsWindowVisible(window_handle):
                return True
            if self._window_is_cloaked(window_handle):
                return True
            extended_style = self._user32.GetWindowLongPtrW(
                window_handle,
                self._GWL_EXSTYLE,
            )
            has_owner = bool(
                self._user32.GetWindow(window_handle, self._GW_OWNER)
            )
            is_app_window = bool(extended_style & self._WS_EX_APPWINDOW)
            if extended_style & self._WS_EX_TOOLWINDOW and not is_app_window:
                return True
            if has_owner and not is_app_window:
                return True
            title_length = self._user32.GetWindowTextLengthW(window_handle)
            if title_length <= 0:
                return True
            title_buffer = ctypes.create_unicode_buffer(title_length + 1)
            self._user32.GetWindowTextW(
                window_handle,
                title_buffer,
                len(title_buffer),
            )
            title = title_buffer.value.strip()
            if not title:
                return True
            process_id = ctypes.c_uint32()
            self._user32.GetWindowThreadProcessId(
                window_handle,
                ctypes.byref(process_id),
            )
            windows.append(
                WindowInfo(
                    int(window_handle),
                    title,
                    self._process_name(process_id.value),
                )
            )
            return True

        callback = callback_type(collect_window)
        if not self._user32.EnumWindows(callback, None):
            error_code = ctypes.get_last_error()
            if error_code:
                raise ctypes.WinError(error_code)
        return windows

    def invoke_taskbar_button(self, button: TaskbarButton) -> None:
        """Click one taskbar app button while preserving the pointer."""

        if button.width <= 0 or button.height <= 0:
            raise OSError("Windows did not expose the taskbar button bounds")
        original_x, original_y = self.cursor_position()
        target_x = button.x_position + button.width // 2
        target_y = button.y_position + button.height // 2
        if not self._user32.SetCursorPos(target_x, target_y):
            raise ctypes.WinError(ctypes.get_last_error())
        inputs = (Input * 2)(
            Input(
                type=self._INPUT_MOUSE,
                value=InputValue(
                    mouse=MouseInput(flags=self._MOUSEEVENTF_LEFTDOWN)
                ),
            ),
            Input(
                type=self._INPUT_MOUSE,
                value=InputValue(
                    mouse=MouseInput(flags=self._MOUSEEVENTF_LEFTUP)
                ),
            ),
        )
        try:
            inserted = self._user32.SendInput(
                len(inputs),
                inputs,
                ctypes.sizeof(Input),
            )
            if inserted != len(inputs):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self._user32.SetCursorPos(original_x, original_y)


class TaskbarIndex:
    """Refresh expensive taskbar-button order on one background worker."""

    def __init__(self, desktop: TaskbarDesktop) -> None:
        self._desktop = desktop
        self._lock = threading.Lock()
        self._revision = 0
        self._buttons: tuple[TaskbarButton, ...] = ()
        self._error: str | None = None
        self._is_refreshing = False
        self._completed_at: float | None = None

    def request_refresh(self) -> bool:
        """Start a background scan unless one is already running."""

        with self._lock:
            if self._is_refreshing:
                return False
            self._is_refreshing = True
        threading.Thread(
            target=self._refresh,
            name="Taskbar index refresh",
            daemon=True,
        ).start()
        return True

    def _refresh(self) -> None:
        try:
            buttons = tuple(self._desktop.taskbar_buttons())
            error = None
        except Exception as scan_error:
            buttons = None
            error = str(scan_error)

        with self._lock:
            if buttons is not None:
                self._buttons = buttons
            self._error = error
            self._is_refreshing = False
            self._completed_at = time.monotonic()
            self._revision += 1

    def snapshot(self) -> TaskbarIndexSnapshot:
        """Return cached state without performing desktop work."""

        with self._lock:
            return TaskbarIndexSnapshot(
                revision=self._revision,
                buttons=self._buttons,
                error=self._error,
                is_refreshing=self._is_refreshing,
                completed_at=self._completed_at,
            )

    def current_entries(self) -> tuple[TaskbarEntry, ...]:
        """Combine cached taskbar order with current top-level windows."""

        buttons = self.snapshot().buttons
        if not buttons:
            return ()
        windows = self._desktop.top_level_windows()
        return tuple(build_taskbar_entries(buttons, windows))


class TaskbarMapPanel:
    """Render a passive taskbar reference controlled by Deck."""

    _ROW_HEIGHT = TASKBAR_MAP_ROW_HEIGHT
    _MAX_VISIBLE_ROWS = TASKBAR_MAP_MAX_VISIBLE_ROWS
    _MAX_LIST_HEIGHT = _MAX_VISIBLE_ROWS * _ROW_HEIGHT + 6
    _COMMAND_WIDTH = 100
    _APPLICATION_WIDTH = 220
    _WINDOW_WIDTH = 460
    _CANVAS_WIDTH = (
        _COMMAND_WIDTH + _APPLICATION_WIDTH + _WINDOW_WIDTH
    )

    def __init__(
        self,
        parent: object,
        desktop: TaskbarDesktop,
        entries: Sequence[TaskbarEntry] | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont

        apply_theme(self)
        self._tk = tk
        self._desktop = desktop
        self._targets: dict[str, CommandTarget] = {}
        self._row_font = tkfont.Font(
            root=parent,
            family=UI_FONT[0],
            size=UI_FONT[1],
        )
        self._command_font = tkfont.Font(
            root=parent,
            family=UI_FONT[0],
            size=UI_FONT[1],
        )
        self.frame = tk.Frame(
            parent,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        header = tk.Frame(self.frame, background=self._BACKGROUND)
        header.pack(fill="x", padx=14, pady=(10, 5))
        tk.Label(
            header,
            text="TASKBAR MAP",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")

        column_header = tk.Frame(self.frame, background=self._BACKGROUND)
        column_header.pack(fill="x", padx=14, pady=(0, 4))
        self._add_column_label(
            column_header,
            "Command",
            self._COMMAND_WIDTH,
        )
        self._add_column_label(
            column_header,
            "Application",
            self._APPLICATION_WIDTH,
        )
        self._add_column_label(
            column_header,
            "Window",
            self._WINDOW_WIDTH,
        )
        self.list_host = tk.Frame(self.frame, background=self._PANEL)
        self.list_host.pack(fill="both", padx=14, pady=(0, 12))
        if entries is None:
            self.refresh()
        else:
            self.set_entries(entries)

    def _add_column_label(
        self,
        parent: object,
        text: str,
        width_pixels: int,
    ) -> None:
        cell = self._tk.Frame(
            parent,
            width=width_pixels,
            height=16,
            background=self._BACKGROUND,
        )
        cell.pack(side="left")
        cell.pack_propagate(False)
        self._tk.Label(
            cell,
            text=text,
            background=self._BACKGROUND,
            foreground=self._MUTED,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="both")

    def _replace_list(self, lines: Sequence[DisplayLine]) -> None:
        from tkinter import ttk

        configure_scrollbar_styles(self.list_host)
        for child in self.list_host.winfo_children():
            child.destroy()
        content_height = max(34, len(lines) * self._ROW_HEIGHT + 6)
        viewport_height = calculate_taskbar_list_height(len(lines))
        canvas = self._tk.Canvas(
            self.list_host,
            width=self._CANVAS_WIDTH,
            height=viewport_height,
            background=self._PANEL,
            borderwidth=0,
            highlightthickness=0,
            takefocus=False,
        )
        scrollbar = ttk.Scrollbar(
            self.list_host,
            orient="vertical",
            command=canvas.yview,
            style="CommDeck.Vertical.TScrollbar",
            takefocus=False,
        )
        canvas.configure(
            yscrollcommand=scrollbar.set,
            scrollregion=(0, 0, self._CANVAS_WIDTH, content_height),
        )
        canvas.pack(side="left", fill="both")
        if content_height > self._MAX_LIST_HEIGHT:
            scrollbar.pack(side="right", fill="y")
        canvas.bind(
            "<MouseWheel>",
            lambda event: canvas.yview_scroll(
                -int(event.delta / 120),
                "units",
            ),
        )

        for index, line in enumerate(lines):
            center_y = index * self._ROW_HEIGHT + 16
            row_color = self._TEXT if line.is_open else self._MUTED
            command = (
                f"  {line.command}" if line.is_variant else line.command
            )
            canvas.create_text(
                0,
                center_y,
                text=command,
                fill=self._ACCENT if line.is_open else self._MUTED,
                font=self._command_font,
                anchor="w",
            )
            canvas.create_text(
                self._COMMAND_WIDTH,
                center_y,
                text=normalize_canvas_text(line.application_name),
                fill=row_color,
                font=self._row_font,
                anchor="w",
            )
            canvas.create_text(
                self._COMMAND_WIDTH + self._APPLICATION_WIDTH,
                center_y,
                text=normalize_canvas_text(line.window_title),
                fill=row_color,
                font=self._row_font,
                anchor="w",
            )

    def refresh(self) -> None:
        """Refresh taskbar order, open state, titles, and commands."""

        buttons = self._desktop.taskbar_buttons()
        windows = self._desktop.top_level_windows()
        entries = build_taskbar_entries(buttons, windows)
        self.set_entries(entries)

    def set_entries(self, entries: Sequence[TaskbarEntry]) -> None:
        """Render entries supplied by Deck's background cache."""

        self._targets = build_command_targets(entries)
        window = self.list_host.winfo_toplevel()
        was_topmost = bool(window.attributes("-topmost"))
        if was_topmost:
            window.attributes("-topmost", False)
        try:
            self._replace_list(build_display_lines(entries))
        finally:
            if was_topmost:
                window.attributes("-topmost", True)
                window.lift()

    def resolve_command(self, entered_text: str) -> CommandTarget | None:
        """Resolve one Deck entry against the displayed map."""

        return resolve_map_command(entered_text, self._targets)

    def activate(self, target: CommandTarget) -> None:
        """Activate a resolved map target."""

        activate_command_target(self._desktop, target)


class TaskbarMapWindow:
    """Display a read-only standalone taskbar reference."""

    def __init__(
        self,
        owner: object,
        desktop: TaskbarDesktop,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        self._on_close = on_close
        self._closed = False
        self._previous_foreground_window = desktop.foreground_window()
        self.window = tk.Toplevel(owner)
        self.window.title("CommDeck - Taskbar Map")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", self._handle_escape)
        self.window.bind("<F5>", self._handle_refresh)
        self.panel = TaskbarMapPanel(self.window, desktop)
        self.panel.frame.pack()
        self._position()
        self.window.after_idle(self._take_focus)

    @property
    def is_open(self) -> bool:
        """Return whether the map window remains available."""

        return not self._closed

    def _position(self) -> None:
        self.window.update_idletasks()
        window_width = self.panel.frame.winfo_reqwidth()
        window_height = self.panel.frame.winfo_reqheight()
        cursor_x, cursor_y = self._desktop.cursor_position()
        screen = self._desktop.screen_bounds_at(cursor_x, cursor_y)
        x_position, y_position = calculate_map_position(
            window_width,
            window_height,
            screen,
        )
        self.window.geometry(
            f"{window_width}x{window_height}+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)

    def _take_focus(self) -> None:
        if self._closed:
            return
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.window.focus_force()

    def _handle_escape(self, _event: object) -> str:
        self.close()
        return "break"

    def _handle_refresh(self, _event: object) -> str:
        self.panel.refresh()
        self._position()
        return "break"

    def close(self, *, restore_focus: bool = True) -> None:
        """Close the standalone map and optionally restore focus."""

        if self._closed:
            return
        self._closed = True
        self.window.withdraw()
        self.window.destroy()
        if restore_focus and self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)
        if self._on_close is not None:
            self._on_close()


class TaskbarMapRunner:
    """Own the hidden Tk root used by an independently started TBM window."""

    def __init__(self, desktop: TaskbarDesktop) -> None:
        import tkinter as tk

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._report_callback_exception
        self.window = TaskbarMapWindow(
            self.root,
            desktop,
            on_close=self.root.destroy,
        )

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "Taskbar Map Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )
        self.window.close()

    def run(self) -> None:
        """Run TBM until its transient panel closes."""

        self.root.mainloop()


def main() -> int:
    """Run Taskbar Map as a standalone transient utility."""

    try:
        TaskbarMapRunner(WindowsTaskbarDesktop()).run()
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Taskbar Map error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
