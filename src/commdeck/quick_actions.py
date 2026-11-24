"""Run configured, bounded application and browser actions from Deck.

Flight constructs one runner with its validated actions.toml snapshot at
startup. Action and application names, launch identities, HTTPS URLs, key
sequences, and timing come from that file. New actions require only TOML edits
and corresponding commands.toml references, followed by a Flight restart.
Default behavior and configuration rules are documented in docs/manual.md.

Application actions reuse the first matching process/title window or launch
via an installed Windows name, Windows app_id, or configured Edge PWA identity.
URL actions open HTTPS destinations in Edge without injecting keys. The runner
uses scheduled callbacks with a bounded timeout covering discovery, focus,
and the full sequence; it never sleeps in Tk or polls after completion.
It verifies the intended foreground window before each step. Configurable
waits do not prove that an application's controls or page are ready.

Launch adapters accept identity data rather than executable paths, unrestricted
arguments, shell commands, or Python callables. Key codes use the same Windows
translator as configuration validation. No keyboard input, clipboard data, or
usage history is collected or persisted. Configured external applications and
websites handle networking, account data, dictation audio, and retention under
their own settings. Windows is required.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from commdeck.action_config import (
    ActionApplication, ActionConfig, load_action_config, validate_https_url,
)
from commdeck.applications import (
    ApplicationEntry,
    ApplicationIndex,
    WindowsApplicationSource,
)
from commdeck.keyboard_keys import virtual_keys_for_action
from commdeck.taskbar_map import WindowInfo, WindowsTaskbarDesktop


class MouseInput(ctypes.Structure):
    """Win32 MOUSEINPUT structure used to size the INPUT union correctly."""

    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
        ("mouse_data", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class KeyboardInput(ctypes.Structure):
    """Win32 KEYBDINPUT structure."""

    _fields_ = [
        ("virtual_key", ctypes.c_ushort),
        ("scan_code", ctypes.c_ushort),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class HardwareInput(ctypes.Structure):
    """Win32 HARDWAREINPUT structure used to complete the INPUT union."""

    _fields_ = [
        ("message", ctypes.c_uint32),
        ("parameter_low", ctypes.c_ushort),
        ("parameter_high", ctypes.c_ushort),
    ]


class InputValue(ctypes.Union):
    """Win32 INPUT union with its required native size."""

    _fields_ = [
        ("mouse", MouseInput),
        ("keyboard", KeyboardInput),
        ("hardware", HardwareInput),
    ]


class Input(ctypes.Structure):
    """Win32 INPUT structure limited to keyboard input."""

    _anonymous_ = ("value",)
    _fields_ = [("type", ctypes.c_uint32), ("value", InputValue)]


class FocusDesktop(Protocol):
    """Describe the existing Flight focus operations reused here."""

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle."""

    def focus_window(self, window_handle: int) -> None:
        """Bring one window to the foreground."""


class QuickActionDesktop(Protocol):
    """Describe the narrow Windows boundary used by quick actions."""

    def launch_application(self, application: ActionApplication) -> None:
        """Launch a configured application through a bounded adapter."""

    def open_edge_url(self, url: str) -> None:
        """Open a validated HTTPS URL in Microsoft Edge."""

    def top_level_windows(self) -> list[WindowInfo]:
        """Return current visible application windows."""

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle."""

    def focus_window(self, window_handle: int) -> None:
        """Bring one application window to the foreground."""

    def send_shortcut(self, keys: Sequence[str]) -> None:
        """Send one predefined key or chord to the foreground window."""


class WindowsQuickActionDesktop:
    """Run configured actions through installed apps and Win32 input."""

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002

    def __init__(
        self,
        application_source: WindowsApplicationSource,
        application_index: ApplicationIndex,
        window_source: WindowsTaskbarDesktop,
        focus_desktop: FocusDesktop,
    ) -> None:
        if sys.platform != "win32":
            raise OSError("Quick actions currently support Windows only")
        self._application_source = application_source
        self._application_index = application_index
        self._window_source = window_source
        self._focus_desktop = focus_desktop
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(Input),
            ctypes.c_int,
        ]
        self._user32.SendInput.restype = ctypes.c_uint32

    def launch_application(self, application: ActionApplication) -> None:
        """Launch an installed application using configured identity data."""

        if application.edge_app_id is not None:
            program_files = Path(os.environ.get(
                "ProgramFiles(x86)", r"C:\Program Files (x86)",
            ))
            edge = program_files / "Microsoft/Edge/Application/msedge.exe"
            subprocess.Popen(
                [str(edge), f"--profile-directory={application.edge_profile}",
                 f"--app-id={application.edge_app_id}", "--new-window",
                 application.launch_url],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        elif application.app_id is not None:
            self._application_source.run(ApplicationEntry(
                application.installed_name, application.app_id,
            ))
        else:
            self.launch_installed_application(application.installed_name)

    def open_edge_url(self, url: str) -> None:
        """Open an HTTPS URL through Microsoft Edge's Windows protocol."""

        validate_https_url(url)
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        explorer = system_root / "explorer.exe"
        subprocess.Popen(
            [str(explorer), f"microsoft-edge:{url}"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def launch_installed_application(self, name: str) -> None:
        """Launch an exact installed name through the application cache."""

        snapshot = self._application_index.snapshot()
        application = next(
            (
                candidate
                for candidate in snapshot.applications
                if candidate.name.casefold() == name.casefold()
            ),
            None,
        )
        if application is None:
            detail = (
                " while the application inventory is loading"
                if snapshot.is_refreshing
                else ""
            )
            raise OSError(
                f"{name} is not installed or available{detail}"
            )
        self._application_source.launch(application)

    def top_level_windows(self) -> list[WindowInfo]:
        """Return current visible taskbar-candidate windows."""

        return self._window_source.top_level_windows()

    def foreground_window(self) -> int | None:
        """Return the current foreground window handle."""

        return self._focus_desktop.foreground_window()

    def focus_window(self, window_handle: int) -> None:
        """Bring a target application window to the foreground."""

        # Restore minimized app windows before using Flight's stronger focus
        # adapter, which also handles Windows foreground-lock restrictions.
        self._window_source.focus_window(window_handle)
        self._focus_desktop.focus_window(window_handle)

    def send_shortcut(self, keys: Sequence[str]) -> None:
        """Send one chord through the shared Windows key translator."""

        virtual_keys = virtual_keys_for_action(keys)
        if virtual_keys is None:
            raise ValueError("Unsupported quick-action key or chord")
        events = [
            (virtual_key, 0)
            for virtual_key in virtual_keys
        ] + [
            (virtual_key, self._KEYEVENTF_KEYUP)
            for virtual_key in reversed(virtual_keys)
        ]
        inputs = (Input * len(events))(
            *(
                Input(
                    type=self._INPUT_KEYBOARD,
                    value=InputValue(
                        keyboard=KeyboardInput(
                            virtual_key=virtual_key,
                            flags=flags,
                        )
                    ),
                )
                for virtual_key, flags in events
            )
        )
        inserted = self._user32.SendInput(
            len(inputs),
            inputs,
            ctypes.sizeof(Input),
        )
        if inserted != len(inputs):
            raise ctypes.WinError(ctypes.get_last_error())


def find_application_window(
    windows: Sequence[WindowInfo], application: ActionApplication,
) -> WindowInfo | None:
    """Find the first window matching the configured process and title."""

    return next((
        window for window in windows
        if window.process_name.casefold() == application.process.casefold()
        and application.title_contains.casefold() in window.title.casefold()
    ), None)


class QuickActionRunner:
    """Run configured actions without blocking Flight's event loop."""

    _POLL_MS = 100
    _FOCUS_SETTLE_MS = 150

    def __init__(
        self,
        desktop: QuickActionDesktop,
        schedule: Callable[[int, Callable[[], None]], object],
        *,
        clock: Callable[[], float] = time.monotonic,
        config: ActionConfig | None = None,
    ) -> None:
        self._config = config if config is not None else load_action_config()
        self._desktop = desktop
        self._schedule = schedule
        self._clock = clock
        self._running = False
        self._deadline = 0.0
        self._window_handle: int | None = None
        self._window_finder: (
            Callable[[Sequence[WindowInfo]], WindowInfo | None] | None
        ) = None
        self._shortcuts: tuple[tuple[str, ...], ...] = ()
        self._next_shortcut = 0
        self._step_delays: tuple[int, ...] = ()
        self._focus_settle_ms = self._FOCUS_SETTLE_MS
        self._action_name = "application"

    @property
    def is_running(self) -> bool:
        """Return whether a bounded quick action is still active."""

        return self._running

    def run(self, target: str) -> None:
        """Run one target from the validated configuration snapshot."""

        if self._running:
            return
        self._running = True
        try:
            definition = self._config.actions.get(target)
            if definition is None:
                raise ValueError(f"Unknown quick action: {target}")
            if definition.url is not None:
                self._desktop.open_edge_url(definition.url)
                self._finish()
                return
            if definition.application is None:
                raise ValueError("Application action has no application")
            application = self._config.applications[definition.application]

            def find_window(
                windows: Sequence[WindowInfo],
            ) -> WindowInfo | None:
                return find_application_window(windows, application)

            self._step_delays = tuple(
                step.wait_after_ms for step in definition.steps
            )
            self._start_window_action(
                application.installed_name, find_window,
                tuple(step.keys for step in definition.steps),
                launch_missing=lambda: self._desktop.launch_application(
                    application,
                ),
                focus_settle_ms=definition.focus_wait_ms,
                timeout_ms=definition.timeout_ms,
            )
        except Exception:
            self._finish()
            raise

    def _start_window_action(
        self,
        action_name: str,
        window_finder: Callable[
            [Sequence[WindowInfo]], WindowInfo | None
        ],
        shortcuts: tuple[tuple[str, ...], ...],
        *,
        launch_missing: Callable[[], None],
        focus_settle_ms: int = _FOCUS_SETTLE_MS,
        timeout_ms: int = 5000,
    ) -> None:
        current_time = self._clock()
        self._deadline = current_time + timeout_ms / 1000
        self._timeout_ms = timeout_ms
        self._action_name = action_name
        self._window_finder = window_finder
        self._shortcuts = shortcuts
        self._next_shortcut = 0
        self._focus_settle_ms = focus_settle_ms
        window = window_finder(self._desktop.top_level_windows())
        if window is None:
            launch_missing()
            self._schedule(self._POLL_MS, self._poll_window)
            return
        self._focus_window(window)

    def _poll_window(self) -> None:
        if not self._running:
            return
        try:
            if self._window_finder is None:
                raise RuntimeError("Quick action has no window matcher")
            window = self._window_finder(self._desktop.top_level_windows())
            if self._clock() >= self._deadline:
                raise OSError(
                    f"{self._action_name} did not open within "
                    f"{self._timeout_ms} ms"
                )
            elif window is not None:
                self._focus_window(window)
            else:
                self._schedule(self._POLL_MS, self._poll_window)
        except Exception:
            self._finish()
            raise

    def _focus_window(self, window: WindowInfo) -> None:
        self._window_handle = window.handle
        self._desktop.focus_window(window.handle)
        self._schedule(self._focus_settle_ms, self._send_next_shortcut)

    def _send_next_shortcut(self) -> None:
        if not self._running or self._window_handle is None:
            return
        try:
            if self._clock() >= self._deadline:
                raise OSError(
                    f"{self._action_name} could not receive keyboard focus "
                    "or complete before timeout"
                )
            if self._desktop.foreground_window() != self._window_handle:
                self._desktop.focus_window(self._window_handle)
                self._schedule(
                    self._focus_settle_ms,
                    self._send_next_shortcut,
                )
                return
            if not self._shortcuts:
                self._finish()
                return
            shortcut = self._shortcuts[self._next_shortcut]
            self._desktop.send_shortcut(shortcut)
            self._next_shortcut += 1
            if self._next_shortcut == len(self._shortcuts):
                self._finish()
            else:
                self._schedule(
                    self._step_delays[self._next_shortcut - 1],
                    self._send_next_shortcut,
                )
        except Exception:
            self._finish()
            raise

    def _finish(self) -> None:
        self._running = False
        self._deadline = 0.0
        self._window_handle = None
        self._window_finder = None
        self._shortcuts = ()
        self._step_delays = ()
        self._next_shortcut = 0
        self._focus_settle_ms = self._FOCUS_SETTLE_MS
        self._action_name = "application"

    def cancel(self) -> None:
        """Stop an in-progress action; Flight owns scheduled callback cleanup."""

        self._finish()
