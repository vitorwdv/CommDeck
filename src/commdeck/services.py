"""Run explicit, low-cost Windows services owned by Flight.

AWAKE keeps the monitor on and the system awake during reading, presentations,
or other work with little input. It uses a thread-scoped Windows execution-state
request to prevent idle display power-off and system sleep while Flight runs;
manual sleep and laptop lid actions still take precedence. ACTIVE is an
independent optional activity signal for uninterrupted screen use. It sends a
relative mouse-motion event through Windows SendInput after one minute: one
unit right, then one unit left after the next minute, repeating while enabled.
It sends no click or key and stores no cursor history. Windows settings and
organizational policies still apply. Both states end with Flight.
STARTUP toggles a CommDeck shortcut in the current user's Startup folder.
The shortcut targets the root commdeck.pyw launcher directly and uses
the checkout as its working directory. A Windows .pyw association with a
compatible Python installation and a stable checkout path are required.
STARTUP persists until toggled off; Keep Awake and Keep Active end with Flight.
WSSTARTUP toggles automatic workspace restoration at the next Flight takeoff.
Its choice persists in ignored ``state/config/workspace.toml`` as the sole
boolean ``startup_enabled``; the public default is off. Enabling it does not
load immediately or change Windows Startup. Loading uses the existing trusted
``state/workspace.json`` snapshot, starts missing applications and maximizes
their windows. See ``workspace`` for its stored data and launch boundary.
M toggles the default microphone and S the default playback device through
Core Audio. These are persistent Windows setting toggles, not installed
Windows services. Their #on state means unmuted; #off means muted. Status is
read from Windows on demand, and missing devices raise an error. No audio is
recorded, no audio streams are opened, and volume is preserved. See ``audio``
for default-device scope and the independent diagnostic entry point. Audio
state is never set at Flight startup or restored at shutdown.
Keep Awake and Keep Active can be enabled automatically at takeoff through
their validated ``start_enabled`` command settings. Runtime toggles are held
only in memory and never rewrite configuration. Both services have
``start_enabled = true`` in the checked-in defaults; set it to ``false`` in
``state/config/commands.toml`` and restart Flight to start either service off.
The workspace preference adds no history or telemetry.
"""

from __future__ import annotations

import ctypes
import os
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

from commdeck.configuration import ConfigurationError, config_path, read_toml


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
KEEP_ACTIVE_INTERVAL_MS = 60_000
STARTUP_NAME = "CommDeck.lnk"
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001


class MouseInput(ctypes.Structure):
    """Win32 MOUSEINPUT structure for one relative motion event."""

    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouse_data", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class KeyboardInput(ctypes.Structure):
    """Win32 KEYBDINPUT structure required to size the INPUT union."""

    _fields_ = [
        ("virtual_key", ctypes.c_ushort),
        ("scan_code", ctypes.c_ushort),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class HardwareInput(ctypes.Structure):
    """Win32 HARDWAREINPUT structure required to size the INPUT union."""

    _fields_ = [
        ("message", ctypes.c_uint32),
        ("parameter_low", ctypes.c_ushort),
        ("parameter_high", ctypes.c_ushort),
    ]


class InputValue(ctypes.Union):
    """Win32 INPUT union."""

    _fields_ = [
        ("mouse", MouseInput),
        ("keyboard", KeyboardInput),
        ("hardware", HardwareInput),
    ]


class Input(ctypes.Structure):
    """Win32 INPUT structure used by Keep Active."""

    _anonymous_ = ("value",)
    _fields_ = [("type", ctypes.c_uint32), ("value", InputValue)]


class ServiceDesktop(Protocol):
    """Expose the small Windows effects needed by Flight services."""

    def set_keep_awake(self, enabled: bool) -> None: ...
    def send_mouse_move(self, delta_x: int) -> None: ...
    def startup_enabled(self) -> bool: ...
    def set_startup(self, enabled: bool) -> None: ...


class AudioMuteDesktop(Protocol):
    """Expose default-device mute without audio recording or key injection."""

    def get_mute(self, device: str) -> bool: ...
    def toggle_mute(self, device: str) -> bool: ...


AUDIO_SERVICE_DEVICES = {"microphone": "microphone", "sound": "speakers"}


def _com_guid(value: str) -> ctypes.Array[ctypes.c_char]:
    return ctypes.create_string_buffer(uuid.UUID(value).bytes_le)


def _com_method(
    interface: ctypes.c_void_p,
    index: int,
    restype: object,
    *argument_types: object,
) -> object:
    vtable = ctypes.cast(
        interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    return ctypes.WINFUNCTYPE(
        restype, ctypes.c_void_p, *argument_types
    )(vtable[index])


def _check_hresult(result: int, action: str) -> None:
    if result < 0:
        raise OSError(f"{action} failed (HRESULT 0x{result & 0xFFFFFFFF:08X})")


def _create_shortcut(
    link: Path, target: Path, working_directory: Path
) -> None:
    """Save one Windows Shell Link through IShellLinkW and IPersistFile."""

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    _check_hresult(ole32.CoInitializeEx(None, 2), "COM initialization")
    shell_link = ctypes.c_void_p()
    persist_file = ctypes.c_void_p()
    try:
        class_id = _com_guid("00021401-0000-0000-C000-000000000046")
        shell_iid = _com_guid("000214F9-0000-0000-C000-000000000046")
        persist_iid = _com_guid("0000010B-0000-0000-C000-000000000046")
        _check_hresult(
            ole32.CoCreateInstance(
                class_id, None, 1, shell_iid, ctypes.byref(shell_link)
            ),
            "Shell Link creation",
        )
        _check_hresult(
            _com_method(shell_link, 20, ctypes.c_long, ctypes.c_wchar_p)(
                shell_link, str(target)
            ),
            "Shortcut target",
        )
        _check_hresult(
            _com_method(shell_link, 9, ctypes.c_long, ctypes.c_wchar_p)(
                shell_link, str(working_directory)
            ),
            "Shortcut working directory",
        )
        _check_hresult(
            _com_method(shell_link, 15, ctypes.c_long, ctypes.c_int)(
                shell_link, 7
            ),
            "Shortcut window state",
        )
        _check_hresult(
            _com_method(
                shell_link, 0, ctypes.c_long,
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            )(shell_link, persist_iid, ctypes.byref(persist_file)),
            "Shortcut persistence interface",
        )
        _check_hresult(
            _com_method(
                persist_file, 6, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int
            )(persist_file, str(link), 1),
            "Shortcut save",
        )
    finally:
        if persist_file.value:
            _com_method(persist_file, 2, ctypes.c_ulong)(persist_file)
        if shell_link.value:
            _com_method(shell_link, 2, ctypes.c_ulong)(shell_link)
        ole32.CoUninitialize()


class WindowsServiceDesktop:
    """Call Windows power, pointer, and current-user Startup interfaces."""

    def __init__(self, project_root: Path | None = None) -> None:
        self._project_root = project_root or Path(__file__).resolve().parents[2]
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise OSError("APPDATA is unavailable; cannot locate user Startup folder")
        self._startup_link = (
            Path(appdata) / "Microsoft" / "Windows" / "Start Menu"
            / "Programs" / "Startup" / STARTUP_NAME
        )
        self._kernel32 = ctypes.windll.kernel32
        self._kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
        self._kernel32.SetThreadExecutionState.restype = ctypes.c_uint
        self._user32 = ctypes.windll.user32
        self._user32.SendInput.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(Input),
            ctypes.c_int,
        ]
        self._user32.SendInput.restype = ctypes.c_uint32

    def set_keep_awake(self, enabled: bool) -> None:
        """Set or clear the current thread's system and display request."""

        flags = (
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
            if enabled
            else ES_CONTINUOUS
        )
        if not self._kernel32.SetThreadExecutionState(flags):
            raise ctypes.WinError()

    def send_mouse_move(self, delta_x: int) -> None:
        """Inject one relative horizontal motion event into the input stream."""

        event = Input(
            type=INPUT_MOUSE,
            value=InputValue(
                mouse=MouseInput(
                    dx=delta_x,
                    flags=MOUSEEVENTF_MOVE,
                )
            ),
        )
        inserted = self._user32.SendInput(
            1,
            ctypes.byref(event),
            ctypes.sizeof(Input),
        )
        if inserted != 1:
            raise ctypes.WinError(ctypes.get_last_error())

    def startup_enabled(self) -> bool:
        """Report whether the CommDeck user Startup shortcut exists."""

        return self._startup_link.is_file()

    def set_startup(self, enabled: bool) -> None:
        """Create or remove the fixed current-user source launcher shortcut."""

        link = self._startup_link
        if not enabled:
            link.unlink(missing_ok=True)
            return
        if link.exists():
            raise FileExistsError(f"Startup shortcut already exists: {link}")
        link.parent.mkdir(parents=True, exist_ok=True)
        _create_shortcut(
            link,
            self._project_root / "commdeck.pyw",
            self._project_root,
        )


class ServiceController:
    """Own Flight services, their live state, and shutdown cleanup."""

    def __init__(
        self,
        desktop: ServiceDesktop,
        schedule: Callable[[int, Callable[[], None]], str],
        cancel: Callable[[str], None],
        *,
        audio: AudioMuteDesktop | None = None,
        workspace_config: Path | None = None,
    ) -> None:
        self._desktop = desktop
        self._audio_desktop = audio
        self._schedule = schedule
        self._cancel = cancel
        self._awake = False
        self._active = False
        self._active_timer: str | None = None
        self._next_delta = 1
        self._workspace_config = workspace_config

    def _workspace_path(self) -> Path:
        return self._workspace_config or config_path("workspace.toml")

    def workspace_startup_enabled(self) -> bool:
        """Read the persistent, validated workspace takeoff preference."""

        data = read_toml(self._workspace_path())
        enabled = data.get("startup_enabled")
        if set(data) != {"startup_enabled"} or not isinstance(enabled, bool):
            raise ConfigurationError(
                "workspace.toml must contain only startup_enabled = true or false"
            )
        return enabled

    def start(self, targets: Iterable[str]) -> None:
        """Enable configured session services at Flight takeoff."""

        for target in targets:
            if target not in {"keep_awake", "keep_active"}:
                raise ValueError(f"Unsupported startup Service target: {target}")
            if not self.enabled(target):
                self.toggle(target)

    def enabled(self, target: str) -> bool:
        """Return the current state of one toggleable Service target."""

        if target == "workspace_startup":
            return self.workspace_startup_enabled()
        if target in AUDIO_SERVICE_DEVICES:
            return not self._audio().get_mute(AUDIO_SERVICE_DEVICES[target])
        if target == "keep_awake":
            return self._awake
        if target == "keep_active":
            return self._active
        if target == "windows_startup":
            return self._desktop.startup_enabled()
        raise ValueError(f"Unsupported Service target: {target}")

    def toggle(self, target: str) -> bool:
        """Flip one allowlisted state and return its new value."""

        if target == "workspace_startup":
            enabled = not self.workspace_startup_enabled()
            path = self._workspace_path()
            temporary = path.with_suffix(".toml.tmp")
            temporary.write_text(
                f"startup_enabled = {str(enabled).lower()}\n", encoding="utf-8",
            )
            temporary.replace(path)
            return enabled
        if target in AUDIO_SERVICE_DEVICES:
            return not self._audio().toggle_mute(AUDIO_SERVICE_DEVICES[target])
        if target == "keep_awake":
            new_state = not self._awake
            self._desktop.set_keep_awake(new_state)
            self._awake = new_state
            return new_state
        if target == "keep_active":
            self._active = not self._active
            if self._active:
                self._next_delta = 1
                self._active_timer = self._schedule(
                    KEEP_ACTIVE_INTERVAL_MS, self._move_for_keep_active
                )
            elif self._active_timer is not None:
                self._cancel(self._active_timer)
                self._active_timer = None
            return self._active
        if target == "windows_startup":
            new_state = not self._desktop.startup_enabled()
            self._desktop.set_startup(new_state)
            return new_state
        raise ValueError(f"Unsupported Service target: {target}")

    def _audio(self) -> AudioMuteDesktop:
        if self._audio_desktop is None:
            from commdeck.audio import WindowsAudioDesktop

            self._audio_desktop = WindowsAudioDesktop()
        return self._audio_desktop

    def _move_for_keep_active(self) -> None:
        self._active_timer = None
        if not self._active:
            return
        try:
            self._desktop.send_mouse_move(self._next_delta)
        except OSError:
            self._active = False
            raise
        self._next_delta *= -1
        if self._active:
            self._active_timer = self._schedule(
                KEEP_ACTIVE_INTERVAL_MS, self._move_for_keep_active
            )

    def stop(self) -> None:
        """Release session resources, preserving Startup and Windows audio state."""

        if self._active_timer is not None:
            self._cancel(self._active_timer)
            self._active_timer = None
        self._active = False
        if self._awake:
            self._desktop.set_keep_awake(False)
            self._awake = False
