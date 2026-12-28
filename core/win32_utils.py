from __future__ import annotations

import ctypes
import os
import shlex
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
SW_SHOW = 5
GA_ROOT = 2

# Ensure DPI awareness if called outside Qt
def enable_dpi_awareness() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process: str
    pid: int


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def get_process_name_for_pid(pid: int) -> str:
    if not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(handle)


def get_window_info(hwnd: int) -> WindowInfo | None:
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = get_window_title(hwnd)
    proc = get_process_name_for_pid(pid.value)
    return WindowInfo(hwnd=int(hwnd), title=title, process=proc, pid=int(pid.value))


def get_foreground_window_info() -> WindowInfo | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    return get_window_info(root)


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def get_window_at_point(x: int, y: int) -> WindowInfo | None:
    pt = wintypes.POINT(int(x), int(y))
    hwnd = user32.WindowFromPoint(pt)
    if not hwnd:
        return None
    root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    return get_window_info(root)


def list_visible_windows() -> list[WindowInfo]:
    results: list[WindowInfo] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            title = get_window_title(hwnd)
            if title:
                info = get_window_info(hwnd)
                if info and info.process:
                    results.append(info)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return results


def find_matching_window(process: str = "", title: str = "") -> WindowInfo | None:
    proc_q = process.strip().lower()
    title_q = title.strip().lower()
    if not proc_q and not title_q:
        return None

    # Check foreground first
    fg = get_foreground_window_info()
    if fg and _matches_window(fg, proc_q, title_q):
        return fg

    for win in list_visible_windows():
        if _matches_window(win, proc_q, title_q):
            return win
    return None


def _matches_window(win: WindowInfo, proc_q: str, title_q: str) -> bool:
    if proc_q and proc_q not in win.process.lower():
        return False
    if title_q and title_q not in win.title.lower():
        return False
    return True


def focus_window(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)

    fg_hwnd = user32.GetForegroundWindow()
    if fg_hwnd == hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = False
    attached_target = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid:
            attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        if not ok:
            # Fallback Alt-tap trick to satisfy Windows foreground lock
            VK_MENU = 0x12
            KEYEVENTF_KEYUP = 0x0002
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            ok = bool(user32.SetForegroundWindow(hwnd))
        return ok
    finally:
        if attached_target:
            user32.AttachThreadInput(cur_tid, target_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def wait_and_focus_window(
    process: str = "",
    title: str = "",
    timeout: float = 10.0,
    should_stop: Callable[[], bool] | None = None,
) -> WindowInfo | None:
    deadline = time.monotonic() + max(0.1, timeout)
    while True:
        if should_stop and should_stop():
            return None
        match = find_matching_window(process=process, title=title)
        if match:
            focus_window(match.hwnd)
            return match
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.15)


def launch_target(path: str, args: str = "", workdir: str = "") -> None:
    target = path.strip()
    if not target:
        raise ValueError("Empty path for Run action.")
    cwd = workdir.strip() or None
    if args.strip():
        cmd = [target] + shlex.split(args, posix=False)
        subprocess.Popen(cmd, cwd=cwd)
    else:
        p = Path(target)
        if p.exists() and p.suffix.lower() not in {".exe", ".bat", ".cmd", ".com"}:
            os.startfile(str(p))
        elif target.startswith(("http://", "https://")):
            os.startfile(target)
        else:
            subprocess.Popen([target], cwd=cwd)
