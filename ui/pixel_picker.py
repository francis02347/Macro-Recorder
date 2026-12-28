from __future__ import annotations

import ctypes

import mss
from PIL import Image
from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog

from core.vision import rgb_to_hex
from core.win32_utils import get_cursor_pos


_user32 = ctypes.windll.user32
VK_SPACE = 0x20
VK_ESCAPE = 0x1B


def _hotkey_virtual_keys(hotkey: str) -> tuple[int, ...]:
    named_keys = {
        "alt": 0x12,
        "ctrl": 0x11,
        "shift": 0x10,
        "win": 0x5B,
        "space": VK_SPACE,
        "tab": 0x09,
        "enter": 0x0D,
        "backspace": 0x08,
        "delete": 0x2E,
        "esc": VK_ESCAPE,
    }
    keys: list[int] = []
    for part in hotkey.lower().split("+"):
        token = part.strip()
        if not token:
            continue
        if token in named_keys:
            keys.append(named_keys[token])
        elif len(token) == 1:
            keys.append(ord(token.upper()))
        elif token.startswith("f") and token[1:].isdigit():
            fn = int(token[1:])
            if 1 <= fn <= 12:
                keys.append(0x70 + fn - 1)
    return tuple(keys)


def _is_vk_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


class PixelPickerDialog(QDialog):
    """Floating live magnifier HUD that follows the mouse and captures (x, y, RGB) on Spacebar."""

    _capture_requested = Signal()
    _cancel_requested = Signal()

    GRID_RADIUS = 5  # 11x11 pixels around cursor
    CELL_PX = 10     # 110x110 zoomed preview

    def __init__(
        self,
        parent=None,
        hint: str = "ESPACIO: Capturar píxel  ·  ESC: Cancelar",
        capture_hotkey: str = "space",
    ) -> None:
        super().__init__(parent)
        self._hint = hint
        self._capture_hotkey = capture_hotkey
        self._capture_vks = _hotkey_virtual_keys(capture_hotkey)
        self.picked_x: int = 0
        self.picked_y: int = 0
        self.picked_rgb: tuple[int, int, int] = (255, 255, 255)
        self.picked_hex: str = "#FFFFFF"

        self._cur_x: int = 0
        self._cur_y: int = 0
        self._cur_rgb: tuple[int, int, int] = (0, 0, 0)
        self._patch_pixmap: QPixmap | None = None
        self._sct = getattr(mss, "MSS", mss.mss)()
        self._virt = dict(self._sct.monitors[0])
        self._finished_flag = False

        # Require the capture key to be released first if it opened this picker.
        self._capture_armed = not self._is_capture_hotkey_down()
        self._esc_armed = not _is_vk_down(VK_ESCAPE)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setFixedSize(286, 152)

        self._capture_requested.connect(self._confirm_capture)
        self._cancel_requested.connect(self._cancel_capture)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(25)

        self._poll_cursor()

    def _cleanup(self) -> None:
        self._finished_flag = True
        if self._timer.isActive():
            self._timer.stop()
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    def _tick(self) -> None:
        if self._finished_flag:
            return
        self._poll_cursor()

        # Global key-state polling works even while the picker is floating over another app.
        capture_down = self._is_capture_hotkey_down()
        if not self._capture_armed:
            if not capture_down:
                self._capture_armed = True
        elif capture_down:
            self._confirm_capture()
            return

        esc_down = _is_vk_down(VK_ESCAPE)
        if not self._esc_armed:
            if not esc_down:
                self._esc_armed = True
        elif esc_down:
            self._cancel_capture()
            return

    def _poll_cursor(self) -> None:
        if self._finished_flag or self._sct is None:
            return
        px, py = get_cursor_pos()
        self._cur_x, self._cur_y = px, py

        # Grab clamped region around (px, py) and place it on a clean 11x11 canvas
        r = self.GRID_RADIUS
        size = 2 * r + 1
        v_left = int(self._virt["left"])
        v_top = int(self._virt["top"])
        v_right = v_left + int(self._virt["width"])
        v_bottom = v_top + int(self._virt["height"])

        x0 = max(v_left, px - r)
        y0 = max(v_top, py - r)
        x1 = min(v_right, px + r + 1)
        y1 = min(v_bottom, py + r + 1)

        canvas = Image.new("RGB", (size, size), (15, 23, 42))
        if x1 > x0 and y1 > y0:
            try:
                shot = self._sct.grab({"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0})
                crop = Image.frombytes("RGB", shot.size, shot.rgb)
                canvas.paste(crop, (x0 - (px - r), y0 - (py - r)))
            except Exception:
                pass

        rgb = canvas.getpixel((r, r))
        self._cur_rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2]))

        raw = canvas.tobytes("raw", "RGB")
        qimg = QImage(raw, size, size, size * 3, QImage.Format.Format_RGB888).copy()
        self._patch_pixmap = QPixmap.fromImage(qimg)

        self._move_near_cursor()
        self.update()

    def _is_capture_hotkey_down(self) -> bool:
        return bool(self._capture_vks) and all(_is_vk_down(vk) for vk in self._capture_vks)

    def _move_near_cursor(self) -> None:
        pos = QCursor.pos()
        scr = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        geo = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)

        offset = 24
        tx = pos.x() + offset
        ty = pos.y() + offset
        if tx + self.width() > geo.right():
            tx = pos.x() - self.width() - offset
        if ty + self.height() > geo.bottom():
            ty = pos.y() - self.height() - offset
        tx = max(geo.left(), tx)
        ty = max(geo.top(), ty)
        self.move(tx, ty)

    def _confirm_capture(self) -> None:
        if self._finished_flag:
            return
        # Sample exact latest cursor position & color right at key press
        self._poll_cursor()
        self.picked_x = self._cur_x
        self.picked_y = self._cur_y
        self.picked_rgb = self._cur_rgb
        self.picked_hex = rgb_to_hex(self._cur_rgb)
        self._cleanup()
        self.accept()

    def _cancel_capture(self) -> None:
        if self._finished_flag:
            return
        self._cleanup()
        self.reject()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.raise_()
        self.activateWindow()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._esc_armed:
                self._cancel_capture()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._cleanup()
        super().closeEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Dark rounded HUD background
        p.setBrush(QColor(15, 23, 42, 242))
        p.setPen(QPen(QColor("#38bdf8"), 1.5))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)

        # Left side: magnified 11x11 pixel grid
        mag_x, mag_y = 12, 12
        mag_size = (2 * self.GRID_RADIUS + 1) * self.CELL_PX  # 110
        mag_rect = QRect(mag_x, mag_y, mag_size, mag_size)

        if self._patch_pixmap is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            p.drawPixmap(mag_rect, self._patch_pixmap)

        # Grid border + center pixel highlight box
        p.setPen(QPen(QColor("#64748b"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(mag_rect)

        center_x = mag_x + self.GRID_RADIUS * self.CELL_PX
        center_y = mag_y + self.GRID_RADIUS * self.CELL_PX
        p.setPen(QPen(QColor("#ef4444"), 2))
        p.drawRect(QRect(center_x, center_y, self.CELL_PX, self.CELL_PX))

        # Right side: color swatch + coordinates + hex + RGB
        info_x = mag_x + mag_size + 12
        r, g, b = self._cur_rgb
        hex_str = rgb_to_hex(self._cur_rgb)

        p.setBrush(QColor(r, g, b))
        p.setPen(QPen(QColor("#e2e8f0"), 1.2))
        p.drawRoundedRect(QRect(info_x, 14, 140, 28), 4, 4)

        p.setPen(QColor("#f8fafc"))
        font_bold = QFont("Consolas", 10)
        font_bold.setBold(True)
        p.setFont(font_bold)
        p.drawText(info_x, 60, f"X: {self._cur_x}   Y: {self._cur_y}")
        p.drawText(info_x, 80, f"HEX: {hex_str}")

        font_reg = QFont("Consolas", 9)
        p.setFont(font_reg)
        p.setPen(QColor("#cbd5e1"))
        p.drawText(info_x, 98, f"RGB: ({r}, {g}, {b})")

        # Bottom instruction bar
        p.setPen(QColor("#38bdf8"))
        font_hint = QFont("Segoe UI", 8)
        font_hint.setBold(True)
        p.setFont(font_hint)
        p.drawText(
            QRect(10, 128, self.width() - 20, 20),
            Qt.AlignmentFlag.AlignCenter,
            self._hint,
        )
