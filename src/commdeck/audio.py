"""Toggle Windows default-device mute without recording or injecting keys.

Deck's M Service toggles the default microphone; S toggles the default playback
device (speakers or headphones). Both use the Windows console/default role,
resolved anew for each invocation, and preserve the volume level. Applications
using a different device or their own mute switch are unaffected. Hardware
privacy switches cannot be overridden. Missing devices and Windows failures
produce an error rather than selecting another device.

Core Audio's IMMDeviceEnumerator and IAudioEndpointVolume are called through
ctypes. Each operation releases its COM interfaces and balances successful COM
initialization on the calling thread. No polling, hooks, audio streams, device
identifiers, recordings, or usage history are collected or persisted. No network
access or additional packages are used. Windows is required.

Run ``uv run --locked python scripts/run_audio.py microphone`` (or ``speakers``)
to inspect mute state without changing it. Add ``--toggle`` to toggle it.
The diagnostic entry point does not start Flight or install global shortcuts.

API provenance: Microsoft Learn's IMMDeviceEnumerator::GetDefaultAudioEndpoint,
IMMDevice::Activate, and IAudioEndpointVolume::GetMute/SetMute documentation.
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager


_DEVICES = {"microphone": 1, "speakers": 0}  # eCapture / eRender
_RPC_E_CHANGED_MODE = -2147417850


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, value: str) -> _Guid:
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


def _method(interface: ctypes.c_void_p, index: int, *types: object) -> object:
    table = ctypes.cast(
        interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    return ctypes.WINFUNCTYPE(
        ctypes.c_int32, ctypes.c_void_p, *types,
    )(table[index])


def _check(result: int, operation: str) -> None:
    if result < 0:
        if result & 0xFFFFFFFF == 0x80070490:  # E_NOTFOUND
            raise OSError(f"No default {operation} is available. "
                          "Check Windows sound settings.")
        raise OSError(
            f"Windows could not access {operation} mute "
            f"(error 0x{result & 0xFFFFFFFF:08X}). Check Windows sound settings."
        )


class WindowsAudioDesktop:
    """Read and change mute on the current Windows default audio devices."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Audio controls currently support Windows only")
        self._ole32 = ctypes.WinDLL("ole32")
        self._ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._ole32.CoInitializeEx.restype = ctypes.c_int32
        self._ole32.CoUninitialize.argtypes = []
        self._ole32.CoUninitialize.restype = None
        self._ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_Guid), ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ole32.CoCreateInstance.restype = ctypes.c_int32

    @contextmanager
    def _endpoint(self, device: str) -> Iterator[ctypes.c_void_p]:
        if device not in _DEVICES:
            raise ValueError("Audio device must be microphone or speakers")
        initialized = self._ole32.CoInitializeEx(None, 2)  # apartment threaded
        if initialized != _RPC_E_CHANGED_MODE:
            _check(initialized, device)
        enumerator = ctypes.c_void_p()
        endpoint = ctypes.c_void_p()
        volume = ctypes.c_void_p()
        try:
            clsid = _Guid.parse("BCDE0395-E52F-467C-8E3D-C4579291692E")
            iid = _Guid.parse("A95664D2-9614-4F35-A746-DE8DB63617E6")
            _check(self._ole32.CoCreateInstance(
                ctypes.byref(clsid), None, 1, ctypes.byref(iid),
                ctypes.byref(enumerator),
            ), device)
            get_default = _method(
                enumerator, 4, ctypes.c_int32, ctypes.c_int32,
                ctypes.POINTER(ctypes.c_void_p),
            )
            _check(get_default(
                enumerator, _DEVICES[device], 0, ctypes.byref(endpoint),
            ), device)  # eConsole, not an application's separate device
            volume_iid = _Guid.parse("5CDF2C82-841E-4546-9722-0CF74078229A")
            activate = _method(
                endpoint, 3, ctypes.POINTER(_Guid), ctypes.c_uint32,
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            )
            _check(activate(
                endpoint, ctypes.byref(volume_iid), 23, None,
                ctypes.byref(volume),
            ), device)
            yield volume
        finally:
            for interface in (volume, endpoint, enumerator):
                if interface.value:
                    _method(interface, 2)(interface)
            if initialized >= 0:
                self._ole32.CoUninitialize()

    @staticmethod
    def _read_mute(volume: ctypes.c_void_p, device: str) -> bool:
        muted = ctypes.c_int32()  # Win32 BOOL, not a one-byte Python bool
        get_mute = _method(volume, 15, ctypes.POINTER(ctypes.c_int32))
        _check(get_mute(volume, ctypes.byref(muted)), device)
        return bool(muted.value)

    @staticmethod
    def _write_mute(
        volume: ctypes.c_void_p, device: str, muted: bool,
    ) -> None:
        set_mute = _method(volume, 14, ctypes.c_int32, ctypes.c_void_p)
        _check(set_mute(volume, int(muted), None), device)

    def get_mute(self, device: str) -> bool:
        """Read the default device's current mute state without changing it."""

        with self._endpoint(device) as volume:
            return self._read_mute(volume, device)

    def set_mute(self, device: str, muted: bool) -> None:
        """Set a default device's mute state, preserving its volume level."""

        if type(muted) is not bool:
            raise ValueError("Mute state must be a boolean")
        with self._endpoint(device) as volume:
            self._write_mute(volume, device, muted)

    def toggle_mute(self, device: str) -> bool:
        """Toggle one endpoint and verify the resulting state before returning."""

        with self._endpoint(device) as volume:
            muted = not self._read_mute(volume, device)
            self._write_mute(volume, device, muted)
            if self._read_mute(volume, device) != muted:
                raise OSError(f"Windows did not change {device} mute state")
            return muted


def main(argv: list[str] | None = None) -> int:
    """Inspect or explicitly toggle one default device from the command line."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device", choices=tuple(_DEVICES))
    parser.add_argument("--toggle", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        desktop = WindowsAudioDesktop()
        muted = (
            desktop.toggle_mute(arguments.device) if arguments.toggle
            else desktop.get_mute(arguments.device)
        )
        print(f"{arguments.device}: {'muted' if muted else 'unmuted'}")
        return 0
    except OSError as error:
        print(f"Audio control error: {error}", file=sys.stderr)
        return 1
