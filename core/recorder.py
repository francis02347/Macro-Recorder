from __future__ import annotations

import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

from pynput import keyboard, mouse

from core.models import MacroAction, image_to_base64
from core.vision import capture_patch_around
from core.win32_utils import WindowInfo, get_foreground_window_info, get_window_at_point


MODIFIER_KEYS = {
    keyboard.Key.ctrl,
    keyboard.Key.ctrl_l,
    keyboard.Key.ctrl_r,
    keyboard.Key.alt,
    keyboard.Key.alt_l,
    keyboard.Key.alt_r,
    keyboard.Key.alt_gr,
    keyboard.Key.shift,
    keyboard.Key.shift_l,
    keyboard.Key.shift_r,
    keyboard.Key.cmd,
    keyboard.Key.cmd_l,
    keyboard.Key.cmd_r,
}

SPECIAL_KEY_NAMES: dict[keyboard.Key, str] = {
    keyboard.Key.enter: "enter",
    keyboard.Key.tab: "tab",
    keyboard.Key.space: "space",
    keyboard.Key.backspace: "backspace",
    keyboard.Key.delete: "delete",
    keyboard.Key.esc: "esc",
    keyboard.Key.up: "up",
    keyboard.Key.down: "down",
    keyboard.Key.left: "left",
    keyboard.Key.right: "right",
    keyboard.Key.home: "home",
    keyboard.Key.end: "end",
    keyboard.Key.page_up: "page_up",
    keyboard.Key.page_down: "page_down",
    keyboard.Key.insert: "insert",
    keyboard.Key.caps_lock: "caps_lock",
    keyboard.Key.print_screen: "print_screen",
    keyboard.Key.f1: "f1",
    keyboard.Key.f2: "f2",
    keyboard.Key.f3: "f3",
    keyboard.Key.f4: "f4",
    keyboard.Key.f5: "f5",
    keyboard.Key.f6: "f6",
    keyboard.Key.f7: "f7",
    keyboard.Key.f8: "f8",
    keyboard.Key.f9: "f9",
    keyboard.Key.f10: "f10",
    keyboard.Key.f11: "f11",
    keyboard.Key.f12: "f12",
}


def _normalize_modifier(key: keyboard.Key | keyboard.KeyCode) -> str | None:
    if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
        return "ctrl"
    if key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
        return "alt"
    if key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r):
        return "shift"
    if key in (keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r):
        return "win"
    return None


def _key_to_token(key: keyboard.Key | keyboard.KeyCode) -> str | None:
    if isinstance(key, keyboard.Key):
        return SPECIAL_KEY_NAMES.get(key)
    if isinstance(key, keyboard.KeyCode):
        # Handle Ctrl+A..Z control characters on Windows via virtual key code
        if key.vk is not None:
            if 0x41 <= key.vk <= 0x5A:
                return chr(key.vk).lower()
            if 0x30 <= key.vk <= 0x39:
                return chr(key.vk)
        if key.char and key.char.isprintable():
            return key.char.lower()
    return None


@dataclass
class RecorderOptions:
    smart_click: bool = True
    smart_click_size: int = 52
    record_moves: bool = True
    move_min_distance: int = 35
    record_delays: bool = True
    min_delay_ms: int = 200
    record_window_changes: bool = True
    ignore_pid: int = 0


class MacroRecorder:
    """Captures mouse, keyboard, SmartClick thumbnails, and active window transitions."""

    def __init__(
        self,
        on_action: Callable[[MacroAction], None],
        on_update_last: Callable[[MacroAction], None] | None = None,
        options: RecorderOptions | None = None,
    ) -> None:
        self.on_action = on_action
        self.on_update_last = on_update_last
        self.options = options or RecorderOptions(ignore_pid=os.getpid())
        if not self.options.ignore_pid:
            self.options.ignore_pid = os.getpid()

        self._lock = threading.RLock()
        self._running = False
        self._mouse_listener: mouse.Listener | None = None
        self._key_listener: keyboard.Listener | None = None

        self._last_event_time: float = 0.0
        self._pressed_modifiers: set[str] = set()
        self._text_buffer: list[str] = []

        self._move_start: tuple[int, int] | None = None
        self._move_last: tuple[int, int] | None = None

        self._last_window_sig: tuple[str, str] | None = None
        self._last_click_meta: tuple[float, int, int, str, MacroAction] | None = None

    @property
    def is_recording(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._last_event_time = time.monotonic()
            self._pressed_modifiers.clear()
            self._text_buffer.clear()
            self._move_start = None
            self._move_last = None
            self._last_window_sig = None
            self._last_click_meta = None

            self._mouse_listener = mouse.Listener(
                on_move=self._on_move,
                on_click=self._on_click,
                on_scroll=self._on_scroll,
            )
            self._key_listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=self._on_key_release,
            )
            self._mouse_listener.start()
            self._key_listener.start()

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            self._flush_text_locked()
            self._flush_move_locked()
            ml = self._mouse_listener
            kl = self._key_listener
            self._mouse_listener = None
            self._key_listener = None

        if ml:
            ml.stop()
        if kl:
            kl.stop()

    def _emit_locked(self, action: MacroAction, insert_delay: bool = True) -> None:
        now = time.monotonic()
        if insert_delay and self.options.record_delays and self._last_event_time > 0:
            elapsed_ms = int((now - self._last_event_time) * 1000)
            if elapsed_ms >= self.options.min_delay_ms:
                wait_action = MacroAction("wait", {"ms": elapsed_ms})
                self.on_action(wait_action)
        self._last_event_time = now
        self.on_action(action)

    def _maybe_record_window_locked(self, info: WindowInfo | None) -> None:
        if not self.options.record_window_changes or info is None:
            return
        if info.pid == self.options.ignore_pid:
            return
        if not info.process and not info.title:
            return
        sig = (info.process, info.title)
        if sig != self._last_window_sig:
            self._last_window_sig = sig
            self._emit_locked(
                MacroAction(
                    "window_change",
                    {
                        "process": info.process,
                        "title": info.title,
                        "timeout": 10.0,
                    },
                ),
                insert_delay=False,
            )

    def _flush_text_locked(self) -> None:
        if not self._text_buffer:
            return
        text = "".join(self._text_buffer)
        self._text_buffer.clear()
        self._emit_locked(MacroAction("type_text", {"text": text}), insert_delay=False)

    def _flush_move_locked(self) -> None:
        if not self.options.record_moves or not self._move_start or not self._move_last:
            self._move_start = None
            self._move_last = None
            return
        sx, sy = self._move_start
        ex, ey = self._move_last
        self._move_start = None
        self._move_last = None
        dist = math.hypot(ex - sx, ey - sy)
        if dist >= self.options.move_min_distance:
            self._emit_locked(
                MacroAction(
                    "mouse_move",
                    {"from_x": sx, "from_y": sy, "x": ex, "y": ey, "duration_ms": 180},
                ),
                insert_delay=False,
            )

    def _on_move(self, x: int, y: int) -> None:
        with self._lock:
            if not self._running or not self.options.record_moves:
                return
            ix, iy = int(x), int(y)
            if self._move_start is None:
                self._move_start = (ix, iy)
            self._move_last = (ix, iy)

    def _on_click(self, x: int, y: int, button: mouse.Button, pressed: bool) -> None:
        if not pressed:
            return
        ix, iy = int(x), int(y)
        win_info = get_window_at_point(ix, iy)
        if win_info and win_info.pid == self.options.ignore_pid:
            return

        btn_name = getattr(button, "name", "left")
        if btn_name not in ("left", "right", "middle"):
            btn_name = "left"

        # Capture visual patch immediately before UI changes if SmartClick is active
        patch_b64: str | None = None
        offset = (0, 0)
        if self.options.smart_click:
            try:
                patch_img, offset = capture_patch_around(ix, iy, self.options.smart_click_size)
                patch_b64 = image_to_base64(patch_img)
            except Exception:
                patch_b64 = None

        with self._lock:
            if not self._running:
                return
            self._flush_text_locked()

            # Check for double-click merge (same button, close position, <420ms)
            now = time.monotonic()
            if self._last_click_meta is not None:
                prev_t, px, py, pbtn, prev_action = self._last_click_meta
                if (
                    pbtn == btn_name
                    and (now - prev_t) <= 0.42
                    and math.hypot(ix - px, iy - py) <= 8
                    and int(prev_action.params.get("clicks", 1)) == 1
                ):
                    prev_action.params["clicks"] = 2
                    self._last_click_meta = None
                    self._last_event_time = now
                    if self.on_update_last:
                        self.on_update_last(prev_action)
                    return

            self._flush_move_locked()
            self._maybe_record_window_locked(win_info)

            if patch_b64:
                action = MacroAction(
                    "smart_click",
                    {
                        "button": btn_name,
                        "clicks": 1,
                        "x": ix,
                        "y": iy,
                        "offset_x": offset[0],
                        "offset_y": offset[1],
                        "confidence": 0.85,
                        "timeout": 5.0,
                        "fallback_to_coords": True,
                        "image_b64": patch_b64,
                    },
                )
            else:
                action = MacroAction(
                    "mouse_click",
                    {"button": btn_name, "clicks": 1, "x": ix, "y": iy},
                )

            self._emit_locked(action, insert_delay=True)
            self._last_click_meta = (now, ix, iy, btn_name, action)

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        ix, iy = int(x), int(y)
        win_info = get_window_at_point(ix, iy)
        if win_info and win_info.pid == self.options.ignore_pid:
            return
        with self._lock:
            if not self._running:
                return
            self._flush_text_locked()
            self._flush_move_locked()
            self._maybe_record_window_locked(win_info)
            self._emit_locked(
                MacroAction(
                    "mouse_scroll",
                    {"x": ix, "y": iy, "dx": int(dx), "dy": int(dy)},
                ),
                insert_delay=True,
            )

    def _on_key_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        # Ignore control hotkeys handled at app level
        if key in (keyboard.Key.f8, keyboard.Key.f9, keyboard.Key.esc):
            return

        mod = _normalize_modifier(key)
        with self._lock:
            if not self._running:
                return
            if mod:
                self._pressed_modifiers.add(mod)
                return

            fg = get_foreground_window_info()
            if fg and fg.pid == self.options.ignore_pid:
                return

            self._flush_move_locked()
            self._maybe_record_window_locked(fg)

            non_shift_mods = [m for m in ("ctrl", "alt", "win") if m in self._pressed_modifiers]

            # Hotkey combination (Ctrl/Alt/Win + key)
            if non_shift_mods:
                self._flush_text_locked()
                token = _key_to_token(key)
                if token:
                    combo_parts = list(non_shift_mods)
                    if "shift" in self._pressed_modifiers:
                        combo_parts.append("shift")
                    combo_parts.append(token)
                    self._emit_locked(
                        MacroAction("key_press", {"keys": "+".join(combo_parts)}),
                        insert_delay=True,
                    )
                return

            # Printable character typing (coalesced into type_text)
            if isinstance(key, keyboard.KeyCode) and key.char and key.char.isprintable():
                if not self._text_buffer:
                    # Insert wait before starting a new text sequence
                    now = time.monotonic()
                    if self.options.record_delays and self._last_event_time > 0:
                        elapsed_ms = int((now - self._last_event_time) * 1000)
                        if elapsed_ms >= self.options.min_delay_ms:
                            self.on_action(MacroAction("wait", {"ms": elapsed_ms}))
                    self._last_event_time = now
                self._text_buffer.append(key.char)
                self._last_event_time = time.monotonic()
                return

            if key == keyboard.Key.space and self._text_buffer:
                self._text_buffer.append(" ")
                self._last_event_time = time.monotonic()
                return

            if key == keyboard.Key.backspace and self._text_buffer:
                self._text_buffer.pop()
                self._last_event_time = time.monotonic()
                return

            # Other special keys (Enter, Tab, Arrows, Function keys, etc.)
            self._flush_text_locked()
            token = _key_to_token(key)
            if token:
                if "shift" in self._pressed_modifiers and token in (
                    "tab",
                    "left",
                    "right",
                    "up",
                    "down",
                    "home",
                    "end",
                ):
                    token = f"shift+{token}"
                self._emit_locked(MacroAction("key_press", {"keys": token}), insert_delay=True)

    def _on_key_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        mod = _normalize_modifier(key)
        if mod:
            with self._lock:
                self._pressed_modifiers.discard(mod)
