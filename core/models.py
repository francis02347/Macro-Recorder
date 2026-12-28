from __future__ import annotations

import base64
import io
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image


ACTION_LABELS: dict[str, str] = {
    "run": "Run",
    "window_change": "Window change",
    "smart_click": "SmartClick",
    "mouse_click": "Mouse click",
    "mouse_move": "Mouse move",
    "mouse_scroll": "Mouse scroll",
    "type_text": "Type text",
    "key_press": "Key / Hotkey",
    "wait": "Wait",
    "wait_hotkey": "Wait for hotkey",
    "wait_key": "Wait for key (choose route)",
    "wait_screen_change": "Wait for screen changes",
    "wait_pixel_color": "Wait for pixel color",
    "screenshot": "Get image (screenshot)",
    "choice_dialog": "Show choice dialog",
    "set_variable": "Set variable",
    "save_variable": "Save variable",
    "loop_start": "Loop start",
    "loop_end": "Loop end",
    "goto": "Go to label",
}


def image_to_base64(image: Image.Image) -> str:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def base64_to_image(data: str) -> Image.Image:
    raw = base64.b64decode(data.encode("ascii"))
    return Image.open(io.BytesIO(raw)).convert("RGB")


@dataclass
class MacroAction:
    action_type: str
    params: dict[str, Any] = field(default_factory=dict)
    comment: str = ""
    enabled: bool = True
    label: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    @property
    def display_action(self) -> str:
        if self.action_type == "smart_click":
            btn = self.params.get("button", "left").capitalize()
            clicks = int(self.params.get("clicks", 1))
            prefix = "Double " if clicks >= 2 else ""
            return f"{prefix}{btn} SmartClick"
        if self.action_type == "mouse_click":
            btn = self.params.get("button", "left").capitalize()
            clicks = int(self.params.get("clicks", 1))
            prefix = "Double " if clicks >= 2 else ""
            return f"{prefix}{btn} click"
        return ACTION_LABELS.get(self.action_type, self.action_type)

    @property
    def display_value(self) -> str:
        p = self.params
        t = self.action_type
        if t == "run":
            target = p.get("path", "")
            args = p.get("args", "")
            return f'"{target}" {args}'.strip() if args else f'"{target}"'
        if t == "window_change":
            proc = p.get("process", "")
            title = p.get("title", "")
            if proc and title:
                return f'{proc}, "{title}"'
            return proc or f'"{title}"'
        if t == "smart_click":
            conf = int(round(float(p.get("confidence", 0.85)) * 100))
            timeout = float(p.get("timeout", 5.0))
            x, y = p.get("x", 0), p.get("y", 0)
            fb = " (fallback)" if p.get("fallback_to_coords", True) else ""
            return f"Match ≥{conf}%, timeout {timeout:g}s · ({x}, {y}){fb}"
        if t == "mouse_click":
            return f"({p.get('x', 0)}, {p.get('y', 0)})"
        if t == "mouse_move":
            if "from_x" in p and "from_y" in p:
                return f"{p['from_x']}, {p['from_y']} -> {p.get('x', 0)}, {p.get('y', 0)}"
            return f"-> {p.get('x', 0)}, {p.get('y', 0)}"
        if t == "mouse_scroll":
            dx = p.get("dx", 0)
            dy = p.get("dy", 0)
            return f"({p.get('x', 0)}, {p.get('y', 0)}) delta ({dx}, {dy})"
        if t == "type_text":
            text = p.get("text", "")
            preview = text.replace("\n", "↵").replace("\t", "⇥")
            return f'"{preview}"'
        if t == "key_press":
            keys = str(p.get("keys", ""))
            repeat = max(1, int(p.get("repeat", 1)))
            return f"{keys}  ×{repeat}" if repeat > 1 else keys
        if t == "wait":
            ms = int(p.get("ms", 500))
            if ms >= 1000 and ms % 100 == 0:
                return f"{ms / 1000:g} s ({ms} ms)"
            return f"{ms} ms"
        if t == "wait_hotkey":
            keys = str(p.get("keys", "alt"))
            timeout = float(p.get("timeout", 120.0))
            on_match = str(p.get("on_match", "$NEXT") or "$NEXT")
            on_timeout = str(p.get("on_timeout", "$END") or "$END")
            routes: list[str] = []
            if on_match != "$NEXT":
                routes.append(f"pressed → {on_match}")
            if on_timeout != "$END":
                routes.append(f"timeout → {on_timeout}")
            suffix = f" [{', '.join(routes)}]" if routes else ""
            return f"{keys} · {timeout:g}s{suffix}"
        if t == "wait_key":
            key_routes = p.get("routes", {})
            choices = (
                ", ".join(f"{key} → {target}" for key, target in key_routes.items())
                if isinstance(key_routes, dict)
                else ""
            )
            timeout = float(p.get("timeout", 120.0))
            on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
            suffix = f" · timeout → {on_timeout}" if on_timeout != "$ERROR" else ""
            return f"{choices or 'No keys configured'} · {timeout:g}s{suffix}"
        if t == "wait_screen_change":
            region = p.get("region")
            timeout = float(p.get("timeout", 15.0))
            threshold = float(p.get("threshold", 2.0))
            area = (
                f"Region {region['x']},{region['y']} ({region['w']}×{region['h']})"
                if region
                else "Full screen"
            )
            return f"{area} · Δ≥{threshold:g}%, timeout {timeout:g}s"
        if t == "wait_pixel_color":
            x, y = int(p.get("x", 0)), int(p.get("y", 0))
            color = str(p.get("color", "#FFFFFF")).upper()
            tol = int(p.get("tolerance", 10))
            timeout = float(p.get("timeout", 30.0))
            mode = str(p.get("mode", "appear"))
            op = "==" if mode == "appear" else "!="
            on_match = str(p.get("on_match", "$NEXT") or "$NEXT")
            on_timeout = str(p.get("on_timeout", "$ERROR") or "$ERROR")
            jump_parts: list[str] = []
            if on_match != "$NEXT":
                jump_parts.append(f"✓→{on_match}")
            if on_timeout != "$ERROR":
                jump_parts.append(f"⏱→{on_timeout}")
            alternative = p.get("or_condition")
            alternative_text = ""
            if isinstance(alternative, dict):
                alt_x = int(alternative.get("x", 0))
                alt_y = int(alternative.get("y", 0))
                alt_color = str(alternative.get("color", "#FFFFFF")).upper()
                alt_tol = int(alternative.get("tolerance", tol))
                alt_op = "!=" if alternative.get("mode") == "disappear" else "=="
                alternative_text = (
                    f" OR ({alt_x}, {alt_y}) {alt_op} {alt_color} (±{alt_tol})"
                )
            jumps = f"  [{', '.join(jump_parts)}]" if jump_parts else ""
            return (
                f"({x}, {y}) {op} {color} (±{tol}){alternative_text}, "
                f"{timeout:g}s{jumps}"
            )
        if t == "screenshot":
            var = p.get("variable", "imgcapture")
            region = p.get("region")
            area = (
                f"Region {region['w']}×{region['h']}"
                if region
                else "Full screen"
            )
            return f"{var} ({area})"
        if t == "choice_dialog":
            choices = p.get("choices", [])
            labels = ", ".join(
                str(choice.get("text", ""))
                for choice in choices
                if isinstance(choice, dict)
            )
            question = str(p.get("question", "")).strip()
            return f"{question} · {labels}" if question else labels
        if t == "set_variable":
            return f"{p.get('name', 'var')} = {p.get('value', '')}"
        if t == "save_variable":
            return f"{{{p.get('name', 'var')}}} -> {p.get('path', '')}"
        if t == "loop_start":
            count = int(p.get("count", 3))
            return f"Repeat {count} times" if count > 0 else "Repeat forever"
        if t == "loop_end":
            return "End loop"
        if t == "goto":
            return f"-> {p.get('target', '$NEXT')}"
        return json.dumps(p, ensure_ascii=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "action_type": self.action_type,
            "params": self.params,
            "comment": self.comment,
            "enabled": self.enabled,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroAction":
        return cls(
            id=data.get("id") or uuid.uuid4().hex[:10],
            action_type=data["action_type"],
            params=dict(data.get("params", {})),
            comment=str(data.get("comment", "")),
            enabled=bool(data.get("enabled", True)),
            label=str(data.get("label", "")),
        )

    def clone(self) -> "MacroAction":
        copied = json.loads(json.dumps(self.to_dict()))
        copied["id"] = uuid.uuid4().hex[:10]
        return MacroAction.from_dict(copied)


@dataclass
class MacroDocument:
    name: str = "Untitled Macro"
    actions: list[MacroAction] = field(default_factory=list)
    repeat_count: int = 1
    speed: float = 1.0
    variables: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "name": self.name,
            "repeat_count": self.repeat_count,
            "speed": self.speed,
            "variables": self.variables,
            "actions": [a.to_dict() for a in self.actions],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroDocument":
        return cls(
            name=str(data.get("name", "Untitled Macro")),
            repeat_count=int(data.get("repeat_count", 1)),
            speed=float(data.get("speed", 1.0)),
            variables=dict(data.get("variables", {})),
            actions=[MacroAction.from_dict(a) for a in data.get("actions", [])],
        )

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> "MacroDocument":
        source = Path(path)
        data = json.loads(source.read_text(encoding="utf-8"))
        return cls.from_dict(data)
