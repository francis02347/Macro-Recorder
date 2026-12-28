from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


LIGHT_STYLESHEET = """
QWidget {
    color: #243247;
    font-family: "Segoe UI", "Arial", sans-serif;
    font-size: 12px;
}
QMainWindow, QDialog {
    background: #f4f7fb;
}
QMenuBar {
    background: #ffffff;
    border-bottom: 1px solid #dce4ef;
    padding: 3px 6px;
}
QMenuBar::item {
    padding: 6px 10px;
    border-radius: 5px;
}
QMenuBar::item:selected, QMenu::item:selected {
    background: #e8f0fe;
    color: #1d4ed8;
}
QMenu {
    background: #ffffff;
    border: 1px solid #d8e1ed;
    padding: 5px;
}
QMenu::item {
    padding: 6px 28px 6px 28px;
    border-radius: 4px;
}
QMenu::separator {
    height: 1px;
    background: #e5eaf1;
    margin: 4px 8px;
}
QTabWidget::pane {
    border: 1px solid #dce4ef;
    border-radius: 6px;
    top: -1px;
    background: #ffffff;
}
QTabBar::tab {
    background: #edf2f8;
    color: #536278;
    padding: 7px 13px;
    margin-right: 3px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #1d4ed8;
    font-weight: 600;
}
QTabBar::tab:hover:!selected {
    background: #e4ebf5;
}
QTabWidget#RibbonTabs::pane {
    border: none;
    border-bottom: 1px solid #d4dce7;
    border-radius: 0;
    background: #f8fafc;
}
QTabWidget#RibbonTabs > QTabBar::tab {
    background: transparent;
    color: #526176;
    padding: 6px 14px;
    margin-right: 2px;
    border: 1px solid transparent;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    font-weight: 500;
}
QTabWidget#RibbonTabs > QTabBar::tab:selected {
    background: #f8fafc;
    color: #1d4ed8;
    border-color: #d4dce7;
    border-bottom-color: #f8fafc;
    font-weight: 600;
}
QTabWidget#RibbonTabs > QTabBar::tab:hover:!selected {
    background: #edf2f7;
}
QFrame#RibbonGroup {
    border-right: 1px solid #dce3ec;
    padding-right: 8px;
    margin-right: 4px;
}
QLabel#GroupCaption {
    color: #64748b;
    font-size: 11px;
}
QToolButton#RibbonBtn, QToolButton#SmallEditBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 4px 8px;
    color: #26364b;
    font-size: 12px;
}
QToolButton#RibbonBtn:hover, QToolButton#SmallEditBtn:hover {
    background: #e8f0fe;
    border-color: #c7d9f7;
}
QToolButton#RibbonBtn:pressed, QToolButton#RibbonBtn:checked {
    background: #dbeafe;
    border-color: #93b8f1;
}
QToolButton:disabled {
    color: #9aa7b8;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 6px 12px;
    min-height: 18px;
}
QPushButton:hover {
    background: #f1f6fd;
    border-color: #9db8df;
}
QPushButton:pressed {
    background: #e4edf9;
}
QPushButton:default {
    background: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
    font-weight: 600;
}
QPushButton:default:hover {
    background: #1d4ed8;
}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 5px 7px;
    selection-background-color: #2563eb;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #5b91e5;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QGroupBox {
    background: #ffffff;
    border: 1px solid #dce4ef;
    border-radius: 7px;
    margin-top: 12px;
    padding: 12px 10px 8px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
    color: #475569;
}
QCheckBox {
    spacing: 7px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
}
QTableWidget, QListWidget {
    background: #ffffff;
    alternate-background-color: #f7f9fc;
    gridline-color: #edf1f6;
    border: 1px solid #dce4ed;
    border-radius: 5px;
    selection-background-color: #3478d4;
    selection-color: #ffffff;
}
QTableWidget#ActionTable {
    border: none;
    border-radius: 0;
    font-size: 13px;
}
QTableWidget::item, QListWidget::item {
    padding: 5px 8px;
}
QHeaderView::section {
    background: #eef2f7;
    color: #46566c;
    padding: 7px 8px;
    border: none;
    border-right: 1px solid #dce4ed;
    border-bottom: 1px solid #d2dbe7;
    font-weight: 600;
    font-size: 12px;
}
QSplitter::handle {
    background: #e2e8f0;
}
QSplitter::handle:hover {
    background: #93b8f1;
}
QStatusBar {
    background: #f0f4f8;
    border-top: 1px solid #dce4ed;
    color: #475569;
}
QStatusBar::item {
    border: none;
}
QPlainTextEdit#LogView {
    background: #111c2e;
    color: #dce7f5;
    font-family: Consolas, "Cascadia Mono", monospace;
    font-size: 12px;
    border: none;
    border-radius: 0;
    padding: 7px;
}
QFrame#WelcomeCard {
    background: #ffffff;
    border: 1px solid #dce4ed;
    border-radius: 10px;
}
QLabel#WelcomeLinks {
    font-size: 20px;
    font-weight: 700;
}
QLabel#WelcomeLinks a {
    color: #2563eb;
}
QLabel#WelcomeLinks span {
    color: #64748b;
}
QLabel#WelcomeRecentTitle, QLabel#MutedHint {
    color: #64748b;
}
QLabel#MutedHint {
    font-size: 11px;
}
QLabel#PreviewBox {
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
}
QLabel#StatusState {
    font-weight: 600;
    padding: 0 10px;
}
QLabel#StatusState[status="recording"] {
    color: #dc2626;
    font-weight: 700;
}
QLabel#StatusState[status="playing"] {
    color: #15803d;
    font-weight: 700;
}
QLabel#StatusHotkeys {
    color: #64748b;
}
QLabel#WelcomeNoRecent {
    color: #94a3b8;
    padding: 8px 0;
}
QListWidget#WelcomeRecentFiles {
    color: #2563eb;
    border: none;
    background: transparent;
}
QListWidget#WelcomeRecentFiles::item {
    color: #2563eb;
    padding: 5px 2px;
}
QListWidget#WelcomeRecentFiles::item:selected {
    color: #ffffff;
    background: #2563eb;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #c6d0dd;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #9eacbd;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0;
}
QToolTip {
    background: #17243a;
    color: #f8fafc;
    border: 1px solid #33445e;
    padding: 5px 7px;
}
"""

DARK_STYLESHEET = """
QWidget {
    color: #dbe5f2;
    font-family: "Segoe UI", "Arial", sans-serif;
    font-size: 12px;
}
QMainWindow, QDialog { background: #111827; }
QMenuBar { background: #182234; border-bottom: 1px solid #2c3b50; padding: 3px 6px; }
QMenuBar::item { padding: 6px 10px; border-radius: 5px; }
QMenuBar::item:selected, QMenu::item:selected { background: #263b59; color: #bfdbfe; }
QMenu { background: #1b2738; border: 1px solid #35465d; padding: 5px; }
QMenu::item { padding: 6px 28px; border-radius: 4px; }
QMenu::separator { height: 1px; background: #35445a; margin: 4px 8px; }
QTabWidget::pane { border: 1px solid #34445a; border-radius: 6px; top: -1px; background: #1a2637; }
QTabBar::tab { background: #202e41; color: #a9b8cc; padding: 7px 13px; margin-right: 3px; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabBar::tab:selected { background: #1a2637; color: #93c5fd; font-weight: 600; }
QTabBar::tab:hover:!selected { background: #2b3b52; }
QTabWidget#RibbonTabs::pane { border: none; border-bottom: 1px solid #34445a; border-radius: 0; background: #1b2738; }
QTabWidget#RibbonTabs > QTabBar::tab { background: transparent; color: #a9b8cc; padding: 6px 14px; margin-right: 2px; border: 1px solid transparent; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabWidget#RibbonTabs > QTabBar::tab:selected { background: #1b2738; color: #93c5fd; border-color: #34445a; border-bottom-color: #1b2738; font-weight: 600; }
QTabWidget#RibbonTabs > QTabBar::tab:hover:!selected { background: #26364b; }
QFrame#RibbonGroup { border-right: 1px solid #34445a; padding-right: 8px; margin-right: 4px; }
QLabel#GroupCaption { color: #92a2b8; font-size: 11px; }
QToolButton#RibbonBtn, QToolButton#SmallEditBtn { background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 4px 8px; color: #dbe5f2; }
QToolButton#RibbonBtn:hover, QToolButton#SmallEditBtn:hover { background: #263b59; border-color: #3e5b82; }
QToolButton#RibbonBtn:pressed, QToolButton#RibbonBtn:checked { background: #304c70; border-color: #5b83b4; }
QToolButton:disabled { color: #718096; }
QPushButton { background: #253348; border: 1px solid #42536a; border-radius: 5px; padding: 6px 12px; min-height: 18px; }
QPushButton:hover { background: #30445f; border-color: #6686ad; }
QPushButton:pressed { background: #1f2d40; }
QPushButton:default { background: #2563eb; color: #ffffff; border-color: #3b82f6; font-weight: 600; }
QPushButton:default:hover { background: #3b82f6; }
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #172336; border: 1px solid #42536a; border-radius: 5px; padding: 5px 7px; selection-background-color: #2563eb;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #60a5fa; }
QComboBox::drop-down { border: none; width: 22px; }
QGroupBox { background: #1a2637; border: 1px solid #34445a; border-radius: 7px; margin-top: 12px; padding: 12px 10px 8px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: #a9b8cc; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator { width: 15px; height: 15px; }
QTableWidget, QListWidget { background: #172336; alternate-background-color: #1b293d; gridline-color: #26364b; border: 1px solid #34445a; border-radius: 5px; selection-background-color: #315f9b; selection-color: #ffffff; }
QTableWidget#ActionTable { border: none; border-radius: 0; font-size: 13px; }
QTableWidget::item, QListWidget::item { padding: 5px 8px; }
QHeaderView::section { background: #202e41; color: #c4d0df; padding: 7px 8px; border: none; border-right: 1px solid #34445a; border-bottom: 1px solid #3b4c63; font-weight: 600; }
QSplitter::handle { background: #26364b; }
QSplitter::handle:hover { background: #4b76a8; }
QStatusBar { background: #182234; border-top: 1px solid #34445a; color: #a9b8cc; }
QStatusBar::item { border: none; }
QPlainTextEdit#LogView { background: #0b1220; color: #dbe5f2; font-family: Consolas, "Cascadia Mono", monospace; font-size: 12px; border: none; padding: 7px; }
QFrame#WelcomeCard { background: #1a2637; border: 1px solid #34445a; border-radius: 10px; }
QLabel#WelcomeLinks { font-size: 20px; font-weight: 700; }
QLabel#WelcomeLinks a { color: #93c5fd; }
QLabel#WelcomeLinks span { color: #9aabc0; }
QLabel#WelcomeRecentTitle, QLabel#MutedHint { color: #9aabc0; }
QLabel#MutedHint { font-size: 11px; }
QLabel#PreviewBox { background: #172336; border: 1px solid #42536a; border-radius: 4px; }
QLabel#StatusState { color: #c4d0df; font-weight: 600; padding: 0 10px; }
QLabel#StatusState[status="recording"] { color: #f87171; font-weight: 700; }
QLabel#StatusState[status="playing"] { color: #4ade80; font-weight: 700; }
QLabel#StatusHotkeys { color: #9aabc0; }
QLabel#WelcomeNoRecent { color: #8191a7; padding: 8px 0; }
QListWidget#WelcomeRecentFiles { color: #93c5fd; border: none; background: transparent; }
QListWidget#WelcomeRecentFiles::item { color: #93c5fd; padding: 5px 2px; }
QListWidget#WelcomeRecentFiles::item:selected { color: #ffffff; background: #315f9b; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #43546b; min-height: 24px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #5a6e89; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; height: 0; }
QToolTip { background: #26364b; color: #f8fafc; border: 1px solid #526985; padding: 5px 7px; }
"""

APP_STYLESHEET = LIGHT_STYLESHEET


def apply_theme(application, theme: str = "light") -> str:
    """Apply a built-in palette and return the normalized theme name."""
    normalized = "dark" if str(theme).strip().lower() == "dark" else "light"
    application.setStyleSheet(
        DARK_STYLESHEET if normalized == "dark" else LIGHT_STYLESHEET
    )
    return normalized


def make_icon(kind: str, size: int = 24) -> QIcon:
    """Render clean vector icons programmatically using QPainter."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    s = float(size)
    m = s * 0.14

    if kind == "play":
        p.setPen(QPen(QColor("#15803d"), 1.5))
        p.setBrush(QBrush(QColor("#22c55e")))
        poly = QPolygonF([
            QPointF(s * 0.28, s * 0.18),
            QPointF(s * 0.82, s * 0.50),
            QPointF(s * 0.28, s * 0.82),
        ])
        p.drawPolygon(poly)

    elif kind == "record":
        p.setPen(QPen(QColor("#b91c1c"), 1.5))
        p.setBrush(QBrush(QColor("#ef4444")))
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64))

    elif kind == "stop":
        p.setPen(QPen(QColor("#0284c7"), 1.5))
        p.setBrush(QBrush(QColor("#38bdf8")))
        p.drawRoundedRect(QRectF(s * 0.22, s * 0.22, s * 0.56, s * 0.56), 2.5, 2.5)

    elif kind == "add":
        p.setPen(QPen(QColor("#15803d"), 2.2))
        p.drawLine(QPointF(s * 0.50, s * 0.20), QPointF(s * 0.50, s * 0.80))
        p.drawLine(QPointF(s * 0.20, s * 0.50), QPointF(s * 0.80, s * 0.50))

    elif kind == "paste":
        p.setPen(QPen(QColor("#475569"), 1.5))
        p.setBrush(QBrush(QColor("#f8fafc")))
        p.drawRoundedRect(QRectF(s * 0.24, s * 0.20, s * 0.58, s * 0.68), 3, 3)
        p.setBrush(QBrush(QColor("#cbd5e1")))
        p.drawRoundedRect(QRectF(s * 0.38, s * 0.12, s * 0.30, s * 0.20), 2, 2)
        p.drawLine(QPointF(s * 0.36, s * 0.48), QPointF(s * 0.70, s * 0.48))
        p.drawLine(QPointF(s * 0.36, s * 0.64), QPointF(s * 0.66, s * 0.64))

    elif kind in ("mouse", "mouse_click", "mouse_move", "mouse_scroll"):
        p.setPen(QPen(QColor("#334155"), 1.6))
        p.setBrush(QBrush(QColor("#e2e8f0")))
        p.drawRoundedRect(QRectF(s * 0.28, s * 0.14, s * 0.44, s * 0.72), s * 0.22, s * 0.22)
        p.drawLine(QPointF(s * 0.50, s * 0.14), QPointF(s * 0.50, s * 0.44))
        p.drawLine(QPointF(s * 0.28, s * 0.44), QPointF(s * 0.72, s * 0.44))
        if kind == "mouse_click":
            p.setBrush(QBrush(QColor("#3b82f6")))
            p.drawPie(QRectF(s * 0.28, s * 0.14, s * 0.44, s * 0.52), 90 * 16, 90 * 16)

    elif kind == "smart_click":
        p.setPen(QPen(QColor("#2563eb"), 1.6))
        p.setBrush(QBrush(QColor("#dbeafe")))
        p.drawRoundedRect(QRectF(m, m, s - 2 * m, s - 2 * m), 4, 4)
        # Target crosshair + dot
        p.setPen(QPen(QColor("#dc2626"), 1.8))
        p.drawEllipse(QRectF(s * 0.30, s * 0.30, s * 0.40, s * 0.40))
        p.setBrush(QBrush(QColor("#dc2626")))
        p.drawEllipse(QRectF(s * 0.44, s * 0.44, s * 0.12, s * 0.12))

    elif kind in ("text", "type_text", "key_press"):
        p.setPen(QPen(QColor("#334155"), 1.5))
        p.setBrush(QBrush(QColor("#f8fafc")))
        p.drawRoundedRect(QRectF(s * 0.12, s * 0.24, s * 0.76, s * 0.52), 3.5, 3.5)
        p.setPen(QPen(QColor("#1d4ed8"), 1.6))
        for row_y in (0.38, 0.52):
            for col_x in (0.22, 0.38, 0.54, 0.70):
                p.drawRect(QRectF(s * col_x, s * row_y, s * 0.09, s * 0.07))
        p.drawLine(QPointF(s * 0.30, s * 0.66), QPointF(s * 0.70, s * 0.66))

    elif kind in ("wait", "wait_screen_change"):
        p.setPen(QPen(QColor("#0f766e" if kind == "wait_screen_change" else "#475569"), 1.7))
        p.setBrush(QBrush(QColor("#ccfbf1" if kind == "wait_screen_change" else "#f1f5f9")))
        p.drawEllipse(QRectF(m, m, s - 2 * m, s - 2 * m))
        p.drawLine(QPointF(s * 0.50, s * 0.50), QPointF(s * 0.50, s * 0.28))
        p.drawLine(QPointF(s * 0.50, s * 0.50), QPointF(s * 0.68, s * 0.56))

    elif kind == "wait_pixel_color":
        # Eyedropper / pixel color icon
        p.setPen(QPen(QColor("#7c3aed"), 1.6))
        p.setBrush(QBrush(QColor("#ede9fe")))
        p.drawRoundedRect(QRectF(m, m, s - 2 * m, s - 2 * m), 4, 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#ef4444")))
        p.drawRect(QRectF(s * 0.24, s * 0.24, s * 0.24, s * 0.24))
        p.setBrush(QBrush(QColor("#22c55e")))
        p.drawRect(QRectF(s * 0.52, s * 0.24, s * 0.24, s * 0.24))
        p.setBrush(QBrush(QColor("#3b82f6")))
        p.drawRect(QRectF(s * 0.24, s * 0.52, s * 0.24, s * 0.24))
        p.setBrush(QBrush(QColor("#f59e0b")))
        p.drawRect(QRectF(s * 0.52, s * 0.52, s * 0.24, s * 0.24))

    elif kind in ("window", "window_change", "run"):
        p.setPen(QPen(QColor("#1d4ed8"), 1.5))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawRoundedRect(QRectF(m, s * 0.18, s - 2 * m, s * 0.64), 3, 3)
        p.setBrush(QBrush(QColor("#3b82f6")))
        p.drawRect(QRectF(m, s * 0.18, s - 2 * m, s * 0.18))
        if kind == "run":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#16a34a")))
            poly = QPolygonF([
                QPointF(s * 0.42, s * 0.44),
                QPointF(s * 0.66, s * 0.58),
                QPointF(s * 0.42, s * 0.72),
            ])
            p.drawPolygon(poly)

    elif kind in ("image", "screenshot"):
        p.setPen(QPen(QColor("#0284c7"), 1.5))
        p.setBrush(QBrush(QColor("#e0f2fe")))
        p.drawRoundedRect(QRectF(m, s * 0.18, s - 2 * m, s * 0.64), 3, 3)
        p.setBrush(QBrush(QColor("#16a34a")))
        poly = QPolygonF([
            QPointF(s * 0.20, s * 0.74),
            QPointF(s * 0.44, s * 0.46),
            QPointF(s * 0.62, s * 0.64),
            QPointF(s * 0.74, s * 0.52),
            QPointF(s * 0.84, s * 0.74),
        ])
        p.drawPolygon(poly)
        p.setBrush(QBrush(QColor("#facc15")))
        p.drawEllipse(QRectF(s * 0.62, s * 0.26, s * 0.14, s * 0.14))

    elif kind == "goto":
        p.setPen(QPen(QColor("#7c3aed"), 1.8))
        p.setBrush(QBrush(QColor("#ede9fe")))
        p.drawRoundedRect(QRectF(m, m, s - 2 * m, s - 2 * m), 4, 4)
        p.drawLine(QPointF(s * 0.28, s * 0.64), QPointF(s * 0.28, s * 0.42))
        p.drawLine(QPointF(s * 0.28, s * 0.42), QPointF(s * 0.72, s * 0.42))
        p.drawLine(QPointF(s * 0.56, s * 0.28), QPointF(s * 0.72, s * 0.42))
        p.drawLine(QPointF(s * 0.56, s * 0.56), QPointF(s * 0.72, s * 0.42))

    elif kind in (
        "misc",
        "set_variable",
        "save_variable",
        "loop_start",
        "loop_end",
        "choice_dialog",
    ):
        color = "#7c3aed" if kind.startswith("loop") else "#b45309"
        fill = "#ede9fe" if kind.startswith("loop") else "#fef3c7"
        p.setPen(QPen(QColor(color), 1.6))
        p.setBrush(QBrush(QColor(fill)))
        p.drawRoundedRect(QRectF(m, m, s - 2 * m, s - 2 * m), 4, 4)
        if kind == "choice_dialog":
            p.drawLine(QPointF(s * 0.28, s * 0.50), QPointF(s * 0.48, s * 0.50))
            p.drawLine(QPointF(s * 0.48, s * 0.50), QPointF(s * 0.68, s * 0.32))
            p.drawLine(QPointF(s * 0.48, s * 0.50), QPointF(s * 0.68, s * 0.68))
        else:
            p.drawLine(QPointF(s * 0.32, s * 0.42), QPointF(s * 0.68, s * 0.42))
            p.drawLine(QPointF(s * 0.32, s * 0.60), QPointF(s * 0.58, s * 0.60))

    elif kind == "edit":
        p.setPen(QPen(QColor("#2563eb"), 1.8))
        p.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.76, s * 0.24))
        p.drawLine(QPointF(s * 0.64, s * 0.20), QPointF(s * 0.80, s * 0.36))

    elif kind == "delete":
        p.setPen(QPen(QColor("#dc2626"), 2.0))
        p.drawLine(QPointF(s * 0.24, s * 0.24), QPointF(s * 0.76, s * 0.76))
        p.drawLine(QPointF(s * 0.76, s * 0.24), QPointF(s * 0.24, s * 0.76))

    elif kind == "search":
        p.setPen(QPen(QColor("#0284c7"), 1.8))
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.44, s * 0.44))
        p.drawLine(QPointF(s * 0.56, s * 0.56), QPointF(s * 0.82, s * 0.82))

    elif kind == "duplicate":
        p.setPen(QPen(QColor("#475569"), 1.5))
        p.setBrush(QBrush(QColor("#f8fafc")))
        p.drawRect(QRectF(s * 0.18, s * 0.18, s * 0.46, s * 0.46))
        p.drawRect(QRectF(s * 0.36, s * 0.36, s * 0.46, s * 0.46))

    elif kind == "up":
        p.setPen(QPen(QColor("#334155"), 2.0))
        p.drawLine(QPointF(s * 0.50, s * 0.24), QPointF(s * 0.50, s * 0.78))
        p.drawLine(QPointF(s * 0.28, s * 0.46), QPointF(s * 0.50, s * 0.24))
        p.drawLine(QPointF(s * 0.72, s * 0.46), QPointF(s * 0.50, s * 0.24))

    elif kind == "down":
        p.setPen(QPen(QColor("#334155"), 2.0))
        p.drawLine(QPointF(s * 0.50, s * 0.22), QPointF(s * 0.50, s * 0.76))
        p.drawLine(QPointF(s * 0.28, s * 0.54), QPointF(s * 0.50, s * 0.76))
        p.drawLine(QPointF(s * 0.72, s * 0.54), QPointF(s * 0.50, s * 0.76))

    p.end()
    return QIcon(pm)


def make_color_swatch_icon(hex_color: str, size: int = 18) -> QIcon:
    """Create a small bordered square color swatch icon for table rows."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(hex_color)
    if not color.isValid():
        color = QColor("#ffffff")
    p.setPen(QPen(QColor("#334155"), 1.2))
    p.setBrush(QBrush(color))
    p.drawRoundedRect(QRectF(1.5, 1.5, size - 3.0, size - 3.0), 3.0, 3.0)
    p.end()
    return QIcon(pm)
