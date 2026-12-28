from __future__ import annotations

import ctypes
import logging
import os
import threading
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
FIRST_HOTKEY_ID = 0x4D00

_MODIFIERS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "cmd": MOD_WIN,
    "super": MOD_WIN,
}
_KEYS = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "pause": 0x13,
    "caps_lock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "page_up": 0x21,
    "pageup": 0x21,
    "page_down": 0x22,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "print_screen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
}
_ALIASES = {
    "control": "ctrl",
    "cmd": "win",
    "super": "win",
    "escape": "esc",
    "return": "enter",
    "del": "delete",
    "pageup": "page_up",
    "pagedown": "page_down",
}

_logger = logging.getLogger("macro_recorder")


def parse_hotkey(value: str) -> tuple[int, int]:
    """Convert the app's hotkey syntax into RegisterHotKey modifiers and VK."""
    tokens = [
        _ALIASES.get(part.strip().lower(), part.strip().lower())
        for part in str(value).split("+")
        if part.strip()
    ]
    if not tokens:
        raise ValueError("No key was assigned.")

    modifiers = MOD_NOREPEAT
    key_tokens: list[str] = []
    for token in tokens:
        if token in _MODIFIERS:
            modifiers |= _MODIFIERS[token]
        else:
            key_tokens.append(token)
    if len(key_tokens) != 1:
        raise ValueError(
            "Windows global hotkeys need exactly one non-modifier key; "
            "modifier-only shortcuts are not supported."
        )

    key_token = key_tokens[0]
    if len(key_token) == 1 and key_token.isalpha():
        virtual_key = ord(key_token.upper())
    elif len(key_token) == 1 and key_token.isdigit():
        virtual_key = ord(key_token)
    elif key_token.startswith("f") and key_token[1:].isdigit():
        number = int(key_token[1:])
        if not 1 <= number <= 24:
            raise ValueError(f"Unsupported function key: {key_token}")
        virtual_key = 0x70 + number - 1
    elif key_token in _KEYS:
        virtual_key = _KEYS[key_token]
    elif len(key_token) == 1 and os.name == "nt":
        # Preserve punctuation keys captured by pynput, including Shift needs.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
        user32.VkKeyScanW.restype = ctypes.c_short
        translated = user32.VkKeyScanW(key_token)
        if translated == -1:
            raise ValueError(f"Windows cannot register this key: {key_token!r}")
        virtual_key = translated & 0xFF
        shift_state = (translated >> 8) & 0xFF
        if shift_state & 1:
            modifiers |= MOD_SHIFT
        if shift_state & 2:
            modifiers |= MOD_CONTROL
        if shift_state & 4:
            modifiers |= MOD_ALT
    else:
        raise ValueError(f"Unsupported global hotkey key: {key_token!r}")

    return modifiers, virtual_key


class WindowsGlobalHotkeys:
    """Dispatch system-wide shortcuts on a dedicated Win32 message-loop thread."""

    def __init__(
        self,
        callback: Callable[[str], None],
    ) -> None:
        if os.name != "nt":
            raise OSError("RegisterHotKey is available only on Windows.")
        self._callback = callback
        self._bridge = _HotkeySignals()
        self._bridge.activated.connect(
            self._callback, Qt.ConnectionType.QueuedConnection
        )
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.PeekMessageW.restype = wintypes.BOOL
        self._user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.GetMessageW.restype = ctypes.c_int
        self._user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        self._user32.PostThreadMessageW.restype = wintypes.BOOL
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self._bindings: dict[str, str] = {}
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._registration_errors: list[str] = []

    def set_bindings(self, bindings: dict[str, str]) -> list[str]:
        self.close()
        self._bindings = {
            name: value.strip()
            for name, value in bindings.items()
            if value.strip()
        }
        self._ready = threading.Event()
        self._registration_errors = []
        self._thread = threading.Thread(
            target=self._message_loop,
            args=(dict(self._bindings),),
            name="RegisterHotKeyMessageLoop",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(3.0):
            self.close()
            return ["Windows hotkey message thread did not start in time."]
        return list(self._registration_errors)

    def _message_loop(self, bindings: dict[str, str]) -> None:
        registered: dict[int, str] = {}
        try:
            message = wintypes.MSG()
            # Ensure the queue exists before the GUI thread might post WM_QUIT.
            self._user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            self._thread_id = int(self._kernel32.GetCurrentThreadId())

            for offset, (name, value) in enumerate(bindings.items()):
                hotkey_id = FIRST_HOTKEY_ID + offset
                try:
                    modifiers, virtual_key = parse_hotkey(value)
                except ValueError as exc:
                    self._registration_errors.append(
                        f"{name} ({value}): {exc}"
                    )
                    continue
                if not self._user32.RegisterHotKey(
                    None, hotkey_id, modifiers, virtual_key
                ):
                    error_code = ctypes.get_last_error()
                    error_text = ctypes.FormatError(error_code).strip()
                    self._registration_errors.append(
                        f"{name} ({value}): Windows could not register it "
                        f"({error_code}: {error_text})."
                    )
                    continue
                registered[hotkey_id] = name

            self._ready.set()
            while True:
                result = self._user32.GetMessageW(
                    ctypes.byref(message), None, 0, 0
                )
                if result <= 0:
                    break
                if message.message == WM_HOTKEY:
                    name = registered.get(int(message.wParam))
                    if name:
                        self._bridge.activated.emit(name)
        except Exception:
            _logger.exception("Native global hotkey message loop failed")
        finally:
            self._ready.set()
            for hotkey_id in registered:
                self._user32.UnregisterHotKey(None, hotkey_id)
            self._thread_id = 0

    def close(self) -> None:
        thread = self._thread
        if thread is None:
            return
        if thread.is_alive():
            if self._thread_id:
                self._user32.PostThreadMessageW(
                    self._thread_id, 0x0012, 0, 0  # WM_QUIT
                )
            thread.join(timeout=2.0)
        if thread.is_alive():
            raise RuntimeError("Windows hotkey message thread did not stop.")
        self._thread = None


class _HotkeySignals(QObject):
    activated = Signal(str)
