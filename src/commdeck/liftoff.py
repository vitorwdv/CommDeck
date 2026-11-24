"""Deliver the configured Liftoff chord through a Windows keyboard hook.

The low-level hook runs on a dedicated message-loop thread, tracks only the
configured virtual keys, ignores injected input, and queues one notification
for each inactive-to-active chord transition. A separate dispatcher invokes
Flight's thread-safe Tk event relay so the hook callback always returns quickly.
No general keyboard input is stored or exposed.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
from collections.abc import Callable, Iterable


class Point(ctypes.Structure):
    """Win32 POINT structure used inside MSG."""

    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class Message(ctypes.Structure):
    """Win32 MSG structure used by the hook thread's message loop."""

    _fields_ = [
        ("window", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wparam", ctypes.c_size_t),
        ("lparam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("point", Point),
        ("private", ctypes.c_uint32),
    ]


class KeyboardHookData(ctypes.Structure):
    """Win32 KBDLLHOOKSTRUCT delivered to a low-level keyboard hook."""

    _fields_ = [
        ("virtual_key", ctypes.c_uint32),
        ("scan_code", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("extra_info", ctypes.c_size_t),
    ]


class LiftoffChordState:
    """Track configured key transitions and report new complete chords."""

    def __init__(
        self,
        virtual_keys: Iterable[int],
        initially_pressed: Iterable[int] = (),
    ) -> None:
        keys = frozenset(virtual_keys)
        if not keys:
            raise ValueError("Liftoff requires at least one virtual key")
        self._keys = keys
        self._pressed = set(initially_pressed) & keys

    def update(self, virtual_key: int, pressed: bool) -> bool:
        """Return true only when this event newly completes the chord."""

        if virtual_key not in self._keys:
            return False
        was_complete = self._keys <= self._pressed
        if pressed:
            self._pressed.add(virtual_key)
        else:
            self._pressed.discard(virtual_key)
        return not was_complete and self._keys <= self._pressed


class WindowsLiftoffHook:
    """Deliver Liftoff transitions from a dedicated native hook thread."""

    _WH_KEYBOARD_LL = 13
    _WM_KEYDOWN = 0x0100
    _WM_KEYUP = 0x0101
    _WM_SYSKEYDOWN = 0x0104
    _WM_SYSKEYUP = 0x0105
    _WM_QUIT = 0x0012
    _LLKHF_INJECTED = 0x10
    _PM_NOREMOVE = 0x0000

    def __init__(
        self,
        virtual_keys: Iterable[int],
        on_liftoff: Callable[[], None],
        *,
        ignore_injected: bool = True,
    ) -> None:
        if sys.platform != "win32":
            raise OSError("Liftoff hooks currently support Windows only")
        self._virtual_keys = tuple(dict.fromkeys(virtual_keys))
        if not self._virtual_keys:
            raise ValueError("Liftoff requires at least one virtual key")
        self._on_liftoff = on_liftoff
        self._ignore_injected = ignore_injected
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            ctypes.c_int,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        )
        self._callback = self._callback_type(self._handle_key_event)
        self._declare_functions()
        self._hook_handle: int | None = None
        self._hook_thread: threading.Thread | None = None
        self._dispatch_thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._state: LiftoffChordState | None = None
        self._notifications: queue.Queue[object | None] = queue.Queue()

    def _declare_functions(self) -> None:
        self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self._user32.GetAsyncKeyState.restype = ctypes.c_short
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
        self._user32.GetMessageW.argtypes = [
            ctypes.POINTER(Message),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        self._user32.GetMessageW.restype = ctypes.c_int
        self._user32.PeekMessageW.argtypes = [
            ctypes.POINTER(Message),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
        ]
        self._user32.PeekMessageW.restype = ctypes.c_bool
        self._user32.PostThreadMessageW.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        self._user32.PostThreadMessageW.restype = ctypes.c_bool
        self._kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        self._kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = ctypes.c_uint32

    def _handle_key_event(self, code: int, message: int, data_address: int) -> int:
        try:
            if code >= 0 and self._state is not None:
                data = ctypes.cast(
                    data_address,
                    ctypes.POINTER(KeyboardHookData),
                ).contents
                if not (
                    self._ignore_injected
                    and data.flags & self._LLKHF_INJECTED
                ):
                    if message in (self._WM_KEYDOWN, self._WM_SYSKEYDOWN):
                        triggered = self._state.update(
                            data.virtual_key,
                            True,
                        )
                    elif message in (self._WM_KEYUP, self._WM_SYSKEYUP):
                        triggered = self._state.update(
                            data.virtual_key,
                            False,
                        )
                    else:
                        triggered = False
                    if triggered:
                        self._notifications.put_nowait(object())
        except Exception:
            pass
        return int(
            self._user32.CallNextHookEx(
                self._hook_handle,
                code,
                message,
                data_address,
            )
        )

    def _run_hook(self) -> None:
        try:
            self._thread_id = int(self._kernel32.GetCurrentThreadId())
            message = Message()
            self._user32.PeekMessageW(
                ctypes.byref(message),
                None,
                0,
                0,
                self._PM_NOREMOVE,
            )
            initially_pressed = (
                key
                for key in self._virtual_keys
                if self._user32.GetAsyncKeyState(key) & 0x8000
            )
            self._state = LiftoffChordState(
                self._virtual_keys,
                initially_pressed,
            )
            module_handle = self._kernel32.GetModuleHandleW(None)
            hook_handle = self._user32.SetWindowsHookExW(
                self._WH_KEYBOARD_LL,
                self._callback,
                module_handle,
                0,
            )
            if not hook_handle:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hook_handle = int(hook_handle)
        except BaseException as error:
            self._start_error = error
            self._ready.set()
            return

        self._ready.set()
        try:
            while True:
                result = self._user32.GetMessageW(
                    ctypes.byref(message),
                    None,
                    0,
                    0,
                )
                if result == 0:
                    break
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if self._hook_handle is not None:
                self._user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None

    def _dispatch_notifications(self) -> None:
        while True:
            notification = self._notifications.get()
            if notification is None:
                return
            try:
                self._on_liftoff()
            except Exception:
                pass

    def start(self) -> None:
        """Start the dispatcher and native hook message-loop thread."""

        if self._hook_thread is not None:
            return
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_notifications,
            name="LiftoffEventDispatcher",
            daemon=True,
        )
        self._dispatch_thread.start()
        self._hook_thread = threading.Thread(
            target=self._run_hook,
            name="LiftoffKeyboardHook",
            daemon=True,
        )
        self._hook_thread.start()
        if not self._ready.wait(5.0):
            self.stop()
            raise TimeoutError("Liftoff hook did not start within five seconds")
        if self._start_error is not None:
            error = self._start_error
            self.stop()
            raise OSError(f"Unable to start Liftoff hook: {error}") from error

    def stop(self) -> None:
        """Remove the native hook and stop notification dispatch."""

        hook_thread = self._hook_thread
        if hook_thread is not None and hook_thread.is_alive() and self._thread_id:
            self._user32.PostThreadMessageW(
                self._thread_id,
                self._WM_QUIT,
                0,
                0,
            )
            hook_thread.join(2.0)
        self._hook_thread = None
        self._thread_id = None
        self._notifications.put_nowait(None)
        dispatch_thread = self._dispatch_thread
        if dispatch_thread is not None:
            dispatch_thread.join(0.1)
        self._dispatch_thread = None

    @property
    def is_running(self) -> bool:
        """Return whether the native hook thread is alive."""

        return self._hook_thread is not None and self._hook_thread.is_alive()
