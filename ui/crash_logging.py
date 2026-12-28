from __future__ import annotations

import atexit
import faulthandler
import json
import logging
import logging.handlers
import os
import sys
import threading
from datetime import datetime
import tempfile
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QStandardPaths, QtMsgType, qInstallMessageHandler


LOGGER_NAME = "macro_recorder"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUPS = 5

_logger = logging.getLogger(LOGGER_NAME)
_faulthandler_file = None
_previous_sys_hook = None
_previous_thread_hook = None
_previous_qt_handler = None
_qt_handler_installed = False
_active_log_directory: Path | None = None
_active_session_marker: Path | None = None
_exit_hook_registered = False


def log_directory() -> Path:
    """Return the per-user local folder used for persistent app diagnostics."""
    if _active_log_directory is not None:
        return _active_log_directory
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppLocalDataLocation
    )
    if location:
        return Path(location) / "logs"

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "Macro Recorder Studio" / "logs"
    return Path.home() / ".macro-recorder-studio" / "logs"


def log_file_path() -> Path:
    return log_directory() / "macro-recorder.log"


def get_logger() -> logging.Logger:
    return _logger


def _sys_exception_hook(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_traceback: TracebackType | None,
) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        if _previous_sys_hook:
            _previous_sys_hook(exc_type, exc_value, exc_traceback)
        return
    _logger.critical(
        "Uncaught exception on the main thread",
        exc_info=(exc_type, exc_value, exc_traceback),
    )
    for handler in _logger.handlers:
        handler.flush()
    if _previous_sys_hook:
        _previous_sys_hook(exc_type, exc_value, exc_traceback)


def _thread_exception_hook(args: threading.ExceptHookArgs) -> None:
    _logger.critical(
        "Uncaught exception in background thread %r",
        args.thread.name if args.thread else "<unknown>",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )
    for handler in _logger.handlers:
        handler.flush()
    if _previous_thread_hook:
        _previous_thread_hook(args)


def _qt_message_handler(mode, context, message: str) -> None:
    level_by_mode = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }
    level = level_by_mode.get(mode, logging.WARNING)
    source = ""
    if context:
        file_name = getattr(context, "file", None)
        line = getattr(context, "line", 0)
        function = getattr(context, "function", None)
        if file_name:
            source = f" ({file_name}:{line}"
            if function:
                source += f", {function}"
            source += ")"
    _logger.log(level, "Qt: %s%s", message, source)
    if level >= logging.ERROR:
        for handler in _logger.handlers:
            handler.flush()

    if mode == QtMsgType.QtFatalMsg:
        # A custom Qt message handler replaces Qt's default fatal handler.
        os.abort()
    if _previous_qt_handler is not None:
        _previous_qt_handler(mode, context, message)


def configure_crash_logging(directory: Path | None = None) -> Path:
    """Install persistent handlers for Python, worker-thread, Qt and fatal errors."""
    global _faulthandler_file
    global _previous_sys_hook
    global _previous_thread_hook
    global _previous_qt_handler
    global _qt_handler_installed
    global _active_log_directory
    global _active_session_marker
    global _exit_hook_registered

    directory = Path(directory) if directory is not None else log_directory()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        directory = Path(tempfile.gettempdir()) / "Macro Recorder Studio" / "logs"
        directory.mkdir(parents=True, exist_ok=True)
    _active_log_directory = directory
    target = directory / "macro-recorder.log"

    if not any(
        isinstance(handler, logging.handlers.RotatingFileHandler)
        and Path(handler.baseFilename) == target
        for handler in _logger.handlers
    ):
        handler = logging.handlers.RotatingFileHandler(
            target,
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
            delay=False,
        )
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s.%(msecs)03d %(levelname)s [%(threadName)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        _logger.addHandler(handler)

    _logger.setLevel(logging.DEBUG)
    _logger.propagate = False

    _active_session_marker = directory / "session-active.json"
    if _active_session_marker.is_file():
        try:
            previous = json.loads(_active_session_marker.read_text(encoding="utf-8"))
            _logger.error(
                "Previous application session did not record a normal shutdown "
                "(pid=%s, started=%s).",
                previous.get("pid", "unknown"),
                previous.get("started_at", "unknown"),
            )
        except Exception:
            _logger.error(
                "Found a session marker from a previous run; it did not record a normal shutdown."
            )
    _active_session_marker.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
        ),
        encoding="utf-8",
    )
    if not _exit_hook_registered:
        atexit.register(mark_session_clean_exit)
        _exit_hook_registered = True

    if _previous_sys_hook is None:
        _previous_sys_hook = sys.excepthook
        sys.excepthook = _sys_exception_hook
    if _previous_thread_hook is None and hasattr(threading, "excepthook"):
        _previous_thread_hook = threading.excepthook
        threading.excepthook = _thread_exception_hook
    if not _qt_handler_installed:
        _previous_qt_handler = qInstallMessageHandler(_qt_message_handler)
        _qt_handler_installed = True

    if _faulthandler_file is None:
        fatal_log = directory / "fatal-crash.log"
        _faulthandler_file = fatal_log.open("a", encoding="utf-8")
        faulthandler.enable(file=_faulthandler_file, all_threads=True)

    _logger.info("Application session started; diagnostics file: %s", target)
    return target


def mark_session_clean_exit() -> None:
    """Record a normal shutdown; a leftover marker indicates an abrupt exit."""
    global _active_session_marker
    marker = _active_session_marker
    if marker is None:
        return
    try:
        _logger.info("Application session ended normally.")
        for handler in _logger.handlers:
            handler.flush()
        marker.unlink(missing_ok=True)
        _active_session_marker = None
    except OSError:
        _logger.exception("Could not clear normal-shutdown marker")
