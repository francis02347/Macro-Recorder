from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from core.models import MacroAction, MacroDocument


VK_NAMES: dict[int, str] = {
    0x08: "backspace",
    0x09: "tab",
    0x0D: "enter",
    0x10: "shift",
    0x11: "ctrl",
    0x12: "alt",
    0x14: "caps_lock",
    0x1B: "esc",
    0x20: "space",
    0x21: "page_up",
    0x22: "page_down",
    0x23: "end",
    0x24: "home",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x2C: "print_screen",
    0x2D: "insert",
    0x2E: "delete",
    0x5B: "win",
    0x5C: "win",
    0x70: "f1",
    0x71: "f2",
    0x72: "f3",
    0x73: "f4",
    0x74: "f5",
    0x75: "f6",
    0x76: "f7",
    0x77: "f8",
    0x78: "f9",
    0x79: "f10",
    0x7A: "f11",
    0x7B: "f12",
    0xA0: "shift",
    0xA1: "shift",
    0xA2: "ctrl",
    0xA3: "ctrl",
    0xA4: "alt",
    0xA5: "alt",
}

MODIFIER_TOKENS = {"ctrl", "alt", "shift", "win"}
VKL_SIGNATURE = b"VKL\x00VKL\x00"
COMPACT_SIGNATURE = b"\xD0\xC6\x2D\x00\xD0\xC6\x2D\x00"


def _vk_to_key_name(vk: int) -> str:
    if vk in VK_NAMES:
        return VK_NAMES[vk]
    if 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return str(vk - 0x60)
    return f"vk_{vk}"


def _argb_int_to_hex(val: int) -> str:
    u = val & 0xFFFFFFFF
    r = (u >> 16) & 0xFF
    g = (u >> 8) & 0xFF
    b = u & 0xFF
    return f"#{r:02X}{g:02X}{b:02X}"


def _read_u32(buf: bytes, off: int) -> tuple[int, int]:
    return struct.unpack_from("<I", buf, off)[0], off + 4


def _read_i32(buf: bytes, off: int) -> tuple[int, int]:
    return struct.unpack_from("<i", buf, off)[0], off + 4


def _read_utf16_str(buf: bytes, off: int) -> tuple[str, int]:
    byte_len, off = _read_u32(buf, off)
    if byte_len == 0:
        return "", off
    end = off + byte_len
    if end > len(buf):
        raise ValueError(f"Truncated UTF-16 string at offset {off} (expected {byte_len} bytes).")
    return buf[off:end].decode("utf-16-le", errors="replace"), end


@dataclass
class _RawMrfRecord:
    index: int
    atype: int
    params: list[int]
    s1: str
    s2: str
    label: str
    on_match: str
    on_timeout: str
    comment: str


def _parse_raw_mrf(data: bytes) -> tuple[float, tuple[int, int], list[_RawMrfRecord]]:
    if data[0:8] == VKL_SIGNATURE:
        if len(data) < 88:
            raise ValueError("Truncated Macro Recorder (.mrf / VKL) file.")
        record_offset = 88
        compact_records = False
    elif data[0:8] == COMPACT_SIGNATURE:
        if len(data) < 60:
            raise ValueError("Truncated Macro Recorder (.mrf) file.")
        record_offset = 60
        compact_records = True
    else:
        raise ValueError("Not a valid Macro Recorder (.mrf / VKL) file.")

    screen_w = struct.unpack_from("<I", data, 20)[0]
    screen_h = struct.unpack_from("<I", data, 24)[0]
    speed = float(struct.unpack_from("<f", data, 36)[0])
    if not (0.05 <= speed <= 20.0):
        speed = 1.0
    action_count = struct.unpack_from("<I", data, 40)[0]

    off = record_offset
    records: list[_RawMrfRecord] = []
    for i in range(action_count):
        minimum_record_size = 51 if compact_records else 48
        if off + minimum_record_size > len(data):
            raise ValueError(f"Unexpected end of .mrf file at record {i + 1}/{action_count}.")
        if compact_records:
            # Newer files store two per-action metadata words before the type,
            # and use an 11-byte flags block instead of the legacy 16-byte block.
            _, off = _read_u32(data, off)
            _, off = _read_u32(data, off)
        atype, off = _read_u32(data, off)
        params = []
        for _ in range(7):
            v, off = _read_i32(data, off)
            params.append(v)
        off += 11 if compact_records else 16  # flags block
        s1, off = _read_utf16_str(data, off)
        s2, off = _read_utf16_str(data, off)
        s3, off = _read_utf16_str(data, off)  # label
        s4, off = _read_utf16_str(data, off)  # on_match jump
        s5, off = _read_utf16_str(data, off)  # on_timeout jump
        s6, off = _read_utf16_str(data, off)  # comment
        if not compact_records:
            off += 12  # trailing record metadata
        if off > len(data):
            raise ValueError(f"Unexpected end of .mrf file at record {i + 1}/{action_count}.")
        if compact_records:
            label, on_match, on_timeout = s2, s3, s4
            comment = "; ".join(part for part in (s5.strip(), s6.strip()) if part)
        else:
            label, on_match, on_timeout, comment = s3, s4, s5, s6
        records.append(
            _RawMrfRecord(
                index=i,
                atype=atype,
                params=params,
                s1=s1,
                s2=s2,
                label=label.strip(),
                on_match=on_match.strip(),
                on_timeout=on_timeout.strip(),
                comment=comment.strip(),
            )
        )
    return speed, (screen_w, screen_h), records


def import_mrf(path: str | Path) -> tuple[MacroDocument, dict[str, int]]:
    """Import a Bartels Media Macro Recorder (.mrf) file into a MacroDocument.

    Returns (MacroDocument, stats_dict).
    """
    src = Path(path)
    data = src.read_bytes()
    speed, (screen_w, screen_h), raw_records = _parse_raw_mrf(data)

    actions: list[MacroAction] = []
    held_mods: list[str] = []
    pending_label = ""
    pending_comment = ""
    coalesced_hotkeys = 0
    unknown_count = 0

    def attach_pending(act: MacroAction, rec: _RawMrfRecord) -> MacroAction:
        nonlocal pending_label, pending_comment
        if not act.label and pending_label:
            act.label = pending_label
            pending_label = ""
        elif rec.label:
            act.label = rec.label
        if pending_comment:
            act.comment = f"{pending_comment}; {act.comment}".strip("; ") if act.comment else pending_comment
            pending_comment = ""
        return act

    for rec in raw_records:
        t = rec.atype
        p = rec.params

        # Type 4: Modifier / Key down (p[3]==1) or up (p[3]==0)
        if t == 4:
            token = _vk_to_key_name(p[1])
            is_down = p[3] != 0
            if token in MODIFIER_TOKENS:
                if is_down:
                    if token not in held_mods:
                        held_mods.append(token)
                    if rec.label and not pending_label:
                        pending_label = rec.label
                    if rec.comment:
                        pending_comment = f"{pending_comment}; {rec.comment}".strip("; ") if pending_comment else rec.comment
                else:
                    if token in held_mods:
                        held_mods.remove(token)
                continue
            # Non-modifier key down -> treat as key_press; ignore key up
            if not is_down:
                continue
            combo = "+".join(held_mods + [token]) if held_mods else token
            act = MacroAction("key_press", {"keys": combo}, comment=rec.comment, label=rec.label)
            actions.append(attach_pending(act, rec))
            continue

        # Type 5: Single key press (coalesce with any held modifiers from type 4)
        if t == 5:
            token = _vk_to_key_name(p[1])
            if held_mods:
                combo = "+".join(held_mods + [token])
                coalesced_hotkeys += 1
            else:
                combo = token
            act = MacroAction("key_press", {"keys": combo}, comment=rec.comment, label=rec.label)
            actions.append(attach_pending(act, rec))
            continue

        # Type 3: Mouse click
        if t == 3:
            btn_code = p[1]
            btn = {1: "left", 2: "right", 3: "middle"}.get(btn_code, "left")
            clicks = max(1, p[2])
            x, y = p[3], p[4]
            act = MacroAction(
                "mouse_click",
                {"button": btn, "clicks": clicks, "x": x, "y": y},
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 1: Mouse move
        if t == 1:
            x, y = p[3], p[4]
            act = MacroAction(
                "mouse_move",
                {"x": x, "y": y, "duration_ms": max(20, p[0])},
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 6 & 10: Type text
        if t in (6, 10):
            act = MacroAction(
                "type_text",
                {"text": rec.s1, "char_delay_ms": 12},
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 7: Wait (ms)
        if t == 7:
            ms = max(10, p[0])
            act = MacroAction("wait", {"ms": ms}, comment=rec.comment, label=rec.label)
            actions.append(attach_pending(act, rec))
            continue

        # Type 8: Window change
        if t == 8:
            parts = rec.s1.split("|")
            proc = parts[0].strip() if len(parts) >= 1 and parts[0].strip() != "*" else ""
            title = parts[1].strip() if len(parts) >= 2 and parts[1].strip() != "*" else ""
            timeout = max(0.5, float(p[0] & 0xFFFF))
            act = MacroAction(
                "window_change",
                {
                    "process": proc,
                    "title": title,
                    "timeout": timeout,
                    "on_match": rec.on_match or "$NEXT",
                    "on_timeout": rec.on_timeout or "$END",
                },
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 9: Wait for pixel color
        if t == 9:
            timeout = max(0.5, float(p[0] & 0xFFFF))
            x, y = p[1], p[2]
            hex_color = _argb_int_to_hex(p[3])
            act = MacroAction(
                "wait_pixel_color",
                {
                    "x": x,
                    "y": y,
                    "color": hex_color,
                    "mode": "appear",
                    "tolerance": 10,
                    "timeout": timeout,
                    "on_match": rec.on_match or "$NEXT",
                    "on_timeout": rec.on_timeout or "$END",
                },
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 14: Wait for hotkey. In this MRF variant, key code 9 means Alt.
        if t == 14:
            hotkey = "alt" if p[1] == 9 else _vk_to_key_name(p[1])
            timeout = max(0.5, float(p[0] & 0xFFFF))
            act = MacroAction(
                "wait_hotkey",
                {
                    "keys": hotkey,
                    "timeout": timeout,
                    "on_match": rec.on_match or "$NEXT",
                    "on_timeout": rec.on_timeout or "$END",
                },
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Type 11: GOTO label
        if t == 11:
            act = MacroAction(
                "goto",
                {"target": rec.s1 or "$NEXT"},
                comment=rec.comment,
                label=rec.label,
            )
            actions.append(attach_pending(act, rec))
            continue

        # Unknown record fallback (kept disabled so nothing is silently lost)
        unknown_count += 1
        act = MacroAction(
            "wait",
            {"ms": 100},
            comment=f"[Unsupported MRF type={t}] {rec.s1} {rec.comment}".strip(),
            enabled=False,
            label=rec.label,
        )
        actions.append(attach_pending(act, rec))

    doc = MacroDocument(
        name=src.stem,
        actions=actions,
        repeat_count=1,
        speed=round(speed, 2),
    )
    stats = {
        "raw_records": len(raw_records),
        "imported_actions": len(actions),
        "coalesced_hotkeys": coalesced_hotkeys,
        "unknown_records": unknown_count,
        "screen_w": screen_w,
        "screen_h": screen_h,
    }
    return doc, stats
