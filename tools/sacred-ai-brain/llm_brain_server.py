"""Ollama-powered Tactical Brain Server for Sacred AI Co-pilot (M4).

Features:
- Overlapped Windows Named Pipe server (\\\\.\\pipe\\sacred_ai) with 16-bit LE framing.
- Direct structured Markdown Guide parser (guides/<hero_class>.md) with hot-reload:
  [Buffs], [Rotation], [Ignore], [Playbook].
- Instant <1ms [Buffs] self-cast + [Rotation] recast control + Smart Looting (LOOT).
"""

import argparse
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import pywintypes
import win32api
import win32event
import win32file
import win32pipe

PIPE_NAME = r"\\.\pipe\sacred_ai"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GUIDES_DIR = os.path.join(BASE_DIR, "guides")

BUFFER_SIZE = 65536
WAIT_TIMEOUT_MS = 200
ERROR_BROKEN_PIPE = 109
ERROR_NO_DATA = 232
ERROR_IO_PENDING = 997
ERROR_PIPE_CONNECTED = 535

SYSTEM_PROMPT = (
    "Fast tactical combat AI for Sacred Gold. Return JSON only.\n"
    "Rules:\n"
    "1. action: 'cast_ability', 'attack', or 'hold'.\n"
    "2. If 'abilities' has any item with role='buff', you MUST pick 'cast_ability' for it.\n"
    "3. Otherwise follow 'playbook' and pick the best ready skill from 'abilities' (pre-ranked).\n"
    "4. Pick the best target_id from 'enemies'.\n"
    "5. If 'abilities' is empty, use action='attack', ability_id=null.\n"
    "6. Write 'reason' in English, max 20 chars."
)

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["cast_ability", "attack", "hold"]},
        "target_id": {"type": ["integer", "null"]},
        "ability_id": {"type": ["integer", "null"]},
        "reason": {"type": "string"},
    },
    "required": ["action", "target_id", "ability_id", "reason"],
    "additionalProperties": False,
}


def _parse_entry_line(line: str) -> dict[str, Any] | None:
    """Parse '- Name | min_enemies=2 | hp_below=65 | when=caster' or '1. Name'."""
    cleaned = re.sub(r"^(?:[-*]|\d+\.)\s*", "", line.strip())
    if not cleaned:
        return None
    parts = [p.strip() for p in cleaned.split("|")]
    name = parts[0].strip("*` ")
    if not name:
        return None

    entry: dict[str, Any] = {
        "name": name.lower(),
        "raw_name": name,
        "min_enemies": 1,
        "hp_below": None,
        "when": None,
    }
    for param in parts[1:]:
        if "=" not in param:
            continue
        k, v = [x.strip().lower() for x in param.split("=", 1)]
        if k == "when":
            if v in ("caster", "ranged"):
                entry["when"] = v
            continue
        num_match = re.search(r"[\d.]+", v)
        if not num_match:
            continue
        val = float(num_match.group(0))
        if k == "min_enemies":
            entry["min_enemies"] = int(val)
        elif k == "hp_below":
            entry["hp_below"] = val
    return entry


def parse_guide_markdown(raw_text: str) -> dict[str, Any]:
    """Directly parse [Buffs], [Rotation], [Ignore], [Playbook] from Markdown."""
    section = None
    buffs: list[dict[str, Any]] = []
    rotation: list[dict[str, Any]] = []
    ignore: list[str] = []
    playbook_lines: list[str] = []

    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        header_match = re.match(r"^#{1,6}\s*\[?([a-zA-Z0-9_\s-]+)\]?", stripped)
        if header_match:
            title = header_match.group(1).strip().lower()
            if "buff" in title:
                section = "buffs"
            elif "rotation" in title:
                section = "rotation"
            elif "ignore" in title:
                section = "ignore"
            elif "playbook" in title or "strategy" in title:
                section = "playbook"
            else:
                section = None
            continue

        if section == "buffs":
            item = _parse_entry_line(stripped)
            if item:
                buffs.append(item)
        elif section == "rotation":
            item = _parse_entry_line(stripped)
            if item:
                rotation.append(item)
        elif section == "ignore":
            item = _parse_entry_line(stripped)
            if item:
                ignore.append(item["name"])
        elif section == "playbook":
            playbook_lines.append(stripped)

    return {
        "buffs": buffs,
        "rotation": rotation,
        "ignore": ignore,
        "playbook": " ".join(playbook_lines)[:400],
    }


class GuideManager:
    """Maps hero class -> guides/<class>.md and hot-reloads structured rules."""

    CLASS_ALIASES = {
        "darkelf": "dark_elf",
        "woodelf": "wood_elf",
        "battlemage": "battle_mage",
    }

    def __init__(self, guides_dir: str = GUIDES_DIR) -> None:
        self.guides_dir = guides_dir
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._active_key: str | None = None

    @staticmethod
    def _normalize_class(hero_class: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", hero_class.strip().lower()).strip("_")
        return slug or "default"

    def _resolve_guide_path(self, hero_class: str) -> str | None:
        slug = self._normalize_class(hero_class)
        alias = self.CLASS_ALIASES.get(slug.replace("_", ""), slug)
        for candidate in (
            f"{slug}.md",
            f"{slug}.txt",
            f"{alias}.md",
            f"{alias}.txt",
            "default.md",
            "default.txt",
        ):
            path = os.path.join(self.guides_dir, candidate)
            if os.path.isfile(path):
                return path
        return None

    def get_guide(self, hero_class: str) -> dict[str, Any]:
        empty = {"buffs": [], "rotation": [], "ignore": [], "playbook": ""}
        path = self._resolve_guide_path(hero_class)
        if not path:
            return empty

        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return empty

        guide_name = os.path.basename(path)
        with self._lock:
            cached = self._cache.get(guide_name)
            if cached and cached[0] == mtime:
                if self._active_key != f"{hero_class}:{guide_name}":
                    self._active_key = f"{hero_class}:{guide_name}"
                    print(f"[Guide] Active: {guide_name} for class='{hero_class}'")
                return cached[1]

        try:
            with open(path, "r", encoding="utf-8") as f:
                parsed = parse_guide_markdown(f.read())
        except OSError:
            return empty

        with self._lock:
            self._cache[guide_name] = (mtime, parsed)
            self._active_key = f"{hero_class}:{guide_name}"
        print(
            f"[Guide] Loaded {guide_name} (class='{hero_class}'): "
            f"Buffs={[b['raw_name'] for b in parsed['buffs']]} | "
            f"Rotation={[r['raw_name'] for r in parsed['rotation']]} | "
            f"Ignore={parsed['ignore']}"
        )
        return parsed


GUIDES = GuideManager()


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


def write_frame(handle: Any, payload: dict[str, Any], lock: threading.Lock) -> None:
    """Thread-safe write of one 16-bit LE length-prefixed UTF-8 JSON frame."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > 0xFFFF:
        raise ValueError(f"Payload too large for 16-bit framing: {len(body)} bytes")
    frame = struct.pack("<H", len(body)) + body
    with lock:
        overlapped = pywintypes.OVERLAPPED()
        overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
        try:
            win32file.WriteFile(handle, frame, overlapped)
            wait_overlapped(handle, overlapped)
        finally:
            win32api.CloseHandle(overlapped.hEvent)


def _match_name(ab_name_lower: str, pattern_lower: str) -> bool:
    """Match exact name first, or substring when unambiguous."""
    if ab_name_lower == pattern_lower:
        return True
    return len(pattern_lower) >= 4 and pattern_lower in ab_name_lower


def _find_matching_rule(ab_name_lower: str, entries: list[dict[str, Any]]) -> tuple[int, dict[str, Any]] | None:
    for idx, entry in enumerate(entries):
        if _match_name(ab_name_lower, entry["name"]):
            return idx, entry
    return None


CASTER_KEYWORDS = (
    "lich", "shaman", "mage", "wizard", "sorcer", "necromanc",
    "priest", "warlock", "witch", "druid", "cleric", "magician", "illusionist",
)
RANGED_KEYWORDS = (
    "archer", "bowman", "crossbow", "ranger", "sniper", "marksman",
    "hunter", "sling", "javelin", "thrower", "sharpshooter",
)


def detect_enemy_kinds(enemies: list[dict[str, Any]]) -> set[str]:
    """Detect whether ranged or caster enemies are present via action() or name keywords."""
    kinds: set[str] = set()
    for enemy in enemies:
        act = str(enemy.get("action", "")).upper()
        if act == "SHOOT":
            kinds.add("ranged")
        elif act == "CAST":
            kinds.add("caster")
        name_lower = str(enemy.get("name", "")).lower()
        if any(kw in name_lower for kw in CASTER_KEYWORDS):
            kinds.add("caster")
        if any(kw in name_lower for kw in RANGED_KEYWORDS):
            kinds.add("ranged")
    return kinds


def rank_abilities_from_guide(
    abilities: list[dict[str, Any]],
    active_buffs: set[int],
    hp_pct: float,
    enemy_count: int,
    guide: dict[str, Any],
    last_cast: dict[int, float],
    recent_ability_ids: list[int],
    enemy_kinds: set[str] | None = None,
) -> tuple[list[dict[str, Any]], set[int], list[str]]:
    """Whitelist [Buffs] + [Rotation], filter [Ignore]/active_buffs/recast, and rank for LLM."""
    buffs = guide.get("buffs", [])
    rotation = guide.get("rotation", [])
    ignore = guide.get("ignore", [])
    now = time.monotonic()

    candidates: list[tuple[int, float, dict[str, Any]]] = []
    self_cast_ids: set[int] = set()
    buff_debug: list[str] = []

    for ab in abilities:
        ab_id = ab.get("id")
        name = str(ab.get("name", ""))
        name_lower = name.strip().lower()
        target_mode = ab.get("target_mode")

        if any(_match_name(name_lower, pat) for pat in ignore):
            continue

        last_ts = last_cast.get(ab_id)
        in_grace = last_ts is not None and (now - last_ts) < 1.5

        buff_match = _find_matching_rule(name_lower, buffs)
        if buff_match is not None:
            idx, rule = buff_match
            if ab_id in active_buffs:
                buff_debug.append(f"{name}({ab_id}):active")
                continue
            if not ab.get("ready"):
                buff_debug.append(f"{name}({ab_id}):not_ready")
                continue
            if in_grace:
                rem = 1.5 - (now - last_ts)
                buff_debug.append(f"{name}({ab_id}):grace({rem:.1f}s)")
                continue
            hp_below = rule.get("hp_below")
            if hp_below is not None and hp_pct >= float(hp_below):
                buff_debug.append(f"{name}({ab_id}):hp>={hp_below}")
                continue
            when_kind = rule.get("when")
            if when_kind and (enemy_kinds is None or when_kind not in enemy_kinds):
                buff_debug.append(f"{name}({ab_id}):no_{when_kind}")
                continue
            self_cast_ids.add(ab_id)
            score = 220 - idx * 5
            role = "buff"
            buff_debug.append(f"{name}({ab_id}):READY")
        else:
            if in_grace or not ab.get("ready"):
                continue
            rot_match = _find_matching_rule(name_lower, rotation)
            if rot_match is None:
                continue
            idx, rule = rot_match
            if enemy_count < int(rule.get("min_enemies", 1)):
                continue
            when_kind = rule.get("when")
            if when_kind and (enemy_kinds is None or when_kind not in enemy_kinds):
                continue
            score = 200 - idx * 10
            role = "combat"
            if target_mode in (2, 5):
                self_cast_ids.add(ab_id)

        if ab_id in recent_ability_ids:
            score -= 25 if recent_ability_ids[-1] == ab_id else 10

        regen_max = float(ab.get("regen_max", 0.0))
        candidates.append((
            score,
            regen_max,
            {
                "id": ab_id,
                "name": name,
                "role": role,
            },
        ))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [c[2] for c in candidates], self_cast_ids, buff_debug


def decide_loot(state: dict[str, Any]) -> dict[str, Any]:
    """Fast-rule smart looting: pick gold, quest, potions, runes, and rare+ items."""
    seq = state.get("seq", 0)
    items = state.get("items", [])

    for it in items:
        is_valuable = (
            it.get("gold")
            or it.get("quest")
            or it.get("potion") is not None
            or int(it.get("quality_rank", 1)) >= 3
            or str(it.get("category", "")).lower() == "rune"
        )
        if is_valuable:
            name = it.get("name", "Item")
            quality = it.get("quality", "normal")
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.5,
                "action": "pickup",
                "target_id": None,
                "ability_id": None,
                "item_id": it.get("id"),
                "self_cast": False,
                "reason": f"Loot {quality}: {name}"[:55],
            }

    return {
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


def query_ollama(
    url: str,
    model: str,
    state: dict[str, Any],
    guide: dict[str, Any],
    last_cast: dict[int, float],
    recent_ability_ids: list[int],
) -> dict[str, Any]:
    """Query Ollama /api/chat with ranked abilities and structured guide playbook."""
    hero = state.get("hero", {})
    abilities = state.get("abilities", [])
    active_buffs = {int(x) for x in state.get("active_buffs", []) if isinstance(x, int)}
    enemies = state.get("enemies", [])

    hp = float(hero.get("hp", 0))
    max_hp = max(1.0, float(hero.get("max_hp", 1)))
    hp_pct = round((hp / max_hp) * 100.0, 1)

    enemy_kinds = detect_enemy_kinds(enemies)
    ranked_abilities, self_cast_ids, buff_debug = rank_abilities_from_guide(
        abilities, active_buffs, hp_pct, len(enemies), guide, last_cast, recent_ability_ids, enemy_kinds
    )
    top_abilities = ranked_abilities[:3]
    compact_enemies = [
        {"id": e["id"], "hp": e.get("hp", 0), "dist": e.get("dist", 0)}
        for e in enemies[:3]
    ]

    compact_prompt = {
        "playbook": guide.get("playbook", "")[:220],
        "hp_pct": hp_pct,
        "abilities": top_abilities,
        "enemies": compact_enemies,
    }

    req_body = {
        "model": model,
        "stream": False,
        "keep_alive": "10m",
        "format": DECISION_SCHEMA,
        "options": {"temperature": 0.1, "num_predict": 90, "num_ctx": 1024},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(compact_prompt, ensure_ascii=False)},
        ],
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(req_body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    decision: dict[str, Any] = {}
    llm_ok = True
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw.get("message", {}).get("content", "{}")
        decision = json.loads(content)
        if not isinstance(decision, dict):
            decision = {}
    except (json.JSONDecodeError, ValueError):
        llm_ok = False

    ready_ids = {a["id"] for a in top_abilities}
    enemy_ids = {e["id"] for e in enemies}
    fallback_target = enemies[0]["id"] if enemies else None

    action = decision.get("action", "attack")
    target_id = decision.get("target_id")
    ability_id = decision.get("ability_id")
    reason = str(decision.get("reason", ""))[:30]

    if target_id not in enemy_ids:
        target_id = fallback_target

    if action == "cast_ability" and ability_id not in ready_ids:
        action = "attack" if target_id is not None else "hold"
        ability_id = None
        reason = reason or "Fallback attack"

    # Guard rail: small models ignore 'must pick buff'. Enforce deterministically.
    forced = ""
    if top_abilities and enemies:
        best = top_abilities[0]
        if best["role"] == "buff":
            if not (action == "cast_ability" and ability_id == best["id"]):
                forced = "force-buff"
            action, ability_id = "cast_ability", best["id"]
        elif action != "cast_ability":
            forced = "force-skill"
            action, ability_id = "cast_ability", best["id"]
        if target_id is None:
            target_id = fallback_target
    if forced:
        reason = forced
    elif not llm_ok:
        reason = reason or "llm-parse-fallback"

    if action == "attack" and target_id is None:
        action = "hold"

    self_cast = action == "cast_ability" and ability_id in self_cast_ids
    buffs_str = ", ".join(buff_debug) if buff_debug else "none"
    active_list = sorted(active_buffs)

    return {
        "type": "command",
        "seq": state.get("seq", 0),
        "ttl": 1.8,
        "action": action,
        "target_id": target_id,
        "ability_id": ability_id,
        "item_id": None,
        "self_cast": self_cast,
        "reason": reason or f"{action} -> {target_id}",
        "_debug": f"ab={len(ranked_abilities)}/{len(abilities)} en={len(enemies)} active={active_list} buffs=[{buffs_str}]",
    }


class BrainWorker:
    """Latest-state worker thread for COMBAT (fast buffs + Ollama rotation)."""

    def __init__(self, pipe_handle: Any, write_lock: threading.Lock, url: str, model: str) -> None:
        self.pipe = pipe_handle
        self.write_lock = write_lock
        self.url = url
        self.model = model
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = False
        self._latest_state: dict[str, Any] | None = None
        self._last_cast: dict[int, float] = {}
        self._recent_abilities: list[int] = []
        self._blocked_until: dict[int, float] = {}
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._latest_state = state
        self._event.set()

    def record_cast_result(self, msg: dict[str, Any]) -> None:
        ability_id = msg.get("ability_id")
        ok = msg.get("ok") is True
        err = msg.get("err")
        if ok and isinstance(ability_id, int):
            with self._lock:
                self._last_cast[ability_id] = time.monotonic()
            print(f"[Cast] OK ability={ability_id}")
        else:
            if isinstance(ability_id, int):
                with self._lock:
                    self._blocked_until[ability_id] = time.monotonic() + 3.0
            print(f"[Cast] FAIL ability={ability_id} err={err} (blocked 3s)")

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
                self._latest_state = None
                last_cast_snapshot = dict(self._last_cast)
                now_m = time.monotonic()
                blocked = {k for k, v in self._blocked_until.items() if v > now_m}

            if state is None:
                continue
            if blocked:
                state = dict(state)
                state["abilities"] = [
                    a for a in state.get("abilities", []) if a.get("id") not in blocked
                ]

            hero_class = str(state.get("hero", {}).get("class", "default"))
            guide = GUIDES.get_guide(hero_class)

            t0 = time.perf_counter()
            try:
                cmd = query_ollama(
                    self.url,
                    self.model,
                    state,
                    guide,
                    last_cast_snapshot,
                    self._recent_abilities,
                )
                if cmd["action"] == "cast_ability" and isinstance(cmd.get("ability_id"), int):
                    self._recent_abilities.append(cmd["ability_id"])
                    if len(self._recent_abilities) > 2:
                        self._recent_abilities.pop(0)

                debug_info = cmd.pop("_debug", "")
                elapsed_ms = (time.perf_counter() - t0) * 1000
                print(
                    f"[LLM {elapsed_ms:5.0f}ms] seq={cmd['seq']} ({debug_info}) | "
                    f"{cmd['action']} target={cmd['target_id']} "
                    f"ability={cmd['ability_id']} | {cmd['reason']}"
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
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
                    "reason": f"LLM fallback ({type(exc).__name__})",
                }
                print(f"[LLM err] {exc}", file=sys.stderr)

            try:
                write_frame(self.pipe, cmd, self.write_lock)
            except (EOFError, pywintypes.error):
                break


def handle_client(handle: Any, url: str, model: str) -> None:
    """Process incoming snapshots with fast-path standby/loot + async combat worker."""
    write_lock = threading.Lock()
    worker = BrainWorker(handle, write_lock, url, model)
    logged_class: str | None = None
    try:
        while True:
            msg = read_frame(handle)
            if msg is None:
                continue

            if msg.get("type") == "cast_result":
                worker.record_cast_result(msg)
                continue

            hero_class = str(msg.get("hero", {}).get("class", "default"))
            abilities = msg.get("abilities", [])
            if hero_class != logged_class and abilities:
                logged_class = hero_class
                summary = ", ".join(f"{a.get('id')}={a.get('name')}" for a in abilities)
                print(f"[Hero] class='{hero_class}' | Abilities ({len(abilities)}): {summary}")

            mode = msg.get("mode", "IDLE")
            enemies = msg.get("enemies", [])
            items = msg.get("items", [])
            seq = msg.get("seq", 0)

            if mode == "LOOT" and items:
                loot_cmd = decide_loot(msg)
                if loot_cmd["action"] == "pickup":
                    print(f"[LOOT] seq={seq} | {loot_cmd['reason']}")
                write_frame(handle, loot_cmd, write_lock)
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
                write_frame(handle, standby, write_lock)
                continue

            worker.submit(msg)
    finally:
        worker.stop()


def warmup_ollama(url: str, model: str) -> None:
    """Pre-load the Ollama model into memory before Sacred connects."""
    print(f"[sacred-ai-brain] Warming up {model} ...")
    t0 = time.perf_counter()
    req_body = {
        "model": model,
        "stream": False,
        "keep_alive": "10m",
        "format": "json",
        "options": {"num_predict": 1, "num_ctx": 1024},
        "messages": [{"role": "user", "content": "{}"}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(req_body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            resp.read()
        print(f"[sacred-ai-brain] Model ready ({(time.perf_counter() - t0):.1f}s).")
    except Exception as exc:
        print(f"[sacred-ai-brain] Warmup failed: {exc}", file=sys.stderr)


def run_server(url: str, model: str) -> None:
    """Run the Named Pipe server with automatic reconnect."""
    print(f"[sacred-ai-brain] Model={model} | Ollama={url}")
    warmup_ollama(url, model)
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
            handle_client(pipe, url, model)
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
    parser = argparse.ArgumentParser(description="Sacred AI Co-pilot Ollama Brain Server")
    parser.add_argument("--model", default="qwen2.5:1.5b-instruct", help="Ollama model name")
    parser.add_argument("--url", default="http://127.0.0.1:11434/api/chat", help="Ollama chat API URL")
    args = parser.parse_args()

    try:
        run_server(args.url, args.model)
    except KeyboardInterrupt:
        print("\n[sacred-ai-brain] Stopped.")
