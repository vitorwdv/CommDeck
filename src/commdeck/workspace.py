"""Save and restore applications across Windows displays.

Workspace offers Load Saved, Open Config File, and Save Current. Use Up/Down
and Enter, click or double-click, or press L, O, or S. Escape closes. Loading
reuses open windows, starts an application only when no matching instance is
open, and maximizes each reused or started window on its saved display. It does
not recreate additional saved windows for an application that is already
running. Loading waits up to 60 seconds in total for newly launched applications
to expose their windows, finishing sooner when all are found. WindowsApps
package updates do not change application identity: matching keeps the package family, publisher,
and relative executable path while ignoring its versioned install directory.
If every application is already open, loading does not wait or launch copies.
A missing display falls back to the primary display.

The ignored ``state/workspace.json`` stores application names, executable paths,
registered application IDs, display devices, and the save time. These values
can reveal private paths and installed applications. Exact window geometry is
not saved. Load only trusted snapshots: their paths and IDs are used to launch
applications. It does not store window titles, documents, browser tabs,
keyboard input, or screen contents. Applications remain responsible for
restoring their own documents or sessions. Windows Terminal and Windows
PowerShell (powershell.exe) are excluded because they may host Flight;
PowerShell 7 (pwsh.exe) is not excluded. Appearance comes from
``state/config/themes.toml``.

Open Workspace with ``WS`` or run
``uv run --locked python scripts/run_workspace.py`` on Windows.
Add ``--load-only`` to restore once without opening the panel, returning a
nonzero exit status if the snapshot cannot be loaded. Unavailable individual
applications do not abort restoration. Flight uses this mode when WSSTARTUP
is on; that persistent choice lives in ``state/config/workspace.toml`` and
does not change the snapshot or the Windows sign-in startup setting.

The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, Queue
from typing import Protocol

from commdeck.configuration import state_directory
from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    create_command_text,
)


_SNAPSHOT_VERSION = 2
_SW_SHOWMAXIMIZED = 3
_IGNORED_EXECUTABLE_NAMES = frozenset(
    {"powershell.exe", "windowsterminal.exe"}
)
_SHARED_HOST_EXECUTABLE_NAMES = frozenset({"msedge.exe"})


@dataclass(frozen=True, slots=True)
class Bounds:
    """Describe a rectangle in virtual-screen coordinates."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        """Return the non-negative rectangle width."""

        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        """Return the non-negative rectangle height."""

        return max(0, self.bottom - self.top)


@dataclass(frozen=True, slots=True)
class Display:
    """Describe one Windows display and its usable work area."""

    device: str
    work_area: Bounds
    is_primary: bool = False


@dataclass(frozen=True, slots=True)
class WorkspaceWindow:
    """Describe one application's identity and saved display."""

    application: str
    executable: str
    display_device: str
    application_id: str | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    """Describe the complete saved workspace."""

    saved_at: datetime
    windows: tuple[WorkspaceWindow, ...]


@dataclass(frozen=True, slots=True)
class LiveWindow:
    """Describe one currently available window during restoration."""

    handle: int
    process_id: int
    executable: str
    title: str = ""


@dataclass(frozen=True, slots=True)
class SaveResult:
    """Summarize one completed workspace capture."""

    saved_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class LoadResult:
    """Summarize one completed workspace restoration."""

    restored_count: int
    started_count: int
    missing_count: int


class WorkspaceDesktop(Protocol):
    """Describe desktop operations used by the workspace manager and UI."""

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the pointer position in virtual-screen coordinates."""

    def screen_at(self, x_position: int, y_position: int) -> Bounds:
        """Return the usable monitor bounds containing one point."""

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle, if available."""

    def focus_window(self, window_handle: int) -> None:
        """Bring one native window to the foreground."""

    def window_is_foreground(self, window_handle: int) -> bool:
        """Return whether a native window owns the foreground."""

    def keep_window_topmost(self, window_handle: int) -> None:
        """Keep a native window above ordinary windows."""

    def capture_windows(
        self,
        excluded_process_id: int,
    ) -> tuple[tuple[WorkspaceWindow, ...], int]:
        """Return persistable windows and the count that could not be read."""

    def live_windows(self, excluded_process_id: int) -> list[LiveWindow]:
        """Return current persistable top-level windows."""

    def displays(self) -> list[Display]:
        """Return currently connected displays."""

    def place_window(
        self,
        window_handle: int,
        placement: WorkspaceWindow,
        displays: Sequence[Display],
    ) -> None:
        """Move and maximize one live window on its saved display."""


class ApplicationStarter(Protocol):
    """Describe executable running used during restoration."""

    def run(self, placement: WorkspaceWindow) -> None:
        """Run one saved application without waiting for it to exit."""


def _normalized_executable(executable: str) -> str:
    """Compare executable locations across WindowsApps package updates."""

    normalized = os.path.normcase(os.path.normpath(executable.strip()))
    parts = Path(normalized).parts
    for index, part in enumerate(parts):
        if index == 0 or parts[index - 1].casefold() != "windowsapps":
            continue
        package_parts = part.rsplit("_", 4)
        if len(package_parts) != 5:
            continue
        _name, version, architecture, _resource, _publisher = package_parts
        if (
            len(version.split(".")) != 4
            or not all(component.isdecimal() for component in version.split("."))
            or architecture not in {"x86", "x64", "arm", "arm64", "neutral"}
        ):
            continue
        family = _package_family_from_path(Path(part))
        if family and index + 1 < len(parts):
            relative = str(Path(*parts[index + 1:]))
            return f"windowsapps:{family}\\{relative}".casefold()
    return normalized


def calculate_workspace_position(
    window_width: int,
    window_height: int,
    screen: Bounds,
) -> tuple[int, int]:
    """Center WS horizontally with its top 48 pixels inside the usable work area."""

    horizontal_space = max(0, screen.width - window_width)
    vertical_space = max(0, screen.height - window_height)
    return (
        screen.left + horizontal_space // 2,
        screen.top + min(vertical_space, max(0, PANEL_TOP_MARGIN)),
    )


def move_workspace_selection(current_index: int, amount: int) -> int:
    """Move between the three workspace actions without wrapping."""

    return min(2, max(0, current_index + amount))


def workspace_action_for_keysym(keysym: str) -> str | None:
    """Return the workspace action selected by a direct keyboard shortcut."""

    return {
        "l": "load",
        "o": "open",
        "s": "save",
    }.get(keysym.casefold())


def open_workspace_file(path: Path) -> None:
    """Open the saved workspace JSON in its Windows-associated application."""

    if not path.is_file():
        raise OSError("no workspace has been saved yet")
    os.startfile(str(path))


def choose_display(
    placement: WorkspaceWindow,
    displays: Sequence[Display],
) -> Display:
    """Choose the saved display when present, otherwise the primary display."""

    if not displays:
        raise OSError("Windows did not report any connected displays")
    saved_device = placement.display_device.casefold()
    for display in displays:
        if display.device.casefold() == saved_device:
            return display

    return next(
        (display for display in displays if display.is_primary),
        displays[0],
    )


def match_workspace_windows(
    saved_windows: Sequence[WorkspaceWindow],
    live_windows: Iterable[LiveWindow],
) -> tuple[tuple[tuple[WorkspaceWindow, LiveWindow], ...], tuple[WorkspaceWindow, ...]]:
    """Pair saved windows with distinct live windows having the same executable."""

    available: dict[str, list[LiveWindow]] = defaultdict(list)
    for live_window in live_windows:
        available[_normalized_executable(live_window.executable)].append(live_window)

    matches: list[tuple[WorkspaceWindow, LiveWindow]] = []
    missing: list[WorkspaceWindow] = []
    for saved_window in saved_windows:
        candidates = available[_normalized_executable(saved_window.executable)]
        candidate_index = next(
            (
                index
                for index, candidate in enumerate(candidates)
                if _live_window_matches_application(saved_window, candidate)
            ),
            None,
        )
        if candidate_index is None:
            missing.append(saved_window)
            continue
        candidate = candidates.pop(candidate_index)
        matches.append((saved_window, candidate))
    return tuple(matches), tuple(missing)


def _live_window_matches_application(
    saved_window: WorkspaceWindow,
    live_window: LiveWindow,
) -> bool:
    """Return whether a live window belongs to one saved application."""

    if _normalized_executable(saved_window.executable) != _normalized_executable(
        live_window.executable
    ):
        return False
    executable_name = Path(saved_window.executable).name.casefold()
    if executable_name not in _SHARED_HOST_EXECUTABLE_NAMES:
        return True
    saved_identity = _window_identity(saved_window.application)
    executable_identity = _window_identity(Path(saved_window.executable).stem)
    return (
        not saved_identity
        or saved_identity == executable_identity
        or saved_identity in _window_identity(live_window.title)
    )


def _workspace_application_key(placement: WorkspaceWindow) -> tuple[str, str]:
    """Return the identity used to prevent duplicate application launches."""

    executable = _normalized_executable(placement.executable)
    if (
        Path(placement.executable).name.casefold()
        not in _SHARED_HOST_EXECUTABLE_NAMES
    ):
        return executable, ""
    identity = placement.application_id or placement.application
    return executable, _window_identity(identity)


def _is_ignored_workspace_executable(executable: str) -> bool:
    """Return whether Workspace must omit an application executable."""

    return Path(executable).name.casefold() in _IGNORED_EXECUTABLE_NAMES


def _window_identity(value: str) -> str:
    """Return an alphanumeric identity for transient window matching."""

    from commdeck.taskbar_map import parse_taskbar_button_label

    application_name, _is_open, _window_count = parse_taskbar_button_label(
        value
    )
    return "".join(
        character
        for character in application_name.casefold()
        if character.isalnum()
    )


def serialize_snapshot(snapshot: WorkspaceSnapshot) -> str:
    """Return stable, human-readable JSON for one workspace snapshot."""

    data = {
        "version": _SNAPSHOT_VERSION,
        "saved_at": snapshot.saved_at.astimezone(UTC)
        .isoformat()
        .replace("+00:00", "Z"),
        "windows": [
            {
                "application": item.application,
                "executable": item.executable,
                "display_device": item.display_device,
                "application_id": item.application_id,
            }
            for item in snapshot.windows
        ],
    }
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def parse_snapshot(serialized_data: str) -> WorkspaceSnapshot:
    """Parse and validate a workspace JSON document."""

    try:
        data = json.loads(serialized_data)
    except json.JSONDecodeError as error:
        raise OSError("saved workspace is not valid JSON") from error
    if not isinstance(data, dict) or data.get("version") not in {
        1,
        _SNAPSHOT_VERSION,
    }:
        raise OSError("saved workspace has an unsupported version")
    raw_windows = data.get("windows")
    if not isinstance(raw_windows, list):
        raise OSError("saved workspace windows must be a list")
    try:
        saved_at_text = str(data["saved_at"]).replace("Z", "+00:00")
        saved_at = datetime.fromisoformat(saved_at_text)
    except (KeyError, ValueError) as error:
        raise OSError("saved workspace timestamp is invalid") from error
    if saved_at.tzinfo is None:
        raise OSError("saved workspace timestamp must include a timezone")

    windows: list[WorkspaceWindow] = []
    for raw_window in raw_windows:
        if not isinstance(raw_window, dict):
            raise OSError("saved workspace contains an invalid window")
        try:
            application = str(raw_window["application"]).strip()
            executable = str(raw_window["executable"]).strip()
            display_device = str(raw_window["display_device"]).strip()
            application_id = str(raw_window.get("application_id") or "").strip()
        except KeyError as error:
            raise OSError("saved workspace window is missing a field") from error
        if not application or not executable or not display_device:
            raise OSError("saved workspace window has an empty identity")
        windows.append(
            WorkspaceWindow(
                application=application,
                executable=executable,
                display_device=display_device,
                application_id=application_id or None,
            )
        )
    return WorkspaceSnapshot(saved_at.astimezone(UTC), tuple(windows))


def default_workspace_path() -> Path:
    """Return the ignored project-local path for the saved workspace."""

    return state_directory() / "workspace.json"


class WorkspaceStore:
    """Persist one workspace snapshot with atomic replacement."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> WorkspaceSnapshot | None:
        """Return the saved snapshot, or None when it does not exist."""

        try:
            data = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise OSError(f"could not read saved workspace: {error}") from error
        return parse_snapshot(data)

    def save(self, snapshot: WorkspaceSnapshot) -> None:
        """Atomically replace the saved snapshot."""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            temporary_path.write_text(serialize_snapshot(snapshot), encoding="utf-8")
            temporary_path.replace(self.path)
        except OSError as error:
            raise OSError(f"could not save workspace: {error}") from error


class SubprocessApplicationStarter:
    """Run saved desktop applications by registered ID or executable path."""

    def run(self, placement: WorkspaceWindow) -> None:
        """Start one GUI application without waiting for it."""

        if placement.application_id is not None:
            _run_apps_folder_id(placement.application_id)
            return
        executable_path = Path(placement.executable)
        try:
            subprocess.Popen(
                [str(executable_path)],
                cwd=str(executable_path.parent),
            )
            return
        except OSError as direct_error:
            packaged_id = _packaged_application_id(executable_path)
            if packaged_id is None:
                raise direct_error
        _run_apps_folder_id(packaged_id)


def _run_apps_folder_id(application_id: str) -> None:
    """Run one registered application through the AppsFolder namespace."""

    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    subprocess.Popen(
        [
            str(system_root / "explorer.exe"),
            f"shell:AppsFolder\\{application_id}",
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _package_family_from_path(executable_path: Path) -> str | None:
    """Return a package family name encoded in a WindowsApps path."""

    for part in executable_path.parts:
        package_parts = part.rsplit("_", 4)
        if len(package_parts) != 5:
            continue
        package_name, version, architecture, _resource_id, publisher_id = (
            package_parts
        )
        if package_name and version and architecture and publisher_id:
            return f"{package_name}_{publisher_id}"
    return None


def _packaged_application_id(executable_path: Path) -> str | None:
    """Find the registered Start application ID for a packaged executable."""

    family = _package_family_from_path(executable_path)
    if family is None:
        return None
    from commdeck.applications import WindowsApplicationSource

    candidates = [
        application.app_id
        for application in WindowsApplicationSource().applications()
        if application.app_id.casefold().startswith(f"{family.casefold()}!")
    ]
    return candidates[0] if len(candidates) == 1 else None


class WorkspaceManager:
    """Coordinate capture, persistence, running, and placement."""

    _RESTORE_TIMEOUT_SECONDS = 60.0
    _RESTORE_POLL_SECONDS = 0.2
    _PLACEMENT_SETTLE_SECONDS = 1.0

    def __init__(
        self,
        desktop: WorkspaceDesktop,
        store: WorkspaceStore,
        starter: ApplicationStarter,
        *,
        process_id: int | None = None,
    ) -> None:
        self._desktop = desktop
        self._store = store
        self._starter = starter
        self._process_id = process_id if process_id is not None else os.getpid()

    def save_current(self) -> SaveResult:
        """Capture ordinary windows and replace the saved workspace."""

        windows, skipped_count = self._desktop.capture_windows(self._process_id)
        windows = tuple(
            window
            for window in windows
            if not _is_ignored_workspace_executable(window.executable)
        )
        snapshot = WorkspaceSnapshot(datetime.now(UTC), windows)
        self._store.save(snapshot)
        return SaveResult(len(windows), skipped_count)

    def load_saved(self) -> LoadResult:
        """Run missing programs, wait up to a minute, and restore their windows."""

        snapshot = self._store.load()
        if snapshot is None:
            raise OSError("no workspace has been saved yet")

        saved_windows = tuple(
            placement
            for placement in snapshot.windows
            if not _is_ignored_workspace_executable(placement.executable)
        )
        live_windows = self._desktop.live_windows(self._process_id)
        _matches, missing = match_workspace_windows(saved_windows, live_windows)
        started_count = 0
        started_placements: set[WorkspaceWindow] = set()
        live_applications = tuple(live_windows)
        started_applications: dict[tuple[str, str], WorkspaceWindow] = {}
        for placement in missing:
            application_key = _workspace_application_key(placement)
            if application_key in started_applications or any(
                _live_window_matches_application(placement, live_window)
                for live_window in live_applications
            ):
                continue
            try:
                self._starter.run(placement)
                started_count += 1
                started_placements.add(placement)
                started_applications[application_key] = placement
            except (OSError, subprocess.SubprocessError):
                pass

        deadline = time.monotonic() + self._RESTORE_TIMEOUT_SECONDS
        while started_applications and time.monotonic() < deadline:
            time.sleep(self._RESTORE_POLL_SECONDS)
            live_windows = self._desktop.live_windows(self._process_id)
            _matches, missing = match_workspace_windows(saved_windows, live_windows)
            if all(
                any(
                    _live_window_matches_application(placement, live_window)
                    for live_window in live_windows
                )
                for placement in started_applications.values()
            ):
                break

        matches, missing = match_workspace_windows(saved_windows, live_windows)
        displays = self._desktop.displays()
        restored_count = 0
        for placement, live_window in matches:
            try:
                self._desktop.place_window(live_window.handle, placement, displays)
                restored_count += 1
            except OSError:
                pass
        if started_placements:
            time.sleep(self._PLACEMENT_SETTLE_SECONDS)
            live_windows = self._desktop.live_windows(self._process_id)
            settled_matches, missing = match_workspace_windows(
                saved_windows,
                live_windows,
            )
            for placement, live_window in settled_matches:
                if placement not in started_placements:
                    continue
                try:
                    self._desktop.place_window(
                        live_window.handle,
                        placement,
                        displays,
                    )
                except OSError:
                    pass
        return LoadResult(restored_count, started_count, len(missing))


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


class WindowPlacement(ctypes.Structure):
    """Win32 WINDOWPLACEMENT structure."""

    _fields_ = [
        ("length", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("show_command", ctypes.c_uint32),
        ("minimum_position", Point),
        ("maximum_position", Point),
        ("normal_position", Rect),
        ("device", Rect),
    ]


class MonitorInfoEx(ctypes.Structure):
    """Win32 MONITORINFOEXW structure."""

    _fields_ = [
        ("size", ctypes.c_uint32),
        ("monitor", Rect),
        ("work_area", Rect),
        ("flags", ctypes.c_uint32),
        ("device", ctypes.c_wchar * 32),
    ]


class WindowsWorkspaceDesktop:
    """Capture and place desktop windows through narrow Win32 calls."""

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _GWL_EXSTYLE = -20
    _GW_OWNER = 4
    _WS_EX_APPWINDOW = 0x00040000
    _WS_EX_TOOLWINDOW = 0x00000080
    _DWMWA_CLOAKED = 14
    _MONITOR_DEFAULTTONEAREST = 2
    _MONITORINFOF_PRIMARY = 1
    _SW_RESTORE = 9
    _GA_ROOT = 2
    _HWND_TOPMOST = -1
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_NOACTIVATE = 0x0010
    _SWP_SHOWWINDOW = 0x0040

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Workspace currently supports Windows only")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        self._user32.SetProcessDPIAware.restype = ctypes.c_bool
        if hasattr(self._user32, "SetProcessDpiAwarenessContext"):
            self._user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self._user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(Point)]
        self._user32.GetCursorPos.restype = ctypes.c_bool
        self._user32.MonitorFromPoint.argtypes = [Point, ctypes.c_uint32]
        self._user32.MonitorFromPoint.restype = ctypes.c_void_p
        self._user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._user32.MonitorFromWindow.restype = ctypes.c_void_p
        self._user32.GetMonitorInfoW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(MonitorInfoEx),
        ]
        self._user32.GetMonitorInfoW.restype = ctypes.c_bool
        self._user32.EnumDisplayMonitors.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        self._user32.EnumDisplayMonitors.restype = ctypes.c_bool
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
        self._user32.GetWindowPlacement.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(WindowPlacement),
        ]
        self._user32.GetWindowPlacement.restype = ctypes.c_bool
        self._user32.SetWindowPlacement.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(WindowPlacement),
        ]
        self._user32.SetWindowPlacement.restype = ctypes.c_bool
        self._user32.GetForegroundWindow.restype = ctypes.c_void_p
        self._user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self._user32.GetAncestor.restype = ctypes.c_void_p
        self._user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self._user32.SetForegroundWindow.restype = ctypes.c_bool
        self._user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        self._user32.BringWindowToTop.restype = ctypes.c_bool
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
        self._user32.ShowWindowAsync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._user32.ShowWindowAsync.restype = ctypes.c_bool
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
        set_context = getattr(
            self._user32,
            "SetProcessDpiAwarenessContext",
            None,
        )
        if set_context is None or not set_context(ctypes.c_void_p(-4)):
            self._user32.SetProcessDPIAware()

    def cursor_position(self) -> tuple[int, int]:
        point = Point()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def _display_for_handle(self, monitor_handle: int) -> Display:
        info = MonitorInfoEx()
        info.size = ctypes.sizeof(MonitorInfoEx)
        if not self._user32.GetMonitorInfoW(monitor_handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        area = info.work_area
        return Display(
            info.device,
            Bounds(area.left, area.top, area.right, area.bottom),
            bool(info.flags & self._MONITORINFOF_PRIMARY),
        )

    def screen_at(self, x_position: int, y_position: int) -> Bounds:
        monitor = self._user32.MonitorFromPoint(
            Point(x_position, y_position),
            self._MONITOR_DEFAULTTONEAREST,
        )
        if not monitor:
            raise ctypes.WinError(ctypes.get_last_error())
        return self._display_for_handle(monitor).work_area

    def foreground_window(self) -> int | None:
        handle = self._user32.GetForegroundWindow()
        return int(handle) if handle else None

    def focus_window(self, window_handle: int) -> None:
        root_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_handle:
            window_handle = int(root_handle)
        self._user32.BringWindowToTop(window_handle)
        self._user32.SetForegroundWindow(window_handle)

    def window_is_foreground(self, window_handle: int) -> bool:
        root_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_handle:
            window_handle = int(root_handle)
        foreground_handle = self._user32.GetForegroundWindow()
        return bool(foreground_handle) and int(foreground_handle) == window_handle

    def keep_window_topmost(self, window_handle: int) -> None:
        root_handle = self._user32.GetAncestor(window_handle, self._GA_ROOT)
        if root_handle:
            window_handle = int(root_handle)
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

    def _is_cloaked(self, handle: int) -> bool:
        cloaked = ctypes.c_uint32()
        result = self._dwmapi.DwmGetWindowAttribute(
            handle,
            self._DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return result == 0 and bool(cloaked.value)

    def _executable(self, process_id: int) -> str:
        process = self._kernel32.OpenProcess(
            self._PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            process_id,
        )
        if not process:
            return ""
        try:
            size = ctypes.c_uint32(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not self._kernel32.QueryFullProcessImageNameW(
                process,
                0,
                buffer,
                ctypes.byref(size),
            ):
                return ""
            return buffer.value
        finally:
            self._kernel32.CloseHandle(process)

    def _window_handles(
        self,
        excluded_process_id: int,
    ) -> tuple[list[tuple[int, int, str, str]], int]:
        windows: list[tuple[int, int, str, str]] = []
        skipped = 0
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )

        def collect(handle: int, _parameter: int) -> bool:
            nonlocal skipped
            if not self._user32.IsWindowVisible(handle) or self._is_cloaked(handle):
                return True
            style = self._user32.GetWindowLongPtrW(handle, self._GWL_EXSTYLE)
            has_owner = bool(self._user32.GetWindow(handle, self._GW_OWNER))
            is_app = bool(style & self._WS_EX_APPWINDOW)
            if (
                style & self._WS_EX_TOOLWINDOW
                and not is_app
                or has_owner
                and not is_app
            ):
                return True
            title_length = self._user32.GetWindowTextLengthW(handle)
            if title_length <= 0:
                return True
            title_buffer = ctypes.create_unicode_buffer(title_length + 1)
            self._user32.GetWindowTextW(
                handle,
                title_buffer,
                len(title_buffer),
            )
            title = title_buffer.value.strip()
            if not title:
                return True
            process_id = ctypes.c_uint32()
            self._user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
            if process_id.value == excluded_process_id:
                return True
            executable = self._executable(process_id.value)
            if not executable:
                skipped += 1
                return True
            windows.append(
                (int(handle), process_id.value, executable, title)
            )
            return True

        callback = callback_type(collect)
        if not self._user32.EnumWindows(callback, None):
            error_code = ctypes.get_last_error()
            if error_code:
                raise ctypes.WinError(error_code)
        return windows, skipped

    def capture_windows(
        self,
        excluded_process_id: int,
    ) -> tuple[tuple[WorkspaceWindow, ...], int]:
        handles, skipped = self._window_handles(excluded_process_id)
        identities = self._taskbar_identities()
        windows: list[WorkspaceWindow] = []
        for handle, _process_id, executable, _title in handles:
            monitor = self._user32.MonitorFromWindow(
                handle,
                self._MONITOR_DEFAULTTONEAREST,
            )
            if not monitor:
                skipped += 1
                continue
            display = self._display_for_handle(monitor)
            application, application_id = identities.get(
                handle,
                (Path(executable).stem, None),
            )
            windows.append(
                WorkspaceWindow(
                    application=application,
                    executable=executable,
                    display_device=display.device,
                    application_id=application_id,
                )
            )
        return tuple(windows), skipped

    @staticmethod
    def _taskbar_identities() -> dict[int, tuple[str, str]]:
        """Return live window handles mapped to registered launch identities."""

        from commdeck.taskbar_map import (
            WindowsTaskbarDesktop,
            build_taskbar_entries,
        )

        try:
            desktop = WindowsTaskbarDesktop()
            entries = build_taskbar_entries(
                desktop.taskbar_buttons(),
                desktop.top_level_windows(),
            )
        except OSError:
            return {}
        identities: dict[int, tuple[str, str]] = {}
        for entry in entries:
            application_id = entry.button.automation_id
            if application_id.casefold().startswith("appid:"):
                application_id = application_id.split(":", 1)[1].strip()
            if not application_id:
                continue
            for window in entry.windows:
                identities[window.handle] = (
                    entry.button.application_name,
                    application_id,
                )
        return identities

    def live_windows(self, excluded_process_id: int) -> list[LiveWindow]:
        handles, _skipped = self._window_handles(excluded_process_id)
        return [
            LiveWindow(handle, process_id, executable, title)
            for handle, process_id, executable, title in handles
        ]

    def displays(self) -> list[Display]:
        displays: list[Display] = []
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(Rect),
            ctypes.c_void_p,
        )

        def collect(
            monitor: int,
            _device_context: int,
            _rect: object,
            _parameter: int,
        ) -> bool:
            displays.append(self._display_for_handle(monitor))
            return True

        callback = callback_type(collect)
        if not self._user32.EnumDisplayMonitors(None, None, callback, None):
            raise ctypes.WinError(ctypes.get_last_error())
        return displays

    def place_window(
        self,
        window_handle: int,
        placement: WorkspaceWindow,
        displays: Sequence[Display],
    ) -> None:
        target_display = choose_display(placement, displays)
        bounds = target_display.work_area
        native = WindowPlacement()
        native.length = ctypes.sizeof(WindowPlacement)
        if not self._user32.GetWindowPlacement(
            window_handle,
            ctypes.byref(native),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        native.show_command = _SW_SHOWMAXIMIZED
        native.normal_position = Rect(
            bounds.left,
            bounds.top,
            bounds.right,
            bounds.bottom,
        )
        if not self._user32.SetWindowPlacement(
            window_handle,
            ctypes.byref(native),
        ):
            raise ctypes.WinError(ctypes.get_last_error())


class WorkspacePanel:
    """Display the compact keyboard-first workspace controls."""

    _ROW_HEIGHT = 42
    _CANVAS_WIDTH = 500

    def __init__(
        self,
        root: object,
        desktop: WorkspaceDesktop,
        snapshot: WorkspaceSnapshot | None,
        on_load: Callable[[], None],
        on_open: Callable[[], None],
        on_save: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        import tkinter as tk

        apply_theme(self)
        self._desktop = desktop
        self._on_load = on_load
        self._on_open = on_open
        self._on_save = on_save
        self._on_close = on_close
        self._closed = False
        self._busy = False
        self._snapshot = snapshot
        self._selected_index = 0
        self._previous_foreground = desktop.foreground_window()
        self.window = tk.Toplevel(root)
        self.window.title("CommDeck - Workspace")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        body = tk.Frame(
            self.window,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.pack()
        tk.Label(
            body,
            text="WORKSPACE",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x", padx=15, pady=(11, 7))

        self._canvas = tk.Canvas(
            body,
            width=self._CANVAS_WIDTH,
            height=self._ROW_HEIGHT * 3,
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

        self.status = tk.StringVar(
            value="L/O/S run  ·  ↑↓ select  ·  Enter run  ·  Esc close"
        )
        create_command_text(
            body,
            textvariable=self.status,
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(7, 11))

        for key, handler in (
            ("<Up>", self._handle_up),
            ("<Down>", self._handle_down),
            ("<Home>", self._handle_home),
            ("<End>", self._handle_end),
            ("<Return>", self._handle_run),
            ("<KP_Enter>", self._handle_run),
            ("<Escape>", self._handle_close),
        ):
            self.window.bind(key, handler)
        self.window.bind("<KeyPress>", self._handle_action_key)

        self._draw_actions()
        self.window.update_idletasks()
        x_cursor, y_cursor = desktop.cursor_position()
        window_width = body.winfo_reqwidth()
        window_height = body.winfo_reqheight()
        x_position, y_position = calculate_workspace_position(
            window_width,
            window_height,
            desktop.screen_at(x_cursor, y_cursor),
        )
        self.window.geometry(
            f"{window_width}x{window_height}+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.after_idle(self._take_focus)

    def _action_details(self) -> tuple[str, str, str]:
        save_detail = "Replace saved" if self._snapshot is not None else "Create"
        if self._snapshot is None:
            load_detail = "No saved workspace"
            open_detail = "No saved workspace"
        else:
            local_time = self._snapshot.saved_at.astimezone().strftime(
                "%Y-%m-%d %H:%M"
            )
            load_detail = f"{len(self._snapshot.windows)} WINDOWS · {local_time}"
            open_detail = "workspace.json"
        return load_detail, open_detail, save_detail

    def _draw_actions(self) -> None:
        self._canvas.delete("all")
        details = self._action_details()
        actions = (
            ("L", "Load saved"),
            ("O", "Open config file"),
            ("S", "Save current"),
        )
        for index, ((shortcut, label), detail) in enumerate(zip(actions, details)):
            row_top = index * self._ROW_HEIGHT
            selected = index == self._selected_index
            enabled = not self._busy and (
                index == 2 or self._snapshot is not None
            )
            background = (
                self._SELECTION_BACKGROUND if selected else self._PANEL
            )
            label_color = self._SELECTION_TEXT if selected else self._MUTED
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
                12,
                row_top + self._ROW_HEIGHT // 2,
                text=shortcut,
                fill=(
                    self._SELECTION_TEXT
                    if selected
                    else self._ACCENT if enabled else self._MUTED
                ),
                font=UI_FONT,
                anchor="w",
            )
            self._canvas.create_text(
                38,
                row_top + self._ROW_HEIGHT // 2,
                text=label,
                fill=label_color,
                font=UI_FONT,
                anchor="w",
            )
            self._canvas.create_text(
                self._CANVAS_WIDTH - 12,
                row_top + self._ROW_HEIGHT // 2,
                text=detail,
                fill=detail_color,
                font=UI_FONT,
                anchor="e",
            )

    def _set_selected_index(self, index: int) -> None:
        self._selected_index = move_workspace_selection(index, 0)
        self._draw_actions()

    def _handle_up(self, _event: object) -> str:
        self._set_selected_index(
            move_workspace_selection(self._selected_index, -1)
        )
        return "break"

    def _handle_down(self, _event: object) -> str:
        self._set_selected_index(
            move_workspace_selection(self._selected_index, 1)
        )
        return "break"

    def _handle_home(self, _event: object) -> str:
        self._set_selected_index(0)
        return "break"

    def _handle_end(self, _event: object) -> str:
        self._set_selected_index(2)
        return "break"

    def _index_at(self, y_position: int) -> int:
        return move_workspace_selection(y_position // self._ROW_HEIGHT, 0)

    def _handle_click(self, event: object) -> str:
        self._set_selected_index(self._index_at(int(getattr(event, "y", 0))))
        return "break"

    def _handle_double_click(self, event: object) -> str:
        self._set_selected_index(self._index_at(int(getattr(event, "y", 0))))
        return self._run_selected()

    def _handle_run(self, _event: object) -> str:
        return self._run_selected()

    def _handle_action_key(self, event: object) -> str | None:
        action = workspace_action_for_keysym(str(getattr(event, "keysym", "")))
        if action is None:
            return None
        self._set_selected_index(
            {"load": 0, "open": 1, "save": 2}[action]
        )
        return self._run_selected()

    def _run_selected(self) -> str:
        if self._busy:
            return "break"
        if self._selected_index < 2 and self._snapshot is None:
            self.status.set("No workspace saved yet · press S to save current")
        elif self._selected_index == 0:
            self._on_load()
        elif self._selected_index == 1:
            self._on_open()
        else:
            self._on_save()
        return "break"

    def _handle_close(self, _event: object) -> str:
        self.close()
        return "break"

    def update_snapshot(self, snapshot: WorkspaceSnapshot | None) -> None:
        """Refresh saved-workspace metadata shown to the user."""

        self._snapshot = snapshot
        self._draw_actions()

    def set_busy(self, busy: bool, message: str) -> None:
        """Disable actions while background capture or restoration runs."""

        self._busy = busy
        self.status.set(message)
        self._draw_actions()

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.window.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.window.winfo_id())
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.window.focus_force()
        if attempt < 4 and not self._desktop.window_is_foreground(
            self.window.winfo_id()
        ):
            retry_delays = (40, 90, 180, 320)
            self.window.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def close(self) -> None:
        """Close WS and restore the previously focused application."""

        if self._closed:
            return
        self._closed = True
        self.window.withdraw()
        self.window.destroy()
        if self._previous_foreground is not None:
            self._desktop.focus_window(self._previous_foreground)
        self._on_close()


class WorkspaceRunner:
    """Own the transient WS window and its background operations."""

    _POLL_MS = 40

    def __init__(self, desktop: WorkspaceDesktop, store: WorkspaceStore) -> None:
        import tkinter as tk

        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        self._store = store
        self._manager = WorkspaceManager(desktop, store, SubprocessApplicationStarter())
        self._events: Queue[tuple[str, object]] = Queue()
        self.root = tk.Tk()
        self.root.withdraw()
        self.window: WorkspacePanel | None = None

    def _start(self, operation: str) -> None:
        if self.window is None:
            return
        message = (
            "Saving current workspace…"
            if operation == "save"
            else "Running applications and maximizing their windows…"
        )
        self.window.set_busy(True, message)

        def run_operation() -> None:
            try:
                result = (
                    self._manager.save_current()
                    if operation == "save"
                    else self._manager.load_saved()
                )
                self._events.put((operation, result))
            except (OSError, subprocess.SubprocessError) as error:
                self._events.put(("error", str(error)))

        threading.Thread(
            target=run_operation,
            name=f"Workspace {operation}",
            daemon=True,
        ).start()

    def _open_file(self) -> None:
        if self.window is None:
            return
        try:
            open_workspace_file(self._store.path)
        except OSError as error:
            self.window.set_busy(False, f"Workspace error · {error}")
            return
        self.window.set_busy(False, "Opened workspace.json")

    def _poll_events(self) -> None:
        try:
            operation, result = self._events.get_nowait()
        except Empty:
            self.root.after(self._POLL_MS, self._poll_events)
            return
        if self.window is None:
            return
        if operation == "save" and isinstance(result, SaveResult):
            snapshot = self._store.load()
            self.window.update_snapshot(snapshot)
            detail = f"Saved {result.saved_count} windows"
            if result.skipped_count:
                detail += f" · skipped {result.skipped_count} unreadable"
            self.window.set_busy(False, detail)
        elif operation == "load" and isinstance(result, LoadResult):
            detail = (
                f"Restored {result.restored_count} windows · "
                f"started {result.started_count}"
            )
            if result.missing_count:
                detail += f" · {result.missing_count} unavailable"
            self.window.set_busy(False, detail)
        else:
            self.window.set_busy(False, f"Workspace error · {result}")
        self.root.after(self._POLL_MS, self._poll_events)

    def run(self) -> None:
        """Show WS and run until the transient panel closes."""

        snapshot = self._store.load()
        self.window = WorkspacePanel(
            self.root,
            self._desktop,
            snapshot,
            lambda: self._start("load"),
            self._open_file,
            lambda: self._start("save"),
            self.root.destroy,
        )
        self.root.after(self._POLL_MS, self._poll_events)
        self.root.mainloop()


def main(argv: Sequence[str] | None = None) -> int:
    """Run Workspace as a standalone transient utility."""

    parser = argparse.ArgumentParser(description="CommDeck Workspace")
    parser.add_argument(
        "--load-only", action="store_true",
        help="Restore the saved workspace once without opening the panel.",
    )
    arguments = parser.parse_args(argv)
    try:
        store = WorkspaceStore(default_workspace_path())
        desktop = WindowsWorkspaceDesktop()
        if arguments.load_only:
            desktop.enable_dpi_awareness()
            manager = WorkspaceManager(desktop, store, SubprocessApplicationStarter())
            manager.load_saved()
        else:
            WorkspaceRunner(desktop, store).run()
        return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Workspace error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
