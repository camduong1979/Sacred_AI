"""Async Smart Hybrid Worker & Pipe Client Handler for Sacred AI Brain."""

from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable
import urllib.error

import pywintypes

from .guide import GUIDES, GuideManager
from .llm_client import DEFAULT_MODEL, DEFAULT_OLLAMA_URL, LLMClient
from .pipe_io import PIPE_NAME, read_frame, serve_named_pipe, write_frame
from .recorder import FlightRecorder
from .tactical_context import (
    HeroVitalsTracker,
    classify_loot,
    try_fast_combat_decision,
    try_idle_prepull_decision,
)


class BrainWorker:
    """Latest-state async worker for Tier-2 COMBAT, Tier-2 LOOT, and background guide synthesis."""

    def __init__(
        self,
        pipe_handle: Any,
        write_lock: threading.Lock,
        url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_MODEL,
        llm_client: LLMClient | None = None,
        guides: GuideManager | None = None,
        recorder: FlightRecorder | None = None,
        query_combat_fn: Callable[..., dict[str, Any]] | None = None,
        write_frame_fn: Callable[[Any, dict[str, Any], threading.Lock], None] | None = None,
    ) -> None:
        self.pipe = pipe_handle
        self.write_lock = write_lock
        self.url = url
        self.model = model
        self.llm_client = llm_client or LLMClient(backend="ollama", url=url, model=model)
        self.guides = guides or GUIDES
        self.recorder = recorder
        self._query_combat_fn = query_combat_fn
        self._write_frame_fn = write_frame_fn or write_frame

        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = False
        self._latest_state: dict[str, Any] | None = None
        self._latest_tier2_loot: list[dict[str, Any]] = []
        self._current_mode: str = ""
        self._latest_mode_seq: int = 0
        self._last_cast: dict[int, float] = {}
        self._pending_dispatch: dict[int, float] = {}
        self._recent_abilities: list[int] = []
        self._blocked_until: dict[int, float] = {}
        self._recent_loot_until: dict[int, float] = {}
        self._last_fast_seq: int = 0
        self._last_kite_ts: float = 0.0
        self._last_potion_ts: dict[str, float] = {}
        self._last_weapon_switch_ts: float = 0.0
        self._stance: str = "AGGRESSIVE"
        self._equipment: dict[str, Any] | None = None
        self._ability_catalog: list[dict[str, Any]] = []
        self._vitals = HeroVitalsTracker()
        self._auto_synth_done: set[str] = set()

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def get_dispatch_snapshot(self) -> dict[str, Any]:
        with self._lock:
            now_m = time.monotonic()
            blocked = {k for k, v in self._blocked_until.items() if v > now_m}
            pending = {k: v for k, v in self._pending_dispatch.items() if (now_m - v) < 1.2}
            return {
                "last_cast": dict(self._last_cast),
                "pending_dispatch": pending,
                "blocked": blocked,
                "recent": list(self._recent_abilities),
                "last_kite_ts": self._last_kite_ts,
                "last_potion_ts": dict(self._last_potion_ts),
                "last_weapon_switch_ts": self._last_weapon_switch_ts,
                "stance": self._stance,
                "equipment": self._equipment,
            }

    def sync_mode(self, mode: str, seq: int) -> None:
        """Invalidate queued stale LLM tasks whenever the game mode changes."""
        with self._lock:
            if self._current_mode != mode:
                self._current_mode = mode
                self._latest_mode_seq = seq
                self._latest_state = None
                self._latest_tier2_loot = []

    def reset_hero_state(self, hero_class: str = "", hero_name: str = "") -> None:
        with self._lock:
            self._latest_state = None
            self._latest_tier2_loot = []
            self._last_cast.clear()
            self._pending_dispatch.clear()
            self._recent_abilities.clear()
            self._blocked_until.clear()
            self._recent_loot_until.clear()
            self._last_kite_ts = 0.0
            self._last_potion_ts.clear()
            self._last_weapon_switch_ts = 0.0
            self._equipment = None
            self._ability_catalog = []
            self._vitals.reset()
        if self.recorder:
            self.recorder.record("hero_changed", hero_class=hero_class, hero_name=hero_name)

    def set_stance(self, stance: str) -> None:
        with self._lock:
            self._stance = stance
        print(f"[Stance] Active: {stance}")
        if self.recorder:
            self.recorder.record("stance_change", stance=stance)

    def set_equipment(self, equipment: dict[str, Any]) -> None:
        with self._lock:
            self._equipment = equipment

    def record_vitals(self, state: dict[str, Any]) -> float:
        hero = state.get("hero", {})
        hp = float(hero.get("hp", 0))
        max_hp = max(1.0, float(hero.get("max_hp", 1)))
        hp_pct = (hp / max_hp) * 100.0
        with self._lock:
            return self._vitals.record(hp_pct)

    def record_fast_dispatch(self, cmd_or_ability_id: dict[str, Any] | int, seq: int) -> None:
        cmd = (
            {"action": "cast_ability", "ability_id": cmd_or_ability_id}
            if isinstance(cmd_or_ability_id, int)
            else cmd_or_ability_id
        )
        now_m = time.monotonic()
        action = cmd.get("action")
        ab_id = cmd.get("ability_id")
        with self._lock:
            if seq > self._last_fast_seq:
                self._last_fast_seq = seq
            if action == "cast_ability" and isinstance(ab_id, int):
                self._last_cast[ab_id] = now_m
                self._pending_dispatch[ab_id] = now_m
                self._recent_abilities.append(ab_id)
                if len(self._recent_abilities) > 2:
                    self._recent_abilities.pop(0)
            elif action == "kite":
                self._last_kite_ts = now_m
            elif action == "drink_potion":
                kind = str(cmd.get("potion_kind", "health"))
                self._last_potion_ts[kind] = now_m
            elif action == "use_weapon_slot":
                self._last_weapon_switch_ts = now_m

    def record_loot_filter(self, item_ids: list[int], ttl_sec: float = 4.0) -> None:
        until = time.monotonic() + ttl_sec
        with self._lock:
            for item_id in item_ids:
                self._recent_loot_until[item_id] = until

    def filter_recent_loot(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now_m = time.monotonic()
        with self._lock:
            return [it for it in items if self._recent_loot_until.get(it.get("id"), 0.0) <= now_m]

    def submit(self, state: dict[str, Any], tier2_loot: list[dict[str, Any]] | None = None) -> None:
        with self._lock:
            self._current_mode = str(state.get("mode", self._current_mode))
            self._latest_state = state
            self._latest_tier2_loot = list(tier2_loot or [])
        self._event.set()

    def record_cast_result(self, msg: dict[str, Any]) -> None:
        ability_id = msg.get("ability_id")
        ok = msg.get("ok") is True
        err = msg.get("err")
        now_m = time.monotonic()
        if ok and isinstance(ability_id, int):
            with self._lock:
                self._last_cast[ability_id] = now_m
                self._pending_dispatch.pop(ability_id, None)
            print(f"[Cast] OK ability={ability_id}")
        else:
            if isinstance(ability_id, int):
                with self._lock:
                    self._blocked_until[ability_id] = now_m + 3.0
                    self._pending_dispatch.pop(ability_id, None)
            print(f"[Cast] FAIL ability={ability_id} err={err} (blocked 3s)")
        if self.recorder:
            self.recorder.record("cast_result", ability_id=ability_id, ok=ok, err=err)

    def maybe_synthesize_auto_guide(
        self,
        hero_class: str,
        hero_name: str,
        catalog: list[dict[str, Any]],
    ) -> None:
        if not catalog:
            return
        if self.guides.has_manual_class_guide(hero_class, hero_name):
            return
        sig = f"{hero_class}:{'-'.join(str(a.get('id')) for a in catalog)}"
        with self._lock:
            if sig in self._auto_synth_done:
                return
            self._auto_synth_done.add(sig)
            self._ability_catalog = list(catalog)
            equip_snap = self._equipment

        def _bg() -> None:
            try:
                md = self.llm_client.synthesize_auto_guide_markdown(hero_class, catalog, equip_snap)
                self.guides.save_auto_guide(hero_class, md)
            except Exception as exc:
                print(f"[Guide] Auto-synthesis failed for {hero_class}: {exc}", file=sys.stderr)

        threading.Thread(target=_bg, daemon=True).start()

    def stop(self) -> None:
        self._stop = True
        self._event.set()
        self._thread.join(timeout=1.0)

    def _run(self) -> None:
        while not self._stop:
            self._event.wait(timeout=0.5)
            self._event.clear()
            if self._stop:
                break

            with self._lock:
                state = self._latest_state
                tier2_loot = self._latest_tier2_loot
                self._latest_state = None
                self._latest_tier2_loot = []
                last_cast_snapshot = dict(self._last_cast)
                pending_snapshot = dict(self._pending_dispatch)
                recent_snapshot = list(self._recent_abilities)
                stance_snap = self._stance
                equip_snap = self._equipment
                hp_drop = self._vitals.last_rate
                now_m = time.monotonic()
                blocked = {k for k, v in self._blocked_until.items() if v > now_m}

            if state is None:
                continue

            state_mode = str(state.get("mode", ""))
            hero = state.get("hero", {})
            hero_class = str(hero.get("class", "default"))
            hero_name = str(hero.get("name", ""))
            guide = self.guides.get_guide(hero_class, hero_name)

            if state_mode == "COMBAT" and blocked:
                state = dict(state)
                state["abilities"] = [
                    a for a in state.get("abilities", []) if a.get("id") not in blocked
                ]

            t0 = time.perf_counter()
            debug_info = ""
            if state_mode == "LOOT":
                cmd = self.llm_client.query_loot(state, tier2_loot, guide)
            else:
                try:
                    if self._query_combat_fn is not None:
                        cmd = self._query_combat_fn(
                            self.url,
                            self.model,
                            state,
                            guide,
                            last_cast_snapshot,
                            recent_snapshot,
                        )
                    else:
                        cmd = self.llm_client.query_combat(
                            state=state,
                            guide=guide,
                            last_cast=last_cast_snapshot,
                            recent_ability_ids=recent_snapshot,
                            pending_dispatch=pending_snapshot,
                            stance=stance_snap,
                            hp_drop_rate=hp_drop,
                            equipment=equip_snap,
                        )
                    debug_info = cmd.pop("_debug", "")
                except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                    enemies = state.get("enemies", [])
                    cmd = {
                        "type": "command",
                        "seq": state.get("seq", 0),
                        "ttl": 1.2,
                        "action": "attack" if enemies else "hold",
                        "target_id": enemies[0]["id"] if enemies else None,
                        "ability_id": None,
                        "item_id": None,
                        "self_cast": False,
                        "fast": False,
                        "reason": f"LLM fallback ({type(exc).__name__})",
                    }
                    print(f"[LLM err] {exc}", file=sys.stderr)

            with self._lock:
                mode_stale = state_mode != self._current_mode or cmd.get("seq", 0) < self._latest_mode_seq
                fast_stale = state_mode == "COMBAT" and cmd.get("seq", 0) < self._last_fast_seq
            if mode_stale or fast_stale:
                continue

            elapsed_ms = (time.perf_counter() - t0) * 1000
            tier_label = "rule" if self.llm_client.backend == "none" else "llm"
            if self.recorder:
                self.recorder.record(
                    "decision",
                    tier=tier_label,
                    mode=state_mode,
                    seq=cmd.get("seq"),
                    action=cmd.get("action"),
                    ability_id=cmd.get("ability_id"),
                    target_id=cmd.get("target_id"),
                    item_id=cmd.get("item_id"),
                    stance=stance_snap,
                    latency_ms=round(elapsed_ms, 1),
                    reason=cmd.get("reason"),
                )

            if state_mode == "LOOT":
                print(
                    f"[LOOT-{tier_label.upper()} {elapsed_ms:4.0f}ms] seq={cmd['seq']} | "
                    f"{cmd['action']} item={cmd.get('item_id')} | {cmd['reason']}"
                )
            elif debug_info:
                print(
                    f"[{tier_label.upper()} {elapsed_ms:5.0f}ms] seq={cmd['seq']} ({debug_info}) | "
                    f"{cmd['action']} target={cmd['target_id']} "
                    f"ability={cmd['ability_id']} | {cmd['reason']}"
                )

            try:
                self._write_frame_fn(self.pipe, cmd, self.write_lock)
                now_sent = time.monotonic()
                if cmd.get("action") == "cast_ability" and isinstance(cmd.get("ability_id"), int):
                    ab_id = cmd["ability_id"]
                    with self._lock:
                        self._pending_dispatch[ab_id] = now_sent
                        self._last_cast[ab_id] = now_sent
                        self._recent_abilities.append(ab_id)
                        if len(self._recent_abilities) > 2:
                            self._recent_abilities.pop(0)
                elif cmd.get("action") == "kite":
                    with self._lock:
                        self._last_kite_ts = now_sent
                elif state_mode == "LOOT":
                    if cmd.get("action") == "pickup" and isinstance(cmd.get("item_id"), int):
                        self.record_loot_filter([cmd["item_id"]], 4.0)
                    elif cmd.get("action") == "hold":
                        self.record_loot_filter([it["id"] for it in tier2_loot if isinstance(it.get("id"), int)], 6.0)
            except (EOFError, pywintypes.error):
                break


def handle_client(
    handle: Any,
    url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_MODEL,
    backend: str = "ollama",
    guides: GuideManager | None = None,
    recorder: FlightRecorder | None = None,
    worker_cls: type[BrainWorker] = BrainWorker,
    write_frame_fn: Callable[[Any, dict[str, Any], threading.Lock], None] = write_frame,
) -> None:
    """Process incoming snapshots with Tier-1 fast-path + Tier-2 async LLM worker."""
    guide_mgr = guides or GUIDES
    client = LLMClient(backend=backend, url=url, model=model)
    write_lock = threading.Lock()
    worker = worker_cls(
        handle,
        write_lock,
        url,
        model,
        llm_client=client,
        guides=guide_mgr,
        recorder=recorder,
        write_frame_fn=write_frame_fn,
    )
    logged_hero_key: str | None = None
    last_sent_kite: dict[str, Any] | None = None

    try:
        while True:
            msg = read_frame(handle)
            if msg is None:
                continue

            msg_type = msg.get("type", "state")
            if msg_type == "cast_result":
                worker.record_cast_result(msg)
                continue
            if msg_type == "hero_changed":
                h_cls = str(msg.get("hero_class", "default"))
                h_name = str(msg.get("hero_name", ""))
                worker.reset_hero_state(h_cls, h_name)
                logged_hero_key = None
                last_sent_kite = None
                print(f"[Hero] Changed -> class='{h_cls}' name='{h_name}'")
                continue
            if msg_type == "stance_change":
                worker.set_stance(str(msg.get("stance", "AGGRESSIVE")))
                continue
            if msg_type == "equipment_snapshot":
                worker.set_equipment(msg)
                continue
            if msg_type == "ability_catalog":
                h_cls = str(msg.get("hero_class", "default"))
                h_name = str(msg.get("hero_name", ""))
                catalog = msg.get("abilities", [])
                worker.maybe_synthesize_auto_guide(h_cls, h_name, catalog)
                continue

            hero = msg.get("hero", {})
            hero_class = str(hero.get("class", "default"))
            hero_name = str(hero.get("name", ""))
            abilities = msg.get("abilities", [])
            hero_key = f"{hero_class}:{hero_name}"
            if hero_key != logged_hero_key and abilities:
                logged_hero_key = hero_key
                summary = ", ".join(f"{a.get('id')}={a.get('name')}" for a in abilities)
                print(f"[Hero] class='{hero_class}' name='{hero_name}' | Abilities ({len(abilities)}): {summary}")

            if isinstance(msg.get("stance"), str) and msg["stance"] != worker._stance:
                worker.set_stance(msg["stance"])

            mode = str(msg.get("mode", "IDLE"))
            seq = int(msg.get("seq", 0))
            worker.sync_mode(mode, seq)
            hp_drop_rate = worker.record_vitals(msg)
            if recorder:
                recorder.record(
                    "snapshot",
                    mode=mode,
                    seq=seq,
                    hp_drop_rate=hp_drop_rate,
                    enemies=len(msg.get("enemies", [])),
                    abilities=[{"id": a.get("id"), "name": a.get("name")} for a in abilities],
                )

            guide = guide_mgr.get_guide(hero_class, hero_name)
            kite_cfg = guide.get("kite")
            if isinstance(kite_cfg, dict) and kite_cfg != last_sent_kite:
                last_sent_kite = dict(kite_cfg)
                write_frame_fn(handle, {"type": "guide_config", "kite": last_sent_kite}, write_lock)

            enemies = msg.get("enemies", [])
            items = msg.get("items", [])

            if mode == "LOOT" and items:
                snap = worker.get_dispatch_snapshot()
                fast_loot, tier2_items = classify_loot(msg, guide=guide, equipment=snap["equipment"])
                if fast_loot is not None:
                    print(f"[LOOT-FAST] seq={seq} | {fast_loot['reason']}")
                    write_frame_fn(handle, fast_loot, write_lock)
                    if isinstance(fast_loot.get("item_id"), int):
                        worker.record_loot_filter([fast_loot["item_id"]], 3.0)
                    if recorder:
                        recorder.record("decision", tier="fast", mode="LOOT", seq=seq, action="pickup", item_id=fast_loot.get("item_id"), latency_ms=0.1)
                    continue
                filtered_t2 = worker.filter_recent_loot(tier2_items)
                if filtered_t2:
                    worker.submit(msg, tier2_loot=filtered_t2)
                else:
                    skip_cmd = {
                        "type": "command",
                        "seq": seq,
                        "ttl": 1.0,
                        "action": "hold",
                        "target_id": None,
                        "ability_id": None,
                        "item_id": None,
                        "self_cast": False,
                        "reason": f"Skip {len(items)} low-value item(s)",
                    }
                    write_frame_fn(handle, skip_cmd, write_lock)
                    worker.record_loot_filter([it["id"] for it in items if isinstance(it.get("id"), int)], 6.0)
                continue

            if mode == "IDLE" and not enemies:
                snap = worker.get_dispatch_snapshot()
                prepull = try_idle_prepull_decision(
                    msg, guide, snap["last_cast"], snap["blocked"], snap["pending_dispatch"]
                )
                if prepull is not None:
                    write_frame_fn(handle, prepull, write_lock)
                    worker.record_fast_dispatch(prepull, seq)
                    print(f"[PREPULL] seq={seq} ability={prepull['ability_id']} | {prepull['reason']}")
                    if recorder:
                        recorder.record("decision", tier="fast", mode="IDLE", seq=seq, action="cast_ability", ability_id=prepull["ability_id"], latency_ms=0.1)
                    continue

            if mode != "COMBAT" or not enemies:
                standby = {
                    "type": "command",
                    "seq": seq,
                    "ttl": 1.0,
                    "action": "hold",
                    "target_id": None,
                    "ability_id": None,
                    "item_id": None,
                    "self_cast": False,
                    "reason": f"Standby ({mode})",
                }
                write_frame_fn(handle, standby, write_lock)
                continue

            if hero.get("kiting") is True:
                continue

            snap = worker.get_dispatch_snapshot()
            t0 = time.perf_counter()
            fast_cmd, debug_info = try_fast_combat_decision(
                msg,
                guide,
                snap["last_cast"],
                snap["blocked"],
                snap["recent"],
                pending_dispatch=snap["pending_dispatch"],
                last_kite_ts=snap["last_kite_ts"],
                last_potion_ts=snap["last_potion_ts"],
                last_weapon_switch_ts=snap["last_weapon_switch_ts"],
                hp_drop_rate=hp_drop_rate,
                stance=snap["stance"],
                equipment=snap["equipment"],
            )
            if fast_cmd is not None:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                write_frame_fn(handle, fast_cmd, write_lock)
                worker.record_fast_dispatch(fast_cmd, seq)
                if recorder:
                    recorder.record(
                        "decision",
                        tier="fast",
                        mode="COMBAT",
                        seq=seq,
                        action=fast_cmd["action"],
                        ability_id=fast_cmd.get("ability_id"),
                        target_id=fast_cmd.get("target_id"),
                        stance=snap["stance"],
                        latency_ms=round(elapsed_ms, 2),
                        reason=fast_cmd.get("reason"),
                    )
                print(
                    f"[FAST {elapsed_ms:4.1f}ms] seq={seq} ({debug_info}) | "
                    f"{fast_cmd['action']} target={fast_cmd.get('target_id')} "
                    f"ability={fast_cmd.get('ability_id')} | {fast_cmd['reason']}"
                )
                continue

            worker.submit(msg)
    finally:
        worker.stop()


def run_server(
    url: str | None = None,
    model: str = DEFAULT_MODEL,
    backend: str = "ollama",
    pipe_name: str = PIPE_NAME,
    record_path: str | None = None,
) -> None:
    """Run the Sacred AI Brain Named Pipe server with optional Flight Recorder."""
    client = LLMClient(backend=backend, url=url, model=model)
    print(f"[sacred-ai-brain] Backend={client.backend} | Model={client.model} | URL={client.url}")
    client.warmup()
    recorder = FlightRecorder(record_path) if record_path else None
    if recorder:
        print(f"[sacred-ai-brain] Recording flight log -> {record_path}")
    try:
        serve_named_pipe(
            pipe_name,
            lambda pipe: handle_client(
                pipe,
                url=client.url,
                model=client.model,
                backend=client.backend,
                recorder=recorder,
            ),
            label="sacred-ai-brain",
        )
    finally:
        if recorder:
            recorder.close()
