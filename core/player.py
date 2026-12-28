from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from pynput import keyboard, mouse

from core.models import MacroAction, MacroDocument, base64_to_image
from core.vision import (
    capture_screen,
    find_template_on_screen,
    hex_to_rgb,
    rgb_to_hex,
    wait_for_pixel_color,
    wait_for_pixel_conditions,
    wait_for_screen_change,
)
from core.win32_utils import launch_target, wait_and_focus_window


_logger = logging.getLogger("macro_recorder")

VAR_PATTERN = re.compile(r"\{([a-zA-Z0-9_]+)\}")

KEY_MAP: dict[str, keyboard.Key] = {
    "ctrl": keyboard.Key.ctrl_l,
    "control": keyboard.Key.ctrl_l,
    "alt": keyboard.Key.alt_l,
    "shift": keyboard.Key.shift_l,
    "win": keyboard.Key.cmd,
    "cmd": keyboard.Key.cmd,
    "super": keyboard.Key.cmd,
    "enter": keyboard.Key.enter,
    "return": keyboard.Key.enter,
    "tab": keyboard.Key.tab,
    "space": keyboard.Key.space,
    "backspace": keyboard.Key.backspace,
    "delete": keyboard.Key.delete,
    "del": keyboard.Key.delete,
    "esc": keyboard.Key.esc,
    "escape": keyboard.Key.esc,
    "up": keyboard.Key.up,
    "down": keyboard.Key.down,
    "left": keyboard.Key.left,
    "right": keyboard.Key.right,
    "home": keyboard.Key.home,
    "end": keyboard.Key.end,
    "page_up": keyboard.Key.page_up,
    "pageup": keyboard.Key.page_up,
    "page_down": keyboard.Key.page_down,
    "pagedown": keyboard.Key.page_down,
    "insert": keyboard.Key.insert,
    "caps_lock": keyboard.Key.caps_lock,
    "print_screen": keyboard.Key.print_screen,
    "f1": keyboard.Key.f1,
    "f2": keyboard.Key.f2,
    "f3": keyboard.Key.f3,
    "f4": keyboard.Key.f4,
    "f5": keyboard.Key.f5,
    "f6": keyboard.Key.f6,
    "f7": keyboard.Key.f7,
    "f8": keyboard.Key.f8,
    "f9": keyboard.Key.f9,
    "f10": keyboard.Key.f10,
    "f11": keyboard.Key.f11,
    "f12": keyboard.Key.f12,
}

BUTTON_MAP: dict[str, mouse.Button] = {
    "left": mouse.Button.left,
    "right": mouse.Button.right,
    "middle": mouse.Button.middle,
}


def _normalize_hotkey_part(part: str) -> str:
    aliases = {
        "control": "ctrl",
        "cmd": "win",
        "super": "win",
        "escape": "esc",
        "return": "enter",
        "del": "delete",
        "pageup": "page_up",
        "pagedown": "page_down",
    }
    return aliases.get(part.strip().lower(), part.strip().lower())


def normalize_single_key(key: str) -> str:
    """Normalize and validate one key token used by a key-choice action."""
    token = _normalize_hotkey_part(key)
    if token not in KEY_MAP and len(token) != 1:
        raise ValueError(f"Unknown single key token: '{key}'")
    return token


def keyboard_event_token(key: keyboard.Key | keyboard.KeyCode) -> str | None:
    if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
        return "ctrl"
    if key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
        return "alt"
    if key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r):
        return "shift"
    if key in (keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r):
        return "win"

    for token, mapped_key in KEY_MAP.items():
        if key == mapped_key:
            return _normalize_hotkey_part(token)
    if isinstance(key, keyboard.KeyCode):
        vk = key.vk
        if vk is not None:
            if 0x41 <= vk <= 0x5A:
                return chr(vk).lower()
            if 0x30 <= vk <= 0x39:
                return chr(vk)
        if key.char and key.char.isprintable():
            return key.char.lower()
    return None


def wait_for_hotkey(
    keys: str,
    timeout: float,
    should_stop: Callable[[], bool] | None = None,
) -> bool:
    """Wait for a global hotkey; return True if pressed before timeout."""
    target = {
        _normalize_hotkey_part(part)
        for part in keys.split("+")
        if part.strip()
    }
    if not target:
        raise ValueError("Wait for hotkey requires at least one key.")

    pressed: set[str] = set()
    matched = threading.Event()

    def on_press(key: keyboard.Key | keyboard.KeyCode):
        token = keyboard_event_token(key)
        if token:
            pressed.add(token)
            if target.issubset(pressed):
                matched.set()
                return False
        return None

    def on_release(key: keyboard.Key | keyboard.KeyCode):
        token = keyboard_event_token(key)
        if token:
            pressed.discard(token)

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while not matched.is_set() and not (should_stop and should_stop()):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            matched.wait(min(0.05, remaining))
        return matched.is_set()
    finally:
        listener.stop()
        listener.join(timeout=1.0)


def wait_for_key_choice(
    keys: list[str],
    timeout: float,
    should_stop: Callable[[], bool] | None = None,
) -> str | None:
    """Wait for one configured key and return its normalized token."""
    target = {normalize_single_key(key) for key in keys}
    if not target:
        raise ValueError("Wait for key requires at least one key.")

    matched_key: list[str] = []
    matched = threading.Event()

    def on_press(key: keyboard.Key | keyboard.KeyCode):
        token = keyboard_event_token(key)
        if token:
            token = _normalize_hotkey_part(token)
            if token in target:
                matched_key.append(token)
                matched.set()
                return False
        return None

    listener = keyboard.Listener(on_press=on_press)
    listener.start()
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while not matched.is_set() and not (should_stop and should_stop()):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            matched.wait(min(0.05, remaining))
        return matched_key[0] if matched_key else None
    finally:
        listener.stop()
        listener.join(timeout=1.0)


def resolve_variables(text: str, variables: dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        return str(variables[name]) if name in variables else match.group(0)

    return VAR_PATTERN.sub(repl, text)


def build_label_map(actions: list[MacroAction]) -> dict[str, int]:
    """Map action label name (upper-cased for resilient lookup) -> index."""
    labels: dict[str, int] = {}
    for idx, act in enumerate(actions):
        lbl = act.label.strip()
        if lbl and lbl.upper() not in labels:
            labels[lbl.upper()] = idx
    return labels


def resolve_jump_target(
    target: str,
    current_idx: int,
    total_actions: int,
    label_map: dict[str, int],
) -> int:
    t = (target or "$NEXT").strip()
    upper = t.upper()
    if not t or upper == "$NEXT":
        return current_idx + 1
    if upper == "$END":
        return total_actions
    if upper == "$START":
        return 0
    if upper in label_map:
        return label_map[upper]
    raise ValueError(f"Jump target label not found: '{target}'")


def build_loop_table(actions: list[MacroAction]) -> dict[int, int]:
    """Map loop_start index <-> loop_end index (only considering enabled loop markers)."""
    stack: list[int] = []
    pairs: dict[int, int] = {}
    for idx, act in enumerate(actions):
        if not act.enabled:
            continue
        if act.action_type == "loop_start":
            stack.append(idx)
        elif act.action_type == "loop_end":
            if not stack:
                raise ValueError(f"Unmatched Loop End at step {idx + 1}.")
            start_idx = stack.pop()
            pairs[start_idx] = idx
            pairs[idx] = start_idx
    if stack:
        raise ValueError(f"Unclosed Loop Start at step {stack[-1] + 1}.")
    return pairs


@dataclass
class PlaybackCallbacks:
    on_step: Callable[[int, MacroAction], None] | None = None
    on_log: Callable[[str], None] | None = None
    on_variables: Callable[[dict[str, str]], None] | None = None
    on_choice: Callable[[dict[str, object]], object] | None = None
    on_finished: Callable[[bool, str], None] | None = None


class MacroPlayer:
    """Executes a MacroDocument with variable support, loops, SmartClick, and abortable waits."""

    def __init__(
        self,
        document: MacroDocument,
        callbacks: PlaybackCallbacks | None = None,
        screenshots_dir: Path | None = None,
        abort_on_key_press: bool = False,
        abort_on_mouse_move: bool = False,
        restore_mouse_position: bool = False,
        start_index: int = 0,
        action_indices: list[int] | None = None,
    ) -> None:
        self.document = document
        self.callbacks = callbacks or PlaybackCallbacks()
        self.screenshots_dir = screenshots_dir or (Path.cwd() / "captures")
        self.abort_on_key_press = bool(abort_on_key_press)
        self.abort_on_mouse_move = bool(abort_on_mouse_move)
        self.restore_mouse_position = bool(restore_mouse_position)
        self.start_index = max(0, int(start_index))
        self.action_indices = (
            None
            if action_indices is None
            else sorted({int(index) for index in action_indices if 0 <= int(index) < len(document.actions)})
        )
        self._action_index_set = set(self.action_indices or [])
        self._stop_event = threading.Event()
        self._mouse = mouse.Controller()
        self._keyboard = keyboard.Controller()
        self._keyboard_abort_listener: keyboard.Listener | None = None
        self._mouse_abort_listener: mouse.Listener | None = None
        self._waiting_for_hotkey = False

    def stop(self) -> None:
        self._stop_event.set()

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def _log(self, msg: str) -> None:
        if self.callbacks.on_log:
            self.callbacks.on_log(msg)

    def _on_abort_key_press(
        self,
        _key: keyboard.Key | keyboard.KeyCode,
        injected: bool = False,
    ):
        if injected or self._waiting_for_hotkey or self.is_stopped():
            return None
        self._log("Playback aborted by key press.")
        self.stop()
        return False

    def _on_abort_mouse_move(self, _x: int, _y: int, injected: bool = False):
        if injected or self.is_stopped():
            return None
        self._log("Playback aborted by mouse movement.")
        self.stop()
        return False

    def _start_abort_listeners(self) -> None:
        if self.abort_on_key_press:
            try:
                self._keyboard_abort_listener = keyboard.Listener(on_press=self._on_abort_key_press)
                self._keyboard_abort_listener.start()
            except Exception as exc:
                self._keyboard_abort_listener = None
                _logger.exception("Could not start playback keyboard-abort listener")
                self._log(f"Warning: could not monitor keyboard input: {exc}")
        if self.abort_on_mouse_move:
            try:
                self._mouse_abort_listener = mouse.Listener(on_move=self._on_abort_mouse_move)
                self._mouse_abort_listener.start()
            except Exception as exc:
                self._mouse_abort_listener = None
                _logger.exception("Could not start playback mouse-abort listener")
                self._log(f"Warning: could not monitor mouse movement: {exc}")

    def _stop_abort_listeners(self) -> None:
        for listener in (self._keyboard_abort_listener, self._mouse_abort_listener):
            if listener is not None:
                listener.stop()
                listener.join(timeout=1.0)
        self._keyboard_abort_listener = None
        self._mouse_abort_listener = None

    def _sleep_abortable(self, seconds: float) -> bool:
        """Sleep up to `seconds`. Returns False if stopped early."""
        if seconds <= 0:
            return not self._stop_event.is_set()
        end = time.monotonic() + seconds
        while not self._stop_event.is_set():
            remaining = end - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.03, remaining))
        return False

    def run(self) -> tuple[bool, str]:
        self._stop_event.clear()
        original_mouse_position = self._mouse.position if self.restore_mouse_position else None
        self._start_abort_listeners()
        try:
            return self._run_actions()
        finally:
            self._stop_abort_listeners()
            self._waiting_for_hotkey = False
            if original_mouse_position is not None:
                try:
                    self._mouse.position = original_mouse_position
                except Exception as exc:
                    _logger.exception("Could not restore mouse position after playback")
                    self._log(f"Warning: could not restore mouse position: {exc}")

    def _run_actions(self) -> tuple[bool, str]:
        actions = self.document.actions
        if not actions:
            msg = "No actions to execute."
            if self.callbacks.on_finished:
                self.callbacks.on_finished(True, msg)
            return True, msg

        try:
            loop_pairs = build_loop_table(actions)
        except ValueError as exc:
            msg = str(exc)
            self._log(f"Error: {msg}")
            if self.callbacks.on_finished:
                self.callbacks.on_finished(False, msg)
            return False, msg

        label_map = build_label_map(actions)
        variables = dict(self.document.variables)
        speed = max(0.1, float(self.document.speed or 1.0))
        repeat_total = int(self.document.repeat_count)  # 0 = infinite
        iteration = 0

        try:
            while not self._stop_event.is_set():
                iteration += 1
                if repeat_total > 0 and iteration > repeat_total:
                    break
                variables["macro_run"] = str(iteration)
                if self.callbacks.on_variables:
                    self.callbacks.on_variables(dict(variables))
                label = f"{iteration}/{repeat_total}" if repeat_total > 0 else f"{iteration}/∞"
                self._log(f"▶ Starting playback pass {label} (speed {speed:g}x)")

                idx = self.start_index
                # stack of (loop_start_idx, remaining_iterations_or_None_for_infinite, current_iter)
                loop_stack: list[list[int | None]] = []

                while idx < len(actions) and not self._stop_event.is_set():
                    if self.action_indices is not None and idx not in self._action_index_set:
                        idx = next(
                            (selected for selected in self.action_indices if selected > idx),
                            len(actions),
                        )
                        continue

                    action = actions[idx]
                    if not action.enabled:
                        idx += 1
                        continue

                    if self.callbacks.on_step:
                        self.callbacks.on_step(idx, action)

                    if action.action_type == "loop_start":
                        count = int(action.params.get("count", 1))
                        if count == 0:
                            loop_stack.append([idx, None, 1])
                        elif count < 0:
                            idx = loop_pairs[idx] + 1
                            continue
                        else:
                            loop_stack.append([idx, count, 1])
                        variables["loop_index"] = "1"
                        if self.callbacks.on_variables:
                            self.callbacks.on_variables(dict(variables))
                        idx += 1
                        continue

                    if action.action_type == "loop_end":
                        if loop_stack:
                            frame = loop_stack[-1]
                            start_idx = int(frame[0])
                            total_cnt = frame[1]
                            cur_iter = int(frame[2])
                            if total_cnt is None or cur_iter < total_cnt:
                                frame[2] = cur_iter + 1
                                variables["loop_index"] = str(frame[2])
                                if self.callbacks.on_variables:
                                    self.callbacks.on_variables(dict(variables))
                                idx = start_idx + 1
                                continue
                            else:
                                loop_stack.pop()
                        idx += 1
                        continue

                    if action.action_type == "goto":
                        target = resolve_variables(str(action.params.get("target", "$NEXT")), variables)
                        next_idx = resolve_jump_target(target, idx, len(actions), label_map)
                        self._log(f"GOTO -> {target}")
                        idx = next_idx
                        continue

                    jump_target = self._execute_action(action, variables, speed)
                    if self.callbacks.on_variables:
                        self.callbacks.on_variables(dict(variables))
                    if jump_target is not None:
                        idx = resolve_jump_target(jump_target, idx, len(actions), label_map)
                    else:
                        idx += 1

            if self._stop_event.is_set():
                msg = "Playback stopped by user."
                self._log(f"■ {msg}")
                if self.callbacks.on_finished:
                    self.callbacks.on_finished(False, msg)
                return False, msg

            msg = "Playback completed successfully."
            self._log(f"✓ {msg}")
            if self.callbacks.on_finished:
                self.callbacks.on_finished(True, msg)
            return True, msg

        except Exception as exc:
            _logger.exception("Macro playback failed")
            msg = f"Playback error: {exc}"
            self._log(f"✖ {msg}")
            if self.callbacks.on_finished:
                self.callbacks.on_finished(False, msg)
            return False, msg

    def _execute_action(
        self,
        action: MacroAction,
        variables: dict[str, str],
        speed: float,
    ) -> str | None:
        t = action.action_type
        p = action.params

        if t == "wait":
            ms = int(p.get("ms", 500))
            self._sleep_abortable((ms / 1000.0) / speed)
            return

        if t == "wait_hotkey":
            keys = resolve_variables(str(p.get("keys", "alt")), variables).strip().lower()
            timeout = max(0.0, float(p.get("timeout", 120.0)))
            self._log(f"Waiting for hotkey: {keys} (timeout {timeout:g}s)...")
            self._waiting_for_hotkey = True
            try:
                matched = wait_for_hotkey(keys, timeout, self.is_stopped)
            finally:
                self._waiting_for_hotkey = False
            if self.is_stopped():
                return
            if matched:
                on_match = str(p.get("on_match", "$NEXT") or "$NEXT")
                self._log(f"Hotkey detected: {keys}")
                return None if on_match.upper() == "$NEXT" else on_match

            on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
            if on_timeout.upper() == "$ERROR":
                raise TimeoutError(f"Hotkey '{keys}' was not pressed within {timeout:g}s.")
            self._log(f"Hotkey '{keys}' timeout -> jumping to {on_timeout}")
            return on_timeout

        if t == "wait_key":
            configured_routes = p.get("routes", {})
            if not isinstance(configured_routes, dict):
                raise ValueError("Wait for key routes must be a key-to-label mapping.")
            routes = {
                normalize_single_key(str(key)): resolve_variables(str(target), variables).strip()
                for key, target in configured_routes.items()
            }
            if not routes:
                raise ValueError("Wait for key requires at least one configured key.")

            timeout = max(0.0, float(p.get("timeout", 120.0)))
            self._log(
                f"Waiting for key choice: {', '.join(routes)} (timeout {timeout:g}s)..."
            )
            self._waiting_for_hotkey = True
            try:
                pressed_key = wait_for_key_choice(list(routes), timeout, self.is_stopped)
            finally:
                self._waiting_for_hotkey = False

            if self.is_stopped():
                return
            if pressed_key is not None:
                target = routes[pressed_key]
                self._log(f"Key '{pressed_key}' detected -> {target}")
                return None if target.upper() == "$NEXT" else target

            on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
            if on_timeout.upper() == "$ERROR":
                raise TimeoutError(f"No configured key was pressed within {timeout:g}s.")
            self._log(f"Key choice timeout -> jumping to {on_timeout}")
            return on_timeout

        if t == "run":
            path = resolve_variables(str(p.get("path", "")), variables)
            args = resolve_variables(str(p.get("args", "")), variables)
            workdir = resolve_variables(str(p.get("workdir", "")), variables)
            self._log(f"Run: {path} {args}".strip())
            launch_target(path, args, workdir)
            return

        if t == "window_change":
            proc = resolve_variables(str(p.get("process", "")), variables)
            title = resolve_variables(str(p.get("title", "")), variables)
            timeout = float(p.get("timeout", 10.0))
            self._log(f"Waiting for window: {proc} {title}".strip())
            win = wait_and_focus_window(
                process=proc,
                title=title,
                timeout=timeout,
                should_stop=self.is_stopped,
            )
            if win:
                self._log(f"Focused window: {win.process} — {win.title}")
                self._sleep_abortable(0.12)
                on_match = str(p.get("on_match", "$NEXT") or "$NEXT")
                return None if on_match.upper() == "$NEXT" else on_match
            elif not self.is_stopped():
                on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
                if on_timeout.upper() == "$ERROR":
                    raise TimeoutError(f"Window not found within {timeout:g}s: {proc} {title}")
                self._log(f"Window not found within {timeout:g}s -> jumping to {on_timeout}")
                return on_timeout
            return None

        if t == "mouse_move":
            tx, ty = int(p.get("x", 0)), int(p.get("y", 0))
            duration_ms = int(p.get("duration_ms", 160))
            self._smooth_move(tx, ty, (duration_ms / 1000.0) / speed)
            return

        if t == "mouse_click":
            tx, ty = int(p.get("x", 0)), int(p.get("y", 0))
            btn = BUTTON_MAP.get(str(p.get("button", "left")).lower(), mouse.Button.left)
            clicks = int(p.get("clicks", 1))
            self._mouse.position = (tx, ty)
            self._sleep_abortable(0.02)
            self._mouse.click(btn, clicks)
            return

        if t == "smart_click":
            img_b64 = p.get("image_b64")
            btn = BUTTON_MAP.get(str(p.get("button", "left")).lower(), mouse.Button.left)
            clicks = int(p.get("clicks", 1))
            conf = float(p.get("confidence", 0.85))
            timeout = float(p.get("timeout", 5.0))
            offset_x = int(p.get("offset_x", 0))
            offset_y = int(p.get("offset_y", 0))
            fallback = bool(p.get("fallback_to_coords", True))

            target_x, target_y = int(p.get("x", 0)), int(p.get("y", 0))
            if img_b64:
                templ = base64_to_image(img_b64)
                res = find_template_on_screen(
                    templ,
                    min_confidence=conf,
                    timeout=timeout,
                    should_stop=self.is_stopped,
                )
                if self.is_stopped():
                    return
                if res.found:
                    target_x = res.x + offset_x
                    target_y = res.y + offset_y
                    self._log(
                        f"SmartClick matched ({res.confidence * 100:.1f}%) at ({target_x}, {target_y})"
                    )
                elif fallback:
                    self._log(
                        f"SmartClick best match {res.confidence * 100:.1f}% < {conf * 100:.0f}%, "
                        f"falling back to ({target_x}, {target_y})"
                    )
                else:
                    raise TimeoutError(
                        f"SmartClick target not found (best {res.confidence * 100:.1f}%, required {conf * 100:.0f}%)"
                    )

            self._mouse.position = (target_x, target_y)
            self._sleep_abortable(0.03)
            self._mouse.click(btn, clicks)
            return

        if t == "mouse_scroll":
            tx, ty = int(p.get("x", 0)), int(p.get("y", 0))
            dx, dy = int(p.get("dx", 0)), int(p.get("dy", 0))
            self._mouse.position = (tx, ty)
            self._mouse.scroll(dx, dy)
            return

        if t == "type_text":
            text = resolve_variables(str(p.get("text", "")), variables)
            interval = float(p.get("char_delay_ms", 12)) / 1000.0 / speed
            for ch in text:
                if self._stop_event.is_set():
                    return
                if ch == "\n":
                    self._keyboard.tap(keyboard.Key.enter)
                elif ch == "\t":
                    self._keyboard.tap(keyboard.Key.tab)
                else:
                    self._keyboard.type(ch)
                if interval > 0:
                    self._sleep_abortable(interval)
            return

        if t == "key_press":
            combo = resolve_variables(str(p.get("keys", "")), variables).strip().lower()
            repeat = max(1, int(p.get("repeat", 1)))
            delay_s = max(0, int(p.get("repeat_delay_ms", 40))) / 1000.0 / speed
            if combo:
                for i in range(repeat):
                    if self._stop_event.is_set():
                        return None
                    self._press_combo(combo)
                    if i + 1 < repeat and delay_s > 0:
                        self._sleep_abortable(delay_s)
            return None

        if t == "wait_screen_change":
            region = p.get("region")
            threshold = float(p.get("threshold", 2.0))
            timeout = float(p.get("timeout", 15.0))
            self._log(f"Waiting for screen change (≥{threshold:g}%, timeout {timeout:g}s)...")
            changed, pct = wait_for_screen_change(
                region=region,
                threshold_percent=threshold,
                timeout=timeout,
                should_stop=self.is_stopped,
            )
            if self.is_stopped():
                return
            if changed:
                self._log(f"Screen changed ({pct:.2f}% pixels).")
            else:
                raise TimeoutError(
                    f"Screen did not change by ≥{threshold:g}% within {timeout:g}s (max {pct:.2f}%)"
                )
            return

        if t == "wait_pixel_color":
            tx, ty = int(p.get("x", 0)), int(p.get("y", 0))
            color_hex = resolve_variables(str(p.get("color", "#FFFFFF")), variables).strip()
            target_rgb = hex_to_rgb(color_hex)
            tol = int(p.get("tolerance", 10))
            mode = str(p.get("mode", "appear"))
            timeout = float(p.get("timeout", 30.0))
            verb = "appear" if mode == "appear" else "disappear"
            alternative = p.get("or_condition")
            if isinstance(alternative, dict):
                alt_x = int(alternative.get("x", 0))
                alt_y = int(alternative.get("y", 0))
                alt_color = resolve_variables(
                    str(alternative.get("color", "#FFFFFF")), variables
                ).strip()
                alt_rgb = hex_to_rgb(alt_color)
                alt_tol = int(alternative.get("tolerance", tol))
                alt_mode = str(alternative.get("mode", "appear"))
                conditions = [
                    {
                        "x": tx,
                        "y": ty,
                        "target_rgb": target_rgb,
                        "tolerance": tol,
                        "mode": mode,
                    },
                    {
                        "x": alt_x,
                        "y": alt_y,
                        "target_rgb": alt_rgb,
                        "tolerance": alt_tol,
                        "mode": alt_mode,
                    },
                ]
                self._log(
                    "Waiting for either pixel condition: "
                    f"({tx}, {ty}) {verb} {rgb_to_hex(target_rgb)} (±{tol}) OR "
                    f"({alt_x}, {alt_y}) "
                    f"{'disappear' if alt_mode == 'disappear' else 'appear'} "
                    f"{rgb_to_hex(alt_rgb)} (±{alt_tol}) "
                    f"(timeout {timeout:g}s)..."
                )
                matched, matched_indexes, last_rgbs = wait_for_pixel_conditions(
                    conditions,
                    timeout=timeout,
                    match_mode="any",
                    should_stop=self.is_stopped,
                )
                last_rgb = last_rgbs[0]
                matched_condition = (
                    matched_indexes[0] if matched_indexes else 0
                )
            else:
                self._log(
                    f"Waiting for pixel ({tx}, {ty}) color {rgb_to_hex(target_rgb)} (±{tol}) to {verb} (timeout {timeout:g}s)..."
                )
                matched, last_rgb = wait_for_pixel_color(
                    x=tx,
                    y=ty,
                    target_rgb=target_rgb,
                    tolerance=tol,
                    mode=mode,
                    timeout=timeout,
                    should_stop=self.is_stopped,
                )
                matched_condition = 0
            if self.is_stopped():
                return
            if matched:
                on_match = str(p.get("on_match", "$NEXT") or "$NEXT")
                if isinstance(alternative, dict):
                    if matched_condition == 1:
                        tx, ty = alt_x, alt_y
                    last_rgb = last_rgbs[matched_condition]
                self._log(
                    f"Pixel condition met at ({tx}, {ty}): {rgb_to_hex(last_rgb)}"
                    + (f" -> jumping to {on_match}" if on_match.upper() != "$NEXT" else "")
                )
                return None if on_match.upper() == "$NEXT" else on_match
            else:
                on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
                if on_timeout.upper() == "$ERROR":
                    if isinstance(alternative, dict):
                        raise TimeoutError(
                            "Neither pixel condition matched within "
                            f"{timeout:g}s (last colors: "
                            f"({conditions[0]['x']}, {conditions[0]['y']}) "
                            f"{rgb_to_hex(last_rgbs[0])}, "
                            f"({conditions[1]['x']}, {conditions[1]['y']}) "
                            f"{rgb_to_hex(last_rgbs[1])})"
                        )
                    raise TimeoutError(
                        f"Pixel ({tx}, {ty}) did not meet color {rgb_to_hex(target_rgb)} ({verb}) "
                        f"within {timeout:g}s (last seen {rgb_to_hex(last_rgb)})"
                    )
                self._log(
                    (
                        f"Pixel conditions timed out ({timeout:g}s) -> jumping to {on_timeout}"
                        if isinstance(alternative, dict)
                        else f"Pixel ({tx}, {ty}) timeout ({timeout:g}s, last {rgb_to_hex(last_rgb)}) -> jumping to {on_timeout}"
                    )
                )
                return on_timeout

        if t == "screenshot":
            var_name = str(p.get("variable", "imgcapture")).strip() or "imgcapture"
            region = p.get("region")
            out_path_raw = resolve_variables(str(p.get("save_path", "")), variables).strip()
            img, _, _ = capture_screen(region)
            if out_path_raw:
                out_path = Path(out_path_raw)
                out_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                self.screenshots_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                out_path = self.screenshots_dir / f"{var_name}_{stamp}.png"
            img.save(out_path)
            variables[var_name] = str(out_path)
            self._log(f"Captured screenshot -> {var_name} = {out_path}")
            return

        if t == "choice_dialog":
            if self.callbacks.on_choice is None:
                raise RuntimeError("Choice dialog requires an interactive UI callback.")
            raw_choices = p.get("choices", [])
            if not isinstance(raw_choices, list) or len(raw_choices) < 2:
                raise ValueError("Choice dialog requires at least two buttons.")
            choices: list[dict[str, object]] = []
            for choice in raw_choices:
                if not isinstance(choice, dict):
                    raise ValueError("Choice dialog buttons must be configured as objects.")
                text = resolve_variables(str(choice.get("text", "")).strip(), variables)
                mode = str(choice.get("mode", "jump")).strip().lower()
                if not text:
                    raise ValueError("Each choice dialog button needs text.")
                if mode == "inline":
                    actions = choice.get("actions", [])
                    if not isinstance(actions, list) or not actions:
                        raise ValueError(f"Button '{text}' has no inline actions configured.")
                    choices.append({"text": text, "mode": "inline", "actions": actions})
                else:
                    target = resolve_variables(str(choice.get("target", "")).strip(), variables)
                    if not target:
                        raise ValueError(f"Button '{text}' needs a destination label.")
                    choices.append({"text": text, "mode": "jump", "target": target})

            prompt: dict[str, object] = {
                "title": resolve_variables(str(p.get("title", "")).strip(), variables),
                "question": resolve_variables(str(p.get("question", "")).strip(), variables),
                "choices": choices,
                "on_cancel": resolve_variables(
                    str(p.get("on_cancel", "$END") or "$END").strip(), variables
                ),
            }
            if not prompt["question"]:
                raise ValueError("Choice dialog requires a question or message.")
            self._log(f"Showing choice dialog: {prompt['question']}")
            selection = self.callbacks.on_choice(prompt)
            if self.is_stopped():
                return
            if selection is None:
                return
            if isinstance(selection, dict):
                mode = str(selection.get("mode", "jump")).strip().lower()
                if mode == "inline":
                    raw_actions = selection.get("actions", [])
                    if not isinstance(raw_actions, list):
                        raise ValueError("Selected button has an invalid inline action list.")
                    inline_actions = [
                        MacroAction.from_dict(item)
                        for item in raw_actions
                        if isinstance(item, dict)
                    ]
                    self._run_inline_actions(inline_actions, variables, speed)
                    return
                target = str(selection.get("target", "")).strip()
            else:
                # Also accept a plain target string from older/custom UI callbacks.
                target = str(selection).strip()
            if not target:
                raise ValueError("Selected button has no destination or inline actions.")
            if target.upper() == "$ERROR":
                raise RuntimeError("Choice dialog was cancelled.")
            return None if target.upper() == "$NEXT" else target

        if t == "set_variable":
            name = str(p.get("name", "var")).strip()
            value = resolve_variables(str(p.get("value", "")), variables)
            if name:
                variables[name] = value
                self._log(f"Variable {name} = {value}")
            return

        if t == "save_variable":
            name = str(p.get("name", "var")).strip()
            path_str = resolve_variables(str(p.get("path", "")), variables).strip()
            append = bool(p.get("append", False))
            if not path_str:
                raise ValueError("Save variable requires a destination file path.")
            target = Path(path_str)
            target.parent.mkdir(parents=True, exist_ok=True)
            val = variables.get(name, "")
            mode = "a" if append else "w"
            with target.open(mode, encoding="utf-8") as fh:
                fh.write(val + ("\n" if append else ""))
            self._log(f"Saved {{{name}}} -> {target}")
            return

    def _run_inline_actions(
        self,
        actions: list[MacroAction],
        variables: dict[str, str],
        speed: float,
    ) -> None:
        """Run a branch-local action sequence without adding it to the parent macro."""
        if not actions:
            return

        loop_pairs = build_loop_table(actions)
        label_map = build_label_map(actions)
        loop_stack: list[list[int | None]] = []
        idx = 0

        while idx < len(actions) and not self._stop_event.is_set():
            action = actions[idx]
            if not action.enabled:
                idx += 1
                continue

            if action.action_type == "loop_start":
                count = int(action.params.get("count", 1))
                if count < 0:
                    idx = loop_pairs[idx] + 1
                    continue
                loop_stack.append([idx, None if count == 0 else count, 1])
                variables["loop_index"] = "1"
                if self.callbacks.on_variables:
                    self.callbacks.on_variables(dict(variables))
                idx += 1
                continue

            if action.action_type == "loop_end":
                if loop_stack:
                    frame = loop_stack[-1]
                    start_idx = int(frame[0])
                    total_count = frame[1]
                    current_iteration = int(frame[2])
                    if total_count is None or current_iteration < total_count:
                        frame[2] = current_iteration + 1
                        variables["loop_index"] = str(frame[2])
                        if self.callbacks.on_variables:
                            self.callbacks.on_variables(dict(variables))
                        idx = start_idx + 1
                        continue
                    loop_stack.pop()
                idx += 1
                continue

            if action.action_type == "goto":
                target = resolve_variables(
                    str(action.params.get("target", "$NEXT")), variables
                )
                idx = resolve_jump_target(target, idx, len(actions), label_map)
                continue

            self._log(f"  Inline step {idx + 1}: {action.display_action}")
            jump_target = self._execute_action(action, variables, speed)
            if self.callbacks.on_variables:
                self.callbacks.on_variables(dict(variables))
            if jump_target is not None:
                idx = resolve_jump_target(jump_target, idx, len(actions), label_map)
            else:
                idx += 1

    def _smooth_move(self, tx: int, ty: int, duration: float) -> None:
        sx, sy = self._mouse.position
        steps = max(1, min(20, int(duration / 0.015)))
        if steps <= 1 or duration <= 0.02:
            self._mouse.position = (tx, ty)
            return
        step_sleep = duration / steps
        for i in range(1, steps + 1):
            if self._stop_event.is_set():
                return
            frac = i / steps
            nx = int(round(sx + (tx - sx) * frac))
            ny = int(round(sy + (ty - sy) * frac))
            self._mouse.position = (nx, ny)
            self._sleep_abortable(step_sleep)

    def _press_combo(self, combo: str) -> None:
        parts = [part.strip() for part in combo.split("+") if part.strip()]
        keys: list[keyboard.Key | str] = []
        for part in parts:
            if part in KEY_MAP:
                keys.append(KEY_MAP[part])
            elif len(part) == 1:
                keys.append(part)
            else:
                raise ValueError(f"Unknown key token: {part}")

        pressed: list[keyboard.Key | str] = []
        try:
            for k in keys[:-1]:
                self._keyboard.press(k)
                pressed.append(k)
            if keys:
                self._keyboard.press(keys[-1])
                time.sleep(0.02)
                self._keyboard.release(keys[-1])
        finally:
            for k in reversed(pressed):
                self._keyboard.release(k)
