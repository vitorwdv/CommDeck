"""Search and run Windows Start applications.

Typing filters the Start application list. Up and Down select a row; Enter runs
it. Shift+Enter opens an available executable's containing folder in a new
Explorer window, while Ctrl+Enter requests a new Explorer tab on Windows 11.
F5 refreshes the cached inventory. Escape clears the query before closing on a
second press.
Ctrl+Backspace and Ctrl+Delete remove the previous or next word in the entry;
selected text is deleted first.

The search entry receives the insertion cursor when the panel opens; pressing
Liftoff again while Flight owns the panel reasserts that input focus.

Flight builds the AppsFolder inventory asynchronously and reuses matching open
windows before launching another instance. Packaged applications without an
executable remain runnable but report that their file location is unavailable.
Appearance comes from ``state/config/themes.toml``. Search input and usage
history are never stored.

Open Applications with ``A`` in Deck or run
``uv run --locked python scripts/run_applications.py`` on Windows.

The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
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
import xml.etree.ElementTree as element_tree
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Protocol

from commdeck.text_editing import bind_entry_word_deletion
from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    configure_scrollbar_styles,
    create_command_text,
)


_APPLICATION_QUERY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$applications = @(
    Get-StartApps | ForEach-Object {
        [PSCustomObject]@{
            name = [string]$_.Name
            app_id = [string]$_.AppID
        }
    }
)
ConvertTo-Json -InputObject $applications -Compress
"""

_CLIXML_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_APPLICATION_FILE_SUFFIXES = frozenset({".com", ".cpl", ".exe", ".msc"})


@dataclass(frozen=True, slots=True)
class ApplicationEntry:
    """Describe one runnable application exposed by Windows Start."""

    name: str
    app_id: str
    target_path: str | None = None


@dataclass(frozen=True, slots=True)
class ScreenBounds:
    """Describe the usable rectangular bounds of a Windows monitor."""

    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class ApplicationIndexSnapshot:
    """Describe the current state of the Start-menu application cache."""

    revision: int
    applications: tuple[ApplicationEntry, ...]
    error: str | None
    is_refreshing: bool
    completed_at: float | None


class ApplicationSource(Protocol):
    """Describe application discovery used by the background index."""

    def applications(self) -> list[ApplicationEntry]:
        """Return runnable applications exposed by Windows Start."""


class ApplicationsDesktop(Protocol):
    """Describe desktop operations used by the transient panel window."""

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
        """Keep a native window above ordinary windows."""


def calculate_application_position(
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


def clamp_application_scroll_top(
    requested_index: int,
    item_count: int,
    visible_count: int,
) -> int:
    """Clamp the first visible application to the available result range."""

    maximum_top = max(0, item_count - visible_count)
    return min(maximum_top, max(0, requested_index))


def application_scrollbar_range(
    top_index: int,
    item_count: int,
    visible_count: int,
) -> tuple[float, float]:
    """Return the native scrollbar thumb range for a bounded result slice."""

    if item_count <= 0:
        return 0.0, 1.0
    clamped_top = clamp_application_scroll_top(
        top_index,
        item_count,
        visible_count,
    )
    return (
        clamped_top / item_count,
        min(1.0, (clamped_top + visible_count) / item_count),
    )


def normalize_search_text(value: str) -> str:
    """Normalize application names and queries for forgiving matching."""

    decomposed = unicodedata.normalize("NFKD", value)
    return " ".join(
        "".join(
            character
            for character in decomposed
            if not unicodedata.combining(character)
        )
        .casefold()
        .split()
    )


def normalize_application_display_text(value: str) -> str:
    """Remove unsupported controls and supplementary display glyphs."""

    return "".join(
        " "
        if ord(character) > 0xFFFF
        or unicodedata.category(character).startswith("C")
        else character
        for character in value
    )


def is_application_entry(application: ApplicationEntry) -> bool:
    """Return whether a Start entry identifies an app rather than a file."""

    app_id = application.app_id.strip()
    lowered_id = app_id.casefold()
    if lowered_id.startswith(("http://", "https://")):
        return False
    if "\\" not in app_id and "/" not in app_id:
        return True
    suffix = PureWindowsPath(app_id).suffix.casefold()
    return not suffix or suffix in _APPLICATION_FILE_SUFFIXES


def deduplicate_applications(
    applications: Sequence[ApplicationEntry],
) -> tuple[ApplicationEntry, ...]:
    """Collapse repeated identities and return a stable alphabetical list."""

    unique: dict[tuple[str, str], ApplicationEntry] = {}
    for application in applications:
        name = application.name.strip()
        app_id = application.app_id.strip()
        candidate = ApplicationEntry(name, app_id, application.target_path)
        if not name or not app_id or not is_application_entry(candidate):
            continue
        key = (normalize_search_text(name), app_id.casefold())
        existing = unique.get(key)
        if existing is None or (
            existing.target_path is None and candidate.target_path is not None
        ):
            unique[key] = candidate
    return tuple(
        sorted(
            unique.values(),
            key=lambda item: (
                normalize_search_text(item.name),
                item.app_id.casefold(),
            ),
        )
    )


def _match_rank(application_name: str, query: str) -> int | None:
    normalized_name = normalize_search_text(application_name)
    if not query:
        return 0
    if normalized_name == query:
        return 0
    if normalized_name.startswith(query):
        return 1
    words = normalized_name.split()
    if any(word.startswith(query) for word in words):
        return 2
    query_words = query.split()
    if all(any(word.startswith(token) for word in words) for token in query_words):
        return 3
    if all(token in normalized_name for token in query_words):
        return 4
    return None


def filter_applications(
    applications: Sequence[ApplicationEntry],
    query: str,
) -> tuple[ApplicationEntry, ...]:
    """Return matching applications in relevance and alphabetical order."""

    normalized_query = normalize_search_text(query)
    ranked: list[tuple[int, str, str, ApplicationEntry]] = []
    for application in applications:
        rank = _match_rank(application.name, normalized_query)
        if rank is None:
            continue
        ranked.append(
            (
                rank,
                normalize_search_text(application.name),
                application.app_id.casefold(),
                application,
            )
        )
    ranked.sort(key=lambda item: item[:3])
    return tuple(item[3] for item in ranked)


def parse_application_data(serialized_data: str) -> tuple[ApplicationEntry, ...]:
    """Parse and normalize application inventory returned by PowerShell."""

    try:
        raw_items = json.loads(serialized_data or "[]")
    except json.JSONDecodeError as error:
        raise OSError("Windows returned unreadable application data") from error
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        raise OSError("Windows returned unreadable application data")
    applications = [
        ApplicationEntry(
            name=str(item.get("name", "")),
            app_id=str(item.get("app_id", "")),
        )
        for item in raw_items
        if isinstance(item, Mapping)
    ]
    return deduplicate_applications(applications)


def _decode_powershell_output(output: bytes) -> str:
    if output.startswith((b"\xff\xfe", b"\xfe\xff")):
        return output.decode("utf-16").strip()
    if b"\x00" in output[:64]:
        return output.decode("utf-16-le").strip()
    for encoding in ("utf-8-sig", "utf-16-le", "mbcs"):
        try:
            return output.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return output.decode("utf-8", errors="replace").strip()


def _decode_clixml_text(value: str) -> str:
    """Decode PowerShell's escaped control characters in CLIXML text."""

    return _CLIXML_ESCAPE.sub(
        lambda match: chr(int(match.group(1), 16)),
        value,
    )


def _powershell_error_detail(output: bytes) -> str:
    """Return a concise readable error from plain text or PowerShell CLIXML."""

    detail = _decode_powershell_output(output)
    marker = "#< CLIXML"
    marker_index = detail.find(marker)
    if marker_index < 0:
        return detail
    serialized = detail[marker_index + len(marker) :].lstrip()
    try:
        root = element_tree.fromstring(serialized)
    except element_tree.ParseError:
        return detail
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "S" or node.get("S") != "Error":
            continue
        decoded = _decode_clixml_text(node.text or "")
        first_line = next(
            (line.strip() for line in decoded.splitlines() if line.strip()),
            "",
        )
        if first_line:
            return first_line
    return "Windows application query failed"


def _run_powershell(
    script: str,
    *,
    timeout_seconds: float = 10,
) -> subprocess.CompletedProcess[bytes]:
    encoded_script = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = system_root / "System32/WindowsPowerShell/v1.0/powershell.exe"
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
        check=False,
        timeout=timeout_seconds,
    )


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


class _PropertyKey(ctypes.Structure):
    """Win32 PROPERTYKEY used to request one Shell metadata value."""

    _fields_ = [
        ("format_id", _Guid),
        ("property_id", ctypes.c_ulong),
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


def _check_shell_hresult(result: int) -> None:
    """Raise an OSError for a failing Windows Shell HRESULT."""

    if result < 0:
        code = result & 0xFFFFFFFF
        raise OSError(f"Windows application discovery failed (0x{code:08X})")


def _release_com_interface(interface: ctypes.c_void_p | None) -> None:
    """Release one COM interface when it was returned successfully."""

    if interface and interface.value:
        release = _com_method(interface, 2, ctypes.c_ulong)
        release(interface)


class _NativeApplicationCatalog:
    """Enumerate AppsFolder through dependency-free Windows Shell COM APIs."""

    _APPS_FOLDER = "shell:::{4234d49b-0245-4df3-b780-3893943456e1}"
    _IID_SHELL_ITEM = "43826D1E-E718-42EE-BC55-A1E261C37BFE"
    _IID_SHELL_ITEM_2 = "7E9FB0D3-919F-4307-AB2E-9B1860310C93"
    _BHID_ENUM_ITEMS = "94F60519-2850-4924-AA5A-D15E84868039"
    _IID_ENUM_SHELL_ITEMS = "70629033-E363-4A28-A567-0DB78006E6D7"
    _PKEY_LINK_TARGET_PARSING_PATH = _PropertyKey(
        _Guid.parse("B9B4B3FC-2B51-4A42-B5D8-324146AFCF25"),
        2,
    )
    _COINIT_APARTMENTTHREADED = 2
    _RPC_E_CHANGED_MODE = -2147417850
    _SIGDN_NORMALDISPLAY = 0
    _SIGDN_PARENTRELATIVEPARSING = 0x80018001

    def __init__(self) -> None:
        self._ole32 = ctypes.OleDLL("ole32")
        self._shell32 = ctypes.OleDLL("shell32")
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._ole32.CoInitializeEx.restype = ctypes.c_long
        self._ole32.CoUninitialize.argtypes = []
        self._ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self._shell32.SHCreateItemFromParsingName.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(_Guid),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._shell32.SHCreateItemFromParsingName.restype = ctypes.c_long

    def _display_name(self, item: ctypes.c_void_p, kind: int) -> str:
        get_display_name = _com_method(
            item,
            5,
            ctypes.c_long,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        )
        value = ctypes.c_void_p()
        _check_shell_hresult(get_display_name(item, kind, ctypes.byref(value)))
        try:
            return ctypes.wstring_at(value.value) if value.value else ""
        finally:
            if value.value:
                self._ole32.CoTaskMemFree(value)

    def _target_path(self, item: ctypes.c_void_p) -> str | None:
        """Return the filesystem target exposed by one AppsFolder link."""

        query_interface = _com_method(
            item,
            0,
            ctypes.c_long,
            ctypes.POINTER(_Guid),
            ctypes.POINTER(ctypes.c_void_p),
        )
        shell_item_2 = ctypes.c_void_p()
        interface_id = _Guid.parse(self._IID_SHELL_ITEM_2)
        result = query_interface(
            item,
            ctypes.byref(interface_id),
            ctypes.byref(shell_item_2),
        )
        if result < 0:
            return None
        value = ctypes.c_void_p()
        try:
            get_string = _com_method(
                shell_item_2,
                17,
                ctypes.c_long,
                ctypes.POINTER(_PropertyKey),
                ctypes.POINTER(ctypes.c_void_p),
            )
            result = get_string(
                shell_item_2,
                ctypes.byref(self._PKEY_LINK_TARGET_PARSING_PATH),
                ctypes.byref(value),
            )
            if result < 0 or not value.value:
                return None
            target = ctypes.wstring_at(value.value).strip()
            return target or None
        finally:
            if value.value:
                self._ole32.CoTaskMemFree(value)
            _release_com_interface(shell_item_2)

    def _read_items(self, enumerator: ctypes.c_void_p) -> list[ApplicationEntry]:
        next_item = _com_method(
            enumerator,
            3,
            ctypes.c_long,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_ulong),
        )
        applications: list[ApplicationEntry] = []
        while True:
            item = ctypes.c_void_p()
            fetched = ctypes.c_ulong()
            result = next_item(enumerator, 1, ctypes.byref(item), ctypes.byref(fetched))
            if result == 1 or fetched.value == 0:
                break
            _check_shell_hresult(result)
            try:
                applications.append(
                    ApplicationEntry(
                        name=self._display_name(item, self._SIGDN_NORMALDISPLAY),
                        app_id=self._display_name(
                            item,
                            self._SIGDN_PARENTRELATIVEPARSING,
                        ),
                        target_path=self._target_path(item),
                    )
                )
            finally:
                _release_com_interface(item)
        return applications

    def query(self) -> list[ApplicationEntry]:
        """Return AppsFolder entries from one initialized COM apartment."""

        initialized = self._ole32.CoInitializeEx(
            None,
            self._COINIT_APARTMENTTHREADED,
        )
        if initialized != self._RPC_E_CHANGED_MODE:
            _check_shell_hresult(initialized)
        should_uninitialize = initialized in (0, 1)
        folder = ctypes.c_void_p()
        enumerator = ctypes.c_void_p()
        try:
            shell_item_id = _Guid.parse(self._IID_SHELL_ITEM)
            _check_shell_hresult(
                self._shell32.SHCreateItemFromParsingName(
                    self._APPS_FOLDER,
                    None,
                    ctypes.byref(shell_item_id),
                    ctypes.byref(folder),
                )
            )
            bind_to_handler = _com_method(
                folder,
                3,
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_Guid),
                ctypes.POINTER(_Guid),
                ctypes.POINTER(ctypes.c_void_p),
            )
            handler_id = _Guid.parse(self._BHID_ENUM_ITEMS)
            enumerator_id = _Guid.parse(self._IID_ENUM_SHELL_ITEMS)
            _check_shell_hresult(
                bind_to_handler(
                    folder,
                    None,
                    ctypes.byref(handler_id),
                    ctypes.byref(enumerator_id),
                    ctypes.byref(enumerator),
                )
            )
            return self._read_items(enumerator)
        finally:
            _release_com_interface(enumerator)
            _release_com_interface(folder)
            if should_uninitialize:
                self._ole32.CoUninitialize()


def _open_shell_target(target: str) -> None:
    """Ask the Windows shell to open one target and reject immediate errors."""

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    result = shell32.ShellExecuteW(None, "open", target, None, None, 1)
    result_code = int(result or 0)
    if result_code <= 32:
        raise OSError(
            result_code,
            f"Windows could not open {target!r}",
        )


class WindowsApplicationSource:
    """Discover and run Start-menu applications through Windows Shell."""

    _FOCUS_RETRY_DELAYS_SECONDS = (0.04, 0.09, 0.18)

    def __init__(self, window_desktop: object | None = None) -> None:
        self._window_desktop = window_desktop

    def _existing_window(self, application: ApplicationEntry) -> int | None:
        """Return a confidently matching current window, if one exists."""

        if self._window_desktop is None:
            from commdeck.taskbar_map import WindowsTaskbarDesktop

            self._window_desktop = WindowsTaskbarDesktop()
        from commdeck.taskbar_map import (
            TaskbarButton,
            window_match_score,
        )

        button = TaskbarButton(
            automation_id=application.app_id,
            application_name=application.name,
            is_open=True,
            running_window_count=1,
        )
        try:
            windows = self._window_desktop.top_level_windows()
        except OSError:
            return None
        if not windows:
            return None
        window = max(
            windows,
            key=lambda candidate: window_match_score(button, candidate),
        )
        score = window_match_score(button, window)
        return window.handle if score >= 130 else None

    def applications(self) -> list[ApplicationEntry]:
        """Return the current application inventory exposed by Windows Start."""

        try:
            applications = _NativeApplicationCatalog().query()
        except OSError as native_error:
            try:
                result = _run_powershell(_APPLICATION_QUERY_SCRIPT)
            except (OSError, subprocess.TimeoutExpired) as fallback_error:
                raise OSError(
                    "could not read Windows applications: "
                    f"{native_error}; fallback failed: {fallback_error}"
                ) from fallback_error
            if result.returncode != 0:
                detail = _powershell_error_detail(result.stderr)
                raise OSError(detail or "Windows application query failed")
            output = _decode_powershell_output(result.stdout)
            return list(parse_application_data(output))
        return list(deduplicate_applications(applications))

    def run(
        self,
        application: ApplicationEntry,
    ) -> None:
        """Activate an existing window or run the selected application."""

        existing_window = self._existing_window(application)
        if existing_window is not None:
            for retry_delay in (0.0, *self._FOCUS_RETRY_DELAYS_SECONDS):
                if retry_delay:
                    time.sleep(retry_delay)
                self._window_desktop.focus_window(existing_window)
                if self._window_desktop.foreground_window() == existing_window:
                    return
            raise OSError(
                f"Windows could not focus the existing {application.name} window"
            )

        _open_shell_target(f"shell:AppsFolder\\{application.app_id}")

    def launch(self, application: ApplicationEntry) -> None:
        """Launch the registered identity without reusing an existing window."""

        _open_shell_target(f"shell:AppsFolder\\{application.app_id}")

    @staticmethod
    def executable_path(application: ApplicationEntry) -> str:
        """Return the selected application's existing filesystem target."""

        target_path = application.target_path
        if target_path is None:
            raise OSError(
                f"{application.name} does not expose an executable file location"
            )
        path = Path(target_path)
        if (
            not path.is_file()
            or path.suffix.casefold() not in _APPLICATION_FILE_SUFFIXES
        ):
            raise OSError(
                f"{application.name} does not expose an executable file location"
            )
        return target_path

    def show_in_folder(self, application: ApplicationEntry) -> None:
        """Open the selected application's folder in a new Explorer window."""

        from commdeck.files import WindowsFilesDesktop

        WindowsFilesDesktop().show_in_folder(self.executable_path(application))

    def show_in_new_tab(self, application: ApplicationEntry) -> None:
        """Select the application target in a new Explorer tab when available."""

        from commdeck.files import WindowsFilesDesktop

        WindowsFilesDesktop().show_in_new_tab(self.executable_path(application))


class ApplicationIndex:
    """Refresh the Start-menu application inventory on one worker."""

    def __init__(self, source: ApplicationSource) -> None:
        self._source = source
        self._lock = threading.Lock()
        self._revision = 0
        self._applications: tuple[ApplicationEntry, ...] = ()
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
            name="Application index refresh",
            daemon=True,
        ).start()
        return True

    def _refresh(self) -> None:
        try:
            applications = deduplicate_applications(self._source.applications())
            error = None
        except Exception as scan_error:
            applications = None
            error = str(scan_error)
        with self._lock:
            if applications is not None:
                self._applications = applications
            self._error = error
            self._is_refreshing = False
            self._completed_at = time.monotonic()
            self._revision += 1

    def snapshot(self) -> ApplicationIndexSnapshot:
        """Return cached state without performing Windows work."""

        with self._lock:
            return ApplicationIndexSnapshot(
                revision=self._revision,
                applications=self._applications,
                error=self._error,
                is_refreshing=self._is_refreshing,
                completed_at=self._completed_at,
            )


class ApplicationListPanel:
    """Render a bounded keyboard-selected slice of application matches."""

    _CANVAS_WIDTH = 430
    _ROW_HEIGHT = 28
    _VISIBLE_ROWS = 15

    def __init__(
        self,
        parent: object,
        applications: Sequence[ApplicationEntry],
        *,
        show_header: bool = True,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont
        from tkinter import ttk

        apply_theme(self)
        self._applications = tuple(applications)
        self._matches = tuple(applications)
        self._selected_index = 0
        self._top_index = 0
        self._duplicate_names: set[str] = set()
        self.frame = tk.Frame(
            parent,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        self.range_text = tk.StringVar()
        if show_header:
            header = tk.Frame(self.frame, background=self._BACKGROUND)
            header.pack(fill="x", padx=10, pady=(7, 5))
            tk.Label(
                header,
                text="APPLICATIONS",
                background=self._BACKGROUND,
                foreground=self._ACCENT,
                font=UI_FONT,
            ).pack(side="left")
            tk.Label(
                header,
                textvariable=self.range_text,
                background=self._BACKGROUND,
                foreground=self._ACCENT,
                font=UI_FONT,
            ).pack(side="right")
        result_area = tk.Frame(self.frame, background=self._BACKGROUND)
        result_area.pack(fill="x", padx=10, pady=(0, 9))
        self._canvas = tk.Canvas(
            result_area,
            width=self._CANVAS_WIDTH,
            height=self._ROW_HEIGHT * self._VISIBLE_ROWS,
            background=self._PANEL,
            borderwidth=0,
            highlightbackground=self._BORDER,
            highlightcolor=self._BORDER,
            highlightthickness=1,
            takefocus=False,
        )
        configure_scrollbar_styles(self.frame)
        self._scrollbar = ttk.Scrollbar(
            result_area,
            orient="vertical",
            command=self._handle_scrollbar,
            style="CommDeck.Vertical.TScrollbar",
            takefocus=False,
        )
        self._canvas.pack(side="left", fill="x", expand=True)
        self._scrollbar.pack(side="right", fill="y")
        self._canvas.bind("<MouseWheel>", self._handle_mousewheel)
        self._canvas.bind("<Button-1>", self._handle_click)
        self._name_font = tkfont.Font(family=UI_FONT[0], size=UI_FONT[1])
        self._detail_font = tkfont.Font(family=UI_FONT[0], size=UI_FONT[1])
        self.set_applications(applications)

    @property
    def match_count(self) -> int:
        """Return the number of applications matching the current query."""

        return len(self._matches)

    def set_applications(
        self,
        applications: Sequence[ApplicationEntry],
        query: str = "",
    ) -> None:
        """Replace the source inventory and reset filtering and selection."""

        self._applications = tuple(applications)
        name_counts = Counter(
            normalize_search_text(item.name) for item in self._applications
        )
        self._duplicate_names = {
            name for name, count in name_counts.items() if count > 1
        }
        self.set_query(query)

    def set_query(self, query: str) -> None:
        """Filter applications and highlight the first result."""

        self._matches = filter_applications(self._applications, query)
        self._selected_index = 0
        self._top_index = 0
        self._render()

    def move_selection(self, offset: int) -> ApplicationEntry | None:
        """Move the keyboard selection and keep it in the visible slice."""

        if not self._matches:
            return None
        last_index = len(self._matches) - 1
        self._selected_index = min(
            last_index,
            max(0, self._selected_index + offset),
        )
        if self._selected_index < self._top_index:
            self._top_index = self._selected_index
        visible_end = self._top_index + self._VISIBLE_ROWS
        if self._selected_index >= visible_end:
            self._top_index = self._selected_index - self._VISIBLE_ROWS + 1
        self._render()
        return self.selected_application()

    def selected_application(self) -> ApplicationEntry | None:
        """Return the currently highlighted application, if any."""

        if not self._matches:
            return None
        return self._matches[self._selected_index]

    def _set_top_index(self, requested_index: int) -> None:
        match_count = len(self._matches)
        if not match_count:
            return
        self._top_index = clamp_application_scroll_top(
            requested_index,
            match_count,
            self._VISIBLE_ROWS,
        )
        visible_end = min(
            match_count,
            self._top_index + self._VISIBLE_ROWS,
        )
        if self._selected_index < self._top_index:
            self._selected_index = self._top_index
        elif self._selected_index >= visible_end:
            self._selected_index = visible_end - 1
        self._render()

    def _handle_scrollbar(self, *arguments: str) -> None:
        if not arguments or not self._matches:
            return
        operation = arguments[0]
        if operation == "moveto":
            maximum_top = max(0, len(self._matches) - self._VISIBLE_ROWS)
            target = round(float(arguments[1]) * maximum_top)
        elif operation == "scroll":
            amount = int(arguments[1])
            units = self._VISIBLE_ROWS if arguments[2] == "pages" else 1
            target = self._top_index + amount * units
        else:
            return
        self._set_top_index(target)

    def _handle_mousewheel(self, event: object) -> str:
        delta = int(getattr(event, "delta", 0))
        if delta:
            direction = -1 if delta > 0 else 1
            self._set_top_index(self._top_index + direction * 3)
        return "break"

    def _handle_click(self, event: object) -> str:
        row_index = int(getattr(event, "y", 0)) // self._ROW_HEIGHT
        application_index = self._top_index + row_index
        if 0 <= application_index < len(self._matches):
            self._selected_index = application_index
            self._render()
        return "break"

    def _render(self) -> None:
        self._canvas.delete("all")
        match_count = len(self._matches)
        if not match_count:
            self._scrollbar.set(0.0, 1.0)
            self.range_text.set("0 results")
            self._canvas.create_text(
                10,
                self._ROW_HEIGHT // 2,
                text="No matching applications",
                fill=self._MUTED,
                font=self._name_font,
                anchor="w",
            )
            return

        visible_end = min(
            match_count,
            self._top_index + self._VISIBLE_ROWS,
        )
        self._scrollbar.set(
            *application_scrollbar_range(
                self._top_index,
                match_count,
                self._VISIBLE_ROWS,
            )
        )
        self.range_text.set(
            f"{self._top_index + 1}-{visible_end} of {match_count}"
        )
        for row_index, application_index in enumerate(
            range(self._top_index, visible_end)
        ):
            application = self._matches[application_index]
            row_top = row_index * self._ROW_HEIGHT
            selected = application_index == self._selected_index
            background = (
                self._SELECTION_BACKGROUND if selected else self._PANEL
            )
            foreground = self._SELECTION_TEXT if selected else self._TEXT
            detail_color = self._SELECTION_TEXT if selected else self._MUTED
            self._canvas.create_rectangle(
                0,
                row_top,
                self._CANVAS_WIDTH,
                row_top + self._ROW_HEIGHT,
                fill=background,
                outline=background,
            )
            self._canvas.create_text(
                9,
                row_top + self._ROW_HEIGHT // 2,
                text=normalize_application_display_text(application.name),
                fill=foreground,
                font=self._name_font,
                anchor="w",
                width=(
                    self._CANVAS_WIDTH - 190
                    if normalize_search_text(application.name)
                    in self._duplicate_names
                    else self._CANVAS_WIDTH - 18
                ),
            )
            if normalize_search_text(application.name) in self._duplicate_names:
                self._canvas.create_text(
                    self._CANVAS_WIDTH - 9,
                    row_top + self._ROW_HEIGHT // 2,
                    text=normalize_application_display_text(application.app_id),
                    fill=detail_color,
                    font=self._detail_font,
                    anchor="e",
                )


class ApplicationsPanel:
    """Show the focused Applications-only search and selection window."""

    def __init__(
        self,
        owner: object,
        desktop: ApplicationsDesktop,
        applications: tuple[ApplicationEntry, ...],
        *,
        loading: bool,
        error: str | None,
        on_run: Callable[[ApplicationEntry], None],
        on_show_in_folder: Callable[[ApplicationEntry], None],
        on_show_in_new_tab: Callable[[ApplicationEntry], None],
        on_refresh_requested: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self._applications = applications
        self._loading = loading
        self._error = error
        self._on_run = on_run
        self._on_show_in_folder = on_show_in_folder
        self._on_show_in_new_tab = on_show_in_new_tab
        self._on_refresh_requested = on_refresh_requested
        self._on_close = on_close
        self._closed = False
        self._previous_foreground_window = desktop.foreground_window()

        self.window = tk.Toplevel(owner)
        self.window.title("CommDeck - Applications")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", self._handle_escape)
        self.window.bind("<F5>", self._handle_refresh)
        self.window.bind("<Shift-Return>", self._handle_show_in_folder)
        self.window.bind("<Control-Return>", self._handle_show_in_new_tab)

        body = tk.Frame(
            self.window,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.pack()
        self.panel = ApplicationListPanel(
            body,
            applications,
            show_header=False,
        )

        header = tk.Frame(body, background=self._BACKGROUND)
        header.pack(fill="x", padx=14, pady=(11, 6))
        tk.Label(
            header,
            text="APPLICATIONS",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")
        tk.Label(
            header,
            textvariable=self.panel.range_text,
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="right")

        entry_frame = tk.Frame(
            body,
            background=self._PANEL,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        entry_frame.pack(fill="x", padx=14)
        self._entry_text = tk.StringVar()
        self.entry = tk.Entry(
            entry_frame,
            textvariable=self._entry_text,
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
        self.entry.bind("<Shift-Return>", self._handle_show_in_folder)
        self.entry.bind("<Control-Return>", self._handle_show_in_new_tab)
        self.entry.bind("<Up>", self._handle_up)
        self.entry.bind("<Down>", self._handle_down)
        self._entry_text.trace_add("write", self._handle_entry_changed)

        self.panel.frame.pack(fill="x", padx=14, pady=(8, 0))
        self.status = tk.StringVar()
        create_command_text(
            body,
            textvariable=self.status,
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(6, 11))
        self._update_status()

        self.window.update_idletasks()
        cursor_x, cursor_y = desktop.cursor_position()
        screen = desktop.screen_bounds_at(cursor_x, cursor_y)
        x_position, y_position = calculate_application_position(
            body.winfo_reqwidth(),
            body.winfo_reqheight(),
            screen,
        )
        self.window.geometry(
            f"{body.winfo_reqwidth()}x{body.winfo_reqheight()}"
            f"+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.after_idle(self._take_focus)

    @property
    def is_open(self) -> bool:
        """Return whether the panel window remains available."""

        return not self._closed

    def _handle_entry_changed(self, *_trace_arguments: object) -> None:
        self.panel.set_query(self.entry.get())
        self._update_status()

    def _update_status(self) -> None:
        if self._loading and not self._applications:
            self.status.set("Applications loading in background")
        elif self._error and not self._applications:
            self.status.set(f"Application scan failed · {self._error}")
        elif self.panel.match_count == 0:
            self.status.set("No matching applications · Esc clears search")
        else:
            self.status.set(
                "↑↓ select · Enter run · Shift+Enter folder · Ctrl+Enter new tab"
            )

    def _handle_up(self, _event: object) -> str:
        self.panel.move_selection(-1)
        return "break"

    def _handle_down(self, _event: object) -> str:
        self.panel.move_selection(1)
        return "break"

    def _handle_submit(self, _event: object) -> str:
        application = self.panel.selected_application()
        if application is None:
            self._update_status()
            return "break"
        self._on_run(application)
        self.close(restore_focus=False)
        return "break"

    def _handle_show_in_folder(self, _event: object) -> str:
        application = self.panel.selected_application()
        if application is None:
            self._update_status()
            return "break"
        self._on_show_in_folder(application)
        self.close(restore_focus=False)
        return "break"

    def _handle_show_in_new_tab(self, _event: object) -> str:
        application = self.panel.selected_application()
        if application is None:
            self._update_status()
            return "break"
        self._on_show_in_new_tab(application)
        self.close(restore_focus=False)
        return "break"

    def _handle_escape(self, _event: object) -> str:
        if self.entry.get():
            self.entry.delete(0, "end")
        else:
            self.close()
        return "break"

    def _handle_refresh(self, _event: object) -> str:
        self._loading = True
        self._on_refresh_requested()
        self.status.set("Applications refreshing in background")
        self.entry.focus_force()
        return "break"

    def update_applications(
        self,
        applications: tuple[ApplicationEntry, ...],
        *,
        error: str | None = None,
        announce: bool = False,
    ) -> None:
        """Update the visible list from a completed background scan."""

        if self._closed:
            return
        self._applications = applications
        self._loading = False
        self._error = error
        self.panel.set_applications(applications, self.entry.get())
        if error is not None:
            self.status.set(f"Application refresh failed · {error}")
        elif announce:
            self.status.set(
                "Applications refreshed · ↑↓ select · Enter run · "
                "Shift+Enter folder · Ctrl+Enter new tab"
            )
        else:
            self._update_status()

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.window.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.window.winfo_id())
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.entry.icursor("end")
        self.entry.focus_force()
        if (
            attempt < 4
            and (
                not self._desktop.window_is_foreground(self.window.winfo_id())
                or self.window.focus_get() != self.entry
            )
        ):
            retry_delays = (40, 90, 180, 320)
            self.window.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def focus_input(self) -> None:
        """Bring Applications forward and place the caret in its search entry."""

        self.entry.icursor("end")
        self._take_focus()

    def close(self, *, restore_focus: bool = True) -> None:
        """Close the panel and optionally restore the previous application."""

        if self._closed:
            return
        self._closed = True
        self.window.withdraw()
        self.window.destroy()
        if restore_focus and self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)
        self._on_close()


class ApplicationsRunner:
    """Own a directly runnable panel and its background inventory."""

    _POLL_MS = 30

    def __init__(
        self,
        desktop: ApplicationsDesktop,
        source: WindowsApplicationSource,
    ) -> None:
        import tkinter as tk

        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        self._source = source
        self._index = ApplicationIndex(source)
        self._revision = -1
        self._manual_refresh_pending = False

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._report_callback_exception
        self.window: ApplicationsPanel | None = None

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "Applications Panel Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )
        if self.window is not None:
            self.window.close()

    def _request_refresh(self) -> None:
        if self._index.request_refresh():
            self._manual_refresh_pending = True
            self.root.after(0, self._poll_index)

    def _poll_index(self) -> None:
        snapshot = self._index.snapshot()
        if snapshot.revision != self._revision:
            self._revision = snapshot.revision
            if self.window is not None:
                self.window.update_applications(
                    snapshot.applications,
                    error=snapshot.error,
                    announce=self._manual_refresh_pending,
                )
            self._manual_refresh_pending = False
        if snapshot.is_refreshing:
            self.root.after(self._POLL_MS, self._poll_index)

    def run(self) -> None:
        """Show immediately, populate asynchronously, and run until close."""

        self._index.request_refresh()
        snapshot = self._index.snapshot()
        self._revision = snapshot.revision
        self.window = ApplicationsPanel(
            self.root,
            self._desktop,
            snapshot.applications,
            loading=snapshot.is_refreshing,
            error=snapshot.error,
            on_run=self._source.run,
            on_show_in_folder=self._source.show_in_folder,
            on_show_in_new_tab=self._source.show_in_new_tab,
            on_refresh_requested=self._request_refresh,
            on_close=self.root.destroy,
        )
        self.root.after(0, self._poll_index)
        self.root.mainloop()


def main() -> int:
    """Run Applications panel as a standalone transient utility."""

    try:
        from commdeck.deck import WindowsDeckDesktop

        ApplicationsRunner(
            WindowsDeckDesktop(),
            WindowsApplicationSource(),
        ).run()
        return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Applications panel error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
