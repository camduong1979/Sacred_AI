"""Multi-backend Local LLM client (Ollama, OpenAI-compatible, --no-llm) & Auto-Guide synthesizer."""

import json
import urllib.error
import urllib.request
from typing import Any

from .guide import _default_kite_config, _default_loot_config
from .tactical_context import (
    build_auto_discovered_guide,
    detect_enemy_kinds,
    enrich_enemies,
    rank_abilities_from_guide,
    select_best_target,
)

DEFAULT_MODEL = "qwen2.5:1.5b-instruct"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_OPENAI_URL = "http://127.0.0.1:8080/v1/chat/completions"

SYSTEM_PROMPT = (
    "Fast tactical combat AI for Sacred Gold. Return JSON only.\n"
    "Rules:\n"
    "1. action: 'cast_ability', 'attack', 'kite', or 'hold'.\n"
    "2. If 'abilities' has any item with role='buff', you MUST pick 'cast_ability' for it.\n"
    "3. Use 'kite' when kite_min_dist > 0, nearest_dist < kite_min_dist, and pressured/low HP.\n"
    "4. Pick 'cast_ability' for AoE on clusters or burst on caster/ranged/boss; 'attack' to save skills or finish weak foes.\n"
    "5. Pick target_id from 'enemies' (prefer caster/ranged/boss or dense cluster for AoE).\n"
    "6. Write 'reason' in brief ASCII English (max 24 chars)."
)

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["cast_ability", "attack", "kite", "hold"]},
        "target_id": {"type": ["integer", "null"]},
        "ability_id": {"type": ["integer", "null"]},
        "reason": {"type": "string", "pattern": "^[A-Za-z0-9 ,.:>+\\-/()]{1,28}$"},
    },
    "required": ["action", "target_id", "ability_id", "reason"],
    "additionalProperties": False,
}

LOOT_SYSTEM_PROMPT = (
    "Smart looting AI for Sacred Gold. Return JSON only.\n"
    "Pick 'pickup' with item_id ONLY if an item is an equipment upgrade (_is_upgrade=true) or matches loot_guide.\n"
    "Otherwise return action='hold', item_id=null.\n"
    "Write 'reason' in brief ASCII English (max 24 chars)."
)

LOOT_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["pickup", "hold"]},
        "item_id": {"type": ["integer", "null"]},
        "reason": {"type": "string", "pattern": "^[A-Za-z0-9 ,.:>+\\-/()]{1,28}$"},
    },
    "required": ["action", "item_id", "reason"],
    "additionalProperties": False,
}

AUTO_GUIDE_SYSTEM_PROMPT = (
    "Build Guide generator for Sacred Gold. Return JSON only.\n"
    "Classify the provided abilities into buffs, rotation, kite_enabled, and a concise 1-sentence playbook."
)

AUTO_GUIDE_SCHEMA = {
    "type": "object",
    "properties": {
        "buffs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "prepull": {"type": "boolean"},
                    "when": {"type": ["string", "null"], "enum": ["caster", "ranged", None]},
                },
                "required": ["name", "prepull", "when"],
                "additionalProperties": False,
            },
        },
        "rotation": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "score": {"type": "integer"},
                    "fast": {"type": "boolean"},
                    "min_enemies": {"type": "integer"},
                },
                "required": ["name", "score", "fast", "min_enemies"],
                "additionalProperties": False,
            },
        },
        "kite_enabled": {"type": "boolean"},
        "playbook": {"type": "string"},
    },
    "required": ["buffs", "rotation", "kite_enabled", "playbook"],
    "additionalProperties": False,
}


def default_url_for_backend(backend: str) -> str:
    if backend == "openai":
        return DEFAULT_OPENAI_URL
    return DEFAULT_OLLAMA_URL


class LLMClient:
    """Unified Local AI client supporting Ollama, OpenAI-compatible endpoints, and --no-llm rule mode."""

    def __init__(
        self,
        backend: str = "ollama",
        url: str | None = None,
        model: str = DEFAULT_MODEL,
        timeout: float = 15.0,
    ) -> None:
        self.backend = backend.strip().lower()
        self.url = url or default_url_for_backend(self.backend)
        self.model = model
        self.timeout = timeout

    def warmup(self) -> None:
        if self.backend == "none":
            print("[sacred-ai-brain] Pure Rule mode (--no-llm) active.")
            return
        print(f"[sacred-ai-brain] Warming up {self.model} via {self.backend} ...")
        try:
            if self.backend == "openai":
                body = {
                    "model": self.model,
                    "temperature": 0.1,
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "{}"}],
                }
            else:
                body = {
                    "model": self.model,
                    "stream": False,
                    "keep_alive": "10m",
                    "format": "json",
                    "options": {"num_predict": 1, "num_ctx": 1024},
                    "messages": [{"role": "user", "content": "{}"}],
                }
            self._post_json(body, timeout=60.0)
            print("[sacred-ai-brain] Model ready.")
        except Exception as exc:
            print(f"[sacred-ai-brain] Warmup failed: {exc}")

    def _post_json(self, body: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def chat_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any],
        schema: dict[str, Any],
        max_tokens: int = 90,
        num_ctx: int = 1280,
    ) -> dict[str, Any]:
        """Execute structured JSON chat completion against Ollama or OpenAI-compatible endpoint."""
        if self.backend == "none":
            return {}
        user_content = json.dumps(user_payload, ensure_ascii=False)
        if self.backend == "openai":
            body: dict[str, Any] = {
                "model": self.model,
                "temperature": 0.1,
                "max_tokens": max_tokens,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "sacred_decision",
                        "strict": True,
                        "schema": schema,
                    },
                },
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            }
            try:
                raw = self._post_json(body)
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    raise
                body["response_format"] = {"type": "json_object"}
                raw = self._post_json(body)
            content = (
                raw.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "{}")
            )
        else:
            body = {
                "model": self.model,
                "stream": False,
                "keep_alive": "10m",
                "format": schema,
                "options": {"temperature": 0.1, "num_predict": max_tokens, "num_ctx": num_ctx},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            }
            raw = self._post_json(body)
            content = raw.get("message", {}).get("content", "{}")

        parsed = json.loads(content)
        return parsed if isinstance(parsed, dict) else {}

    def query_combat(
        self,
        state: dict[str, Any],
        guide: dict[str, Any],
        last_cast: dict[int, float],
        recent_ability_ids: list[int],
        pending_dispatch: dict[int, float] | None = None,
        stance: str = "AGGRESSIVE",
        hp_drop_rate: float = 0.0,
        equipment: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Choose combat action via LLM (without force-skill) or Smart Rule fallback."""
        hero = state.get("hero", {})
        abilities = state.get("abilities", [])
        active_buffs = {int(x) for x in state.get("active_buffs", []) if isinstance(x, int)}
        enemies = state.get("enemies", [])

        hp = float(hero.get("hp", 0))
        max_hp = max(1.0, float(hero.get("max_hp", 1)))
        hp_pct = round((hp / max_hp) * 100.0, 1)

        enriched = enrich_enemies(enemies)
        has_boss = any("boss" in e["tags"] or "champion" in e["tags"] for e in enriched)
        enemy_kinds = detect_enemy_kinds(enemies)

        ranked_abilities, self_cast_ids, buff_debug = rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=active_buffs,
            hp_pct=hp_pct,
            enemy_count=len(enemies),
            guide=guide,
            last_cast=last_cast,
            recent_ability_ids=recent_ability_ids,
            enemy_kinds=enemy_kinds,
            pending_dispatch=pending_dispatch,
            stance=stance,
            has_boss=has_boss,
            hero_class=str(hero.get("class", "default")),
            equipment=equipment,
        )

        kite_cfg = guide.get("kite") or _default_kite_config(False)
        kite_enabled = bool(kite_cfg.get("enabled"))
        kite_min_dist = float(kite_cfg.get("min_dist", 160.0)) if kite_enabled else 0.0
        nearest_dist = enriched[0]["dist"] if enriched else None

        if self.backend == "none":
            return _build_rule_combat_command(
                state=state,
                enriched=enriched,
                ranked_abilities=ranked_abilities,
                self_cast_ids=self_cast_ids,
                buff_debug=buff_debug,
                active_buffs=active_buffs,
                stance=stance,
                kite_enabled=kite_enabled,
                kite_min_dist=kite_min_dist,
                hp_pct=hp_pct,
                hp_drop_rate=hp_drop_rate,
            )

        top_abilities = ranked_abilities[:4]
        prompt_abilities = [
            {
                "id": a["id"],
                "name": a["name"],
                "role": a["role"],
                "score": a["score"],
                "aoe": a.get("aoe", False),
                **({"desc": a["desc"]} if a.get("desc") else {}),
            }
            for a in top_abilities
        ]
        prompt_enemies = [
            {
                "id": e["id"],
                "name": e["name"],
                "tags": e["tags"],
                "action": e["action"],
                "hp_pct": e["hp_pct"],
                "dist": e["dist"],
                "cluster": e["cluster"],
            }
            for e in enriched[:4]
        ]

        compact_prompt = {
            "playbook": guide.get("playbook", "")[:220],
            "stance": stance,
            "hp_pct": hp_pct,
            "hp_drop_rate": hp_drop_rate,
            "nearest_dist": nearest_dist,
            "kite_min_dist": kite_min_dist,
            "abilities": prompt_abilities,
            "enemies": prompt_enemies,
        }

        decision: dict[str, Any] = {}
        llm_ok = True
        try:
            decision = self.chat_json(SYSTEM_PROMPT, compact_prompt, DECISION_SCHEMA)
        except (json.JSONDecodeError, ValueError):
            llm_ok = False

        return _validate_combat_decision(
            decision=decision,
            llm_ok=llm_ok,
            state=state,
            enriched=enriched,
            top_abilities=top_abilities,
            ranked_count=len(ranked_abilities),
            total_abilities=len(abilities),
            self_cast_ids=self_cast_ids,
            buff_debug=buff_debug,
            active_buffs=active_buffs,
            kite_enabled=kite_enabled,
            stance=stance,
        )

    def query_loot(
        self,
        state: dict[str, Any],
        candidates: list[dict[str, Any]],
        guide: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Evaluate Tier-2 magic/normal loot candidates against guide and equipment."""
        seq = state.get("seq", 0)
        if not candidates:
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.0,
                "action": "hold",
                "target_id": None,
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "reason": "Skip low-value items",
            }

        if self.backend == "none":
            for it in candidates:
                if it.get("_is_upgrade"):
                    return {
                        "type": "command",
                        "seq": seq,
                        "ttl": 1.5,
                        "action": "pickup",
                        "target_id": None,
                        "ability_id": None,
                        "item_id": it.get("id"),
                        "self_cast": False,
                        "reason": f"rule-up:{it.get('name', 'Item')}"[:28],
                    }
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.2,
                "action": "hold",
                "target_id": None,
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "reason": f"rule-skip:{len(candidates)}",
            }

        loot_cfg = (guide or {}).get("loot") or _default_loot_config()
        loot_guide = str(loot_cfg.get("text") or (guide or {}).get("playbook", ""))[:200]
        prompt_items = [
            {
                "id": it.get("id"),
                "name": it.get("name", "Item"),
                "category": it.get("category", "unknown"),
                "quality": it.get("quality", "normal"),
                "quality_rank": it.get("quality_rank", 1),
                "_is_upgrade": bool(it.get("_is_upgrade")),
                "dist": it.get("dist", 0),
            }
            for it in candidates[:6]
        ]

        decision: dict[str, Any] = {}
        try:
            decision = self.chat_json(
                LOOT_SYSTEM_PROMPT,
                {"loot_guide": loot_guide, "items": prompt_items},
                LOOT_DECISION_SCHEMA,
                max_tokens=64,
                num_ctx=1024,
            )
        except Exception:
            decision = {}

        valid_ids = {it.get("id"): it for it in candidates}
        action = decision.get("action", "hold")
        item_id = decision.get("item_id")
        reason = str(decision.get("reason", ""))[:28]

        if action == "pickup" and item_id in valid_ids:
            it = valid_ids[item_id]
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.8,
                "action": "pickup",
                "target_id": None,
                "ability_id": None,
                "item_id": item_id,
                "self_cast": False,
                "reason": reason or f"Loot {it.get('name', 'Item')}"[:28],
            }

        return {
            "type": "command",
            "seq": seq,
            "ttl": 1.2,
            "action": "hold",
            "target_id": None,
            "ability_id": None,
            "item_id": None,
            "self_cast": False,
            "reason": reason or f"Skip {len(candidates)} item(s)",
        }

    def synthesize_auto_guide_markdown(
        self,
        hero_class: str,
        catalog: list[dict[str, Any]],
        equipment: dict[str, Any] | None = None,
    ) -> str:
        """Build a Markdown guide for an unconfigured class via LLM or Engine Auto-Discovery."""
        fallback = build_auto_discovered_guide(catalog, hero_class=hero_class, equipment=equipment)
        buffs = fallback["buffs"]
        rotation = fallback["rotation"]
        kite_enabled = bool(fallback["kite"].get("enabled"))
        playbook = fallback["playbook"]

        if self.backend != "none" and catalog:
            compact_catalog = [
                {
                    "name": ab.get("name"),
                    "kind": ab.get("kind"),
                    "target_mode": ab.get("target_mode"),
                    "regen_max": ab.get("regen_max"),
                    "desc": str(ab.get("description", ab.get("desc", "")))[:120],
                }
                for ab in catalog[:16]
            ]
            try:
                res = self.chat_json(
                    AUTO_GUIDE_SYSTEM_PROMPT,
                    {"hero_class": hero_class, "abilities": compact_catalog},
                    AUTO_GUIDE_SCHEMA,
                    max_tokens=280,
                    num_ctx=1536,
                )
                valid_names = {str(a.get("name", "")).strip().lower(): str(a.get("name", "")).strip() for a in catalog}
                if isinstance(res.get("buffs"), list) and isinstance(res.get("rotation"), list):
                    llm_buffs = []
                    for b in res["buffs"]:
                        bname = str(b.get("name", "")).strip()
                        if bname.lower() in valid_names:
                            llm_buffs.append({
                                "raw_name": valid_names[bname.lower()],
                                "prepull": bool(b.get("prepull")),
                                "when": b.get("when") if b.get("when") in ("caster", "ranged") else None,
                            })
                    llm_rot = []
                    for r in res["rotation"]:
                        rname = str(r.get("name", "")).strip()
                        if rname.lower() in valid_names:
                            llm_rot.append({
                                "raw_name": valid_names[rname.lower()],
                                "score": max(60, min(250, int(r.get("score", 140)))),
                                "fast": bool(r.get("fast", False)),
                                "min_enemies": max(1, min(6, int(r.get("min_enemies", 1)))),
                            })
                    if llm_buffs or llm_rot:
                        buffs = llm_buffs
                        rotation = llm_rot
                        kite_enabled = bool(res.get("kite_enabled", kite_enabled))
                        if res.get("playbook"):
                            playbook = str(res["playbook"])[:320]
            except Exception:
                pass

        lines = [f"# {hero_class} (Auto-Synthesized Guide)", "", "## [Buffs]"]
        for b in buffs:
            parts = [f"- {b['raw_name']}"]
            if b.get("prepull"):
                parts.append("prepull=true")
            if b.get("when"):
                parts.append(f"when={b['when']}")
            lines.append(" | ".join(parts))

        lines.extend(["", "## [Rotation]"])
        for idx, r in enumerate(rotation, start=1):
            parts = [f"{idx}. {r['raw_name']}"]
            if r.get("score") is not None:
                parts.append(f"score={int(r['score'])}")
            if r.get("fast"):
                parts.append("fast=true")
            if int(r.get("min_enemies", 1)) > 1:
                parts.append(f"min_enemies={int(r['min_enemies'])}")
            lines.append(" | ".join(parts))

        lines.extend([
            "",
            "## [Kite]",
            f"- enabled={'true' if kite_enabled else 'false'} | min_dist=160 | step=150 | duration=0.45 | cooldown=0.90",
            "",
            "## [Loot]",
            "- min_quality=3 | equip_upgrade=true",
            "",
            "## [Ignore]",
            "- Combo 1",
            "",
            "## [Playbook]",
            playbook,
        ])
        return "\n".join(lines) + "\n"


def _build_rule_combat_command(
    state: dict[str, Any],
    enriched: list[dict[str, Any]],
    ranked_abilities: list[dict[str, Any]],
    self_cast_ids: set[int],
    buff_debug: list[str],
    active_buffs: set[int],
    stance: str,
    kite_enabled: bool,
    kite_min_dist: float,
    hp_pct: float,
    hp_drop_rate: float,
) -> dict[str, Any]:
    seq = state.get("seq", 0)
    buffs_str = ", ".join(buff_debug) if buff_debug else "none"
    active_list = sorted(active_buffs)
    debug = f"ab={len(ranked_abilities)}/{len(state.get('abilities', []))} en={len(enriched)} active={active_list} buffs=[{buffs_str}]"

    if not enriched:
        return {
            "type": "command",
            "seq": seq,
            "ttl": 1.0,
            "action": "hold",
            "target_id": None,
            "ability_id": None,
            "item_id": None,
            "self_cast": False,
            "fast": False,
            "reason": "rule-hold",
            "_debug": debug,
        }

    if kite_enabled and enriched[0]["dist"] < kite_min_dist and (hp_pct <= 70.0 or hp_drop_rate >= 10.0 or stance == "SAFE_KITE"):
        return {
            "type": "command",
            "seq": seq,
            "ttl": 1.6,
            "action": "kite",
            "target_id": None,
            "ability_id": None,
            "item_id": None,
            "self_cast": False,
            "fast": False,
            "reason": "rule-kite",
            "_debug": debug,
        }

    if ranked_abilities:
        best = ranked_abilities[0]
        ab_id = best["id"]
        self_cast = ab_id in self_cast_ids
        target = None if self_cast else select_best_target(enriched, ability=best, stance=stance)
        return {
            "type": "command",
            "seq": seq,
            "ttl": 1.8,
            "action": "cast_ability",
            "target_id": None if target is None else target["id"],
            "ability_id": ab_id,
            "item_id": None,
            "self_cast": self_cast,
            "fast": False,
            "reason": f"rule:{best['name']}"[:28],
            "_debug": debug,
        }

    target = select_best_target(enriched, ability=None, stance=stance)
    return {
        "type": "command",
        "seq": seq,
        "ttl": 1.8,
        "action": "attack" if target else "hold",
        "target_id": None if target is None else target["id"],
        "ability_id": None,
        "item_id": None,
        "self_cast": False,
        "fast": False,
        "reason": f"rule-atk:{target['id']}"[:28] if target else "rule-hold",
        "_debug": debug,
    }


def _validate_combat_decision(
    decision: dict[str, Any],
    llm_ok: bool,
    state: dict[str, Any],
    enriched: list[dict[str, Any]],
    top_abilities: list[dict[str, Any]],
    ranked_count: int,
    total_abilities: int,
    self_cast_ids: set[int],
    buff_debug: list[str],
    active_buffs: set[int],
    kite_enabled: bool,
    stance: str,
) -> dict[str, Any]:
    ready_ids = {a["id"] for a in top_abilities}
    enemy_ids = {e["id"] for e in enriched}
    fallback_enemy = select_best_target(enriched, ability=None, stance=stance)
    fallback_target = fallback_enemy["id"] if fallback_enemy else None

    action = decision.get("action", "attack")
    target_id = decision.get("target_id")
    ability_id = decision.get("ability_id")
    reason = str(decision.get("reason", ""))[:28]

    if action not in ("cast_ability", "attack", "kite", "hold"):
        action = "attack" if fallback_target is not None else "hold"

    if action == "kite" and not kite_enabled:
        action = "attack" if fallback_target is not None else "hold"

    if action == "cast_ability" and ability_id not in ready_ids:
        action = "attack" if fallback_target is not None else "hold"
        ability_id = None
        reason = reason or "Fallback attack"

    # Guard rail ONLY for mandatory buffs (never force-skill over valid LLM choices)
    if top_abilities and enriched and top_abilities[0]["role"] == "buff":
        best_buff = top_abilities[0]
        if not (action == "cast_ability" and ability_id == best_buff["id"]):
            action = "cast_ability"
            ability_id = best_buff["id"]
            reason = "force-buff"

    if not llm_ok and not reason:
        reason = "llm-parse-fallback"

    self_cast = action == "cast_ability" and ability_id in self_cast_ids
    if action in ("kite", "hold") or self_cast:
        target_id = None
    elif target_id not in enemy_ids:
        target_id = fallback_target

    if action == "attack" and target_id is None:
        action = "hold"
    if action != "cast_ability":
        ability_id = None

    buffs_str = ", ".join(buff_debug) if buff_debug else "none"
    active_list = sorted(active_buffs)

    return {
        "type": "command",
        "seq": state.get("seq", 0),
        "ttl": 2.4 if self_cast else (1.6 if action == "kite" else 1.8),
        "action": action,
        "target_id": target_id,
        "ability_id": ability_id,
        "item_id": None,
        "self_cast": self_cast,
        "fast": False,
        "reason": reason or f"{action} -> {target_id}",
        "_debug": f"ab={ranked_count}/{total_abilities} en={len(enriched)} active={active_list} buffs=[{buffs_str}]",
    }


def query_ollama(
    url: str,
    model: str,
    state: dict[str, Any],
    guide: dict[str, Any],
    last_cast: dict[int, float],
    recent_ability_ids: list[int],
    pending_dispatch: dict[int, float] | None = None,
    stance: str = "AGGRESSIVE",
    hp_drop_rate: float = 0.0,
    equipment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Backward-compatible helper delegating to LLMClient(backend='ollama')."""
    client = LLMClient(backend="ollama", url=url, model=model)
    return client.query_combat(
        state=state,
        guide=guide,
        last_cast=last_cast,
        recent_ability_ids=recent_ability_ids,
        pending_dispatch=pending_dispatch,
        stance=stance,
        hp_drop_rate=hp_drop_rate,
        equipment=equipment,
    )
