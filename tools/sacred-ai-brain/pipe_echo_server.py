"""Windows Named Pipe Echo Server for Sacred AI Co-pilot (M1).

Listens on \\\\.\\pipe\\sacred_ai using 16-bit little-endian length-prefixed
UTF-8 JSON framing compatible with Sacred Gear's gear.pipe module.
"""

from typing import Any

from sacred_brain.pipe_io import PIPE_NAME, read_frame, serve_named_pipe, write_frame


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
    serve_named_pipe(PIPE_NAME, handle_client, label="sacred-ai-brain")


if __name__ == "__main__":
    try:
        run_server()
    except KeyboardInterrupt:
        print("\n[sacred-ai-brain] Stopped.")
