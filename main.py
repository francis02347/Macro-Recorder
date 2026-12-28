from __future__ import annotations

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from core.win32_utils import enable_dpi_awareness
from ui.crash_logging import configure_crash_logging, mark_session_clean_exit
from ui.main_window import MainWindow
from ui.styles import APP_STYLESHEET


def main() -> int:
    enable_dpi_awareness()
    app = QApplication(sys.argv)
    app.setApplicationName("Macro Recorder Studio")
    configure_crash_logging()
    app.setStyleSheet(APP_STYLESHEET)

    window = MainWindow()
    window.show()
    QTimer.singleShot(0, window._offer_recovery)
    exit_code = app.exec()
    mark_session_clean_exit()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
