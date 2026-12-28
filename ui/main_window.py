from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QItemSelectionModel,
    QObject,
    QSettings,
    QStandardPaths,
    QSize,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDesktopServices,
    QIcon,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.models import MacroAction, MacroDocument, base64_to_image
from core.mrf_importer import import_mrf
from core.player import MacroPlayer, PlaybackCallbacks
from core.recorder import MacroRecorder, RecorderOptions
from core.app_info import APP_VERSION
from core.updater import UpdateInfo, check_for_update
from core.vision import colors_match, find_template_on_screen, get_pixel_color, hex_to_rgb, rgb_to_hex
from ui.dialogs import (
    ActionEditorDialog,
    ChoicePromptDialog,
    HotkeyCaptureDialog,
    PlaybackSettingsDialog,
    SearchReplaceDialog,
    pil_to_qpixmap,
)
from ui.crash_logging import get_logger, log_directory, log_file_path
from ui.native_hotkeys import WindowsGlobalHotkeys
from ui.styles import apply_theme, make_color_swatch_icon, make_icon


_logger = get_logger()


class BridgeSignals(QObject):
    """Thread-safe Qt signal bridge for pynput hooks and playback thread."""

    recorded_action = Signal(object)
    updated_last_action = Signal(object)
    playback_step = Signal(int)
    playback_log = Signal(str)
    playback_variables = Signal(dict)
    choice_requested = Signal(object)
    choice_dismiss = Signal()
    playback_finished = Signal(bool, str)
    hotkey_record = Signal()
    hotkey_play = Signal()
    hotkey_stop = Signal()
    hotkey_start_new_recording = Signal()
    hotkey_play_from_cursor = Signal()
    hotkey_play_selection = Signal()


class UpdateCheckWorker(QThread):
    completed = Signal(object, str, bool)

    def __init__(self, silent: bool, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.silent = silent

    def run(self) -> None:
        try:
            update = check_for_update()
            self.completed.emit(update, "", self.silent)
        except Exception as exc:
            self.completed.emit(None, str(exc), self.silent)


class MainWindow(QMainWindow):
    RECENT_FILES_KEY = "recentFiles"
    MAX_RECENT_FILES = 10
    DEFAULT_HOTKEYS = {
        "start_append_recording": "f8",
        "start_new_recording": "",
        "stop": "esc",
        "playback": "f9",
        "play_from_cursor": "",
        "play_selection": "",
        "capture_mouse_position": "space",
    }

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Macro Recorder Studio")
        self.resize(1040, 680)
        self.setWindowIcon(make_icon("record", 32))

        self.document = MacroDocument()
        self.current_file: Path | None = None
        self._dirty = False
        self._settings = QSettings(
            QSettings.Format.IniFormat,
            QSettings.Scope.UserScope,
            "MacroRecorderStudio",
            "MacroRecorderStudio",
        )
        local_data = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        )
        recovery_dir = Path(local_data) if local_data else Path(self._settings.fileName()).parent
        self._recovery_path = recovery_dir / "macro-recovery.json"
        self._pending_editor_draft: tuple[MacroAction, int, bool] | None = None
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1200)
        self._autosave_timer.timeout.connect(self._write_recovery_file)
        self._theme = apply_theme(
            QApplication.instance(),
            str(self._settings.value("appearance/theme", "light")),
        )

        self._signals = BridgeSignals(self)
        self._signals.recorded_action.connect(self._on_recorded_action)
        self._signals.updated_last_action.connect(self._on_updated_last_action)
        self._signals.playback_step.connect(self._on_playback_step)
        self._signals.playback_log.connect(self._append_log)
        self._signals.playback_variables.connect(self._update_variables_table)
        self._signals.choice_requested.connect(self._show_choice_dialog)
        self._signals.choice_dismiss.connect(self._dismiss_choice_dialog)
        self._signals.playback_finished.connect(self._on_playback_finished)
        self._signals.hotkey_record.connect(self._start_recording_append)
        self._signals.hotkey_play.connect(self._toggle_play)
        self._signals.hotkey_stop.connect(self.stop_all)
        self._signals.hotkey_start_new_recording.connect(self._start_new_recording)
        self._signals.hotkey_play_from_cursor.connect(self._play_from_cursor)
        self._signals.hotkey_play_selection.connect(self._play_selection)

        self._recorder: MacroRecorder | None = None
        self._player: MacroPlayer | None = None
        self._choice_dialog = None
        self._play_thread: threading.Thread | None = None
        self._update_thread: UpdateCheckWorker | None = None
        self._active_row: int = -1
        self._clipboard_actions: list[dict] = []

        self._build_menus()
        self._build_ui()
        self._build_shortcuts()
        self._global_hotkey_bindings = self._read_hotkey_bindings()
        self._global_hotkey_manager: WindowsGlobalHotkeys | None = None
        self._update_hotkey_labels()
        self._start_global_hotkeys()

        self._refresh_table()
        self._update_state_ui()
        self._append_log(f"Ready. Hotkeys: {self._hotkey_summary()}.")
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.setInterval(5000)
        self._update_check_timer.timeout.connect(
            lambda: self._check_for_updates(silent=True)
        )
        if os.environ.get("MACRO_RECORDER_DISABLE_UPDATE_CHECK") != "1":
            self._update_check_timer.start()

    # ------------------------------------------------------------------ UI setup

    def _build_menus(self) -> None:
        bar = self.menuBar()

        file_menu = bar.addMenu("&File")
        self._act_new = file_menu.addAction("New Macro", self._new_macro, QKeySequence.StandardKey.New)
        self._act_open = file_menu.addAction("Open Macro...", self._open_macro, QKeySequence.StandardKey.Open)
        self._recent_menu = file_menu.addMenu("Open Recent")
        self._recent_menu.aboutToShow.connect(self._refresh_recent_menu)
        self._refresh_recent_menu()
        file_menu.addSeparator()
        file_menu.addAction("Import Macro Recorder (.mrf)...", self._import_mrf_dialog)
        self._act_save = file_menu.addAction("Save", self._save_macro, QKeySequence.StandardKey.Save)
        self._act_save_as = file_menu.addAction("Save As...", self._save_macro_as)
        file_menu.addSeparator()
        file_menu.addAction("Load Demo Macro (Notepad Loop)", self._load_demo_macro)
        file_menu.addSeparator()
        file_menu.addAction("Exit", self.close)

        edit_menu = bar.addMenu("&Edit")
        edit_menu.addAction("Edit Selected", self._edit_selected)
        edit_menu.addSeparator()
        edit_menu.addAction("Cut", self._cut_selected, QKeySequence.StandardKey.Cut)
        edit_menu.addAction("Copy", self._copy_selected, QKeySequence.StandardKey.Copy)
        edit_menu.addAction("Paste", self._paste_actions, QKeySequence.StandardKey.Paste)
        edit_menu.addSeparator()
        edit_menu.addAction("Duplicate", self._duplicate_selected, QKeySequence("Ctrl+D"))
        edit_menu.addAction("Delete", self._delete_selected, QKeySequence.StandardKey.Delete)
        edit_menu.addSeparator()
        edit_menu.addAction("Search && Replace...", self._search_replace, QKeySequence.StandardKey.Find)
        edit_menu.addSeparator()
        edit_menu.addAction("Settings...", self._show_settings)
        edit_menu.addAction("Clear All Actions", self._clear_actions)

        help_menu = bar.addMenu("&Help")
        help_menu.addAction("Hotkeys && Tips", self._show_help)
        help_menu.addAction(
            f"Check for Updates... (v{APP_VERSION})",
            lambda: self._check_for_updates(silent=False),
        )
        help_menu.addAction("Open Logs Folder", self._open_logs_folder)

    def _check_for_updates(self, silent: bool) -> None:
        if self._update_thread is not None and self._update_thread.isRunning():
            return
        self._update_thread = UpdateCheckWorker(silent, self)
        self._update_thread.completed.connect(self._on_update_check_complete)
        self._update_thread.finished.connect(self._update_thread.deleteLater)
        self._update_thread.start()

    def _on_update_check_complete(
        self, update: UpdateInfo | None, error: str, silent: bool
    ) -> None:
        self._update_thread = None
        if error:
            if not silent:
                QMessageBox.warning(self, "Update Check Failed", error)
            return
        if update is None:
            if not silent:
                QMessageBox.information(
                    self, "No Updates", f"You are using the latest version (v{APP_VERSION})."
                )
            return

        notes = f"\n\nRelease notes:\n{update.release_notes}" if update.release_notes else ""
        answer = QMessageBox.question(
            self,
            "Update Available",
            f"Version {update.version} is available (current: {APP_VERSION})."
            f"{notes}\n\nOpen the GitHub release page to download and install it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl(update.release_url))

    def _make_ribbon_btn(
        self,
        text: str,
        icon_kind: str,
        slot=None,
        menu: QMenu | None = None,
        tooltip: str = "",
        checkable: bool = False,
    ) -> QToolButton:
        btn = QToolButton()
        btn.setObjectName("RibbonBtn")
        btn.setText(text)
        btn.setIcon(make_icon(icon_kind, 28))
        btn.setIconSize(QSize(26, 26))
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        btn.setMinimumSize(64, 58)
        btn.setCheckable(checkable)
        if tooltip:
            btn.setToolTip(tooltip)
        if menu is not None:
            btn.setMenu(menu)
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        elif slot is not None:
            btn.clicked.connect(slot)
        return btn

    def _make_group(self, caption: str, widgets: list[QWidget], vertical: bool = False) -> QFrame:
        frame = QFrame()
        frame.setObjectName("RibbonGroup")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(4, 2, 8, 2)
        outer.setSpacing(2)

        body = QVBoxLayout() if vertical else QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(3)
        for w in widgets:
            body.addWidget(w)
        outer.addLayout(body, 1)

        lbl = QLabel(caption)
        lbl.setObjectName("GroupCaption")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(lbl)
        return frame

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Ribbon Tabs
        ribbon = QTabWidget()
        ribbon.setObjectName("RibbonTabs")
        ribbon.setFixedHeight(112)
        main_layout.addWidget(ribbon)

        # --- Tab 1: Record and Edit ---
        tab_rec = QWidget()
        rec_layout = QHBoxLayout(tab_rec)
        rec_layout.setContentsMargins(8, 4, 8, 4)
        rec_layout.setSpacing(4)

        self.btn_play = self._make_ribbon_btn("Play", "play", self._toggle_play, tooltip="Play macro (F9)")
        self.btn_record = self._make_ribbon_btn("Record", "record", self._toggle_record, tooltip="Record actions (F8)")
        self.btn_stop = self._make_ribbon_btn("Stop", "stop", self.stop_all, tooltip="Stop recording or playback (Esc)")

        # Recording options column
        opts_box = QWidget()
        opts_v = QVBoxLayout(opts_box)
        opts_v.setContentsMargins(4, 2, 2, 2)
        opts_v.setSpacing(2)
        self.chk_smartclick = QCheckBox("SmartClick")
        self.chk_smartclick.setChecked(True)
        self.chk_smartclick.setToolTip("Capture visual thumbnail around clicks for resilient visual matching")
        self.chk_moves = QCheckBox("Mouse moves")
        self.chk_moves.setChecked(True)
        self.chk_delays = QCheckBox("Record waits")
        self.chk_delays.setChecked(True)
        opts_v.addWidget(self.chk_smartclick)
        opts_v.addWidget(self.chk_moves)
        opts_v.addWidget(self.chk_delays)

        rec_layout.addWidget(
            self._make_group("Capture & Run", [self.btn_play, self.btn_record, self.btn_stop, opts_box])
        )

        # Add Action Menus
        mouse_menu = QMenu(self)
        mouse_menu.addAction(make_icon("smart_click", 18), "SmartClick (Visual Target)...", lambda: self._add_action("smart_click"))
        mouse_menu.addAction(make_icon("mouse_click", 18), "Mouse Click (X, Y)...", lambda: self._add_action("mouse_click"))
        mouse_menu.addAction(make_icon("mouse_move", 18), "Mouse Move...", lambda: self._add_action("mouse_move"))
        mouse_menu.addAction(make_icon("mouse_scroll", 18), "Mouse Scroll...", lambda: self._add_action("mouse_scroll"))

        text_menu = QMenu(self)
        text_menu.addAction(make_icon("type_text", 18), "Type Text...", lambda: self._add_action("type_text"))
        text_menu.addAction(make_icon("key_press", 18), "Key / Hotkey...", lambda: self._add_action("key_press"))

        wait_menu = QMenu(self)
        wait_menu.addAction(make_icon("wait", 18), "Wait (Delay ms)...", lambda: self._add_action("wait"))
        wait_menu.addAction(
            make_icon("wait_hotkey", 18),
            "Wait for Hotkey...",
            lambda: self._add_action("wait_hotkey"),
        )
        wait_menu.addAction(
            make_icon("wait_hotkey", 18),
            "Wait for Key (choose route)...",
            lambda: self._add_action("wait_key"),
        )
        wait_menu.addAction(
            make_icon("wait_pixel_color", 18),
            "Wait for Pixel Color...",
            lambda: self._add_action("wait_pixel_color"),
        )
        wait_menu.addAction(
            make_icon("wait_screen_change", 18),
            "Wait for Screen Changes...",
            lambda: self._add_action("wait_screen_change"),
        )

        win_menu = QMenu(self)
        win_menu.addAction(make_icon("run", 18), "Run Program / URL...", lambda: self._add_action("run"))
        win_menu.addAction(make_icon("window_change", 18), "Window Change / Focus...", lambda: self._add_action("window_change"))
        win_menu.addAction(make_icon("screenshot", 18), "Get Image (Screenshot)...", lambda: self._add_action("screenshot"))

        flow_menu = QMenu(self)
        flow_menu.addAction(make_icon("set_variable", 18), "Set Variable...", lambda: self._add_action("set_variable"))
        flow_menu.addAction(make_icon("save_variable", 18), "Save Variable to File...", lambda: self._add_action("save_variable"))
        flow_menu.addAction(
            make_icon("wait_hotkey", 18),
            "Show Choice Dialog...",
            lambda: self._add_action("choice_dialog"),
        )
        flow_menu.addSeparator()
        flow_menu.addAction(make_icon("goto", 18), "Go to Label (GOTO)...", lambda: self._add_action("goto"))
        flow_menu.addAction(make_icon("loop_start", 18), "Loop Start...", lambda: self._add_action("loop_start"))
        flow_menu.addAction(make_icon("loop_end", 18), "Loop End", lambda: self._add_action("loop_end", open_dialog=False))

        btn_mouse = self._make_ribbon_btn("Mouse", "mouse", menu=mouse_menu)
        btn_text = self._make_ribbon_btn("Text/Key", "text", menu=text_menu)
        btn_wait = self._make_ribbon_btn("Wait", "wait", menu=wait_menu)
        btn_win = self._make_ribbon_btn("Window/Img", "image", menu=win_menu)
        btn_flow = self._make_ribbon_btn("Vars/Loop", "misc", menu=flow_menu)

        rec_layout.addWidget(
            self._make_group("Add Action", [btn_mouse, btn_text, btn_wait, btn_win, btn_flow])
        )

        # Edit vertical buttons
        def small_btn(label: str, icon_kind: str, slot) -> QToolButton:
            b = QToolButton()
            b.setObjectName("SmallEditBtn")
            b.setText(label)
            b.setIcon(make_icon(icon_kind, 16))
            b.setIconSize(QSize(15, 15))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.clicked.connect(slot)
            return b

        col_edit1 = QWidget()
        v1 = QVBoxLayout(col_edit1)
        v1.setContentsMargins(0, 0, 0, 0)
        v1.setSpacing(1)
        v1.addWidget(small_btn("Edit", "edit", self._edit_selected))
        v1.addWidget(small_btn("Delete", "delete", self._delete_selected))
        v1.addWidget(small_btn("Search & replace", "search", self._search_replace))

        col_edit2 = QWidget()
        v2 = QVBoxLayout(col_edit2)
        v2.setContentsMargins(0, 0, 0, 0)
        v2.setSpacing(1)
        v2.addWidget(small_btn("Duplicate", "duplicate", self._duplicate_selected))
        v2.addWidget(small_btn("Move up", "up", lambda: self._move_selected(-1)))
        v2.addWidget(small_btn("Move down", "down", lambda: self._move_selected(1)))

        rec_layout.addWidget(self._make_group("Edit", [col_edit1, col_edit2]))
        rec_layout.addStretch(1)
        ribbon.addTab(tab_rec, "Record and Edit")

        # --- Tab 2: Playback ---
        tab_play = QWidget()
        play_layout = QHBoxLayout(tab_play)
        play_layout.setContentsMargins(12, 6, 12, 6)
        play_layout.setSpacing(14)

        speed_box = QWidget()
        sh = QHBoxLayout(speed_box)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.addWidget(QLabel("Speed:"))
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.1, 10.0)
        self.speed_spin.setSingleStep(0.25)
        self.speed_spin.setValue(1.0)
        self.speed_spin.setSuffix(" x")
        self.speed_spin.valueChanged.connect(self._on_playback_setting_changed)
        sh.addWidget(self.speed_spin)

        rep_box = QWidget()
        rh = QHBoxLayout(rep_box)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.addWidget(QLabel("Repeat:"))
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setRange(0, 100000)
        self.repeat_spin.setValue(1)
        self.repeat_spin.setSpecialValueText("Infinite (0)")
        self.repeat_spin.valueChanged.connect(self._on_playback_setting_changed)
        rh.addWidget(self.repeat_spin)

        play_layout.addWidget(self._make_group("Playback Settings", [speed_box, rep_box]))

        self.chk_record_win = QCheckBox("Auto-record window changes")
        self.chk_record_win.setChecked(True)
        self.chk_minimize_play = QCheckBox("Minimize on Play")
        self.chk_minimize_play.setChecked(False)
        play_layout.addWidget(
            self._make_group("Behavior", [self.chk_record_win, self.chk_minimize_play], vertical=True)
        )

        btn_demo = self._make_ribbon_btn("Load Demo", "run", self._load_demo_macro, tooltip="Load a safe Notepad loop example")
        btn_import = self._make_ribbon_btn("Import .mrf", "window", self._import_mrf_dialog, tooltip="Import a Macro Recorder (.mrf) file")
        play_layout.addWidget(self._make_group("Quick Start", [btn_import, btn_demo]))
        play_layout.addStretch(1)
        ribbon.addTab(tab_play, "Playback")

        # --- Tab 3: View ---
        tab_view = QWidget()
        view_layout = QHBoxLayout(tab_view)
        view_layout.setContentsMargins(12, 6, 12, 6)
        self.chk_show_drawer = QCheckBox("Show Log & Variables panel")
        self.chk_show_drawer.setChecked(True)
        self.chk_show_drawer.toggled.connect(self._toggle_drawer)

        self.chk_ontop = QCheckBox("Keep window always on top")
        self.chk_ontop.toggled.connect(self._toggle_always_on_top)

        btn_clear_log = QToolButton()
        btn_clear_log.setObjectName("SmallEditBtn")
        btn_clear_log.setText("Clear Log")
        btn_clear_log.clicked.connect(lambda: self.log_view.clear())

        view_layout.addWidget(self._make_group("Panels & Window", [self.chk_show_drawer, self.chk_ontop], vertical=True))
        view_layout.addWidget(self._make_group("Console", [btn_clear_log]))
        view_layout.addStretch(1)
        ribbon.addTab(tab_view, "View")

        # --- Main Splitter: Action Table + Bottom Drawer ---
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        main_layout.addWidget(self.splitter, 1)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("ActionTable")
        self.table.setHorizontalHeaderLabels(["#", "Label", "Action", "Value", "Comment"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(29)
        self.table.setIconSize(QSize(22, 22))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.cellDoubleClicked.connect(lambda r, _c: self._edit_row(r))

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 40)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 145)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 185)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(4, 200)
        self.workspace = QStackedWidget()
        self.workspace.addWidget(self.table)
        self.welcome_page = self._build_welcome_page()
        self.workspace.addWidget(self.welcome_page)
        self.splitter.addWidget(self.workspace)

        # Bottom drawer (Execution Log + Variables)
        self.drawer = QTabWidget()
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.drawer.addTab(self.log_view, "Execution Log")

        self.vars_table = QTableWidget(0, 2)
        self.vars_table.setHorizontalHeaderLabels(["Variable", "Current Value"])
        self.vars_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.vars_table.setColumnWidth(0, 180)
        self.vars_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.vars_table.verticalHeader().setVisible(False)
        self.vars_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.drawer.addTab(self.vars_table, "Variables")

        self.splitter.addWidget(self.drawer)
        self.splitter.setSizes([430, 145])

        # Status Bar
        status = QStatusBar()
        self.setStatusBar(status)
        self.lbl_count = QLabel("0 actions")
        self.lbl_state = QLabel("Ready")
        self.lbl_state.setObjectName("StatusState")
        self.lbl_state.setProperty("status", "ready")
        self.lbl_hotkeys = QLabel()
        self.lbl_hotkeys.setObjectName("StatusHotkeys")
        status.addWidget(self.lbl_count)
        status.addWidget(self.lbl_state)
        status.addPermanentWidget(self.lbl_hotkeys)
        self._refresh_welcome_recent_files()

    def _build_welcome_page(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(24, 20, 24, 20)
        page_layout.addStretch(1)

        card = QFrame()
        card.setObjectName("WelcomeCard")
        card.setMaximumWidth(760)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 22, 24, 22)
        card_layout.setSpacing(12)

        links = QLabel(
            '<a href="record">Record a new macro</a>'
            '<span>&nbsp; or &nbsp;</span>'
            '<a href="open">load a file...</a>'
        )
        links.setObjectName("WelcomeLinks")
        links.setAlignment(Qt.AlignmentFlag.AlignCenter)
        links.setTextFormat(Qt.TextFormat.RichText)
        links.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        links.linkActivated.connect(self._on_welcome_link)
        card_layout.addWidget(links)

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        card_layout.addWidget(separator)

        recent_title = QLabel("Recent files:")
        recent_title.setObjectName("WelcomeRecentTitle")
        card_layout.addWidget(recent_title)

        self.welcome_recent_list = QListWidget()
        self.welcome_recent_list.setObjectName("WelcomeRecentFiles")
        self.welcome_recent_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.welcome_recent_list.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.welcome_recent_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.welcome_recent_list.setMaximumHeight(190)
        self.welcome_recent_list.itemClicked.connect(self._open_welcome_recent_file)
        card_layout.addWidget(self.welcome_recent_list)

        self.welcome_no_recent = QLabel("No recent files yet.")
        self.welcome_no_recent.setObjectName("WelcomeNoRecent")
        card_layout.addWidget(self.welcome_no_recent)

        page_layout.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        page_layout.addStretch(1)
        return page

    def _on_welcome_link(self, link: str) -> None:
        if link == "record":
            self._start_new_recording()
        elif link == "open":
            self._open_macro()

    def _open_welcome_recent_file(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self._open_recent_file(Path(str(path)))

    def _refresh_welcome_recent_files(self) -> None:
        recent_list = getattr(self, "welcome_recent_list", None)
        if recent_list is None:
            return
        recent_list.clear()
        paths = self._recent_file_paths()[:5]
        for path in paths:
            item = QListWidgetItem(path.name)
            item.setForeground(
                QBrush(QColor("#93c5fd" if self._theme == "dark" else "#2563eb"))
            )
            item_font = item.font()
            item_font.setUnderline(True)
            item.setFont(item_font)
            item.setToolTip(str(path))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            recent_list.addItem(item)
        has_recent = bool(paths)
        recent_list.setVisible(has_recent)
        self.welcome_no_recent.setVisible(not has_recent)

    def _update_workspace_page(self) -> None:
        if not hasattr(self, "workspace"):
            return
        page = self.table if self.document.actions else self.welcome_page
        self.workspace.setCurrentWidget(page)

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Alt+Up"), self, activated=lambda: self._move_selected(-1))
        QShortcut(QKeySequence("Alt+Down"), self, activated=lambda: self._move_selected(1))
        QShortcut(QKeySequence("Return"), self.table, activated=self._edit_selected)

    def _start_global_hotkeys(self) -> None:
        if QApplication.platformName() == "offscreen":
            return
        try:
            self._global_hotkey_manager = WindowsGlobalHotkeys(
                self._dispatch_global_hotkey
            )
            self._register_global_hotkeys()
        except Exception:
            _logger.exception("Could not initialize native global hotkeys")
            self._append_log("Warning: native global hotkeys could not be initialized.")

    def _dispatch_global_hotkey(self, name: str) -> None:
        if HotkeyCaptureDialog.is_capturing():
            return
        signal_map = {
            "start_append_recording": self._signals.hotkey_record,
            "start_new_recording": self._signals.hotkey_start_new_recording,
            "playback": self._signals.hotkey_play,
            "stop": self._signals.hotkey_stop,
            "play_from_cursor": self._signals.hotkey_play_from_cursor,
            "play_selection": self._signals.hotkey_play_selection,
        }
        signal = signal_map.get(name)
        if signal is not None:
            signal.emit()

    def _register_global_hotkeys(self) -> None:
        manager = self._global_hotkey_manager
        if manager is None:
            return
        names = {
            "start_append_recording",
            "start_new_recording",
            "stop",
            "playback",
            "play_from_cursor",
            "play_selection",
        }
        bindings = {
            name: value
            for name, value in self._read_hotkey_values().items()
            if name in names and value.strip()
        }
        errors = manager.set_bindings(bindings)
        for error in errors:
            _logger.warning("Global hotkey unavailable: %s", error)
            self._append_log(f"Warning: global hotkey unavailable: {error}")

    def _hotkey_display(self, name: str) -> str:
        value = self._read_hotkey_values().get(name, "")
        if not value:
            return "Unassigned"
        return "+".join(part.upper() if len(part) == 1 else part.capitalize() for part in value.split("+"))

    def _hotkey_summary(self) -> str:
        bindings = (
            ("start_append_recording", "Start/append"),
            ("playback", "Playback"),
            ("stop", "Stop"),
        )
        return " · ".join(
            f"{self._hotkey_display(name)}: {label}"
            for name, label in bindings
            if self._hotkey_display(name) != "Unassigned"
        )

    def _update_hotkey_labels(self) -> None:
        if hasattr(self, "lbl_hotkeys"):
            self.lbl_hotkeys.setText(self._hotkey_summary())
        if hasattr(self, "btn_record"):
            self.btn_record.setToolTip(
                f"Start / append recording ({self._hotkey_display('start_append_recording')})"
            )
        if hasattr(self, "btn_play"):
            self.btn_play.setToolTip(f"Start / Stop Playback ({self._hotkey_display('playback')})")
        if hasattr(self, "btn_stop"):
            self.btn_stop.setToolTip(f"Stop recording or playback ({self._hotkey_display('stop')})")

    # ------------------------------------------------------------------ Table rendering

    def _refresh_table(self, select_row: int | None = None) -> None:
        self.table.setRowCount(len(self.document.actions))
        indent_level = 0

        for idx, action in enumerate(self.document.actions):
            if action.action_type == "loop_end":
                indent_level = max(0, indent_level - 1)

            num_item = QTableWidgetItem(str(idx + 1))
            num_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            lbl_item = QTableWidgetItem(action.label)

            indent = "    " * indent_level
            act_item = QTableWidgetItem(f"{indent}{action.display_action}")
            act_item.setIcon(make_icon(action.action_type, 20))

            val_item = QTableWidgetItem(action.display_value)
            if action.action_type == "smart_click" and action.params.get("image_b64"):
                try:
                    thumb = pil_to_qpixmap(base64_to_image(action.params["image_b64"])).scaled(
                        24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    )
                    val_item.setIcon(QIcon(thumb))
                except Exception:
                    pass
            elif action.action_type == "wait_pixel_color":
                val_item.setIcon(make_color_swatch_icon(str(action.params.get("color", "#FFFFFF")), 18))

            cmt_item = QTableWidgetItem(action.comment)

            items = (num_item, lbl_item, act_item, val_item, cmt_item)
            foreground = QColor("#334155" if action.enabled else "#64748b")
            for item in items:
                # Do not inherit the OS palette: dark Windows themes can render
                # the default text nearly white on this light table background.
                item.setForeground(QBrush(foreground))

            if action.label and action.enabled:
                lbl_item.setForeground(QBrush(QColor("#4f46e5")))
                lbl_font = lbl_item.font()
                lbl_font.setBold(True)
                lbl_item.setFont(lbl_font)

            if not action.enabled:
                for it in items:
                    font = it.font()
                    font.setStrikeOut(True)
                    it.setFont(font)
            elif idx == self._active_row:
                for it in items:
                    it.setBackground(QBrush(QColor("#dcfce7")))

            for col, it in enumerate(items):
                self.table.setItem(idx, col, it)

            if action.action_type == "loop_start":
                indent_level += 1

        self.lbl_count.setText(f"{len(self.document.actions)} action{'s' if len(self.document.actions) != 1 else ''}")
        if select_row is not None and 0 <= select_row < len(self.document.actions):
            self.table.selectRow(select_row)
            self.table.scrollToItem(self.table.item(select_row, 2))
        self._update_workspace_page()
        self._update_title()

    def _update_title(self) -> None:
        name = self.current_file.name if self.current_file else self.document.name
        mark = " *" if self._dirty else ""
        self.setWindowTitle(f"Macro Recorder Studio — {name}{mark}")

    def _update_state_ui(self) -> None:
        recording = bool(self._recorder and self._recorder.is_recording)
        playing = bool(self._play_thread and self._play_thread.is_alive())

        self.btn_record.setEnabled(not playing)
        self.btn_play.setEnabled(not recording and len(self.document.actions) > 0)
        self.btn_stop.setEnabled(recording or playing)

        if recording:
            self.lbl_state.setText(
                f"● Recording... ({self._hotkey_display('start_append_recording')} or "
                f"{self._hotkey_display('stop')} to stop)"
            )
            self.lbl_state.setProperty("status", "recording")
        elif playing:
            self.lbl_state.setText(f"▶ Playing... ({self._hotkey_display('stop')} to stop)")
            self.lbl_state.setProperty("status", "playing")
        else:
            self.lbl_state.setText("Ready")
            self.lbl_state.setProperty("status", "ready")
        self.lbl_state.style().unpolish(self.lbl_state)
        self.lbl_state.style().polish(self.lbl_state)

    # ------------------------------------------------------------------ Recording & Playback

    def _toggle_record(self) -> None:
        if self._play_thread and self._play_thread.is_alive():
            return
        if self._recorder and self._recorder.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording_append(self) -> None:
        if self._play_thread and self._play_thread.is_alive():
            return
        if self._recorder and self._recorder.is_recording:
            return
        self._start_recording()

    def _start_recording(self) -> None:
        opts = RecorderOptions(
            smart_click=self.chk_smartclick.isChecked(),
            record_moves=self.chk_moves.isChecked(),
            record_delays=self.chk_delays.isChecked(),
            record_window_changes=self.chk_record_win.isChecked(),
            ignore_pid=os.getpid(),
        )
        self._recorder = MacroRecorder(
            on_action=lambda a: self._signals.recorded_action.emit(a),
            on_update_last=lambda a: self._signals.updated_last_action.emit(a),
            options=opts,
        )
        self._recorder.start()
        self._append_log(
            f"● Recording started. Perform actions in any other window "
            f"({self._hotkey_display('stop')} to stop)."
        )
        self._update_state_ui()

    def _stop_recording(self) -> None:
        if self._recorder and self._recorder.is_recording:
            self._recorder.stop()
            self._append_log("■ Recording stopped.")
        self._update_state_ui()

    def _on_recorded_action(self, action: MacroAction) -> None:
        self.document.actions.append(action)
        self._mark_dirty()
        self._refresh_table(select_row=len(self.document.actions) - 1)
        self._update_state_ui()

    def _on_updated_last_action(self, _action: MacroAction) -> None:
        self._mark_dirty()
        self._refresh_table(select_row=len(self.document.actions) - 1)

    def _toggle_play(self) -> None:
        if self._recorder and self._recorder.is_recording:
            return
        if self._play_thread and self._play_thread.is_alive():
            self._stop_playback()
        else:
            self._start_playback()

    def _start_playback(
        self,
        start_index: int = 0,
        action_indices: list[int] | None = None,
    ) -> None:
        if not self.document.actions:
            return
        if self._play_thread and self._play_thread.is_alive():
            return
        self.document.speed = float(self.speed_spin.value())
        self.document.repeat_count = int(self.repeat_spin.value())
        self._active_row = -1
        self._refresh_table()
        self.table.clearSelection()

        if self.chk_minimize_play.isChecked():
            self.showMinimized()

        callbacks = PlaybackCallbacks(
            on_step=lambda idx, _act: self._signals.playback_step.emit(idx),
            on_log=lambda msg: self._signals.playback_log.emit(msg),
            on_variables=lambda v: self._signals.playback_variables.emit(v),
            on_choice=self._request_choice_dialog,
            on_finished=lambda ok, msg: self._signals.playback_finished.emit(ok, msg),
        )
        options = self._playback_options()
        self._player = MacroPlayer(
            self.document,
            callbacks=callbacks,
            abort_on_key_press=options["abort_on_key_press"],
            abort_on_mouse_move=options["abort_on_mouse_move"],
            restore_mouse_position=options["restore_mouse_position"],
            start_index=start_index,
            action_indices=action_indices,
        )
        self._play_thread = threading.Thread(target=self._player.run, daemon=True)
        self._play_thread.start()
        self._update_state_ui()

    def _playback_options(self) -> dict[str, bool]:
        defaults = {
            "abort_on_key_press": True,
            "abort_on_mouse_move": False,
            "restore_mouse_position": True,
        }
        return {
            name: self._settings.value(f"playback/{name}", default, type=bool)
            for name, default in defaults.items()
        }

    def _read_hotkey_values(self) -> dict[str, str]:
        return {
            name: str(self._settings.value(f"hotkeys/{name}", default) or "")
            for name, default in self.DEFAULT_HOTKEYS.items()
        }

    def _read_hotkey_bindings(self) -> dict[str, frozenset[str]]:
        aliases = {
            "control": "ctrl",
            "cmd": "win",
            "super": "win",
            "return": "enter",
            "escape": "esc",
            "del": "delete",
        }
        bindings: dict[str, frozenset[str]] = {}
        for name, value in self._read_hotkey_values().items():
            parts = []
            for raw_part in value.lower().split("+"):
                part = raw_part.strip()
                if part:
                    parts.append(aliases.get(part, part))
            bindings[name] = frozenset(parts)
        return bindings

    def _show_settings(self) -> None:
        options = self._playback_options()
        hotkeys = self._read_hotkey_values()
        dialog = PlaybackSettingsDialog(
            self,
            abort_on_key_press=options["abort_on_key_press"],
            abort_on_mouse_move=options["abort_on_mouse_move"],
            restore_mouse_position=options["restore_mouse_position"],
            hotkeys=hotkeys,
            theme=self._theme,
        )
        if dialog.exec() != PlaybackSettingsDialog.DialogCode.Accepted:
            return
        self._settings.setValue("playback/abort_on_key_press", dialog.abort_on_key_press.isChecked())
        self._settings.setValue("playback/abort_on_mouse_move", dialog.abort_on_mouse_move.isChecked())
        self._settings.setValue(
            "playback/restore_mouse_position",
            dialog.restore_mouse_position.isChecked(),
        )
        for name, hotkey in dialog.hotkey_values().items():
            self._settings.setValue(f"hotkeys/{name}", hotkey)
        self._theme = apply_theme(
            QApplication.instance(), str(dialog.theme_combo.currentData())
        )
        self._refresh_welcome_recent_files()
        self._settings.setValue("appearance/theme", self._theme)
        self._settings.sync()
        self._global_hotkey_bindings = self._read_hotkey_bindings()
        self._register_global_hotkeys()
        self._update_hotkey_labels()

    def _capture_mouse_position_hotkey(self) -> str:
        return self._read_hotkey_values()["capture_mouse_position"]

    def _start_new_recording(self) -> None:
        if self._play_thread and self._play_thread.is_alive():
            return
        if self._recorder and self._recorder.is_recording:
            self._stop_recording()
        current_document = self.document
        self._new_macro()
        if self.document is not current_document:
            self._start_recording()

    def _play_from_cursor(self) -> None:
        if self._play_thread and self._play_thread.is_alive():
            return
        row = self.table.currentRow()
        if row < 0:
            selected = self._selected_rows()
            row = selected[0] if selected else 0
        self._start_playback(start_index=row)

    def _play_selection(self) -> None:
        if self._play_thread and self._play_thread.is_alive():
            return
        selected = self._selected_rows()
        if not selected:
            self._append_log("Select one or more actions before using Play Selection.")
            return
        self._start_playback(start_index=selected[0], action_indices=selected)

    def _stop_playback(self) -> None:
        if self._player:
            self._player.stop()

    def _request_choice_dialog(self, prompt: dict[str, object]) -> object:
        request: dict[str, object] = {
            "prompt": prompt,
            "event": threading.Event(),
            "target": None,
        }
        self._signals.choice_requested.emit(request)
        completed = request["event"]
        assert isinstance(completed, threading.Event)
        while not completed.wait(0.05):
            if self._player and self._player.is_stopped():
                self._signals.choice_dismiss.emit()
                return None
        target = request.get("target")
        return target

    def _show_choice_dialog(self, request: dict[str, object]) -> None:
        completed = request.get("event")
        if not isinstance(completed, threading.Event):
            return
        if completed.is_set() or (self._player and self._player.is_stopped()):
            completed.set()
            return

        prompt = request.get("prompt")
        if not isinstance(prompt, dict):
            request["target"] = "$ERROR"
            completed.set()
            return

        dialog = ChoicePromptDialog(
            title=str(prompt.get("title", "")),
            question=str(prompt.get("question", "")),
            choices=prompt.get("choices", []),
        )
        self._choice_dialog = dialog

        def finish(result: int) -> None:
            if result == int(ChoicePromptDialog.DialogCode.Accepted):
                request["target"] = dialog.selected_choice
            else:
                request["target"] = str(prompt.get("on_cancel", "$END") or "$END")
            completed.set()
            if self._choice_dialog is dialog:
                self._choice_dialog = None

        dialog.finished.connect(finish)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _dismiss_choice_dialog(self) -> None:
        if self._choice_dialog is not None:
            self._choice_dialog.reject()

    def stop_all(self) -> None:
        self._stop_recording()
        self._stop_playback()

    def _on_playback_step(self, idx: int) -> None:
        self._active_row = idx
        self._refresh_table()
        if 0 <= idx < self.table.rowCount():
            self.table.selectRow(idx)
            self.table.scrollToItem(self.table.item(idx, 1))

    def _on_playback_finished(self, ok: bool, _msg: str) -> None:
        if ok:
            self._active_row = -1
            self._refresh_table()
            self.table.clearSelection()
        elif 0 <= self._active_row < self.table.rowCount():
            # Keep the last attempted step selected after a stop or playback error.
            self.table.selectRow(self._active_row)
            self.table.scrollToItem(self.table.item(self._active_row, 1))
        if self.isMinimized():
            self.showNormal()
        self._update_state_ui()

    # ------------------------------------------------------------------ Editing Actions

    def _selected_rows(self) -> list[int]:
        return sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})

    def _default_params(self, action_type: str) -> dict:
        defaults = {
            "run": {"path": "notepad.exe", "args": "", "workdir": ""},
            "window_change": {"process": "", "title": "", "timeout": 10.0},
            "smart_click": {
                "button": "left",
                "clicks": 1,
                "x": 0,
                "y": 0,
                "confidence": 0.85,
                "timeout": 5.0,
                "fallback_to_coords": True,
            },
            "mouse_click": {"button": "left", "clicks": 1, "x": 500, "y": 500},
            "mouse_move": {"x": 500, "y": 500, "duration_ms": 180},
            "mouse_scroll": {"x": 500, "y": 500, "dx": 0, "dy": -3},
            "type_text": {"text": "", "char_delay_ms": 12},
            "key_press": {"keys": "enter", "repeat": 1, "repeat_delay_ms": 40},
            "wait": {"ms": 1000},
            "wait_hotkey": {
                "keys": "alt",
                "timeout": 120.0,
                "on_match": "$NEXT",
                "on_timeout": "$END",
            },
            "wait_key": {
                "routes": {"x": "$NEXT", "y": "$NEXT"},
                "timeout": 120.0,
                "on_timeout": "$ERROR",
            },
            "wait_screen_change": {"region": None, "threshold": 2.0, "timeout": 15.0},
            "wait_pixel_color": {
                "x": 0,
                "y": 0,
                "color": "#FFFFFF",
                "mode": "appear",
                "tolerance": 10,
                "timeout": 30.0,
                "on_match": "$NEXT",
                "on_timeout": "$ERROR",
            },
            "screenshot": {"variable": "imgcapture", "save_path": "", "region": None},
            "choice_dialog": {
                "title": "",
                "question": "¿Adquirió productos o servicios?",
                "choices": [
                    {"text": "Productos", "target": "PRODUCTOS"},
                    {"text": "Servicios", "target": "SERVICIOS"},
                ],
                "on_cancel": "$END",
            },
            "set_variable": {"name": "my_var", "value": "value"},
            "save_variable": {"name": "imgcapture", "path": "", "append": False},
            "loop_start": {"count": 3},
            "loop_end": {},
            "goto": {"target": "$NEXT"},
        }
        return defaults.get(action_type, {})

    def _collect_labels(self) -> list[str]:
        seen: set[str] = set()
        labels: list[str] = []
        for act in self.document.actions:
            lbl = act.label.strip()
            if lbl and lbl not in seen:
                seen.add(lbl)
                labels.append(lbl)
        return labels

    def _add_action(self, action_type: str, open_dialog: bool = True, insert_at: int | None = None) -> None:
        action = MacroAction(action_type, self._default_params(action_type))
        rows = self._selected_rows()
        pos = insert_at if insert_at is not None else (
            rows[-1] + 1 if rows else len(self.document.actions)
        )
        if open_dialog:
            dlg = ActionEditorDialog(
                action,
                self,
                available_labels=self._collect_labels(),
                capture_mouse_position_hotkey=self._capture_mouse_position_hotkey(),
                on_draft_changed=lambda draft: self._set_pending_editor_draft(
                    draft, pos, replace_existing=False
                ),
            )
            if dlg.exec() != ActionEditorDialog.DialogCode.Accepted:
                self._clear_pending_editor_draft()
                return
            action = dlg.action
            self._clear_pending_editor_draft()

        self.document.actions.insert(pos, action)
        self._mark_dirty()
        self._refresh_table(select_row=pos)
        self._update_state_ui()

    def _edit_selected(self) -> None:
        rows = self._selected_rows()
        if rows:
            self._edit_row(rows[0])

    def _edit_row(self, row: int) -> None:
        if not (0 <= row < len(self.document.actions)):
            return
        dlg = ActionEditorDialog(
            self.document.actions[row],
            self,
            available_labels=self._collect_labels(),
            capture_mouse_position_hotkey=self._capture_mouse_position_hotkey(),
            on_draft_changed=lambda draft: self._set_pending_editor_draft(
                draft, row, replace_existing=True
            ),
        )
        if dlg.exec() == ActionEditorDialog.DialogCode.Accepted:
            self._clear_pending_editor_draft()
            self.document.actions[row] = dlg.action
            self._mark_dirty()
            self._refresh_table(select_row=row)
        else:
            self._clear_pending_editor_draft()

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for r in reversed(rows):
            del self.document.actions[r]
        self._mark_dirty()
        next_row = min(rows[0], len(self.document.actions) - 1)
        self._refresh_table(select_row=next_row if next_row >= 0 else None)
        self._update_state_ui()

    def _duplicate_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        insert_pos = rows[-1] + 1
        clones = [self.document.actions[r].clone() for r in rows]
        for offset, clone in enumerate(clones):
            self.document.actions.insert(insert_pos + offset, clone)
        self._mark_dirty()
        self._refresh_table()
        self._select_rows(list(range(insert_pos, insert_pos + len(clones))))

    def _select_rows(self, rows: list[int]) -> None:
        sel = self.table.selectionModel()
        sel.clearSelection()
        model = self.table.model()
        for r in rows:
            if 0 <= r < self.table.rowCount():
                sel.select(
                    model.index(r, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
        if rows and 0 <= rows[0] < self.table.rowCount():
            self.table.scrollToItem(self.table.item(rows[0], 1))

    def _write_actions_to_clipboard(self, actions: list[MacroAction]) -> None:
        serialized = [a.to_dict() for a in actions]
        self._clipboard_actions = serialized
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            payload = json.dumps({"macro_recorder_actions": serialized}, ensure_ascii=False)
            clipboard.setText(payload)

    def _read_actions_from_clipboard(self) -> list[MacroAction]:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            raw = clipboard.text()
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and isinstance(parsed.get("macro_recorder_actions"), list):
                        return [MacroAction.from_dict(item).clone() for item in parsed["macro_recorder_actions"]]
                except Exception:
                    pass
        if self._clipboard_actions:
            return [MacroAction.from_dict(item).clone() for item in self._clipboard_actions]
        return []

    def _copy_selected(self) -> None:
        if self.log_view.hasFocus() and self.log_view.textCursor().hasSelection():
            self.log_view.copy()
            return
        rows = self._selected_rows()
        if not rows:
            return
        actions = [self.document.actions[r].clone() for r in rows]
        self._write_actions_to_clipboard(actions)
        self._append_log(f"Copied {len(actions)} action(s).")

    def _cut_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        actions = [self.document.actions[r].clone() for r in rows]
        self._write_actions_to_clipboard(actions)
        for r in reversed(rows):
            del self.document.actions[r]
        self._mark_dirty()
        next_row = min(rows[0], len(self.document.actions) - 1)
        self._refresh_table(select_row=next_row if next_row >= 0 else None)
        self._update_state_ui()
        self._append_log(f"Cut {len(actions)} action(s).")

    def _paste_actions(self) -> None:
        actions = self._read_actions_from_clipboard()
        if not actions:
            return
        rows = self._selected_rows()
        insert_pos = rows[-1] + 1 if rows else len(self.document.actions)
        for offset, act in enumerate(actions):
            self.document.actions.insert(insert_pos + offset, act)
        self._mark_dirty()
        self._refresh_table()
        self._select_rows(list(range(insert_pos, insert_pos + len(actions))))
        self._update_state_ui()
        self._append_log(f"Pasted {len(actions)} action(s) at row #{insert_pos + 1}.")

    def _move_selected(self, delta: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if delta < 0 and rows[0] == 0:
            return
        if delta > 0 and rows[-1] >= len(self.document.actions) - 1:
            return
        order = rows if delta < 0 else list(reversed(rows))
        for r in order:
            self.document.actions[r], self.document.actions[r + delta] = (
                self.document.actions[r + delta],
                self.document.actions[r],
            )
        self._mark_dirty()
        self._refresh_table(select_row=rows[0] + delta)

    def _toggle_enabled_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for r in rows:
            self.document.actions[r].enabled = not self.document.actions[r].enabled
        self._mark_dirty()
        self._refresh_table(select_row=rows[0])

    def _test_smartclick_row(self, row: int) -> None:
        if not (0 <= row < len(self.document.actions)):
            return
        action = self.document.actions[row]
        if action.action_type != "smart_click" or not action.params.get("image_b64"):
            QMessageBox.information(self, "SmartClick Test", "This action has no captured visual image.")
            return
        templ = base64_to_image(action.params["image_b64"])
        conf = float(action.params.get("confidence", 0.85))
        self.hide()
        time.sleep(0.18)
        try:
            res = find_template_on_screen(templ, min_confidence=conf, timeout=0.5)
        finally:
            self.show()
            self.raise_()
        status = "MATCHED" if res.found else "NOT FOUND"
        self._append_log(
            f"[SmartClick Test] Row #{row + 1}: {status} — confidence {res.confidence * 100:.1f}% "
            f"(required ≥{conf * 100:.0f}%) at ({res.x}, {res.y})"
        )

    def _test_pixel_color_row(self, row: int) -> None:
        if not (0 <= row < len(self.document.actions)):
            return
        action = self.document.actions[row]
        if action.action_type != "wait_pixel_color":
            return
        p = action.params
        tx, ty = int(p.get("x", 0)), int(p.get("y", 0))
        target_hex = str(p.get("color", "#FFFFFF")).upper()
        tol = int(p.get("tolerance", 10))
        mode = str(p.get("mode", "appear"))
        self.hide()
        time.sleep(0.18)
        try:
            current_rgb = get_pixel_color(tx, ty)
        finally:
            self.show()
            self.raise_()
        matched = colors_match(current_rgb, hex_to_rgb(target_hex), tol)
        satisfied = matched if mode == "appear" else (not matched)
        status = "MATCHES CONDITION" if satisfied else "DOES NOT MATCH YET"
        self._append_log(
            f"[Pixel Test] Row #{row + 1}: {status} at ({tx}, {ty}) — "
            f"current {rgb_to_hex(current_rgb)} RGB{current_rgb}, expected {target_hex} (±{tol})"
        )

    def _search_replace(self) -> None:
        dlg = SearchReplaceDialog(self)
        if dlg.exec() != SearchReplaceDialog.DialogCode.Accepted:
            return
        needle = dlg.find_edit.text()
        replacement = dlg.replace_edit.text()
        if not needle:
            return
        flags = 0 if dlg.case_chk.isChecked() else re.IGNORECASE
        pattern = re.compile(re.escape(needle), flags)
        replaced = 0
        searchable_keys = (
            "text",
            "path",
            "args",
            "process",
            "title",
            "keys",
            "value",
            "name",
            "variable",
            "save_path",
            "target",
            "on_match",
            "on_timeout",
        )

        for act in self.document.actions:
            new_lbl, n = pattern.subn(replacement, act.label)
            if n:
                act.label = new_lbl
                replaced += n
            new_cmt, n = pattern.subn(replacement, act.comment)
            if n:
                act.comment = new_cmt
                replaced += n
            for k in searchable_keys:
                if k in act.params and isinstance(act.params[k], str):
                    new_val, n = pattern.subn(replacement, act.params[k])
                    if n:
                        act.params[k] = new_val
                        replaced += n

        if replaced:
            self._mark_dirty()
            self._refresh_table()
        self._append_log(f"Search & Replace: replaced {replaced} occurrence(s) of '{needle}'.")

    def _clear_actions(self) -> None:
        if not self.document.actions:
            return
        if (
            QMessageBox.question(self, "Clear Actions", "Remove all actions from this macro?")
            == QMessageBox.StandardButton.Yes
        ):
            self.document.actions.clear()
            self._mark_dirty()
            self._refresh_table()
            self._update_state_ui()

    def _show_table_context_menu(self, pos) -> None:
        clicked_index = self.table.indexAt(pos)
        if clicked_index.isValid():
            clicked_row = clicked_index.row()
            if clicked_row not in self._selected_rows():
                self._select_rows([clicked_row])
        else:
            self.table.clearSelection()

        menu = QMenu(self)
        rows = self._selected_rows()
        has_clip = bool(self._read_actions_from_clipboard())
        if rows:
            menu.addAction(make_icon("edit", 16), "Edit...", self._edit_selected)
            menu.addAction("Enable / Disable", self._toggle_enabled_selected)
            menu.addSeparator()
            menu.addAction("Cut\tCtrl+X", self._cut_selected)
            menu.addAction("Copy\tCtrl+C", self._copy_selected)
            act_paste = menu.addAction("Paste\tCtrl+V", self._paste_actions)
            act_paste.setEnabled(has_clip)
            menu.addAction(make_icon("duplicate", 16), "Duplicate\tCtrl+D", self._duplicate_selected)
            if len(rows) == 1 and self.document.actions[rows[0]].action_type == "smart_click":
                menu.addAction(
                    make_icon("smart_click", 16),
                    "Test SmartClick Match on Screen",
                    lambda: self._test_smartclick_row(rows[0]),
                )
            elif len(rows) == 1 and self.document.actions[rows[0]].action_type == "wait_pixel_color":
                menu.addAction(
                    make_icon("wait_pixel_color", 16),
                    "Test Pixel Color on Screen",
                    lambda: self._test_pixel_color_row(rows[0]),
                )
            menu.addSeparator()
            menu.addAction(make_icon("up", 16), "Move Up", lambda: self._move_selected(-1))
            menu.addAction(make_icon("down", 16), "Move Down", lambda: self._move_selected(1))
            menu.addSeparator()
            menu.addAction(make_icon("delete", 16), "Delete", self._delete_selected)
        else:
            if has_clip:
                menu.addAction(make_icon("paste", 16), "Paste\tCtrl+V", self._paste_actions)
                menu.addSeparator()
        if rows:
            menu.addSeparator()
        self._add_context_insert_menu(menu)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _add_context_insert_menu(self, menu: QMenu) -> None:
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
        for group_index, (group_name, entries) in enumerate(groups):
            if group_index:
                insert_menu.addSeparator()
            for action_type, title in entries:
                insert_menu.addAction(
                    make_icon(action_type, 16),
                    title,
                    lambda _checked=False, kind=action_type: self._add_action(kind),
                )

    # ------------------------------------------------------------------ File I/O & Demo

    def _new_macro(self) -> None:
        if self._dirty and self.document.actions:
            ans = QMessageBox.question(self, "New Macro", "Discard unsaved changes?")
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.document = MacroDocument()
        self.current_file = None
        self._clear_recovery_file()
        self.speed_spin.setValue(1.0)
        self.repeat_spin.setValue(1)
        self._dirty = False
        self._autosave_timer.stop()
        self._refresh_table()
        self._update_state_ui()

    def _open_macro(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Macro",
            "",
            "All Supported Macros (*.mrec.json *.json *.mrf);;Macro Studio (*.mrec.json *.json);;Macro Recorder (*.mrf);;All Files (*.*)",
        )
        if not path:
            return
        self._open_macro_path(path)

    def _open_macro_path(self, path: str | Path) -> None:
        if Path(path).suffix.lower() == ".mrf":
            self._import_mrf_path(path)
            return
        try:
            self.document = MacroDocument.load(path)
            self.current_file = Path(path)
            self._clear_recovery_file()
            self.speed_spin.setValue(self.document.speed)
            self.repeat_spin.setValue(self.document.repeat_count)
            self._dirty = False
            self._autosave_timer.stop()
            self._refresh_table()
            self._update_state_ui()
            self._add_recent_file(path)
            self._append_log(f"Loaded macro: {path} ({len(self.document.actions)} actions)")
        except Exception as exc:
            _logger.exception("Could not open macro %s", path)
            QMessageBox.critical(self, "Open Error", f"Could not open macro:\n{exc}")

    def _recent_file_paths(self) -> list[Path]:
        stored = self._settings.value(self.RECENT_FILES_KEY, [])
        if isinstance(stored, str):
            stored = [stored]
        paths: list[Path] = []
        seen: set[str] = set()
        for value in stored or []:
            path = Path(str(value)).expanduser()
            if not path.is_file():
                continue
            key = os.path.normcase(str(path.resolve()))
            if key not in seen:
                seen.add(key)
                paths.append(path.resolve())
            if len(paths) >= self.MAX_RECENT_FILES:
                break
        return paths

    def _refresh_recent_menu(self) -> None:
        self._recent_menu.clear()
        paths = self._recent_file_paths()
        self._settings.setValue(self.RECENT_FILES_KEY, [str(path) for path in paths])
        if not paths:
            empty = self._recent_menu.addAction("No recent files")
            empty.setEnabled(False)
        else:
            for path in paths:
                action = self._recent_menu.addAction(path.name.replace("&", "&&"))
                action.setToolTip(str(path))
                action.triggered.connect(
                    lambda _checked=False, recent_path=path: self._open_recent_file(recent_path)
                )
        self._recent_menu.addSeparator()
        clear_action = self._recent_menu.addAction("Clear Recent Files")
        clear_action.setEnabled(bool(paths))
        clear_action.triggered.connect(self._clear_recent_files)
        self._refresh_welcome_recent_files()

    def _add_recent_file(self, path: str | Path) -> None:
        recent_path = Path(path).expanduser().resolve()
        paths = [recent_path] + [
            existing
            for existing in self._recent_file_paths()
            if os.path.normcase(str(existing)) != os.path.normcase(str(recent_path))
        ]
        paths = paths[: self.MAX_RECENT_FILES]
        self._settings.setValue(self.RECENT_FILES_KEY, [str(item) for item in paths])
        self._settings.sync()
        self._refresh_recent_menu()

    def _open_recent_file(self, path: Path) -> None:
        if not path.is_file():
            self._settings.setValue(
                self.RECENT_FILES_KEY,
                [str(item) for item in self._recent_file_paths() if item != path],
            )
            self._refresh_recent_menu()
            QMessageBox.warning(self, "Recent File Not Found", f"The file no longer exists:\n{path}")
            return
        self._open_macro_path(path)

    def _clear_recent_files(self) -> None:
        self._settings.setValue(self.RECENT_FILES_KEY, [])
        self._settings.sync()
        self._refresh_recent_menu()

    def _import_mrf_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Macro Recorder (.mrf)", "", "Macro Recorder Files (*.mrf);;All Files (*.*)"
        )
        if path:
            self._import_mrf_path(path)

    def _import_mrf_path(self, path: str | Path) -> None:
        try:
            doc, stats = import_mrf(path)
            self.document = doc
            self.current_file = None
            self._mark_dirty()
            self.speed_spin.setValue(self.document.speed)
            self.repeat_spin.setValue(self.document.repeat_count)
            self._refresh_table(select_row=0 if self.document.actions else None)
            self._update_state_ui()
            self._append_log(
                f"Imported .mrf: {Path(path).name} — {stats['imported_actions']} actions "
                f"(from {stats['raw_records']} raw records, {stats['coalesced_hotkeys']} hotkeys combined, "
                f"recorded at {stats['screen_w']}×{stats['screen_h']})."
            )
            if stats["unknown_records"]:
                self._append_log(
                    f"Note: {stats['unknown_records']} unsupported record(s) were kept as disabled placeholders."
                )
            self._add_recent_file(path)
        except Exception as exc:
            _logger.exception("Could not import Macro Recorder file %s", path)
            QMessageBox.critical(self, "Import .mrf Error", f"Could not import .mrf file:\n{exc}")

    def _save_macro(self) -> None:
        if not self.current_file:
            self._save_macro_as()
            return
        try:
            self.document.speed = float(self.speed_spin.value())
            self.document.repeat_count = int(self.repeat_spin.value())
            self.document.save(self.current_file)
            self._dirty = False
            self._clear_recovery_file()
            self._update_title()
            self._add_recent_file(self.current_file)
            self._append_log(f"Saved macro: {self.current_file}")
        except Exception as exc:
            _logger.exception("Could not save macro %s", self.current_file)
            QMessageBox.critical(self, "Save Error", f"Could not save macro:\n{exc}")

    def _mark_dirty(self) -> None:
        self._dirty = True
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.start()

    def _write_recovery_file(self) -> None:
        if not self._dirty and self._pending_editor_draft is None:
            return
        temp_path = self._recovery_path.with_suffix(".tmp")
        try:
            self.document.speed = float(self.speed_spin.value())
            self.document.repeat_count = int(self.repeat_spin.value())
            document_data = self.document.to_dict()
            pending = self._pending_editor_draft
            if pending is not None:
                draft_action, position, replace_existing = pending
                serialized_draft = draft_action.to_dict()
                actions = document_data["actions"]
                if replace_existing and 0 <= position < len(actions):
                    actions[position] = serialized_draft
                else:
                    actions.insert(max(0, min(position, len(actions))), serialized_draft)
            payload = {
                "version": 1,
                "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "source_file": str(self.current_file) if self.current_file else "",
                "document": document_data,
                "includes_open_editor_draft": pending is not None,
            }
            self._recovery_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temp_path, self._recovery_path)
        except Exception as exc:
            _logger.exception("Could not write autosave recovery file")
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._append_log(f"Autosave recovery failed: {exc}")

    def _set_pending_editor_draft(
        self, action: MacroAction, position: int, *, replace_existing: bool
    ) -> None:
        self._pending_editor_draft = (
            action.clone(),
            int(position),
            bool(replace_existing),
        )
        self._autosave_timer.start()

    def _clear_pending_editor_draft(self) -> None:
        if self._pending_editor_draft is None:
            return
        self._pending_editor_draft = None
        if self._dirty:
            self._autosave_timer.start()
        else:
            self._clear_recovery_file()

    def _clear_recovery_file(self) -> None:
        self._autosave_timer.stop()
        try:
            self._recovery_path.unlink(missing_ok=True)
        except OSError as exc:
            _logger.exception("Could not remove autosave recovery file")
            self._append_log(f"Could not remove recovery file: {exc}")

    def _offer_recovery(self) -> None:
        if not self._recovery_path.is_file():
            return
        try:
            payload = json.loads(self._recovery_path.read_text(encoding="utf-8"))
            document_data = payload.get("document")
            if not isinstance(document_data, dict):
                raise ValueError("Recovery file does not contain a macro document.")
            recovered = MacroDocument.from_dict(document_data)
        except Exception as exc:
            _logger.exception("Could not read autosave recovery file")
            QMessageBox.warning(
                self,
                "Recovery unavailable",
                f"The temporary recovery file could not be read:\n{exc}",
            )
            self._clear_recovery_file()
            return

        saved_at = str(payload.get("saved_at", ""))
        source = str(payload.get("source_file", ""))
        details = f"Autosaved work from {saved_at or 'an earlier session'}."
        if source:
            details += f"\nOriginal macro: {source}"
        answer = QMessageBox.question(
            self,
            "Recover unsaved macro?",
            f"{details}\n\nRestore this recovery copy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._clear_recovery_file()
            return

        self.document = recovered
        self.current_file = None
        self._dirty = True
        self.speed_spin.setValue(recovered.speed)
        self.repeat_spin.setValue(recovered.repeat_count)
        self._refresh_table()
        self._update_state_ui()
        self._update_title()
        self._append_log("Restored the temporary autosaved macro. Use Save As to keep it.")

    def _save_macro_as(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Macro As", "my_macro.mrec.json", "Macro Files (*.mrec.json);;JSON (*.json)"
        )
        if not path:
            return
        self.current_file = Path(path)
        self.document.name = self.current_file.stem.replace(".mrec", "")
        self._save_macro()

    def _load_demo_macro(self) -> None:
        demo_out = str(Path.cwd() / "captures" / "demo_log.txt")
        self.document = MacroDocument(
            name="Notepad Demo Macro",
            actions=[
                MacroAction("set_variable", {"name": "author", "value": "Macro Recorder Studio"}, "Define variable"),
                MacroAction("run", {"path": "notepad.exe", "args": "", "workdir": ""}, "Open Notepad"),
                MacroAction("window_change", {"process": "notepad.exe", "title": "", "timeout": 8.0}, "Focus Notepad"),
                MacroAction("wait", {"ms": 400}, "Brief pause"),
                MacroAction("loop_start", {"count": 3}, "Write 3 lines"),
                MacroAction(
                    "type_text",
                    {"text": "Line #{loop_index} generated by {author}\n", "char_delay_ms": 15},
                    "Type interpolated text",
                ),
                MacroAction("wait", {"ms": 250}),
                MacroAction("loop_end", {}),
                MacroAction("screenshot", {"variable": "imgcapture", "save_path": "", "region": None}, "Capture desktop"),
                MacroAction("save_variable", {"name": "imgcapture", "path": demo_out, "append": False}, "Save path to file"),
            ],
        )
        self.current_file = None
        self._mark_dirty()
        self._refresh_table(select_row=0)
        self._update_state_ui()
        self._append_log(
            f"Loaded Notepad Demo Macro. Press Play (or {self._hotkey_display('playback')}) to watch it run!"
        )

    # ------------------------------------------------------------------ Helpers

    def _on_playback_setting_changed(self) -> None:
        self.document.speed = float(self.speed_spin.value())
        self.document.repeat_count = int(self.repeat_spin.value())
        self._mark_dirty()
        self._update_title()

    def _toggle_drawer(self, checked: bool) -> None:
        self.drawer.setVisible(checked)

    def _toggle_always_on_top(self, checked: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def _append_log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {msg}")

    def _update_variables_table(self, variables: dict[str, str]) -> None:
        self.vars_table.setRowCount(len(variables))
        for row, (k, v) in enumerate(sorted(variables.items())):
            self.vars_table.setItem(row, 0, QTableWidgetItem(k))
            self.vars_table.setItem(row, 1, QTableWidgetItem(str(v)))

    def _show_help(self) -> None:
        bindings = self._read_hotkey_values()
        hotkey_help = "\n".join(
            f"• {self._hotkey_display(name)} — {label}"
            for name, label in (
                ("start_append_recording", "Start / append recording"),
                ("start_new_recording", "Start a new recording"),
                ("stop", "Stop recording or playback"),
                ("playback", "Start / stop playback"),
                ("play_from_cursor", "Play from selected action"),
                ("play_selection", "Play selected actions"),
            )
            if bindings[name]
        )
        QMessageBox.information(
            self,
            "Hotkeys & Tips",
            "Global Hotkeys:\n"
            f"{hotkey_help}\n\n"
            "Editor Shortcuts:\n"
            "• Ctrl+X / Ctrl+C / Ctrl+V — Cut / Copy / Paste selected actions\n"
            "• Ctrl+D — Duplicate selected actions\n"
            "• Alt+Up / Alt+Down — Move actions up or down\n\n"
            "Intermediate Features:\n"
            "• SmartClick: Captures an image around every click so playback finds buttons visually even if windows move.\n"
            "• Window change: Automatically waits for and focuses the target window.\n"
            "• Wait for screen changes: Pauses until a selected region or full screen changes visually.\n"
            "• Variables & Loops: Use {var_name} and {loop_index} inside Text, Run, or Save Variable actions.\n"
            "• Right-click any SmartClick row to test visual detection live on your screen.\n\n"
            f"Diagnostic logs are saved in:\n{log_directory()}",
        )

    def _open_logs_folder(self) -> None:
        folder = log_directory()
        folder.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.warning(
                self,
                "Could not open logs folder",
                f"Open this folder manually:\n{folder}\n\nLog file: {log_file_path()}",
            )

    def closeEvent(self, event) -> None:
        self._update_check_timer.stop()
        if self._update_thread is not None and self._update_thread.isRunning():
            self._update_thread.wait(6000)
        self.stop_all()
        if self._dirty or self._pending_editor_draft is not None:
            self._write_recovery_file()
        if self._global_hotkey_manager is not None:
            self._global_hotkey_manager.close()
            self._global_hotkey_manager = None
        super().closeEvent(event)
