"""Shared Overlapped Windows Named Pipe transport for Sacred AI Co-pilot servers."""

from __future__ import annotations

import json
import struct
import sys
import threading
from typing import Any, Callable

import pywintypes
import win32api
import win32event
import win32file
import win32pipe

PIPE_NAME = r"\\.\pipe\sacred_ai"
BUFFER_SIZE = 65536
WAIT_TIMEOUT_MS = 200
ERROR_BROKEN_PIPE = 109
ERROR_NO_DATA = 232
ERROR_IO_PENDING = 997
ERROR_PIPE_CONNECTED = 535


def wait_overlapped(handle: Any, overlapped: pywintypes.OVERLAPPED) -> int:
    """Wait in short intervals so Ctrl+C (SIGINT) interrupts blocking Win32 I/O."""
    while True:
        rc = win32event.WaitForSingleObject(overlapped.hEvent, WAIT_TIMEOUT_MS)
        if rc == win32event.WAIT_OBJECT_0:
            return win32file.GetOverlappedResult(handle, overlapped, False)


def read_exact(handle: Any, num_bytes: int) -> bytes:
    """Read exactly num_bytes from the overlapped pipe handle."""
    chunks: list[bytes] = []
    remaining = num_bytes
    while remaining > 0:
        overlapped = pywintypes.OVERLAPPED()
        overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
        try:
            rc, buf = win32file.ReadFile(handle, remaining, overlapped)
            if rc == ERROR_IO_PENDING or rc == 0:
                bytes_read = wait_overlapped(handle, overlapped)
            else:
                bytes_read = len(buf)
            data = bytes(buf[:bytes_read])
            if not data:
                raise EOFError("Pipe closed while reading")
            chunks.append(data)
            remaining -= len(data)
        finally:
            win32api.CloseHandle(overlapped.hEvent)
    return b"".join(chunks)


def read_frame(handle: Any) -> dict[str, Any] | None:
    """Read one 16-bit LE length-prefixed UTF-8 JSON frame."""
    header = read_exact(handle, 2)
    (length,) = struct.unpack("<H", header)
    if length == 0:
        return None
    payload = read_exact(handle, length)
    return json.loads(payload.decode("utf-8"))


def _write_raw(handle: Any, frame: bytes) -> None:
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    try:
        win32file.WriteFile(handle, frame, overlapped)
        wait_overlapped(handle, overlapped)
    finally:
        win32api.CloseHandle(overlapped.hEvent)


def write_frame(
    handle: Any,
    payload: dict[str, Any],
    lock: threading.Lock | None = None,
) -> None:
    """Write one 16-bit LE length-prefixed UTF-8 JSON frame (optionally thread-safe)."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > 0xFFFF:
        raise ValueError(f"Payload too large for 16-bit framing: {len(body)} bytes")
    frame = struct.pack("<H", len(body)) + body
    if lock is not None:
        with lock:
            _write_raw(handle, frame)
    else:
        _write_raw(handle, frame)


def serve_named_pipe(
    pipe_name: str,
    client_handler: Callable[[Any], None],
    label: str = "sacred-ai-brain",
    on_disconnect: Callable[[], None] | None = None,
) -> None:
    """Run a single-instance Named Pipe server with automatic reconnect and cleanup."""
    print(f"[{label}] Listening on {pipe_name} ...")
    while True:
        pipe = win32pipe.CreateNamedPipe(
            pipe_name,
            win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
            1,
            BUFFER_SIZE,
            BUFFER_SIZE,
            0,
            None,
        )
        try:
            connect_ov = pywintypes.OVERLAPPED()
            connect_ov.hEvent = win32event.CreateEvent(None, True, False, None)
            try:
                rc = win32pipe.ConnectNamedPipe(pipe, connect_ov)
                if rc == ERROR_IO_PENDING:
                    wait_overlapped(pipe, connect_ov)
            except pywintypes.error as exc:
                if exc.winerror != ERROR_PIPE_CONNECTED:
                    raise
            finally:
                win32api.CloseHandle(connect_ov.hEvent)

            print(f"[{label}] Sacred.exe connected.")
            client_handler(pipe)
        except (EOFError, pywintypes.error) as exc:
            winerror = getattr(exc, "winerror", None)
            if isinstance(exc, EOFError) or winerror in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                print(f"[{label}] Client disconnected. Waiting for reconnect...")
            else:
                print(f"[{label}] Pipe error: {exc}", file=sys.stderr)
        finally:
            if on_disconnect is not None:
                try:
                    on_disconnect()
                except Exception:
                    pass
            try:
                win32pipe.DisconnectNamedPipe(pipe)
            except pywintypes.error:
                pass
            win32file.CloseHandle(pipe)
