"""Run the background coordinator for CommDeck.

Flight owns one Tk event loop, the configured Liftoff activation check,
shared application and taskbar inventories, command dispatch, panel lifetime,
and coordinated shutdown. Applications, Date & Time, Theme, Deck, and its
passive panels share that event loop; File Search, Color Picker, and Workspace
run as child processes. Only one Flight instance may run per Windows session.
Normal runs keep the Tk root hidden. A launcher may explicitly request a
minimized CommDeck taskbar button; activating that button opens
Deck when the interface is hidden and closes visible in-process panels when
it is already showing. This does not add a second process or stop Flight.
Interpreter and environment selection do not change Flight's interface
implicitly. Taskbar mode uses the package's multi-resolution ``assets/icon.ico``
and an explicit Windows application identity so a ``pythonw.exe`` host does not replace the
running window's icon. The icon supplies antialiased sizes from 16 to 256
pixels for small taskbar buttons and Windows display scaling.

Commands and Liftoff come from ``state/config/commands.toml``; themes come from
``state/config/themes.toml``. Application actions come from validated
``state/config/actions.toml`` and take effect after restart. Liftoff uses a
dedicated low-level keyboard-hook
thread that tracks only the configured one-to-five virtual keys and relays a
completed chord to Tk through a virtual event. A 30 ms state poll is retained
only as an installation fallback. General typing is not recorded.
Inventories refresh asynchronously, hidden panels do no presentation polling,
and Print Key's optional hook is created only when enabled. Services run in
Flight: a Windows execution-state request prevents idle system sleep and
display power-off, an optional injected mouse movement runs once per minute,
and a current-user
Startup shortcut can launch the source checkout at sign-in. Shutdown releases
power state and cancels cursor movement; the Startup choice persists.
WSSTARTUP persistently selects one automatic workspace load at the next Flight
start. The load runs without a Workspace panel in a child process; Flight
defers Deck and other primary operations until loading finishes, then opens
Deck. Liftoff does not attempt to focus this windowless child. Loading failures
show a dialog and release Flight. The one-minute window wait and snapshot
privacy rules are described in ``workspace``. Turning WSSTARTUP off affects
future starts, without closing restored applications.
Microphone and Sound Services toggle default-device mute without changing
volume or capturing audio. Their state is read only for enabled commands when
Command Map requests it; unavailable audio devices do not prevent opening Deck.
They are never enabled automatically or changed at Flight shutdown.
TBN toggles passive shortcut numbers along the taskbar's inner edge using the
shared TBM inventory; its two-second refresh runs only while enabled, and
shutdown removes every label. See ``taskbar_numbers`` for scope and privacy.
Pressing Liftoff while Deck or an in-process panel is open reasserts its input
focus. While a child utility is running, Liftoff brings that process's visible
window back to the foreground.

Flight stores no commands, keyboard events, clipboard contents, or usage
history and adds no telemetry. Windows, Python 3.13.11, and Tk are required.
Run ``uv run --locked pythonw commdeck.pyw`` for the standard console-free,
taskbar-enabled workflow. Run ``uv run --locked python scripts/run_flight.py``
when direct Flight console diagnostics are needed. Ctrl+C in a direct run or
the Deck ``CLOSE`` command stops the runtime. ``RESTART`` uses the same cleanup
and launches a fresh process with the same interpreter and taskbar mode. Code
and configuration are reloaded; session toggles return to startup defaults,
and enabled workspace startup restoration runs again. Existing standalone
utility processes may finish independently, just as with CLOSE.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from commdeck.applications import (
    ApplicationIndex,
    ApplicationsPanel,
    WindowsApplicationSource,
)
from commdeck.services import ServiceController, WindowsServiceDesktop
from commdeck.configuration import ConfigurationError
from commdeck.deck import (
    DeckDesktop,
    DeckPrompt,
    WindowsDeckDesktop,
)
from commdeck.quick_actions import (
    QuickActionRunner,
    WindowsQuickActionDesktop,
)
from commdeck.action_config import load_action_config
from commdeck.commands import CommandConfig, load_command_config
from commdeck.liftoff import WindowsLiftoffHook
from commdeck.taskbar_map import (
    TaskbarIndex,
    WindowsTaskbarDesktop,
    should_refresh_taskbar_index,
)
from commdeck.theme import ThemeDefinition, ThemePanel

if TYPE_CHECKING:
    from commdeck.applications import ApplicationEntry
    from commdeck.date_time import DateTimePanel
    from commdeck.print_key import KeyPressController
    from commdeck.taskbar_numbers import TaskbarNumbersController


TASKBAR_ICON_PATH = Path(__file__).resolve().parent / "assets" / "icon.ico"
TASKBAR_APP_ID = "CommDeck.Flight"
WindowEnumerationCallback = ctypes.WINFUNCTYPE(
    ctypes.c_bool,
    ctypes.c_void_p,
    ctypes.c_void_p,
)


class FlightDesktop(DeckDesktop, Protocol):
    """Describe the coordinator's activation and desktop operations."""

    def key_is_pressed(self, virtual_key: int) -> bool:
        """Return whether one configured Windows virtual key is held."""

    def focus_process_window(self, process_id: int) -> bool:
        """Focus one visible top-level window owned by a process."""


class WindowsFlightDesktop(WindowsDeckDesktop):
    """Add the activation-key query to the shared Windows desktop adapter."""

    def __init__(self) -> None:
        super().__init__()
        self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self._user32.GetAsyncKeyState.restype = ctypes.c_short
        self._user32.EnumWindows.argtypes = [
            WindowEnumerationCallback,
            ctypes.c_void_p,
        ]
        self._user32.EnumWindows.restype = ctypes.c_bool
        self._user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        self._user32.IsWindowVisible.restype = ctypes.c_bool

    def key_is_pressed(self, virtual_key: int) -> bool:
        """Read only one configured physical virtual key's current state."""

        return bool(self._user32.GetAsyncKeyState(virtual_key) & 0x8000)

    def focus_process_window(self, process_id: int) -> bool:
        """Focus the first visible top-level window owned by a process."""

        matching_handle: int | None = None

        @WindowEnumerationCallback
        def find_window(window_handle: int, _context: int) -> bool:
            nonlocal matching_handle
            owner_process_id = ctypes.c_uint32()
            self._user32.GetWindowThreadProcessId(
                window_handle,
                ctypes.byref(owner_process_id),
            )
            if (
                owner_process_id.value == process_id
                and self._user32.IsWindowVisible(window_handle)
            ):
                matching_handle = int(window_handle)
                return False
            return True

        self._user32.EnumWindows(find_window, None)
        if matching_handle is None:
            return False
        self.focus_window(matching_handle)
        return True

    def set_taskbar_identity(self) -> None:
        """Identify Flight separately from its hosting Python interpreter."""

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        setter = shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        result = setter(TASKBAR_APP_ID)
        if result < 0:
            raise OSError(
                "Windows could not set Flight's taskbar identity "
                f"(HRESULT 0x{result & 0xFFFFFFFF:08X})",
            )


class WindowsTaskbarIcons:
    """Own native icons loaded at Windows' requested small and large sizes."""

    def __init__(self, window_handle: int, path: Path) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._handles: list[int] = []
        self._user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self._user32.GetSystemMetrics.restype = ctypes.c_int
        self._user32.LoadImageW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        self._user32.LoadImageW.restype = ctypes.c_void_p
        self._user32.SendMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        self._user32.SendMessageW.restype = ctypes.c_ssize_t
        self._user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        self._user32.DestroyIcon.restype = ctypes.c_bool
        try:
            # SM_CX/CYSMICON and SM_CX/CYICON; LoadImage selects exact ICO frames.
            for x_metric, y_metric in ((49, 50), (11, 12)):
                handle = self._user32.LoadImageW(
                    None, str(path), 1,  # IMAGE_ICON
                    self._user32.GetSystemMetrics(x_metric),
                    self._user32.GetSystemMetrics(y_metric),
                    0x0010,  # LR_LOADFROMFILE; handles are owned, never shared.
                )
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                self._handles.append(int(handle))
            for kind, handle in enumerate(self._handles):
                self._user32.SendMessageW(window_handle, 0x0080, kind, handle)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Release owned icons after their window has been destroyed."""

        for handle in self._handles:
            self._user32.DestroyIcon(handle)
        self._handles.clear()


def should_open_prompt(
    was_pressed: bool,
    is_pressed: bool,
    prompt_is_open: bool,
    utility_is_running: bool,
) -> bool:
    """Return whether a Liftoff-key state change should open Deck."""

    return (
        is_pressed
        and not was_pressed
        and not prompt_is_open
        and not utility_is_running
    )


class WindowsSingleInstance:
    """Hold a named Windows mutex while one Flight process is running."""

    _ERROR_ALREADY_EXISTS = 183
    # Keep the mutex identity aligned with the product and Deck terminology.
    _MUTEX_NAME = "Local\\CommDeck.Deck"

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Flight currently supports Windows only")

        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_bool,
            ctypes.c_wchar_p,
        ]
        self._kernel32.CreateMutexW.restype = ctypes.c_void_p
        self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel32.CloseHandle.restype = ctypes.c_bool

        mutex_handle = self._kernel32.CreateMutexW(
            None,
            False,
            self._MUTEX_NAME,
        )
        last_error = ctypes.get_last_error()
        if not mutex_handle:
            raise ctypes.WinError(last_error)

        self._handle: int | None = int(mutex_handle)
        if last_error == self._ERROR_ALREADY_EXISTS:
            self.close()

    @property
    def acquired(self) -> bool:
        """Return whether this process owns the live mutex handle."""

        return self._handle is not None

    def close(self) -> None:
        """Close this process's mutex handle."""

        if self._handle is None:
            return
        self._kernel32.CloseHandle(self._handle)
        self._handle = None


def _run_script(
    script_name: str,
    *arguments: str,
) -> subprocess.Popen[bytes]:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / script_name
    return subprocess.Popen(
        [sys.executable, str(script_path), *arguments],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def run_color_picker() -> subprocess.Popen[bytes]:
    """Run the color picker through its source script."""

    return _run_script("run_color_picker.py")


def run_files() -> subprocess.Popen[bytes]:
    """Run the file finder through its source script."""

    return _run_script("run_files.py")


def run_date_time() -> subprocess.Popen[bytes]:
    """Run Date & Time through its source script."""

    return _run_script("run_date_time.py")


def run_workspace() -> subprocess.Popen[bytes]:
    """Run Workspace through its source script."""

    return _run_script("run_workspace.py")


class FlightRuntime:
    """Own the background lifetime and coordinate CommDeck panels."""

    _POLL_MS = 30
    _RESULT_POLL_MS = 100
    _RUN_DELAY_MS = 75
    _IN_PROCESS_COMMANDS = frozenset({"applications", "date_time", "theme"})
    _TASKBAR_REFRESH_MS = 60_000
    _TASKBAR_OPEN_MAX_AGE_SECONDS = 60.0

    def __init__(
        self,
        desktop: FlightDesktop,
        actions: Mapping[str, Callable[[], subprocess.Popen[bytes]]] | None = None,
        command_config: CommandConfig | None = None,
        *,
        show_taskbar: bool = False,
    ) -> None:
        import tkinter as tk

        self._desktop = desktop
        desktop.enable_dpi_awareness()
        self._action_config = load_action_config()
        self._command_config = command_config or load_command_config(
            action_config=self._action_config,
        )
        self._startup_services = self._command_config.start_enabled_services
        self._liftoff_virtual_keys = self._command_config.liftoff_virtual_keys
        self._actions = dict(
            {
                "color_picker": run_color_picker,
                "files": run_files,
                "workspace": run_workspace,
            }
            if actions is None else actions
        )
        self._liftoff_was_pressed = all(
            desktop.key_is_pressed(key) for key in self._liftoff_virtual_keys
        )
        self._prompt: DeckPrompt | None = None
        self._cached_prompt: DeckPrompt | None = None
        self._active_process: subprocess.Popen[bytes] | None = None
        self._workspace_starting = False
        self._active_process_poll_id: str | None = None
        self._command_pending = False
        self.restart_requested = False
        self._taskbar_map_enabled = False
        self._command_map_enabled = False
        self._services = ServiceController(
            WindowsServiceDesktop(),
            self._schedule,
            self._cancel_timer,
        )
        self._application_source = WindowsApplicationSource()
        self._application_index = ApplicationIndex(self._application_source)
        self._application_revision = -1
        self._manual_application_refresh_pending = False
        self._applications_panel: ApplicationsPanel | None = None
        self._date_time_panel: DateTimePanel | None = None
        self._theme_panel: ThemePanel | None = None
        self._taskbar_desktop = WindowsTaskbarDesktop()
        self._taskbar_index = TaskbarIndex(self._taskbar_desktop)
        self._quick_action_desktop = WindowsQuickActionDesktop(
            self._application_source,
            self._application_index,
            self._taskbar_desktop,
            self._desktop,
        )
        self._quick_actions = QuickActionRunner(
            self._quick_action_desktop,
            self._schedule,
            config=self._action_config,
        )
        self._taskbar_revision = -1
        self._manual_taskbar_refresh_pending = False
        self._print_key: KeyPressController | None = None
        self._taskbar_numbers: TaskbarNumbersController | None = None
        self._stopped = False
        self._timers: set[str] = set()
        self._index_poll_id: str | None = None
        self._liftoff_hook: WindowsLiftoffHook | None = None
        self._activation_mode = "not-started"
        self._taskbar_icons: WindowsTaskbarIcons | None = None

        self.root = tk.Tk()
        if show_taskbar:
            self.root.title("CommDeck")
            self.root.iconbitmap(default=str(TASKBAR_ICON_PATH))
            self.root.geometry("1x1+-32000+-32000")
            self.root.bind("<Map>", self._handle_taskbar_activation)
            self.root.protocol("WM_DELETE_WINDOW", self.stop)
            self.root.iconify()
            self.root.update_idletasks()
            # Tk's ICO loader can rescale frames. Supply exact native sizes.
            self._taskbar_icons = WindowsTaskbarIcons(
                int(self.root.wm_frame(), 0), TASKBAR_ICON_PATH,
            )
        else:
            self.root.withdraw()
        self.root.bind("<<Liftoff>>", self._handle_liftoff_event)
        self.root.report_callback_exception = self._report_callback_exception

    def _schedule(self, delay_ms: int, callback: Callable[[], None]) -> str:
        def invoke() -> None:
            self._timers.discard(timer_id)
            if not self._stopped:
                callback()

        timer_id = self.root.after(delay_ms, invoke)
        self._timers.add(timer_id)
        return timer_id

    def _cancel_timer(self, timer_id: str) -> None:
        self.root.after_cancel(timer_id)
        self._timers.discard(timer_id)

    def _service_states(self) -> dict[str, bool | None]:
        states: dict[str, bool | None] = {
            target: self._services.enabled(target)
            for target in ("keep_awake", "keep_active", "windows_startup")
        }
        audio_targets = {
            command.target for command in self._command_config.active_commands
            if command.operation == "service"
            and command.target in {"microphone", "sound"}
        }
        if any(command.target == "taskbar_numbers"
               for command in self._command_config.active_commands):
            states["taskbar_numbers"] = (
                self._taskbar_numbers is not None and self._taskbar_numbers.enabled
            )
        if any(command.target == "workspace_startup"
               for command in self._command_config.active_commands):
            states["workspace_startup"] = self._services.enabled("workspace_startup")
        for target in audio_targets:
            try:
                states[target] = self._services.enabled(target)
            except OSError:
                states[target] = None
        return states

    def _toggle_service(self, target: str) -> bool:
        if target == "taskbar_numbers":
            if self._taskbar_numbers is None:
                from commdeck.taskbar_numbers import TaskbarNumbersController

                self._taskbar_numbers = TaskbarNumbersController(
                    self.root, self._taskbar_index,
                    self._schedule, self._cancel_timer,
                )
            return self._taskbar_numbers.toggle()
        return self._services.toggle(target)

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "Flight Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )

    def _utility_is_busy(self) -> bool:
        return (
            self._command_pending
            or self._active_process is not None
            or self._applications_panel is not None
            or self._date_time_panel is not None
            or self._theme_panel is not None
            or self._quick_actions.is_running
        )

    def _reap_finished_child(self) -> None:
        if (
            self._active_process is not None
            and self._active_process.poll() is not None
        ):
            return_code = self._active_process.returncode
            self._active_process = None
            if self._workspace_starting:
                self._workspace_starting = False
                if return_code:
                    from tkinter import messagebox

                    messagebox.showerror(
                        "Workspace Startup",
                        "Could not load the saved workspace. Open WS to check "
                        "or save it, or use WSSTARTUP to disable automatic loading.",
                        parent=self.root,
                    )
                self._schedule(0, self._open_prompt)

    def _queue_liftoff(self) -> None:
        """Ask Tk to deliver Liftoff on its owning event-loop thread."""

        if not self._stopped:
            self.root.event_generate("<<Liftoff>>", when="tail")

    def _handle_liftoff_event(self, _event: object) -> None:
        self._handle_liftoff()

    def _handle_taskbar_activation(self, _event: object) -> None:
        """Toggle visible in-process panels from the taskbar button."""

        self.root.iconify()
        if not self._hide_visible_panels():
            self._handle_liftoff()

    def _hide_visible_panels(self) -> bool:
        """Close visible Tk panels without stopping Flight."""

        visible_panels = tuple(
            panel
            for panel in (
                self._prompt,
                self._applications_panel,
                self._date_time_panel,
                self._theme_panel,
            )
            if panel is not None
        )
        for panel in visible_panels:
            panel.close()
        return bool(visible_panels)

    def _handle_liftoff(self) -> None:
        self._reap_finished_child()
        if self._prompt is not None:
            self._prompt.focus_input()
            return
        if self._applications_panel is not None:
            self._applications_panel.focus_input()
            return
        if self._date_time_panel is not None:
            self._date_time_panel.focus()
            return
        if self._theme_panel is not None:
            self._theme_panel.focus()
            return
        if self._active_process is not None:
            if not self._workspace_starting:
                self._desktop.focus_process_window(self._active_process.pid)
            return
        if not self._utility_is_busy():
            self._open_prompt()

    def _start_activation(self) -> None:
        try:
            hook = WindowsLiftoffHook(
                self._liftoff_virtual_keys,
                self._queue_liftoff,
            )
            hook.start()
        except (AttributeError, OSError, TimeoutError) as error:
            self._activation_mode = "poll"
            self._schedule(0, self._poll_activation)
            if not isinstance(error, AttributeError):
                print(
                    f"Liftoff hook unavailable; using 30 ms polling: {error}",
                    file=sys.stderr,
                )
            return
        self._liftoff_hook = hook
        self._activation_mode = "hook"

    def _watch_active_process(self) -> None:
        if (
            self._activation_mode == "hook"
            and self._active_process is not None
            and self._active_process_poll_id is None
        ):
            self._active_process_poll_id = self._schedule(
                self._POLL_MS,
                self._poll_active_process,
            )

    def _poll_active_process(self) -> None:
        self._active_process_poll_id = None
        self._reap_finished_child()
        self._watch_active_process()

    def _poll_activation(self) -> None:
        self._reap_finished_child()
        is_pressed = all(
            self._desktop.key_is_pressed(key)
            for key in self._liftoff_virtual_keys
        )
        try:
            if should_open_prompt(
                was_pressed=self._liftoff_was_pressed,
                is_pressed=is_pressed,
                prompt_is_open=self._prompt is not None,
                utility_is_running=self._utility_is_busy(),
            ):
                self._open_prompt()
            elif is_pressed and not self._liftoff_was_pressed:
                self._handle_liftoff()
        finally:
            self._liftoff_was_pressed = is_pressed
            self._schedule(self._POLL_MS, self._poll_activation)

    def _open_prompt(self) -> None:
        if self._stopped or self._prompt is not None or self._utility_is_busy():
            return
        snapshot = self._taskbar_index.snapshot()
        if should_refresh_taskbar_index(
            snapshot,
            time.monotonic(),
            self._TASKBAR_OPEN_MAX_AGE_SECONDS,
        ):
            self._taskbar_index.request_refresh()
            snapshot = self._taskbar_index.snapshot()
        self._taskbar_revision = snapshot.revision
        taskbar_entries = self._taskbar_index.current_entries()
        prompt = self._cached_prompt
        if prompt is None:
            prompt = self._create_prompt(
                taskbar_entries,
                snapshot.is_refreshing,
            )
            self._cached_prompt = prompt
        else:
            prompt.show(
                taskbar_entries=taskbar_entries,
                taskbar_loading=snapshot.is_refreshing,
                taskbar_map_enabled=self._taskbar_map_enabled,
                command_map_enabled=self._command_map_enabled,
            )
        self._prompt = prompt
        self._watch_visible_indexes()

    def _create_prompt(
        self,
        taskbar_entries: tuple[TaskbarEntry, ...],
        taskbar_loading: bool,
        *,
        show_on_create: bool = True,
    ) -> DeckPrompt:
        """Create the reusable Deck window and wire its callbacks."""

        return DeckPrompt(
            self.root,
            self._desktop,
            on_command=self._schedule_command,
            on_exit=self.stop,
            on_close=self._prompt_closed,
            taskbar_desktop=self._taskbar_desktop,
            taskbar_entries=taskbar_entries,
            taskbar_loading=taskbar_loading,
            on_taskbar_refresh_requested=self._request_taskbar_refresh,
            taskbar_map_enabled=self._taskbar_map_enabled,
            on_taskbar_map_toggled=self._taskbar_map_toggled,
            command_map_enabled=self._command_map_enabled,
            on_command_map_toggled=self._command_map_toggled,
            on_print_key_toggled=self._toggle_print_key,
            on_service_toggled=self._toggle_service,
            service_states=self._service_states,
            command_config=self._command_config,
            show_on_create=show_on_create,
        )

    def _warm_prompt(self) -> None:
        """Build Deck while idle so the first activation only reveals it."""

        if self._stopped or self._cached_prompt is not None:
            return
        self._cached_prompt = self._create_prompt(
            (),
            False,
            show_on_create=False,
        )

    def _prompt_closed(self) -> None:
        self._prompt = None
        self._manual_taskbar_refresh_pending = False
        self._cancel_hidden_index_poll()

    def _taskbar_map_toggled(self, enabled: bool) -> None:
        self._taskbar_map_enabled = enabled

    def _command_map_toggled(self, enabled: bool) -> None:
        self._command_map_enabled = enabled

    def _toggle_print_key(self) -> bool:
        if self._print_key is None:
            from commdeck.print_key import KeyPressController

            self._print_key = KeyPressController(self.root, self._desktop)
        return self._print_key.toggle()

    def _watch_visible_indexes(self) -> None:
        if (
            not self._stopped
            and self._index_poll_id is None
            and (self._prompt is not None or self._applications_panel is not None)
        ):
            self._index_poll_id = self._schedule(
                self._RESULT_POLL_MS, self._sync_visible_indexes,
            )

    def _cancel_hidden_index_poll(self) -> None:
        if (
            self._prompt is None
            and self._applications_panel is None
            and self._index_poll_id is not None
        ):
            self.root.after_cancel(self._index_poll_id)
            self._timers.discard(self._index_poll_id)
            self._index_poll_id = None

    def _sync_visible_indexes(self) -> None:
        self._index_poll_id = None
        pending = False
        if self._prompt is not None:
            pending = self._sync_taskbar_index() or pending
        if self._applications_panel is not None:
            pending = self._sync_application_index() or pending
        if pending:
            self._watch_visible_indexes()

    def _sync_application_index(self) -> bool:
        snapshot = self._application_index.snapshot()
        if snapshot.revision != self._application_revision:
            self._application_revision = snapshot.revision
            self._applications_panel.update_applications(
                snapshot.applications,
                error=snapshot.error,
                announce=self._manual_application_refresh_pending,
            )
            self._manual_application_refresh_pending = False
        return snapshot.is_refreshing

    def _request_application_refresh(self) -> None:
        self._manual_application_refresh_pending = True
        self._application_index.request_refresh()
        self._watch_visible_indexes()

    def _schedule_application_run(
        self,
        application: ApplicationEntry,
    ) -> None:
        self._schedule_application_action(
            self._application_source.run,
            application,
        )

    def _schedule_application_show_in_folder(
        self,
        application: ApplicationEntry,
    ) -> None:
        self._application_source.executable_path(application)
        self._schedule_application_action(
            self._application_source.show_in_folder,
            application,
        )

    def _schedule_application_show_in_new_tab(
        self,
        application: ApplicationEntry,
    ) -> None:
        self._application_source.executable_path(application)
        self._schedule_application_action(
            self._application_source.show_in_new_tab,
            application,
        )

    def _schedule_application_action(
        self,
        action: Callable[[ApplicationEntry], None],
        application: ApplicationEntry,
    ) -> None:
        """Run one selected application action after focus handoff."""

        self._command_pending = True

        def run() -> None:
            try:
                action(application)
            finally:
                self._command_pending = False

        self._schedule(self._RUN_DELAY_MS, run)

    def _open_applications(self) -> None:
        if self._applications_panel is not None:
            return
        snapshot = self._application_index.snapshot()
        self._application_revision = snapshot.revision
        self._applications_panel = ApplicationsPanel(
            self.root,
            self._desktop,
            snapshot.applications,
            loading=snapshot.is_refreshing,
            error=snapshot.error,
            on_run=self._schedule_application_run,
            on_show_in_folder=self._schedule_application_show_in_folder,
            on_show_in_new_tab=self._schedule_application_show_in_new_tab,
            on_refresh_requested=self._request_application_refresh,
            on_close=self._applications_closed,
        )
        self._watch_visible_indexes()

    def _applications_closed(self) -> None:
        self._applications_panel = None
        self._manual_application_refresh_pending = False
        self._cancel_hidden_index_poll()

    def _open_date_time(self) -> None:
        if self._date_time_panel is not None:
            return
        from commdeck.date_time import (
            DateTimePanel,
            WindowsDateTimeDesktop,
        )

        self._date_time_panel = DateTimePanel(
            WindowsDateTimeDesktop(),
            owner=self.root,
            on_close=self._date_time_closed,
        )

    def _date_time_closed(self) -> None:
        self._date_time_panel = None

    def _open_theme(self) -> None:
        if self._theme_panel is not None:
            return
        self._theme_panel = ThemePanel(
            self.root,
            self._desktop,
            on_selected=self._theme_selected,
            on_close=self._theme_closed,
        )

    def _theme_selected(self, theme: ThemeDefinition) -> None:
        self._theme_panel = None
        if self._cached_prompt is not None:
            self._cached_prompt.destroy()
            self._cached_prompt = None
        self._schedule(0, self._warm_prompt)
        if self._taskbar_numbers is not None:
            self._taskbar_numbers.set_theme(theme)

    def _theme_closed(self) -> None:
        self._theme_panel = None

    def _sync_taskbar_index(self) -> bool:
        snapshot = self._taskbar_index.snapshot()
        if snapshot.revision != self._taskbar_revision:
            self._taskbar_revision = snapshot.revision
            if snapshot.error is None:
                self._prompt.update_taskbar_entries(
                    self._taskbar_index.current_entries(),
                    announce=self._manual_taskbar_refresh_pending,
                )
            elif self._manual_taskbar_refresh_pending:
                self._prompt.report_taskbar_refresh_error(snapshot.error)
            self._manual_taskbar_refresh_pending = False
        return snapshot.is_refreshing

    def _request_taskbar_refresh(self) -> None:
        self._manual_taskbar_refresh_pending = True
        self._taskbar_index.request_refresh()
        self._watch_visible_indexes()

    def _periodic_taskbar_refresh(self) -> None:
        self._taskbar_index.request_refresh()
        self._watch_visible_indexes()
        self._schedule(self._TASKBAR_REFRESH_MS, self._periodic_taskbar_refresh)

    def _schedule_command(self, command: str) -> None:
        if self._stopped or self._utility_is_busy():
            return
        self._command_pending = True
        delay_ms = 0 if command in self._IN_PROCESS_COMMANDS else self._RUN_DELAY_MS
        self._schedule(delay_ms, lambda: self._run_command(command))

    def _run_command(self, command: str) -> None:
        try:
            if command == "restart_flight":
                if not self._stopped:
                    self.restart_requested = True
                    self.stop()
                return
            if command == "applications":
                self._open_applications()
                return
            if command == "date_time":
                self._open_date_time()
                return
            if command == "theme":
                self._open_theme()
                return
            if command in self._action_config.actions:
                self._quick_actions.run(command)
                return
            action = self._actions.get(command)
            if action is not None:
                self._active_process = action()
                self._watch_active_process()
        finally:
            self._command_pending = False

    def stop(self) -> None:
        """Cancel Flight's timers and close its owned windows and input hook."""

        if self._stopped:
            return
        self._stopped = True
        self._services.stop()
        if self._taskbar_numbers is not None:
            self._taskbar_numbers.stop()
        for timer_id in self._timers:
            self.root.after_cancel(timer_id)
        self._timers.clear()
        self._index_poll_id = None
        self._active_process_poll_id = None
        self._command_pending = False
        self._quick_actions.cancel()
        if self._liftoff_hook is not None:
            self._liftoff_hook.stop()
            self._liftoff_hook = None
        if self._print_key is not None:
            self._print_key.stop()
        prompt = self._cached_prompt or self._prompt
        self._prompt = None
        self._cached_prompt = None
        if prompt is not None:
            prompt.destroy()
        if self._applications_panel is not None:
            self._applications_panel.close()
        if self._date_time_panel is not None:
            self._date_time_panel.close()
        if self._theme_panel is not None:
            self._theme_panel.close()
        self.root.destroy()
        if self._taskbar_icons is not None:
            self._taskbar_icons.close()
            self._taskbar_icons = None

    def _start_workspace_or_prompt(self) -> None:
        """Restore once at takeoff when selected, then offer Deck."""

        if not self._services.workspace_startup_enabled():
            self._open_prompt()
            return
        self._active_process = _run_script("run_workspace.py", "--load-only")
        self._workspace_starting = True
        self._watch_active_process()

    def run(self) -> None:
        """Run one coordinator until CLOSE, RESTART, or console interruption."""

        try:
            self._services.start(self._startup_services)
            self._application_index.request_refresh()
            self._taskbar_index.request_refresh()
            self._schedule(0, self._start_workspace_or_prompt)
            self._schedule(
                self._TASKBAR_REFRESH_MS, self._periodic_taskbar_refresh,
            )
            self._start_activation()
            print(
                "CommDeck Flight running in the background. "
                f"Press {self._command_config.liftoff_shortcut} to open the "
                "deck.",
                flush=True,
            )
            self.root.mainloop()
        finally:
            self.stop()


def _show_configuration_error(error: ConfigurationError) -> None:
    """Show a startup error when Flight cannot load current configuration."""

    from tkinter import TclError, messagebox

    try:
        messagebox.showerror(
            "CommDeck Configuration Error",
            "Flight could not load its configuration. Update "
            "state/config/commands.toml and state/config/actions.toml "
            "to the current format and try again."
            f"\n\n{error}",
        )
    except TclError:
        pass


def main(*, show_taskbar: bool = False) -> int:
    """Run Flight unless a coordinator is already running in this session."""

    instance: WindowsSingleInstance | None = None
    try:
        instance = WindowsSingleInstance()
        if not instance.acquired:
            return 0
        desktop = WindowsFlightDesktop()
        if show_taskbar:
            desktop.set_taskbar_identity()
        runtime = FlightRuntime(
            desktop,
            show_taskbar=show_taskbar,
        )
        runtime.run()
        if runtime.restart_requested:
            instance.close()
            instance = None
            project_root = Path(__file__).resolve().parents[2]
            launcher = (
                project_root / "commdeck.pyw"
                if show_taskbar
                else project_root / "scripts" / "run_flight.py"
            )
            subprocess.Popen([sys.executable, str(launcher)], cwd=project_root)
        return 0
    except KeyboardInterrupt:
        return 0
    except ConfigurationError as error:
        print(f"Flight error: {error}", file=sys.stderr)
        _show_configuration_error(error)
        return 1
    except OSError as error:
        print(f"Flight error: {error}", file=sys.stderr)
        return 1
    finally:
        if instance is not None:
            instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
