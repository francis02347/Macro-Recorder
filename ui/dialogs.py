from __future__ import annotations

import os
import json
import logging
import time
import uuid
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QFrame,
    QHeaderView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from pynput import keyboard

from core.models import ACTION_LABELS, MacroAction, base64_to_image, image_to_base64
from core.player import build_loop_table, keyboard_event_token, normalize_single_key
from core.vision import get_virtual_screen_rect
from core.win32_utils import list_visible_windows
from ui.pixel_picker import PixelPickerDialog
from ui.region_selector import RegionSelectorDialog
from ui.styles import make_color_swatch_icon, make_icon


_logger = logging.getLogger("macro_recorder")


def pil_to_qpixmap(img) -> QPixmap:
    rgb = img.convert("RGB")
    raw = rgb.tobytes("raw", "RGB")
    qimg = QImage(raw, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888).copy()
    return QPixmap.fromImage(qimg)


class CoordinateMarkerOverlay(QWidget):
    """Click-through full-desktop overlay that marks one physical screen coordinate."""

    def __init__(
        self,
        x: int,
        y: int,
        *,
        virtual_screen: dict[str, int] | None = None,
        geometry: QRect | None = None,
        parent: QWidget | None = None,
    ) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        super().__init__(parent, flags)
        self._x = int(x)
        self._y = int(y)
        self._virtual_screen = virtual_screen or get_virtual_screen_rect()
        self._screen_geometry = QRect(geometry) if geometry is not None else QRect()
        if geometry is None:
            for screen in QGuiApplication.screens():
                self._screen_geometry = self._screen_geometry.united(screen.geometry())
        if self._screen_geometry.isEmpty():
            self._screen_geometry = QRect(
                self._virtual_screen["left"],
                self._virtual_screen["top"],
                self._virtual_screen["width"],
                self._virtual_screen["height"],
            )
        self.setGeometry(self._screen_geometry)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

    def set_position(self, x: int, y: int) -> None:
        self._x = int(x)
        self._y = int(y)
        self.update()

    def marker_position(self) -> QPointF:
        """Return marker coordinates in this overlay's local (Qt logical) space."""
        screen = self._virtual_screen
        width = max(1, int(screen["width"]))
        height = max(1, int(screen["height"]))
        return QPointF(
            (self._x - int(screen["left"])) * self.width() / width,
            (self._y - int(screen["top"])) * self.height() / height,
        )

    def paintEvent(self, _event) -> None:
        point = self.marker_position()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # A white outline keeps the red crosshair visible on both light and dark UI.
        for color, width in ((QColor("#ffffff"), 5), (QColor("#ef1111"), 2)):
            painter.setPen(QPen(color, width))
            painter.drawLine(
                QPointF(point.x() - 52, point.y()),
                QPointF(point.x() + 52, point.y()),
            )
            painter.drawLine(
                QPointF(point.x(), point.y() - 52),
                QPointF(point.x(), point.y() + 52),
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(point, 7, 7)

        label = QRectF(point.x() + 13, point.y() + 12, 90, 22)
        painter.fillRect(label, QColor(15, 23, 42, 220))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter, f"({self._x}, {self._y})")


class ChoicePromptDialog(QDialog):
    """Runtime popup that asks the macro user to choose a labeled branch."""

    def __init__(
        self,
        *,
        title: str,
        question: str,
        choices: list[dict[str, Any]],
    ) -> None:
        # Keep this as an independent top-level window, not an owned child of
        # Macro Recorder. This lets it float over whichever app the macro uses.
        super().__init__(None)
        self.selected_choice: dict[str, Any] | None = None
        self.setWindowTitle(title.strip() or "Macro choice")
        self.setWindowFlags(
            Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setMinimumWidth(520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        panel = QFrame()
        panel.setObjectName("ChoicePromptPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(28, 24, 28, 28)
        panel_layout.setSpacing(22)

        question_label = QLabel(question)
        question_label.setObjectName("ChoicePromptQuestion")
        question_label.setWordWrap(True)
        panel_layout.addWidget(question_label)

        buttons_grid = QGridLayout()
        buttons_grid.setHorizontalSpacing(22)
        buttons_grid.setVerticalSpacing(12)
        for index, choice in enumerate(choices):
            text = str(choice.get("text", "")).strip()
            button = QPushButton(text)
            button.setObjectName("ChoicePromptButton")
            button.setMinimumHeight(66)
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )
            button.clicked.connect(
                lambda _checked=False, selected=dict(choice): self._choose(selected)
            )
            buttons_grid.addWidget(button, index // 2, index % 2)
        panel_layout.addLayout(buttons_grid)
        outer.addWidget(panel)

        self.setStyleSheet(
            "#ChoicePromptPanel { background: #176481; border: 2px solid #0f3444; }"
            "#ChoicePromptQuestion { color: white; font-size: 24px; font-weight: 500; }"
            "#ChoicePromptButton { color: #111827; background: white; border: 2px solid #0f3444;"
            " padding: 8px 14px; font-size: 21px; text-align: left; }"
            "#ChoicePromptButton:hover { background: #e0f2fe; }"
            "#ChoicePromptButton:pressed { background: #bae6fd; }"
        )

    def _choose(self, choice: dict[str, Any]) -> None:
        self.selected_choice = choice
        self.accept()


class HotkeyCaptureDialog(QDialog):
    """Capture a global key or key combination using pynput."""

    hotkey_captured = Signal(str)
    _capture_active = False
    _modifier_order = ("ctrl", "alt", "shift", "win")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Capture Hotkey")
        self.setFixedWidth(360)
        self._listener: keyboard.Listener | None = None
        self._pressed_modifiers: set[str] = set()
        self._seen_modifiers: set[str] = set()
        self._captured = False
        self.hotkey = ""
        self.hotkey_captured.connect(self._finish_capture)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Press the key or key combination to detect."))
        layout.addWidget(QLabel("For a modifier by itself, press and release it."))
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        layout.addWidget(cancel_btn)

    @classmethod
    def is_capturing(cls) -> bool:
        return cls._capture_active

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._listener is not None:
            return
        type(self)._capture_active = True
        try:
            self._listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=self._on_key_release,
            )
            self._listener.start()
        except Exception:
            self._stop_listener()
            raise

    def _combo(self, keys: set[str]) -> str:
        ordered = [key for key in self._modifier_order if key in keys]
        return "+".join(ordered)

    def _on_key_press(self, key: keyboard.Key | keyboard.KeyCode):
        token = keyboard_event_token(key)
        if not token or self._captured:
            return None
        if token in self._modifier_order:
            self._pressed_modifiers.add(token)
            self._seen_modifiers.add(token)
            return None

        modifiers = self._combo(self._pressed_modifiers)
        combo = f"{modifiers}+{token}" if modifiers else token
        self.hotkey_captured.emit(combo)
        return False

    def _on_key_release(self, key: keyboard.Key | keyboard.KeyCode):
        token = keyboard_event_token(key)
        if token not in self._modifier_order:
            return None
        self._pressed_modifiers.discard(token)
        if not self._pressed_modifiers and self._seen_modifiers and not self._captured:
            self.hotkey_captured.emit(self._combo(self._seen_modifiers))
            return False
        return None

    def _finish_capture(self, hotkey: str) -> None:
        if self._captured:
            return
        self._captured = True
        self.hotkey = hotkey
        self._stop_listener()
        self.accept()

    def _stop_listener(self) -> None:
        type(self)._capture_active = False
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.stop()

    def reject(self) -> None:
        self._stop_listener()
        super().reject()

    def keyPressEvent(self, event) -> None:
        # Escape is a capturable hotkey; cancellation is via the Cancel button.
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            return
        super().keyPressEvent(event)


class PlaybackSettingsDialog(QDialog):
    """Application settings for playback and hotkeys."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        abort_on_key_press: bool = True,
        abort_on_mouse_move: bool = False,
        restore_mouse_position: bool = True,
        hotkeys: dict[str, str] | None = None,
        theme: str = "light",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        hotkeys = hotkeys or {}

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        playback_page = QWidget()
        playback_layout = QVBoxLayout(playback_page)
        group = QGroupBox("Playback")
        group_layout = QVBoxLayout(group)

        self.abort_on_key_press = QCheckBox("Abort playback on key press")
        self.abort_on_key_press.setChecked(abort_on_key_press)
        self.abort_on_key_press.setToolTip(
            "Stop on physical key presses. Macro-generated keys are ignored, and Wait for Hotkey still works."
        )
        group_layout.addWidget(self.abort_on_key_press)

        self.abort_on_mouse_move = QCheckBox("Abort playback on mouse move")
        self.abort_on_mouse_move.setChecked(abort_on_mouse_move)
        self.abort_on_mouse_move.setToolTip(
            "Stop the macro when the physical mouse is moved. Movement performed by the macro is ignored."
        )
        group_layout.addWidget(self.abort_on_mouse_move)

        self.restore_mouse_position = QCheckBox("Restore mouse position after playback")
        self.restore_mouse_position.setChecked(restore_mouse_position)
        group_layout.addWidget(self.restore_mouse_position)
        playback_layout.addWidget(group)
        playback_layout.addStretch(1)
        tabs.addTab(playback_page, "Playback")

        appearance_page = QWidget()
        appearance_form = QFormLayout(appearance_page)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Dark", "dark")
        theme_index = self.theme_combo.findData(
            "dark" if str(theme).lower() == "dark" else "light"
        )
        self.theme_combo.setCurrentIndex(max(0, theme_index))
        self.theme_combo.setToolTip("Choose the color palette used throughout the app.")
        appearance_form.addRow("Color theme:", self.theme_combo)
        tabs.addTab(appearance_page, "Appearance")

        hotkeys_page = QWidget()
        hotkeys_form = QFormLayout(hotkeys_page)
        self.hotkey_edits: dict[str, QLineEdit] = {}
        hotkey_rows = (
            ("start_append_recording", "Start/append recording:", "f8"),
            ("start_new_recording", "Start new recording:", ""),
            ("stop", "Stop:", "esc"),
            ("playback", "Playback:", "f9"),
            ("play_from_cursor", "Play from cursor:", ""),
            ("play_selection", "Play selection:", ""),
            ("capture_mouse_position", "Capture mouse position:", "space"),
        )
        for name, label, default in hotkey_rows:
            value = hotkeys.get(name, default)
            edit = QLineEdit()
            edit.setReadOnly(True)
            edit.setProperty("hotkey", value)
            edit.setText(self._format_hotkey(value))

            capture_btn = QPushButton("Define...")
            capture_btn.clicked.connect(
                lambda _checked=False, target=edit: self._capture_hotkey(target)
            )
            clear_btn = QPushButton("×")
            clear_btn.setFixedWidth(30)
            clear_btn.setToolTip("Clear this hotkey")
            clear_btn.clicked.connect(
                lambda _checked=False, target=edit: self._set_hotkey(target, "")
            )
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(capture_btn)
            row.addWidget(clear_btn)
            hotkeys_form.addRow(label, row)
            self.hotkey_edits[name] = edit
        tabs.addTab(hotkeys_page, "Hotkeys")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _format_hotkey(value: str) -> str:
        if not value:
            return "None (click Define to assign)"
        return "+".join(part.upper() if len(part) == 1 else part.capitalize() for part in value.split("+"))

    @staticmethod
    def _set_hotkey(edit: QLineEdit, value: str) -> None:
        edit.setProperty("hotkey", value)
        edit.setText(PlaybackSettingsDialog._format_hotkey(value))

    def _capture_hotkey(self, edit: QLineEdit) -> None:
        capture = HotkeyCaptureDialog(self)
        if capture.exec() == QDialog.DialogCode.Accepted and capture.hotkey:
            self._set_hotkey(edit, capture.hotkey)

    def hotkey_values(self) -> dict[str, str]:
        return {
            name: str(edit.property("hotkey") or "")
            for name, edit in self.hotkey_edits.items()
        }


class ActionEditorDialog(QDialog):
    """Type-aware editor dialog for creating or modifying any MacroAction."""

    def __init__(
        self,
        action: MacroAction,
        parent: QWidget | None = None,
        available_labels: list[str] | None = None,
        capture_mouse_position_hotkey: str = "space",
        on_draft_changed: Callable[[MacroAction], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.action = action.clone()
        self.action.id = action.id
        self._available_labels = list(available_labels or [])
        self.capture_mouse_position_hotkey = capture_mouse_position_hotkey
        self._on_draft_changed_callback = on_draft_changed
        self.setWindowTitle(f"Edit Action — {self.action.display_action}")
        self.setMinimumWidth(480)

        self._widgets: dict[str, Any] = {}
        self._extra_state: dict[str, Any] = {}
        self._coordinate_overlay: CoordinateMarkerOverlay | None = None

        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        root.addLayout(form)

        self._build_fields(form)

        # Common metadata fields
        self._label_edit = QLineEdit(self.action.label)
        self._label_edit.setPlaceholderText("Optional jump target label (e.g. INICIO, OPERA)")
        form.addRow("Label:", self._label_edit)

        self._comment_edit = QLineEdit(self.action.comment)
        self._comment_edit.setPlaceholderText("Optional note for this step...")
        form.addRow("Comment:", self._comment_edit)

        self._enabled_chk = QCheckBox("Action enabled")
        self._enabled_chk.setChecked(self.action.enabled)
        form.addRow("", self._enabled_chk)

        if self.action.action_type == "choice_dialog":
            self._widgets["title"].textChanged.connect(
                lambda _text: self._notify_choice_draft_changed()
            )
            self._widgets["question"].textChanged.connect(
                self._notify_choice_draft_changed
            )
            self._widgets["choices_table"].itemChanged.connect(
                lambda _item: self._notify_choice_draft_changed()
            )
            self._widgets["on_cancel"].currentIndexChanged.connect(
                lambda _index: self._notify_choice_draft_changed()
            )
            for row in range(self._widgets["choices_table"].rowCount()):
                mode_widget = self._widgets["choices_table"].cellWidget(row, 1)
                target_widget = self._widgets["choices_table"].cellWidget(row, 2)
                if mode_widget:
                    mode_widget.currentIndexChanged.connect(
                        lambda _index: self._notify_choice_draft_changed()
                    )
                if target_widget:
                    target_widget.currentIndexChanged.connect(
                        lambda _index: self._notify_choice_draft_changed()
                    )
            self._label_edit.textChanged.connect(
                lambda _text: self._notify_choice_draft_changed()
            )
            self._comment_edit.textChanged.connect(
                lambda _text: self._notify_choice_draft_changed()
            )
            self._enabled_chk.toggled.connect(
                lambda _checked: self._notify_choice_draft_changed()
            )

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.action.action_type not in {"mouse_click", "wait_pixel_color"}:
            return
        x_widget = self._widgets.get("x")
        y_widget = self._widgets.get("y")
        if x_widget is None or y_widget is None:
            return
        x, y = int(x_widget.value()), int(y_widget.value())
        try:
            if self._coordinate_overlay is None:
                self._coordinate_overlay = CoordinateMarkerOverlay(x, y, parent=self)
            else:
                self._coordinate_overlay.set_position(x, y)
            self._coordinate_overlay.show()
            self._coordinate_overlay.raise_()
            # Keep the editor usable while the crosshair is shown behind it.
            self.raise_()
        except Exception:
            self._coordinate_overlay = None

    def hideEvent(self, event) -> None:
        if self._coordinate_overlay is not None:
            self._coordinate_overlay.hide()
        super().hideEvent(event)

    def _update_coordinate_overlay(self, x: int, y: int) -> None:
        if self._coordinate_overlay is not None:
            self._coordinate_overlay.set_position(x, y)

    def _build_fields(self, form: QFormLayout) -> None:
        t = self.action.action_type
        p = self.action.params

        if t == "run":
            path_row = QHBoxLayout()
            path_edit = QLineEdit(str(p.get("path", "")))
            path_edit.setPlaceholderText(r"C:\Windows\notepad.exe or https://...")
            browse_btn = QPushButton("Browse...")
            browse_btn.clicked.connect(lambda: self._browse_file(path_edit))
            path_row.addWidget(path_edit)
            path_row.addWidget(browse_btn)
            form.addRow("Program / URL:", path_row)

            args_edit = QLineEdit(str(p.get("args", "")))
            args_edit.setPlaceholderText("Optional command-line arguments (supports {var})")
            form.addRow("Arguments:", args_edit)

            workdir_edit = QLineEdit(str(p.get("workdir", "")))
            form.addRow("Working folder:", workdir_edit)

            self._widgets.update(path=path_edit, args=args_edit, workdir=workdir_edit)

        elif t == "window_change":
            picker_row = QHBoxLayout()
            win_combo = QComboBox()
            win_combo.addItem("— Pick an open window —", None)
            my_pid = os.getpid()
            for w in list_visible_windows():
                if w.pid != my_pid:
                    win_combo.addItem(f"{w.process} — {w.title[:60]}", (w.process, w.title))
            picker_row.addWidget(win_combo)
            form.addRow("Open windows:", picker_row)

            proc_edit = QLineEdit(str(p.get("process", "")))
            proc_edit.setPlaceholderText("e.g. notepad.exe or msedge.exe")
            form.addRow("Process name:", proc_edit)

            title_edit = QLineEdit(str(p.get("title", "")))
            title_edit.setPlaceholderText("Window title substring (optional)")
            form.addRow("Window title:", title_edit)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.5, 300.0)
            timeout_spin.setValue(float(p.get("timeout", 10.0)))
            timeout_spin.setSuffix(" s")
            form.addRow("Timeout:", timeout_spin)

            on_timeout_combo = self._make_jump_combo(
                str(p.get("on_timeout", "$ERROR") or "$ERROR"),
                ["$ERROR", "$END", "$NEXT"] + self._available_labels,
            )
            form.addRow("If timeout →:", on_timeout_combo)

            def on_pick(idx: int) -> None:
                data = win_combo.itemData(idx)
                if data:
                    proc_edit.setText(data[0])
                    title_edit.setText(data[1])

            win_combo.currentIndexChanged.connect(on_pick)
            self._widgets.update(
                process=proc_edit,
                title=title_edit,
                timeout=timeout_spin,
                on_timeout=on_timeout_combo,
            )

        elif t == "smart_click":
            self._extra_state["image_b64"] = p.get("image_b64")
            self._extra_state["offset_x"] = int(p.get("offset_x", 0))
            self._extra_state["offset_y"] = int(p.get("offset_y", 0))

            preview_row = QHBoxLayout()
            preview_lbl = QLabel("No image captured")
            preview_lbl.setObjectName("PreviewBox")
            preview_lbl.setFixedSize(110, 80)
            preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._refresh_image_preview(preview_lbl, self._extra_state["image_b64"])

            capture_btn = QPushButton("Capture target from screen...")
            capture_btn.clicked.connect(lambda: self._capture_smart_target(preview_lbl))
            preview_row.addWidget(preview_lbl)
            preview_row.addWidget(capture_btn)
            form.addRow("Visual target:", preview_row)

            btn_combo = QComboBox()
            btn_combo.addItems(["left", "right", "middle"])
            btn_combo.setCurrentText(str(p.get("button", "left")))
            form.addRow("Mouse button:", btn_combo)

            clicks_spin = QSpinBox()
            clicks_spin.setRange(1, 3)
            clicks_spin.setValue(int(p.get("clicks", 1)))
            form.addRow("Clicks:", clicks_spin)

            conf_spin = QSpinBox()
            conf_spin.setRange(50, 100)
            conf_spin.setSuffix(" %")
            conf_spin.setValue(int(round(float(p.get("confidence", 0.85)) * 100)))
            form.addRow("Min confidence:", conf_spin)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.2, 120.0)
            timeout_spin.setValue(float(p.get("timeout", 5.0)))
            timeout_spin.setSuffix(" s")
            form.addRow("Search timeout:", timeout_spin)

            coords_row = QHBoxLayout()
            x_spin = QSpinBox()
            x_spin.setRange(-10000, 10000)
            x_spin.setValue(int(p.get("x", 0)))
            y_spin = QSpinBox()
            y_spin.setRange(-10000, 10000)
            y_spin.setValue(int(p.get("y", 0)))
            pick_xy_btn = QPushButton("Capturar con Espacio...")
            pick_xy_btn.setToolTip("Mueve el cursor al punto deseado y presiona la barra espaciadora")
            pick_xy_btn.clicked.connect(self._capture_coords_with_space)
            coords_row.addWidget(QLabel("X:"))
            coords_row.addWidget(x_spin)
            coords_row.addWidget(QLabel("Y:"))
            coords_row.addWidget(y_spin)
            coords_row.addWidget(pick_xy_btn)
            form.addRow("Fallback coords:", coords_row)

            fb_chk = QCheckBox("Fallback to (X, Y) if visual match fails")
            fb_chk.setChecked(bool(p.get("fallback_to_coords", True)))
            form.addRow("", fb_chk)

            self._widgets.update(
                button=btn_combo,
                clicks=clicks_spin,
                confidence=conf_spin,
                timeout=timeout_spin,
                x=x_spin,
                y=y_spin,
                fallback=fb_chk,
            )

        elif t == "mouse_click":
            btn_combo = QComboBox()
            btn_combo.addItems(["left", "right", "middle"])
            btn_combo.setCurrentText(str(p.get("button", "left")))
            form.addRow("Mouse button:", btn_combo)

            clicks_spin = QSpinBox()
            clicks_spin.setRange(1, 3)
            clicks_spin.setValue(int(p.get("clicks", 1)))
            form.addRow("Clicks:", clicks_spin)

            coords_row = QHBoxLayout()
            x_spin = QSpinBox()
            x_spin.setRange(-10000, 10000)
            x_spin.setValue(int(p.get("x", 0)))
            y_spin = QSpinBox()
            y_spin.setRange(-10000, 10000)
            y_spin.setValue(int(p.get("y", 0)))
            pick_xy_btn = QPushButton("Capturar con Espacio...")
            pick_xy_btn.setToolTip("Mueve el cursor al lugar del clic y presiona la barra espaciadora")
            pick_xy_btn.clicked.connect(self._capture_coords_with_space)
            coords_row.addWidget(QLabel("X:"))
            coords_row.addWidget(x_spin)
            coords_row.addWidget(QLabel("Y:"))
            coords_row.addWidget(y_spin)
            coords_row.addWidget(pick_xy_btn)
            form.addRow("Position:", coords_row)

            marker_hint = QLabel("Red crosshair marks the click point on the desktop while editing.")
            marker_hint.setObjectName("MutedHint")
            form.addRow("", marker_hint)
            x_spin.valueChanged.connect(
                lambda value: self._update_coordinate_overlay(value, y_spin.value())
            )
            y_spin.valueChanged.connect(
                lambda value: self._update_coordinate_overlay(x_spin.value(), value)
            )

            self._widgets.update(button=btn_combo, clicks=clicks_spin, x=x_spin, y=y_spin)

        elif t == "mouse_move":
            coords_row = QHBoxLayout()
            x_spin = QSpinBox()
            x_spin.setRange(-10000, 10000)
            x_spin.setValue(int(p.get("x", 0)))
            y_spin = QSpinBox()
            y_spin.setRange(-10000, 10000)
            y_spin.setValue(int(p.get("y", 0)))
            pick_xy_btn = QPushButton("Capturar con Espacio...")
            pick_xy_btn.setToolTip("Mueve el cursor al destino y presiona la barra espaciadora")
            pick_xy_btn.clicked.connect(self._capture_coords_with_space)
            coords_row.addWidget(QLabel("X:"))
            coords_row.addWidget(x_spin)
            coords_row.addWidget(QLabel("Y:"))
            coords_row.addWidget(y_spin)
            coords_row.addWidget(pick_xy_btn)
            dur_spin = QSpinBox()
            dur_spin.setRange(0, 5000)
            dur_spin.setSuffix(" ms")
            dur_spin.setValue(int(p.get("duration_ms", 160)))
            form.addRow("Target:", coords_row)
            form.addRow("Duration:", dur_spin)
            self._widgets.update(x=x_spin, y=y_spin, duration_ms=dur_spin)

        elif t == "mouse_scroll":
            coords_row = QHBoxLayout()
            x_spin = QSpinBox()
            x_spin.setRange(-10000, 10000)
            x_spin.setValue(int(p.get("x", 0)))
            y_spin = QSpinBox()
            y_spin.setRange(-10000, 10000)
            y_spin.setValue(int(p.get("y", 0)))
            pick_xy_btn = QPushButton("Capturar con Espacio...")
            pick_xy_btn.setToolTip("Mueve el cursor a la posición del scroll y presiona la barra espaciadora")
            pick_xy_btn.clicked.connect(self._capture_coords_with_space)
            coords_row.addWidget(QLabel("X:"))
            coords_row.addWidget(x_spin)
            coords_row.addWidget(QLabel("Y:"))
            coords_row.addWidget(y_spin)
            coords_row.addWidget(pick_xy_btn)
            dx_spin = QSpinBox()
            dx_spin.setRange(-50, 50)
            dx_spin.setValue(int(p.get("dx", 0)))
            dy_spin = QSpinBox()
            dy_spin.setRange(-50, 50)
            dy_spin.setValue(int(p.get("dy", -3)))
            form.addRow("Position:", coords_row)
            form.addRow("Horizontal (dx):", dx_spin)
            form.addRow("Vertical (dy):", dy_spin)
            self._widgets.update(x=x_spin, y=y_spin, dx=dx_spin, dy=dy_spin)

        elif t == "type_text":
            text_edit = QPlainTextEdit(str(p.get("text", "")))
            text_edit.setFixedHeight(90)
            text_edit.setPlaceholderText("Supports variables like {loop_index} or {my_var}")
            form.addRow("Text to type:", text_edit)

            delay_spin = QSpinBox()
            delay_spin.setRange(0, 500)
            delay_spin.setSuffix(" ms")
            delay_spin.setValue(int(p.get("char_delay_ms", 12)))
            form.addRow("Keystroke delay:", delay_spin)

            self._widgets.update(text=text_edit, char_delay_ms=delay_spin)

        elif t == "key_press":
            keys_edit = QLineEdit(str(p.get("keys", "enter")))
            keys_edit.setPlaceholderText("e.g. enter, tab, ctrl+c, ctrl+shift+s, alt+f4")
            form.addRow("Key / Hotkey:", keys_edit)

            presets = QHBoxLayout()
            for preset in ("enter", "tab", "ctrl+c", "ctrl+v", "ctrl+s", "alt+tab"):
                b = QPushButton(preset)
                b.setMaximumWidth(64)
                b.clicked.connect(lambda _=False, v=preset: keys_edit.setText(v))
                presets.addWidget(b)
            form.addRow("Presets:", presets)

            repeat_spin = QSpinBox()
            repeat_spin.setRange(1, 1000)
            repeat_spin.setValue(max(1, int(p.get("repeat", 1))))
            repeat_spin.setSuffix(" times")
            form.addRow("Repeat count:", repeat_spin)

            delay_spin = QSpinBox()
            delay_spin.setRange(0, 5000)
            delay_spin.setSingleStep(10)
            delay_spin.setValue(int(p.get("repeat_delay_ms", 40)))
            delay_spin.setSuffix(" ms")
            form.addRow("Delay between presses:", delay_spin)

            self._widgets.update(keys=keys_edit, repeat=repeat_spin, repeat_delay_ms=delay_spin)

        elif t == "wait":
            ms_spin = QSpinBox()
            ms_spin.setRange(10, 3_600_000)
            ms_spin.setSingleStep(100)
            ms_spin.setSuffix(" ms")
            ms_spin.setValue(int(p.get("ms", 1000)))
            form.addRow("Wait time:", ms_spin)
            self._widgets.update(ms=ms_spin)

        elif t == "wait_hotkey":
            keys_edit = QLineEdit(str(p.get("keys", "alt")))
            keys_edit.setPlaceholderText("e.g. alt, ctrl+shift+f, f8")
            keys_edit.setObjectName("waitHotkeyEdit")
            capture_btn = QPushButton("Press a key...")
            capture_btn.clicked.connect(lambda: self._capture_wait_hotkey(keys_edit))
            hotkey_row = QHBoxLayout()
            hotkey_row.addWidget(keys_edit, 1)
            hotkey_row.addWidget(capture_btn)
            form.addRow("Hotkey to wait for:", hotkey_row)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.1, 9999.0)
            timeout_spin.setSuffix(" s")
            timeout_spin.setValue(float(p.get("timeout", 120.0)))
            form.addRow("Continue waiting:", timeout_spin)

            on_match_combo = self._make_jump_combo(
                str(p.get("on_match", "$NEXT") or "$NEXT"),
                ["$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If hotkey is pressed →:", on_match_combo)

            on_timeout_combo = self._make_jump_combo(
                str(p.get("on_timeout", "$END") or "$END"),
                ["$ERROR", "$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If hotkey is not pressed →:", on_timeout_combo)

            self._widgets.update(
                keys=keys_edit,
                timeout=timeout_spin,
                on_match=on_match_combo,
                on_timeout=on_timeout_combo,
            )

        elif t == "wait_key":
            route_table = QTableWidget()
            route_table.setColumnCount(2)
            route_table.setHorizontalHeaderLabels(["Key", "Jump to label"])
            route_table.setMinimumHeight(110)
            route_table.setColumnWidth(0, 110)
            route_table.horizontalHeader().setStretchLastSection(True)

            configured_routes = p.get("routes", {})
            if isinstance(configured_routes, dict):
                for key, target in configured_routes.items():
                    self._add_key_route_row(route_table, str(key), str(target))
            if route_table.rowCount() == 0:
                self._add_key_route_row(route_table, "x", "$NEXT")
                self._add_key_route_row(route_table, "y", "$NEXT")

            route_buttons = QHBoxLayout()
            add_route_btn = QPushButton("Add key")
            remove_route_btn = QPushButton("Remove selected")
            add_route_btn.clicked.connect(
                lambda: self._add_key_route_row(route_table, "", "$NEXT")
            )
            remove_route_btn.clicked.connect(
                lambda: self._remove_key_route_row(route_table)
            )
            route_buttons.addWidget(add_route_btn)
            route_buttons.addWidget(remove_route_btn)
            route_buttons.addStretch(1)
            form.addRow("Key routes:", route_table)
            form.addRow("", route_buttons)

            hint = QLabel(
                "Press one of these keys while the macro waits. "
                "Use a label to branch to the matching action. "
                "For key combinations, use Wait for Hotkey."
            )
            hint.setWordWrap(True)
            hint.setObjectName("MutedHint")
            form.addRow("", hint)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.1, 9999.0)
            timeout_spin.setSuffix(" s")
            timeout_spin.setValue(float(p.get("timeout", 120.0)))
            form.addRow("Wait timeout:", timeout_spin)

            on_timeout_combo = self._make_jump_combo(
                str(p.get("on_timeout", "$ERROR") or "$ERROR"),
                ["$ERROR", "$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If no key is pressed →:", on_timeout_combo)
            self._widgets.update(
                routes_table=route_table,
                timeout=timeout_spin,
                on_timeout=on_timeout_combo,
            )

        elif t == "wait_screen_change":
            self._extra_state["region"] = p.get("region")
            reg_row = QHBoxLayout()
            reg_lbl = QLabel(self._format_region(self._extra_state["region"]))
            pick_btn = QPushButton("Select region...")
            clear_btn = QPushButton("Full screen")
            pick_btn.clicked.connect(lambda: self._pick_region(reg_lbl))
            clear_btn.clicked.connect(lambda: self._clear_region(reg_lbl))
            reg_row.addWidget(reg_lbl, 1)
            reg_row.addWidget(pick_btn)
            reg_row.addWidget(clear_btn)
            form.addRow("Watch area:", reg_row)

            thresh_spin = QDoubleSpinBox()
            thresh_spin.setRange(0.1, 100.0)
            thresh_spin.setSingleStep(0.5)
            thresh_spin.setSuffix(" % pixels")
            thresh_spin.setValue(float(p.get("threshold", 2.0)))
            form.addRow("Change threshold:", thresh_spin)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.5, 600.0)
            timeout_spin.setSuffix(" s")
            timeout_spin.setValue(float(p.get("timeout", 15.0)))
            form.addRow("Timeout:", timeout_spin)

            self._widgets.update(threshold=thresh_spin, timeout=timeout_spin)

        elif t == "wait_pixel_color":
            color_hex = str(p.get("color", "#FFFFFF")).upper()

            color_row = QHBoxLayout()
            swatch_lbl = QLabel()
            swatch_lbl.setFixedSize(36, 26)
            self._set_color_swatch(swatch_lbl, color_hex)

            color_edit = QLineEdit(color_hex)
            color_edit.setMaxLength(7)
            color_edit.setMaximumWidth(90)
            color_edit.textChanged.connect(lambda txt: self._set_color_swatch(swatch_lbl, txt))

            pick_space_btn = QPushButton("Capturar con Espacio...")
            pick_space_btn.setToolTip("Mueve el cursor al píxel deseado y presiona la barra espaciadora")
            pick_space_btn.clicked.connect(lambda: self._capture_pixel_with_space(color_edit, swatch_lbl))

            choose_btn = QPushButton("Color...")
            choose_btn.clicked.connect(lambda: self._choose_color_dialog(color_edit, swatch_lbl))

            color_row.addWidget(swatch_lbl)
            color_row.addWidget(color_edit)
            color_row.addWidget(pick_space_btn)
            color_row.addWidget(choose_btn)
            form.addRow("Target color:", color_row)

            coords_row = QHBoxLayout()
            x_spin = QSpinBox()
            x_spin.setRange(-10000, 10000)
            x_spin.setValue(int(p.get("x", 0)))
            y_spin = QSpinBox()
            y_spin.setRange(-10000, 10000)
            y_spin.setValue(int(p.get("y", 0)))
            coords_row.addWidget(QLabel("X:"))
            coords_row.addWidget(x_spin)
            coords_row.addWidget(QLabel("Y:"))
            coords_row.addWidget(y_spin)
            form.addRow("Pixel coords:", coords_row)

            marker_hint = QLabel(
                "Red crosshair marks the exact pixel being checked on the desktop while editing."
            )
            marker_hint.setWordWrap(True)
            marker_hint.setObjectName("MutedHint")
            form.addRow("", marker_hint)
            x_spin.valueChanged.connect(
                lambda value: self._update_coordinate_overlay(value, y_spin.value())
            )
            y_spin.valueChanged.connect(
                lambda value: self._update_coordinate_overlay(x_spin.value(), value)
            )

            mode_combo = QComboBox()
            mode_combo.addItem("Wait until color appears (==)", "appear")
            mode_combo.addItem("Wait until color disappears (!=)", "disappear")
            cur_mode = str(p.get("mode", "appear"))
            mode_combo.setCurrentIndex(1 if cur_mode == "disappear" else 0)
            form.addRow("Condition:", mode_combo)

            tol_spin = QSpinBox()
            tol_spin.setRange(0, 100)
            tol_spin.setPrefix("± ")
            tol_spin.setSuffix(" RGB")
            tol_spin.setValue(int(p.get("tolerance", 10)))
            form.addRow("Color tolerance:", tol_spin)

            alternate = p.get("or_condition")
            alternate = alternate if isinstance(alternate, dict) else {}
            alternate_group = QGroupBox("Alternative pixel condition (OR)")
            alternate_group.setCheckable(True)
            alternate_group.setChecked(bool(alternate))
            alternate_form = QFormLayout(alternate_group)

            alt_color_hex = str(alternate.get("color", color_hex)).upper()
            alt_color_row = QHBoxLayout()
            alt_swatch = QLabel()
            alt_swatch.setFixedSize(36, 26)
            self._set_color_swatch(alt_swatch, alt_color_hex)
            alt_color_edit = QLineEdit(alt_color_hex)
            alt_color_edit.setMaxLength(7)
            alt_color_edit.setMaximumWidth(90)
            alt_color_edit.textChanged.connect(
                lambda txt: self._set_color_swatch(alt_swatch, txt)
            )
            alt_pick_btn = QPushButton("Capture...")
            alt_pick_btn.clicked.connect(
                lambda: self._capture_pixel_with_space(
                    alt_color_edit, alt_swatch, x_widget=x2_spin, y_widget=y2_spin
                )
            )
            alt_choose_btn = QPushButton("Color...")
            alt_choose_btn.clicked.connect(
                lambda: self._choose_color_dialog(alt_color_edit, alt_swatch)
            )
            alt_color_row.addWidget(alt_swatch)
            alt_color_row.addWidget(alt_color_edit)
            alt_color_row.addWidget(alt_pick_btn)
            alt_color_row.addWidget(alt_choose_btn)
            alternate_form.addRow("Target color:", alt_color_row)

            alt_coords_row = QHBoxLayout()
            x2_spin = QSpinBox()
            x2_spin.setRange(-10000, 10000)
            x2_spin.setValue(int(alternate.get("x", 0)))
            y2_spin = QSpinBox()
            y2_spin.setRange(-10000, 10000)
            y2_spin.setValue(int(alternate.get("y", 0)))
            alt_coords_row.addWidget(QLabel("X:"))
            alt_coords_row.addWidget(x2_spin)
            alt_coords_row.addWidget(QLabel("Y:"))
            alt_coords_row.addWidget(y2_spin)
            alternate_form.addRow("Pixel coords:", alt_coords_row)

            alt_mode_combo = QComboBox()
            alt_mode_combo.addItem("Wait until color appears (==)", "appear")
            alt_mode_combo.addItem("Wait until color disappears (!=)", "disappear")
            alt_mode_combo.setCurrentIndex(
                1 if alternate.get("mode") == "disappear" else 0
            )
            alternate_form.addRow("Condition:", alt_mode_combo)

            alt_tol_spin = QSpinBox()
            alt_tol_spin.setRange(0, 100)
            alt_tol_spin.setPrefix("± ")
            alt_tol_spin.setSuffix(" RGB")
            alt_tol_spin.setValue(int(alternate.get("tolerance", tol_spin.value())))
            alternate_form.addRow("Color tolerance:", alt_tol_spin)
            form.addRow(alternate_group)

            timeout_spin = QDoubleSpinBox()
            timeout_spin.setRange(0.1, 600.0)
            timeout_spin.setSuffix(" s")
            timeout_spin.setValue(float(p.get("timeout", 30.0)))
            form.addRow("Timeout:", timeout_spin)

            on_match_combo = self._make_jump_combo(
                str(p.get("on_match", "$NEXT") or "$NEXT"),
                ["$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If matched →:", on_match_combo)

            on_timeout_combo = self._make_jump_combo(
                str(p.get("on_timeout", "$ERROR") or "$ERROR"),
                ["$ERROR", "$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If timeout →:", on_timeout_combo)

            self._widgets.update(
                color=color_edit,
                x=x_spin,
                y=y_spin,
                mode=mode_combo,
                tolerance=tol_spin,
                or_enabled=alternate_group,
                color2=alt_color_edit,
                x2=x2_spin,
                y2=y2_spin,
                mode2=alt_mode_combo,
                tolerance2=alt_tol_spin,
                timeout=timeout_spin,
                on_match=on_match_combo,
                on_timeout=on_timeout_combo,
            )

        elif t == "choice_dialog":
            title_edit = QLineEdit(str(p.get("title", "")))
            title_edit.setPlaceholderText("Optional popup window title")
            form.addRow("Window title:", title_edit)

            question_edit = QPlainTextEdit(str(p.get("question", "")))
            question_edit.setFixedHeight(78)
            question_edit.setPlaceholderText("Text displayed in the popup")
            form.addRow("Question / message:", question_edit)

            choices_table = QTableWidget()
            choices_table.setColumnCount(4)
            choices_table.setHorizontalHeaderLabels(
                ["Button text", "Behavior", "Destination label", "Inline steps"]
            )
            choices_table.setMinimumHeight(130)
            choices_table.setColumnWidth(0, 125)
            choices_table.setColumnWidth(1, 130)
            choices_table.setColumnWidth(2, 150)
            choices_table.horizontalHeader().setStretchLastSection(True)
            self._extra_state["choice_branch_actions"] = {}
            choices = p.get("choices", [])
            if isinstance(choices, list):
                for choice in choices:
                    if isinstance(choice, dict):
                        self._add_choice_row(
                            choices_table,
                            str(choice.get("text", "")),
                            mode=str(choice.get("mode", "jump")),
                            target=str(choice.get("target", "$NEXT")),
                            actions=choice.get("actions", []),
                        )
            if choices_table.rowCount() == 0:
                self._add_choice_row(
                    choices_table, "Productos", target="PRODUCTOS"
                )
                self._add_choice_row(
                    choices_table, "Servicios", target="SERVICIOS"
                )

            choice_buttons = QHBoxLayout()
            add_choice_btn = QPushButton("Add button")
            remove_choice_btn = QPushButton("Remove selected")
            add_choice_btn.clicked.connect(
                lambda: self._add_choice_row(choices_table, "", target="$NEXT")
            )
            remove_choice_btn.clicked.connect(
                lambda: self._remove_choice_row(choices_table)
            )
            choice_buttons.addWidget(add_choice_btn)
            choice_buttons.addWidget(remove_choice_btn)
            choice_buttons.addStretch(1)
            form.addRow("Popup buttons:", choices_table)
            form.addRow("", choice_buttons)

            hint = QLabel(
                "For each button, choose either a jump to a label or an inline sequence "
                "of actions edited separately."
            )
            hint.setWordWrap(True)
            hint.setObjectName("MutedHint")
            form.addRow("", hint)

            on_cancel_combo = self._make_jump_combo(
                str(p.get("on_cancel", "$END") or "$END"),
                ["$ERROR", "$NEXT", "$END", "$START"] + self._available_labels,
            )
            form.addRow("If popup is closed →:", on_cancel_combo)
            self._widgets.update(
                title=title_edit,
                question=question_edit,
                choices_table=choices_table,
                on_cancel=on_cancel_combo,
            )
        elif t == "screenshot":
            self._extra_state["region"] = p.get("region")
            var_edit = QLineEdit(str(p.get("variable", "imgcapture")))
            form.addRow("Store path in var:", var_edit)

            path_edit = QLineEdit(str(p.get("save_path", "")))
            path_edit.setPlaceholderText("Leave empty to auto-save inside ./captures/")
            form.addRow("Custom PNG path:", path_edit)

            reg_row = QHBoxLayout()
            reg_lbl = QLabel(self._format_region(self._extra_state["region"]))
            pick_btn = QPushButton("Select region...")
            clear_btn = QPushButton("Full screen")
            pick_btn.clicked.connect(lambda: self._pick_region(reg_lbl))
            clear_btn.clicked.connect(lambda: self._clear_region(reg_lbl))
            reg_row.addWidget(reg_lbl, 1)
            reg_row.addWidget(pick_btn)
            reg_row.addWidget(clear_btn)
            form.addRow("Capture area:", reg_row)

            self._widgets.update(variable=var_edit, save_path=path_edit)

        elif t == "set_variable":
            name_edit = QLineEdit(str(p.get("name", "my_var")))
            val_edit = QLineEdit(str(p.get("value", "")))
            val_edit.setPlaceholderText("Value (can reference other {vars})")
            form.addRow("Variable name:", name_edit)
            form.addRow("Value:", val_edit)
            self._widgets.update(name=name_edit, value=val_edit)

        elif t == "save_variable":
            name_edit = QLineEdit(str(p.get("name", "imgcapture")))
            path_row = QHBoxLayout()
            path_edit = QLineEdit(str(p.get("path", "")))
            path_edit.setPlaceholderText(r"C:\Users\...\output.txt")
            browse_btn = QPushButton("Browse...")
            browse_btn.clicked.connect(lambda: self._browse_save_file(path_edit))
            path_row.addWidget(path_edit)
            path_row.addWidget(browse_btn)
            append_chk = QCheckBox("Append new line instead of overwriting")
            append_chk.setChecked(bool(p.get("append", False)))
            form.addRow("Variable name:", name_edit)
            form.addRow("Output file:", path_row)
            form.addRow("", append_chk)
            self._widgets.update(name=name_edit, path=path_edit, append=append_chk)

        elif t == "loop_start":
            cnt_spin = QSpinBox()
            cnt_spin.setRange(0, 100000)
            cnt_spin.setValue(int(p.get("count", 3)))
            cnt_spin.setSpecialValueText("Infinite (0)")
            form.addRow("Repeat count:", cnt_spin)
            hint = QLabel("Tip: use {loop_index} inside actions between Loop Start and Loop End.")
            hint.setObjectName("MutedHint")
            form.addRow("", hint)
            self._widgets.update(count=cnt_spin)

        elif t == "loop_end":
            lbl = QLabel("Marks the end of the nearest preceding Loop Start block.")
            lbl.setObjectName("MutedHint")
            form.addRow("", lbl)

        elif t == "goto":
            target_combo = self._make_jump_combo(
                str(p.get("target", "$NEXT") or "$NEXT"),
                self._available_labels + ["$NEXT", "$START", "$END"],
            )
            form.addRow("Jump to label:", target_combo)
            hint = QLabel("Pick any Label defined on another step, or $START / $NEXT / $END.")
            hint.setObjectName("MutedHint")
            form.addRow("", hint)
            self._widgets.update(target=target_combo)

    @staticmethod
    def _make_jump_combo(current: str, choices: list[str]) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        seen: set[str] = set()
        for item in choices:
            s = item.strip()
            if s and s not in seen:
                seen.add(s)
                combo.addItem(s)
        cur = current.strip()
        if cur and cur not in seen:
            combo.insertItem(0, cur)
        combo.setCurrentText(cur)
        return combo

    def _refresh_image_preview(self, label: QLabel, img_b64: str | None) -> None:
        if not img_b64:
            label.setText("No image")
            return
        try:
            pil = base64_to_image(img_b64)
            pm = pil_to_qpixmap(pil).scaled(
                label.width() - 6,
                label.height() - 6,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            label.setPixmap(pm)
        except Exception:
            label.setText("Invalid image")

    def _conceal_while(self, fn):
        """Temporarily move this modal QDialog off-screen & transparent without calling hide().

        Calling hide() on an active modal QDialog terminates QDialog.exec() with Rejected!
        """
        parent = self.parentWidget()
        orig_pos = self.pos()
        orig_opacity = self.windowOpacity()
        parent_was_visible = bool(parent and parent.isVisible())

        self.setWindowOpacity(0.0)
        self.move(-32000, -32000)
        if parent_was_visible and parent is not None:
            parent.hide()
        QApplication.processEvents()
        time.sleep(0.18)
        try:
            return fn()
        finally:
            if parent_was_visible and parent is not None:
                parent.show()
            self.move(orig_pos)
            self.setWindowOpacity(orig_opacity)
            self.raise_()
            self.activateWindow()

    def _run_region_selector(self, prompt: str) -> tuple[Any, dict[str, int] | None]:
        def run():
            selector = RegionSelectorDialog(prompt)
            if selector.exec() == QDialog.DialogCode.Accepted:
                return selector.selected_image, selector.selected_region
            return None, None

        return self._conceal_while(run)

    def _capture_smart_target(self, preview_lbl: QLabel) -> None:
        img, reg = self._run_region_selector(
            "Drag tightly around the button or icon for SmartClick (Esc to cancel)"
        )
        if img is not None and reg is not None:
            b64 = image_to_base64(img)
            self._extra_state["image_b64"] = b64
            self._extra_state["offset_x"] = 0
            self._extra_state["offset_y"] = 0
            self._widgets["x"].setValue(reg["x"] + reg["w"] // 2)
            self._widgets["y"].setValue(reg["y"] + reg["h"] // 2)
            self._refresh_image_preview(preview_lbl, b64)

    def _pick_region(self, reg_lbl: QLabel) -> None:
        _img, reg = self._run_region_selector("Drag to select screen region (Esc to cancel)")
        if reg is not None:
            self._extra_state["region"] = reg
            reg_lbl.setText(self._format_region(reg))

    def _clear_region(self, reg_lbl: QLabel) -> None:
        self._extra_state["region"] = None
        reg_lbl.setText("Full screen")

    @staticmethod
    def _set_color_swatch(label: QLabel, hex_color: str) -> None:
        col = QColor(hex_color.strip())
        bg = col.name() if col.isValid() else "#ffffff"
        label.setStyleSheet(f"background-color: {bg}; border: 1px solid #475569; border-radius: 4px;")

    def _choose_color_dialog(self, color_edit: QLineEdit, swatch_lbl: QLabel) -> None:
        initial = QColor(color_edit.text().strip())
        chosen = QColorDialog.getColor(initial if initial.isValid() else QColor("#ffffff"), self, "Select Pixel Color")
        if chosen.isValid():
            hex_val = chosen.name().upper()
            color_edit.setText(hex_val)
            self._set_color_swatch(swatch_lbl, hex_val)

    def _capture_coords_with_space(self) -> None:
        def run():
            capture_key = self.capture_mouse_position_hotkey or "None"
            picker = PixelPickerDialog(
                hint=f"{capture_key.upper()}: Capturar coordenadas  ·  ESC: Cancelar",
                capture_hotkey=self.capture_mouse_position_hotkey,
            )
            if picker.exec() == QDialog.DialogCode.Accepted:
                return picker.picked_x, picker.picked_y
            return None

        result = self._conceal_while(run)
        if result is not None:
            px, py = result
            self._widgets["x"].setValue(px)
            self._widgets["y"].setValue(py)

    def _capture_pixel_with_space(
        self,
        color_edit: QLineEdit,
        swatch_lbl: QLabel,
        *,
        x_widget: QSpinBox | None = None,
        y_widget: QSpinBox | None = None,
    ) -> None:
        def run():
            picker = PixelPickerDialog()
            if picker.exec() == QDialog.DialogCode.Accepted:
                return picker.picked_x, picker.picked_y, picker.picked_hex
            return None

        result = self._conceal_while(run)
        if result is not None:
            px, py, phex = result
            target_x = x_widget if x_widget is not None else self._widgets["x"]
            target_y = y_widget if y_widget is not None else self._widgets["y"]
            target_x.setValue(px)
            target_y.setValue(py)
            color_edit.setText(phex)
            self._set_color_swatch(swatch_lbl, phex)

    def _capture_wait_hotkey(self, keys_edit: QLineEdit) -> None:
        capture = HotkeyCaptureDialog(self)
        if capture.exec() == QDialog.DialogCode.Accepted and capture.hotkey:
            keys_edit.setText(capture.hotkey)

    def _add_key_route_row(
        self, table: QTableWidget, key: str, target: str
    ) -> None:
        row = table.rowCount()
        table.insertRow(row)
        table.setItem(row, 0, QTableWidgetItem(key))
        target_combo = self._make_jump_combo(
            target,
            ["$NEXT", "$END", "$START"] + self._available_labels,
        )
        table.setCellWidget(row, 1, target_combo)

    @staticmethod
    def _remove_key_route_row(table: QTableWidget) -> None:
        row = table.currentRow()
        if row >= 0:
            table.removeRow(row)

    def _add_choice_row(
        self,
        table: QTableWidget,
        text: str,
        *,
        mode: str = "jump",
        target: str = "$NEXT",
        actions: object = None,
    ) -> None:
        row = table.rowCount()
        table.insertRow(row)
        branch_id = uuid.uuid4().hex
        text_item = QTableWidgetItem(text)
        text_item.setData(Qt.ItemDataRole.UserRole, branch_id)
        table.setItem(row, 0, text_item)

        mode_combo = QComboBox()
        mode_combo.addItem("Jump to label", "jump")
        mode_combo.addItem("Run inline steps", "inline")
        mode_combo.setCurrentIndex(1 if mode == "inline" else 0)
        table.setCellWidget(row, 1, mode_combo)

        target_combo = self._make_jump_combo(
            target,
            ["$NEXT", "$END", "$START"] + self._available_labels,
        )
        table.setCellWidget(row, 2, target_combo)

        branch_actions = [
            dict(item) for item in actions
            if isinstance(item, dict)
        ] if isinstance(actions, list) else []
        self._extra_state["choice_branch_actions"][branch_id] = branch_actions
        edit_steps_btn = QPushButton(f"Edit steps ({len(branch_actions)})")
        edit_steps_btn.clicked.connect(
            lambda _checked=False, key=branch_id, button=edit_steps_btn:
            self._edit_choice_branch_actions(key, button)
        )
        table.setCellWidget(row, 3, edit_steps_btn)

        def update_mode() -> None:
            inline = mode_combo.currentData() == "inline"
            target_combo.setEnabled(not inline)
            edit_steps_btn.setEnabled(inline)

        mode_combo.currentIndexChanged.connect(update_mode)
        update_mode()

    def _remove_choice_row(self, table: QTableWidget) -> None:
        row = table.currentRow()
        if row >= 0:
            item = table.item(row, 0)
            branch_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            if branch_id:
                self._extra_state["choice_branch_actions"].pop(str(branch_id), None)
            table.removeRow(row)
            self._notify_choice_draft_changed()

    def _edit_choice_branch_actions(self, branch_id: str, button: QPushButton) -> None:
        current = self._extra_state["choice_branch_actions"].get(branch_id, [])
        original_actions = json.loads(json.dumps(current))
        dialog = InlineActionsDialog(
            current,
            self,
            capture_mouse_position_hotkey=self.capture_mouse_position_hotkey,
            on_change=lambda actions: self._choice_branch_draft_changed(
                branch_id, actions, button
            ),
        )
        if dialog.exec() == InlineActionsDialog.DialogCode.Accepted:
            try:
                actions = [action.to_dict() for action in dialog.actions]
            except Exception as exc:
                _logger.exception("Could not transfer saved inline actions to the choice editor")
                QMessageBox.warning(
                    self,
                    "Could not save inline actions",
                    f"The inline steps could not be transferred to this button:\n{exc}",
                )
                return
            self._extra_state["choice_branch_actions"][branch_id] = actions
            button.setText(f"Edit steps ({len(actions)})")
            self._notify_choice_draft_changed()
        else:
            self._choice_branch_draft_changed(
                branch_id, original_actions, button
            )

    def _choice_branch_draft_changed(
        self, branch_id: str, actions: list[dict[str, Any]], button: QPushButton
    ) -> None:
        self._extra_state["choice_branch_actions"][branch_id] = actions
        button.setText(f"Edit steps ({len(actions)})")
        self._notify_choice_draft_changed()

    def _notify_choice_draft_changed(self) -> None:
        if self._on_draft_changed_callback is None or self.action.action_type != "choice_dialog":
            return
        widgets = self._widgets
        params = dict(self.action.params)
        params["title"] = widgets["title"].text().strip()
        params["question"] = widgets["question"].toPlainText().strip()
        params["on_cancel"] = widgets["on_cancel"].currentText().strip() or "$END"

        choices: list[dict[str, Any]] = []
        table = widgets["choices_table"]
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            branch_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
            text = item.text().strip() if item else ""
            mode_widget = table.cellWidget(row, 1)
            mode = str(mode_widget.currentData() or "jump") if mode_widget else "jump"
            target_widget = table.cellWidget(row, 2)
            target = target_widget.currentText().strip() if target_widget else "$NEXT"
            if mode == "inline":
                choices.append(
                    {
                        "text": text,
                        "mode": "inline",
                        "actions": self._extra_state["choice_branch_actions"].get(
                            branch_id, []
                        ),
                    }
                )
            else:
                choices.append({"text": text, "mode": "jump", "target": target})
        params["choices"] = choices

        draft = MacroAction(
            action_type=self.action.action_type,
            params=params,
            comment=self._comment_edit.text().strip(),
            enabled=self._enabled_chk.isChecked(),
            label=self._label_edit.text().strip(),
            id=self.action.id,
        )
        self._on_draft_changed_callback(draft)

    @staticmethod
    def _format_region(reg: dict[str, int] | None) -> str:
        if not reg:
            return "Full screen"
        return f"x={reg['x']}, y={reg['y']} ({reg['w']}×{reg['h']})"

    def _browse_file(self, edit: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Program or File", "", "All Files (*.*)")
        if path:
            edit.setText(path)

    def _browse_save_file(self, edit: QLineEdit) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Select Output File", "output.txt", "Text Files (*.txt);;All Files (*.*)"
        )
        if path:
            edit.setText(path)

    def _on_accept(self) -> None:
        t = self.action.action_type
        w = self._widgets
        p = dict(self.action.params)

        if t == "run":
            p["path"] = w["path"].text().strip()
            p["args"] = w["args"].text().strip()
            p["workdir"] = w["workdir"].text().strip()
        elif t == "window_change":
            p["process"] = w["process"].text().strip()
            p["title"] = w["title"].text().strip()
            p["timeout"] = float(w["timeout"].value())
            p["on_timeout"] = w["on_timeout"].currentText().strip() or "$ERROR"
        elif t == "smart_click":
            p["button"] = w["button"].currentText()
            p["clicks"] = int(w["clicks"].value())
            p["confidence"] = round(w["confidence"].value() / 100.0, 2)
            p["timeout"] = float(w["timeout"].value())
            p["x"] = int(w["x"].value())
            p["y"] = int(w["y"].value())
            p["offset_x"] = int(self._extra_state.get("offset_x", 0))
            p["offset_y"] = int(self._extra_state.get("offset_y", 0))
            p["fallback_to_coords"] = bool(w["fallback"].isChecked())
            if self._extra_state.get("image_b64"):
                p["image_b64"] = self._extra_state["image_b64"]
        elif t == "mouse_click":
            p["button"] = w["button"].currentText()
            p["clicks"] = int(w["clicks"].value())
            p["x"] = int(w["x"].value())
            p["y"] = int(w["y"].value())
        elif t == "mouse_move":
            p["x"] = int(w["x"].value())
            p["y"] = int(w["y"].value())
            p["duration_ms"] = int(w["duration_ms"].value())
        elif t == "mouse_scroll":
            p["x"] = int(w["x"].value())
            p["y"] = int(w["y"].value())
            p["dx"] = int(w["dx"].value())
            p["dy"] = int(w["dy"].value())
        elif t == "type_text":
            p["text"] = w["text"].toPlainText()
            p["char_delay_ms"] = int(w["char_delay_ms"].value())
        elif t == "key_press":
            p["keys"] = w["keys"].text().strip()
            p["repeat"] = int(w["repeat"].value())
            p["repeat_delay_ms"] = int(w["repeat_delay_ms"].value())
        elif t == "wait":
            p["ms"] = int(w["ms"].value())
        elif t == "wait_hotkey":
            p["keys"] = w["keys"].text().strip().lower()
            p["timeout"] = float(w["timeout"].value())
            p["on_match"] = w["on_match"].currentText().strip() or "$NEXT"
            p["on_timeout"] = w["on_timeout"].currentText().strip() or "$END"
        elif t == "wait_key":
            routes: dict[str, str] = {}
            table = w["routes_table"]
            for row in range(table.rowCount()):
                key_item = table.item(row, 0)
                raw_key = key_item.text().strip() if key_item else ""
                target_widget = table.cellWidget(row, 1)
                target = target_widget.currentText().strip() if target_widget else ""
                if not raw_key:
                    continue
                try:
                    key = normalize_single_key(raw_key)
                except ValueError as exc:
                    QMessageBox.warning(self, "Invalid key routes", str(exc))
                    return
                if key in routes:
                    QMessageBox.warning(
                        self, "Invalid key routes", f"The key '{key}' is listed more than once."
                    )
                    return
                if not target:
                    QMessageBox.warning(
                        self, "Invalid key routes", f"Choose a destination for '{key}'."
                    )
                    return
                routes[key] = target
            if not routes:
                QMessageBox.warning(self, "Invalid key routes", "Add at least one key route.")
                return
            p["routes"] = routes
            p["timeout"] = float(w["timeout"].value())
            p["on_timeout"] = w["on_timeout"].currentText().strip() or "$ERROR"
        elif t == "choice_dialog":
            choices: list[dict[str, Any]] = []
            table = w["choices_table"]
            for row in range(table.rowCount()):
                text_item = table.item(row, 0)
                text = text_item.text().strip() if text_item else ""
                branch_id = text_item.data(Qt.ItemDataRole.UserRole) if text_item else ""
                mode_widget = table.cellWidget(row, 1)
                mode = str(mode_widget.currentData() or "jump") if mode_widget else "jump"
                target_widget = table.cellWidget(row, 2)
                target = target_widget.currentText().strip() if target_widget else ""
                if not text:
                    QMessageBox.warning(
                        self,
                        "Invalid popup choices",
                        "Each popup button needs text.",
                    )
                    return
                if mode == "inline":
                    actions = self._extra_state["choice_branch_actions"].get(
                        str(branch_id), []
                    )
                    if not actions:
                        QMessageBox.warning(
                            self,
                            "Inline actions required",
                            f"Add at least one action for the '{text}' button.",
                        )
                        return
                    choices.append(
                        {"text": text, "mode": "inline", "actions": actions}
                    )
                else:
                    if not target:
                        QMessageBox.warning(
                            self,
                            "Invalid popup choices",
                            f"Choose a destination label for '{text}'.",
                        )
                        return
                    choices.append(
                        {"text": text, "mode": "jump", "target": target}
                    )
            if len(choices) < 2:
                QMessageBox.warning(
                    self,
                    "Invalid popup choices",
                    "Add at least two buttons to the popup.",
                )
                return
            question = w["question"].toPlainText().strip()
            if not question:
                QMessageBox.warning(
                    self, "Invalid popup", "Enter the question or message to display."
                )
                return
            p["title"] = w["title"].text().strip()
            p["question"] = question
            p["choices"] = choices
            p["on_cancel"] = w["on_cancel"].currentText().strip() or "$END"
        elif t == "wait_screen_change":
            p["region"] = self._extra_state.get("region")
            p["threshold"] = float(w["threshold"].value())
            p["timeout"] = float(w["timeout"].value())
        elif t == "wait_pixel_color":
            raw_col = w["color"].text().strip().upper()
            if not raw_col.startswith("#"):
                raw_col = "#" + raw_col
            if not QColor(raw_col).isValid():
                raw_col = "#FFFFFF"
            p["color"] = raw_col
            p["x"] = int(w["x"].value())
            p["y"] = int(w["y"].value())
            p["mode"] = str(w["mode"].currentData() or "appear")
            p["tolerance"] = int(w["tolerance"].value())
            p["timeout"] = float(w["timeout"].value())
            if w["or_enabled"].isChecked():
                raw_alt_color = w["color2"].text().strip().upper()
                if not raw_alt_color.startswith("#"):
                    raw_alt_color = "#" + raw_alt_color
                alt_color = QColor(raw_alt_color)
                if not alt_color.isValid():
                    QMessageBox.warning(
                        self,
                        "Invalid alternate pixel color",
                        "Enter a valid color for the OR condition.",
                    )
                    return
                p["or_condition"] = {
                    "x": int(w["x2"].value()),
                    "y": int(w["y2"].value()),
                    "color": alt_color.name().upper(),
                    "mode": str(w["mode2"].currentData() or "appear"),
                    "tolerance": int(w["tolerance2"].value()),
                }
            else:
                p.pop("or_condition", None)
            p["on_match"] = w["on_match"].currentText().strip() or "$NEXT"
            p["on_timeout"] = w["on_timeout"].currentText().strip() or "$ERROR"
        elif t == "screenshot":
            p["variable"] = w["variable"].text().strip() or "imgcapture"
            p["save_path"] = w["save_path"].text().strip()
            p["region"] = self._extra_state.get("region")
        elif t == "set_variable":
            p["name"] = w["name"].text().strip() or "var"
            p["value"] = w["value"].text()
        elif t == "save_variable":
            p["name"] = w["name"].text().strip() or "var"
            p["path"] = w["path"].text().strip()
            p["append"] = bool(w["append"].isChecked())
        elif t == "loop_start":
            p["count"] = int(w["count"].value())
        elif t == "goto":
            p["target"] = w["target"].currentText().strip() or "$NEXT"

        self.action.params = p
        self.action.label = self._label_edit.text().strip()
        self.action.comment = self._comment_edit.text().strip()
        self.action.enabled = self._enabled_chk.isChecked()
        self.accept()


class InlineActionsDialog(QDialog):
    """Action editor styled and organized like the main macro window."""

    def __init__(
        self,
        actions: list[dict[str, Any]],
        parent: QWidget | None = None,
        *,
        capture_mouse_position_hotkey: str = "space",
        on_change: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Inline Actions")
        self.resize(1040, 660)
        self.capture_mouse_position_hotkey = capture_mouse_position_hotkey
        self._on_change_callback = on_change
        self.actions = [
            MacroAction.from_dict(action)
            for action in actions
            if isinstance(action, dict) and action.get("action_type")
        ]

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_ribbon())

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("ActionTable")
        self.table.setHorizontalHeaderLabels(["#", "Label", "Action", "Value", "Comment"])
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(29)
        self.table.setAlternatingRowColors(True)
        self.table.setIconSize(QSize(22, 22))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 40)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 145)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 185)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(4, 200)
        self.table.cellDoubleClicked.connect(lambda row, _column: self._edit_action(row))
        root.addWidget(self.table, 1)
        self._action_shortcuts = [
            QShortcut(QKeySequence.StandardKey.Cut, self, activated=self._cut_selected),
            QShortcut(QKeySequence.StandardKey.Copy, self, activated=self._copy_selected),
            QShortcut(QKeySequence.StandardKey.Paste, self, activated=self._paste_actions),
            QShortcut(QKeySequence("Ctrl+D"), self, activated=self._duplicate_selected),
            QShortcut(QKeySequence.StandardKey.Delete, self, activated=self._delete_selected),
            QShortcut(QKeySequence("Alt+Up"), self, activated=lambda: self._move_selected(-1)),
            QShortcut(QKeySequence("Alt+Down"), self, activated=lambda: self._move_selected(1)),
            QShortcut(QKeySequence("Return"), self.table, activated=self._edit_selected),
        ]

        self.lbl_branch_hint = QLabel(
            "These actions run only when this popup button is selected."
        )
        self.lbl_branch_hint.setObjectName("MutedHint")
        root.addWidget(self.lbl_branch_hint)

        dialog_buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        dialog_buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Save inline actions")
        dialog_buttons.accepted.connect(self._on_accept)
        dialog_buttons.rejected.connect(self.reject)
        root.addWidget(dialog_buttons)
        self._refresh_table()

    def _make_group(self, caption: str, widgets: list[QWidget]) -> QFrame:
        frame = QFrame()
        frame.setObjectName("RibbonGroup")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(4, 2, 8, 2)
        outer.setSpacing(2)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(3)
        for widget in widgets:
            body.addWidget(widget)
        outer.addLayout(body, 1)
        label = QLabel(caption)
        label.setObjectName("GroupCaption")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(label)
        return frame

    def _make_ribbon_button(
        self, text: str, icon: str, menu: QMenu
    ) -> QToolButton:
        button = QToolButton()
        button.setObjectName("RibbonBtn")
        button.setText(text)
        button.setIcon(make_icon(icon, 28))
        button.setIconSize(QSize(26, 26))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setMinimumSize(64, 58)
        button.setMenu(menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        return button

    def _make_action_menu(
        self, entries: list[tuple[str, str, str]]
    ) -> QMenu:
        menu = QMenu(self)
        for icon, title, action_type in entries:
            menu.addAction(
                make_icon(icon, 18),
                title,
                lambda _checked=False, kind=action_type: self._add_action(kind),
            )
        return menu

    def _build_ribbon(self) -> QTabWidget:
        ribbon = QTabWidget()
        ribbon.setObjectName("RibbonTabs")
        ribbon.setFixedHeight(112)
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)

        menus = (
            (
                "Mouse",
                "mouse",
                [
                    ("smart_click", "SmartClick (Visual Target)...", "smart_click"),
                    ("mouse_click", "Mouse Click (X, Y)...", "mouse_click"),
                    ("mouse_move", "Mouse Move...", "mouse_move"),
                    ("mouse_scroll", "Mouse Scroll...", "mouse_scroll"),
                ],
            ),
            (
                "Text/Key",
                "text",
                [
                    ("type_text", "Type Text...", "type_text"),
                    ("key_press", "Key / Hotkey...", "key_press"),
                ],
            ),
            (
                "Wait",
                "wait",
                [
                    ("wait", "Wait (Delay ms)...", "wait"),
                    ("wait_hotkey", "Wait for Hotkey...", "wait_hotkey"),
                    ("wait_hotkey", "Wait for Key (choose route)...", "wait_key"),
                    ("wait_pixel_color", "Wait for Pixel Color...", "wait_pixel_color"),
                    ("wait_screen_change", "Wait for Screen Changes...", "wait_screen_change"),
                ],
            ),
            (
                "Window/Img",
                "image",
                [
                    ("run", "Run Program / URL...", "run"),
                    ("window_change", "Window Change / Focus...", "window_change"),
                    ("screenshot", "Get Image (Screenshot)...", "screenshot"),
                ],
            ),
            (
                "Vars/Loop",
                "misc",
                [
                    ("set_variable", "Set Variable...", "set_variable"),
                    ("save_variable", "Save Variable to File...", "save_variable"),
                    ("wait_hotkey", "Show Choice Dialog...", "choice_dialog"),
                    ("goto", "Go to Label (GOTO)...", "goto"),
                    ("loop_start", "Loop Start...", "loop_start"),
                    ("loop_end", "Loop End", "loop_end"),
                ],
            ),
        )
        for caption, icon, entries in menus:
            menu = self._make_action_menu(entries)
            layout.addWidget(
                self._make_group(
                    caption,
                    [self._make_ribbon_button(caption, icon, menu)],
                )
            )

        edit_widgets: list[QWidget] = []
        for text, icon, handler in (
            ("Edit", "edit", self._edit_selected),
            ("Delete", "delete", self._delete_selected),
            ("Duplicate", "duplicate", self._duplicate_selected),
            ("Move up", "up", lambda: self._move_selected(-1)),
            ("Move down", "down", lambda: self._move_selected(1)),
        ):
            button = QToolButton()
            button.setObjectName("SmallEditBtn")
            button.setText(text)
            button.setIcon(make_icon(icon, 16))
            button.setIconSize(QSize(15, 15))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.clicked.connect(handler)
            edit_widgets.append(button)
        edit_group = QWidget()
        edit_layout = QVBoxLayout(edit_group)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        edit_layout.setSpacing(1)
        for button in edit_widgets:
            edit_layout.addWidget(button)
        layout.addWidget(self._make_group("Edit", [edit_group]))
        layout.addStretch(1)
        ribbon.addTab(tab, "Record and Edit")
        return ribbon

    def _collect_labels(self) -> list[str]:
        return list(dict.fromkeys(action.label.strip() for action in self.actions if action.label.strip()))

    def _refresh_table(self, select_row: int | None = None) -> None:
        self.table.setRowCount(len(self.actions))
        indent_level = 0
        for row, action in enumerate(self.actions):
            if action.action_type == "loop_end":
                indent_level = max(0, indent_level - 1)

            number = QTableWidgetItem(str(row + 1))
            number.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            label = QTableWidgetItem(action.label)
            action_item = QTableWidgetItem(
                f"{'    ' * indent_level}{action.display_action}"
            )
            action_item.setIcon(make_icon(action.action_type, 20))
            value = QTableWidgetItem(action.display_value)
            if action.action_type == "smart_click" and action.params.get("image_b64"):
                try:
                    thumbnail = pil_to_qpixmap(
                        base64_to_image(action.params["image_b64"])
                    ).scaled(
                        24,
                        24,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    from PySide6.QtGui import QIcon

                    value.setIcon(QIcon(thumbnail))
                except Exception:
                    pass
            elif action.action_type == "wait_pixel_color":
                value.setIcon(
                    make_color_swatch_icon(
                        str(action.params.get("color", "#FFFFFF")), 18
                    )
                )
            comment = QTableWidgetItem(action.comment)
            items = (number, label, action_item, value, comment)
            foreground = QColor("#334155" if action.enabled else "#64748b")
            for column, item in enumerate(items):
                item.setForeground(QBrush(foreground))
                if not action.enabled:
                    font = item.font()
                    font.setStrikeOut(True)
                    item.setFont(font)
                self.table.setItem(row, column, item)
            if action.label and action.enabled:
                label.setForeground(QBrush(QColor("#4f46e5")))
                font = label.font()
                font.setBold(True)
                label.setFont(font)
            if action.action_type == "loop_start":
                indent_level += 1
        if select_row is not None and 0 <= select_row < len(self.actions):
            self.table.selectRow(select_row)

    def _notify_changed(self) -> None:
        if self._on_change_callback is not None:
            self._on_change_callback([action.to_dict() for action in self.actions])

    def _add_action(self, action_type: str, insert_at: int | None = None) -> None:
        dialog = ActionEditorDialog(
            MacroAction(action_type, {}),
            self,
            available_labels=self._collect_labels(),
            capture_mouse_position_hotkey=self.capture_mouse_position_hotkey,
        )
        if dialog.exec() == ActionEditorDialog.DialogCode.Accepted:
            rows = self._selected_rows()
            position = insert_at
            if position is None:
                position = rows[-1] + 1 if rows else len(self.actions)
            position = max(0, min(position, len(self.actions)))
            self.actions.insert(position, dialog.action)
            self._refresh_table(position)
            self._notify_changed()

    def _selected_row(self) -> int:
        return self.table.currentRow()

    def _selected_rows(self) -> list[int]:
        return sorted({index.row() for index in self.table.selectionModel().selectedRows()})

    def _edit_selected(self) -> None:
        row = self._selected_row()
        if row >= 0:
            self._edit_action(row)

    def _edit_action(self, row: int) -> None:
        if not 0 <= row < len(self.actions):
            return
        dialog = ActionEditorDialog(
            self.actions[row],
            self,
            available_labels=self._collect_labels(),
            capture_mouse_position_hotkey=self.capture_mouse_position_hotkey,
        )
        if dialog.exec() == ActionEditorDialog.DialogCode.Accepted:
            self.actions[row] = dialog.action
            self._refresh_table(row)
            self._notify_changed()

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if rows:
            for row in reversed(rows):
                del self.actions[row]
            self._refresh_table(min(rows[0], len(self.actions) - 1))

    def _toggle_enabled_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for row in rows:
            self.actions[row].enabled = not self.actions[row].enabled
        self._refresh_table(rows[0])
        self._notify_changed()

    def _copy_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        serialized = [self.actions[row].to_dict() for row in rows]
        QApplication.clipboard().setText(
            json.dumps({"macro_recorder_actions": serialized}, ensure_ascii=False)
        )

    def _cut_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        self._copy_selected()
        for row in reversed(rows):
            del self.actions[row]
        self._refresh_table(min(rows[0], len(self.actions) - 1))
        self._notify_changed()

    def _paste_actions(self) -> None:
        try:
            parsed = json.loads(QApplication.clipboard().text())
            raw_actions = parsed.get("macro_recorder_actions", [])
            if not isinstance(raw_actions, list):
                return
            pasted = [
                MacroAction.from_dict(item).clone()
                for item in raw_actions
                if isinstance(item, dict) and item.get("action_type")
            ]
        except (TypeError, ValueError, AttributeError):
            return
        if not pasted:
            return
        rows = self._selected_rows()
        insert_at = rows[-1] + 1 if rows else len(self.actions)
        self.actions[insert_at:insert_at] = pasted
        self._refresh_table()
        for row in range(insert_at, insert_at + len(pasted)):
            self.table.selectRow(row)
        self._notify_changed()

    def _show_table_context_menu(self, pos) -> None:
        self._select_context_target(pos)

        menu = QMenu(self)
        rows = self._selected_rows()
        has_clip = False
        try:
            parsed = json.loads(QApplication.clipboard().text())
            has_clip = isinstance(parsed, dict) and isinstance(
                parsed.get("macro_recorder_actions"), list
            )
        except (TypeError, ValueError):
            pass

        if rows:
            menu.addAction(make_icon("edit", 16), "Edit...\tEnter", self._edit_selected)
            menu.addAction("Enable / Disable", self._toggle_enabled_selected)
            menu.addSeparator()
            menu.addAction("Cut\tCtrl+X", self._cut_selected)
            menu.addAction("Copy\tCtrl+C", self._copy_selected)
            paste = menu.addAction("Paste\tCtrl+V", self._paste_actions)
            paste.setEnabled(has_clip)
            menu.addAction(
                make_icon("duplicate", 16),
                "Duplicate\tCtrl+D",
                self._duplicate_selected,
            )
            menu.addSeparator()
            menu.addAction(make_icon("up", 16), "Move Up", lambda: self._move_selected(-1))
            menu.addAction(make_icon("down", 16), "Move Down", lambda: self._move_selected(1))
            menu.addSeparator()
            menu.addAction(make_icon("delete", 16), "Delete\tDel", self._delete_selected)
        else:
            if has_clip:
                menu.addAction(
                    make_icon("paste", 16), "Paste\tCtrl+V", self._paste_actions
                )
                menu.addSeparator()
        if rows:
            menu.addSeparator()
        self._add_inline_insert_menu(menu)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _select_context_target(self, pos) -> None:
        clicked_index = self.table.indexAt(pos)
        if clicked_index.isValid():
            if clicked_index.row() not in self._selected_rows():
                self.table.clearSelection()
                self.table.selectRow(clicked_index.row())
        else:
            self.table.clearSelection()

    def _add_inline_insert_menu(self, menu: QMenu) -> None:
        insert_menu = menu.addMenu(make_icon("add", 16), "Insert action")
        groups = (
            ("Mouse", [
                ("smart_click", "SmartClick (Visual Target)..."),
                ("mouse_click", "Mouse Click (X, Y)..."),
                ("mouse_move", "Mouse Move..."),
                ("mouse_scroll", "Mouse Scroll..."),
            ]),
            ("Text/Key", [
                ("type_text", "Type Text..."),
                ("key_press", "Key / Hotkey..."),
            ]),
            ("Wait", [
                ("wait", "Wait (Delay ms)..."),
                ("wait_hotkey", "Wait for Hotkey..."),
                ("wait_key", "Wait for Key (choose route)..."),
                ("wait_pixel_color", "Wait for Pixel Color..."),
                ("wait_screen_change", "Wait for Screen Changes..."),
            ]),
            ("Window/Img", [
                ("run", "Run Program / URL..."),
                ("window_change", "Window Change / Focus..."),
                ("screenshot", "Get Image (Screenshot)..."),
            ]),
            ("Vars/Loop", [
                ("set_variable", "Set Variable..."),
                ("save_variable", "Save Variable to File..."),
                ("choice_dialog", "Show Choice Dialog..."),
                ("goto", "Go to Label (GOTO)..."),
                ("loop_start", "Loop Start..."),
                ("loop_end", "Loop End"),
            ]),
        )
        for group_index, (_group_name, entries) in enumerate(groups):
            if group_index:
                insert_menu.addSeparator()
            for action_type, title in entries:
                insert_menu.addAction(
                    make_icon(action_type, 16),
                    title,
                    lambda _checked=False, kind=action_type: self._add_action(kind),
                )

    def _duplicate_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        insertion = rows[-1] + 1
        copies = [self.actions[row].clone() for row in rows]
        self.actions[insertion:insertion] = copies
        self._refresh_table()
        self.table.clearSelection()
        for row in range(insertion, insertion + len(copies)):
            self.table.selectRow(row)
        self._notify_changed()

    def _move_selected(self, delta: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if delta < 0 and rows[0] == 0:
            return
        if delta > 0 and rows[-1] >= len(self.actions) - 1:
            return
        order = rows if delta < 0 else list(reversed(rows))
        for row in order:
            self.actions[row], self.actions[row + delta] = (
                self.actions[row + delta],
                self.actions[row],
            )
        self._refresh_table(rows[0] + delta)
        self._notify_changed()

    def _on_accept(self) -> None:
        try:
            build_loop_table(self.actions)
        except Exception as exc:
            _logger.exception("Could not validate inline action sequence before saving")
            QMessageBox.warning(self, "Invalid inline actions", str(exc))
            return
        self.accept()


class SearchReplaceDialog(QDialog):
    """Search and replace text across action parameters and comments."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Search & Replace in Macro")
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Text to find...")
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("Replace with...")
        self.case_chk = QCheckBox("Case sensitive")

        form.addRow("Find:", self.find_edit)
        form.addRow("Replace with:", self.replace_edit)
        form.addRow("", self.case_chk)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Replace All")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
