"""Windows Named Pipe Echo Server for Sacred AI Co-pilot (M1).

Listens on \\\\.\\pipe\\sacred_ai using 16-bit little-endian length-prefixed
UTF-8 JSON framing compatible with Sacred Gear's gear.pipe module.
"""

import json
import struct
import sys
from typing import Any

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
    """Wait in short intervals so Ctrl+C (SIGINT) can interrupt blocking pipe I/O."""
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


def write_frame(handle: Any, payload: dict[str, Any]) -> None:
    """Write one 16-bit LE length-prefixed UTF-8 JSON frame."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > 0xFFFF:
        raise ValueError(f"Payload too large for 16-bit framing: {len(body)} bytes")
    frame = struct.pack("<H", len(body)) + body
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    try:
        win32file.WriteFile(handle, frame, overlapped)
        wait_overlapped(handle, overlapped)
    finally:
        win32api.CloseHandle(overlapped.hEvent)


def build_echo_reply(state: dict[str, Any]) -> dict[str, Any]:
    """Build a simulated TacticalCommand echoing the received StateSnapshot."""
    seq = state.get("seq", 0)
    hero = state.get("hero", {})
    enemies = state.get("enemies", [])
    hp = hero.get("hp", 0)
    max_hp = hero.get("max_hp", 0)

    return {
        "type": "command",
        "seq": seq,
        "ttl": 1.5,
        "action": "hold",
        "ability_id": None,
        "target_id": None,
        "item_id": None,
        "reason": f"Echo #{seq}: {len(enemies)} enemies, HP {hp}/{max_hp}",
    }


def handle_telemetry(msg: dict[str, Any], base_ts: float | None) -> float:
    """Print millisecond-accurate telemetry events from Lua."""
    ts = float(msg.get("ts", 0.0))
    if base_ts is None:
        base_ts = ts
    rel = ts - base_ts
    event = msg.get("event", "unknown")

    if event == "action_change":
        print(
            f"[+{rel:7.3f}s] ACTION: {msg.get('from')} -> {msg.get('to')} "
            f"(dist={msg.get('dist')})"
        )
    elif event == "order_attack":
        print(
            f"[+{rel:7.3f}s] ORDER_ATTACK ({msg.get('reason')}, "
            f"action={msg.get('action')}, dist={msg.get('dist')}, "
            f"ok={msg.get('ok')}, err={msg.get('err')})"
        )
    elif event == "toggle":
        base_ts = ts
        print(f"\n[+  0.000s] === TOGGLE active={msg.get('active')} ===")
    else:
        print(f"[+{rel:7.3f}s] {event}: {msg}")

    return base_ts


def handle_client(handle: Any) -> None:
    """Process incoming StateSnapshot or telemetry frames until disconnect."""
    base_ts: float | None = None
    while True:
        msg = read_frame(handle)
        if msg is None:
            continue

        if msg.get("type") == "telemetry":
            base_ts = handle_telemetry(msg, base_ts)
            continue

        seq = msg.get("seq", 0)
        hero = msg.get("hero", {})
        enemies = msg.get("enemies", [])
        print(
            f"[seq={seq}] mode={msg.get('mode')} | "
            f"HP={hero.get('hp')}/{hero.get('max_hp')} | "
            f"action={hero.get('action')} | enemies={len(enemies)}"
        )

        reply = build_echo_reply(msg)
        write_frame(handle, reply)


def run_server() -> None:
    """Run the single-instance Named Pipe server with automatic reconnect."""
    print(f"[sacred-ai-brain] Listening on {PIPE_NAME} ...")
    while True:
        pipe = win32pipe.CreateNamedPipe(
            PIPE_NAME,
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

            print("[sacred-ai-brain] Sacred.exe connected.")
            handle_client(pipe)
        except (EOFError, pywintypes.error) as exc:
            winerror = getattr(exc, "winerror", None)
            if isinstance(exc, EOFError) or winerror in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                print("[sacred-ai-brain] Client disconnected. Waiting for reconnect...")
            else:
                print(f"[sacred-ai-brain] Pipe error: {exc}", file=sys.stderr)
        finally:
            try:
                win32pipe.DisconnectNamedPipe(pipe)
            except pywintypes.error:
                pass
            win32file.CloseHandle(pipe)


if __name__ == "__main__":
    try:
        run_server()
    except KeyboardInterrupt:
        print("\n[sacred-ai-brain] Stopped.")
