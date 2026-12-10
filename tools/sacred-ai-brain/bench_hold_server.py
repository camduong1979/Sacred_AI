"""Win32 LMB Hold Benchmark Server for test-single-attack (\\.\pipe\sacred_bench).

Listens for lmb_down / lmb_up JSON commands over a 16-bit LE length-prefixed
Named Pipe and drives Win32 SendInput with foreground-window and timeout guards.
"""

import ctypes
from ctypes import wintypes
import os
import threading
import time
from typing import Any

import win32api
import win32con
import win32gui
import win32process

from sacred_brain.pipe_io import read_frame, serve_named_pipe

PIPE_NAME = r"\\.\pipe\sacred_bench"

INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_HOLD_SECONDS = 15.0
WATCHDOG_INTERVAL_SEC = 0.05


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT

_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


def send_lmb(down: bool) -> int:
    """Send a Win32 Left Mouse Button down or up event via SendInput."""
    flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
    inp = INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=0,
            dwFlags=flags,
            time=0,
            dwExtraInfo=None,
        ),
    )
    return int(_user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))


def _get_process_basename(pid: int) -> str:
    if pid <= 0:
        return ""
    handle = None
    try:
        handle = win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(int(handle), 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except Exception:
        pass
    finally:
        if handle is not None:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass

    handle = None
    try:
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ,
            False,
            pid,
        )
        exe_path = win32process.GetModuleFileNameEx(handle, 0)
        return os.path.basename(exe_path).lower()
    except Exception:
        return ""
    finally:
        if handle is not None:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass


def is_sacred_foreground() -> bool:
    """Return True only when Sacred.exe (or a Sacred window) holds foreground focus."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc_name = _get_process_basename(pid)
        if proc_name == "sacred.exe":
            return True
        title = (win32gui.GetWindowText(hwnd) or "").lower()
        return "sacred" in title
    except Exception:
        return False


class HoldController:
    """Thread-safe Win32 LMB hold controller with 50ms foreground & timeout watchdog."""

    def __init__(self, start_watchdog: bool = True) -> None:
        self._lock = threading.Lock()
        self._held = False
        self._held_since = 0.0
        self._stop = False
        self._watchdog: threading.Thread | None = None
        if start_watchdog:
            self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
            self._watchdog.start()

    @property
    def held(self) -> bool:
        with self._lock:
            return self._held

    def press(self, reason: str = "") -> bool:
        with self._lock:
            if self._held:
                return True
            if not is_sacred_foreground():
                print(f"[HOLD] SKIP lmb_down (Sacred not foreground) reason={reason}")
                return False
            sent = send_lmb(True)
            if sent != 1:
                err = ctypes.get_last_error()
                print(f"[HOLD] SendInput lmb_down failed sent={sent} err={err}")
                return False
            self._held = True
            self._held_since = time.monotonic()
            print(f"[HOLD] LMB_DOWN reason={reason}")
            return True

    def release(self, reason: str = "") -> bool:
        with self._lock:
            if not self._held:
                return False
            held_for = time.monotonic() - self._held_since
            sent = send_lmb(False)
            self._held = False
            self._held_since = 0.0
            print(f"[HOLD] LMB_UP reason={reason} held={held_for:.3f}s sent={sent}")
            return True

    def _watchdog_loop(self) -> None:
        while not self._stop:
            time.sleep(WATCHDOG_INTERVAL_SEC)
            should_release = False
            with self._lock:
                if self._held:
                    if not is_sacred_foreground() or (time.monotonic() - self._held_since > MAX_HOLD_SECONDS):
                        should_release = True
            if should_release:
                self.release("watchdog_focus_or_timeout")

    def shutdown(self) -> None:
        self._stop = True
        self.release("shutdown")
        if self._watchdog is not None:
            self._watchdog.join(timeout=0.5)


def handle_client(handle: Any, controller: HoldController) -> None:
    """Process incoming lmb_down / lmb_up commands until pipe disconnect."""
    try:
        while True:
            msg = read_frame(handle)
            if msg is None:
                continue
            cmd = msg.get("cmd")
            reason = str(msg.get("reason", ""))
            if cmd == "lmb_down":
                controller.press(reason)
            elif cmd == "lmb_up":
                controller.release(reason)
            elif cmd == "ping":
                continue
    finally:
        controller.release("disconnect")


def run_server() -> None:
    """Run the Named Pipe server with automatic reconnect and LMB release guarantees."""
    controller = HoldController()
    try:
        serve_named_pipe(
            PIPE_NAME,
            lambda pipe: handle_client(pipe, controller),
            label="sacred-bench",
            on_disconnect=lambda: controller.release("pipe_cleanup"),
        )
    finally:
        controller.shutdown()


if __name__ == "__main__":
    try:
        run_server()
    except KeyboardInterrupt:
        print("\n[sacred-bench] Stopped.")
