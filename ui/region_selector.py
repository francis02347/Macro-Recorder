from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog

from core.vision import capture_screen


class RegionSelectorDialog(QDialog):
    """Full-screen translucent snipping overlay that returns (PIL Image, physical region dict)."""

    def __init__(self, prompt: str = "Drag to select region (Esc to cancel)", parent=None) -> None:
        super().__init__(parent)
        self.prompt = prompt
        self.selected_image: Image.Image | None = None
        self.selected_region: dict[str, int] | None = None

        self._full_pil, self._origin_x, self._origin_y = capture_screen(None)
        raw = self._full_pil.tobytes("raw", "RGB")
        qimg = QImage(
            raw,
            self._full_pil.width,
            self._full_pil.height,
            self._full_pil.width * 3,
            QImage.Format.Format_RGB888,
        ).copy()
        self._bg_pixmap = QPixmap.fromImage(qimg)

        # Span all Qt screens cleanly
        screens = QGuiApplication.screens()
        union = QRect()
        for scr in screens:
            union = union.united(scr.geometry())
        self._qt_rect = union

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setGeometry(union)
        self.setCursor(Qt.CursorShape.CrossCursor)

        self._dragging = False
        self._start_pt = QPoint()
        self._end_pt = QPoint()

    def _selection_rect(self) -> QRect:
        return QRect(self._start_pt, self._end_pt).normalized()

    def _widget_rect_to_physical(self, r: QRect) -> tuple[int, int, int, int]:
        w = max(1, self.width())
        h = max(1, self.height())
        sx = self._full_pil.width / w
        sy = self._full_pil.height / h
        px = int(round(r.x() * sx))
        py = int(round(r.y() * sy))
        pw = max(4, int(round(r.width() * sx)))
        ph = max(4, int(round(r.height() * sy)))
        px = max(0, min(px, self._full_pil.width - 4))
        py = max(0, min(py, self._full_pil.height - 4))
        pw = min(pw, self._full_pil.width - px)
        ph = min(ph, self._full_pil.height - py)
        return px, py, pw, ph

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        # Draw captured screen scaled to widget
        painter.drawPixmap(self.rect(), self._bg_pixmap)
        # Dim overlay
        painter.fillRect(self.rect(), QColor(15, 23, 42, 115))

        # Top hint banner
        banner = QRect(self.width() // 2 - 220, 22, 440, 34)
        painter.setBrush(QColor(15, 23, 42, 220))
        painter.setPen(QPen(QColor("#38bdf8"), 1))
        painter.drawRoundedRect(banner, 6, 6)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, self.prompt)

        if self._dragging or not self._selection_rect().isEmpty():
            sel = self._selection_rect()
            if sel.width() > 2 and sel.height() > 2:
                # Reveal crisp un-dimmed image inside selection
                px, py, pw, ph = self._widget_rect_to_physical(sel)
                src = QRect(px, py, pw, ph)
                painter.drawPixmap(sel, self._bg_pixmap, src)

                painter.setPen(QPen(QColor("#ef4444"), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(sel)

                # HUD size badge
                hud_text = f"({self._origin_x + px}, {self._origin_y + py})  {pw}×{ph}px"
                hud = QRect(sel.x(), max(62, sel.y() - 26), 195, 22)
                painter.setBrush(QColor(15, 23, 42, 220))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(hud, 4, 4)
                painter.setPen(QColor("#ffffff"))
                painter.drawText(hud, Qt.AlignmentFlag.AlignCenter, hud_text)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_pt = event.position().toPoint()
            self._end_pt = self._start_pt
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self.reject()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._end_pt = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._end_pt = event.position().toPoint()
            sel = self._selection_rect()
            if sel.width() >= 4 and sel.height() >= 4:
                px, py, pw, ph = self._widget_rect_to_physical(sel)
                self.selected_image = self._full_pil.crop((px, py, px + pw, py + ph))
                self.selected_region = {
                    "x": self._origin_x + px,
                    "y": self._origin_y + py,
                    "w": pw,
                    "h": ph,
                }
                self.accept()
            else:
                self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)
