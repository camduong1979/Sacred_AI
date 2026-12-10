"""Tactical Context, Feature Engineering, Engine Auto-Discovery, and Tier-1 Fast-Path."""

import math
import time
from typing import Any

from .guide import _default_kite_config, _default_loot_config, _default_potion_config

CASTER_KEYWORDS = (
    "lich", "shaman", "mage", "wizard", "sorcer", "necromanc",
    "priest", "warlock", "witch", "druid", "cleric", "magician", "illusionist",
)
RANGED_KEYWORDS = (
    "archer", "bowman", "crossbow", "ranger", "sniper", "marksman",
    "hunter", "sling", "javelin", "thrower", "sharpshooter",
)
RANGED_WEAPON_KEYWORDS = ("bow", "crossbow", "cannon", "sling", "longbow", "shortbow", "pistol")
RANGED_CLASSES = {"woodelf", "wood_elf", "battlemage", "battle_mage", "daemon", "dwarf"}

STANCES = ("AGGRESSIVE", "SAFE_KITE", "BUFF_BASIC", "BOSS_FOCUS")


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


class HeroVitalsTracker:
    """Tracks rolling HP percentage samples to compute HP drop rate (%/sec)."""

    def __init__(self, window_sec: float = 2.5, max_samples: int = 10) -> None:
        self.window_sec = window_sec
        self.max_samples = max_samples
        self._samples: list[tuple[float, float]] = []
        self.last_rate: float = 0.0

    def reset(self) -> None:
        self._samples.clear()
        self.last_rate = 0.0

    def record(self, hp_pct: float, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else now
        self._samples.append((ts, hp_pct))
        cutoff = ts - self.window_sec
        self._samples = [(t, v) for t, v in self._samples if t >= cutoff][-self.max_samples :]
        if len(self._samples) < 2:
            self.last_rate = 0.0
            return 0.0
        t0, hp0 = self._samples[0]
        dt = ts - t0
        if dt < 0.05:
            return self.last_rate
        drop = max(0.0, hp0 - hp_pct)
        self.last_rate = round(drop / dt, 1)
        return self.last_rate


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


def enrich_enemies(enemies: list[dict[str, Any]], aoe_radius: float = 180.0) -> list[dict[str, Any]]:
    """Annotate enemies with hp_pct, tactical tags, and AoE cluster count."""
    coords: list[tuple[float, float] | None] = []
    for e in enemies:
        ex, ey = e.get("x"), e.get("y")
        if isinstance(ex, (int, float)) and isinstance(ey, (int, float)):
            coords.append((float(ex), float(ey)))
        else:
            coords.append(None)

    enriched: list[dict[str, Any]] = []
    for idx, e in enumerate(enemies):
        hp = float(e.get("hp", 0.0))
        max_hp = float(e.get("max_hp", 0.0))
        hp_pct = round((hp / max_hp) * 100.0, 1) if max_hp > 0 else 100.0

        tags: list[str] = []
        if e.get("is_boss"):
            tags.append("boss")
        if e.get("is_champion"):
            tags.append("champion")

        act = str(e.get("action", "")).upper()
        name_lower = str(e.get("name", "")).lower()
        if act == "CAST" or any(kw in name_lower for kw in CASTER_KEYWORDS):
            tags.append("caster")
        elif act == "SHOOT" or any(kw in name_lower for kw in RANGED_KEYWORDS):
            tags.append("ranged")
        else:
            tags.append("melee")

        cluster = 1
        c_i = coords[idx]
        if c_i is not None:
            cluster = 0
            for c_j in coords:
                if c_j is None:
                    continue
                if math.hypot(c_i[0] - c_j[0], c_i[1] - c_j[1]) <= aoe_radius:
                    cluster += 1
            cluster = max(1, cluster)

        enriched.append({
            "id": e.get("id"),
            "name": str(e.get("name", "Enemy")),
            "action": act or "UNKNOWN",
            "hp": hp,
            "max_hp": max_hp,
            "hp_pct": hp_pct,
            "dist": float(e.get("dist", 0.0)),
            "tags": tags,
            "cluster": cluster,
        })
    return enriched


def _infer_ranged_kite(hero_class: str, equipment: dict[str, Any] | None) -> bool:
    cls_norm = hero_class.strip().lower().replace(" ", "_")
    if cls_norm in RANGED_CLASSES:
        return True
    if isinstance(equipment, dict):
        for slot in equipment.get("slots", []):
            if slot.get("slot") == 12:
                wname = str(slot.get("name", "")).lower()
                if any(kw in wname for kw in RANGED_WEAPON_KEYWORDS):
                    return True
    return False


def build_auto_discovered_guide(
    abilities: list[dict[str, Any]],
    hero_class: str = "default",
    equipment: dict[str, Any] | None = None,
    base_guide: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synthesize dynamic guide rules from engine ability metadata when no guide rules exist."""
    base = base_guide or {}
    ignore = list(base.get("ignore", []))
    buffs: list[dict[str, Any]] = []
    rotation: list[dict[str, Any]] = []

    for ab in abilities:
        name = str(ab.get("name", "")).strip()
        if not name:
            continue
        name_lower = name.lower()
        if any(_match_name(name_lower, pat) for pat in ignore):
            continue

        tmode = ab.get("target_mode")
        if tmode == 4:  # corpse-only skill
            continue

        regen_max = float(ab.get("regen_max", 0.0))
        level = int(ab.get("level", 1) or 1)
        has_damage = ab.get("has_damage")
        has_buff_mods = ab.get("has_buff_mods")
        desc = str(ab.get("desc", "") or ab.get("description", "")).lower()

        is_buff = False
        if tmode == 2:
            is_buff = True
        elif has_buff_mods is True and has_damage is False:
            is_buff = True
        elif tmode == 5 and has_damage is False:
            is_buff = True
        elif tmode == 5 and any(kw in desc for kw in ("shield", "deflect", "armor", "aura", "speed", "resist", "regeneration")):
            is_buff = True

        if is_buff:
            buffs.append({
                "name": name_lower,
                "raw_name": name,
                "min_enemies": 1,
                "hp_below": None,
                "when": None,
                "score": 180.0 if tmode == 2 else 160.0,
                "fast": True,
                "prepull": regen_max >= 6.0,
                "boss_only": False,
                "weapon_slot": None,
                "desc": str(ab.get("desc", "") or ab.get("description", ""))[:80],
            })
        else:
            is_aoe = tmode in (3, 5)
            is_combo = bool(ab.get("combo"))
            base_score = 150.0 if is_aoe else 130.0
            score = min(210.0, base_score + min(30.0, level * 2.0) + min(15.0, regen_max))
            rotation.append({
                "name": name_lower,
                "raw_name": name,
                "min_enemies": 2 if is_combo else 1,
                "hp_below": None,
                "when": None,
                "score": score,
                "fast": (not is_combo) and regen_max <= 2.5,
                "prepull": False,
                "boss_only": is_combo,
                "weapon_slot": None,
                "desc": str(ab.get("desc", "") or ab.get("description", ""))[:80],
            })

    kite_cfg = dict(base.get("kite") or _default_kite_config(False))
    if not kite_cfg.get("enabled") and _infer_ranged_kite(hero_class, equipment):
        kite_cfg["enabled"] = True

    return {
        "buffs": buffs,
        "rotation": rotation,
        "ignore": ignore,
        "playbook": base.get("playbook") or "Auto-discovered class playbook: maintain buffs, prioritize AoE on packs and burst on priority threats.",
        "kite": kite_cfg,
        "loot": base.get("loot") or _default_loot_config(),
        "potions": base.get("potions") or _default_potion_config(),
        "_auto_discovered": True,
    }


def rank_abilities_from_guide(
    abilities: list[dict[str, Any]],
    active_buffs: set[int],
    hp_pct: float,
    enemy_count: int,
    guide: dict[str, Any],
    last_cast: dict[int, float],
    recent_ability_ids: list[int],
    enemy_kinds: set[str] | None = None,
    pending_dispatch: dict[int, float] | None = None,
    stance: str = "AGGRESSIVE",
    has_boss: bool = False,
    auto_discover: bool | None = None,
    hero_class: str = "default",
    equipment: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], set[int], list[str]]:
    """Filter, score, and rank abilities. Buffs always take priority tier over combat skills."""
    effective_guide = guide
    no_rules = not guide.get("buffs") and not guide.get("rotation")
    if auto_discover is True or (auto_discover is None and no_rules and abilities):
        effective_guide = build_auto_discovered_guide(
            abilities, hero_class=hero_class, equipment=equipment, base_guide=guide
        )

    buffs = effective_guide.get("buffs", [])
    rotation = effective_guide.get("rotation", [])
    ignore = effective_guide.get("ignore", [])
    now = time.monotonic()

    candidates: list[tuple[int, float, float, dict[str, Any]]] = []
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
        pending_ts = pending_dispatch.get(ab_id) if pending_dispatch else None
        in_pending = pending_ts is not None and (now - pending_ts) < 0.8
        regen_max = float(ab.get("regen_max", 0.0))

        buff_match = _find_matching_rule(name_lower, buffs)
        if buff_match is not None:
            idx, rule = buff_match
            in_buff_grace = last_ts is not None and (now - last_ts) < 1.5
            if ab_id in active_buffs:
                buff_debug.append(f"{name}({ab_id}):active")
                continue
            if not ab.get("ready"):
                buff_debug.append(f"{name}({ab_id}):not_ready")
                continue
            if in_buff_grace or in_pending:
                rem = 1.5 - (now - last_ts) if in_buff_grace and last_ts is not None else 0.8 - (now - pending_ts)
                buff_debug.append(f"{name}({ab_id}):grace({max(0.0, rem):.1f}s)")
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
            score = float(rule["score"]) if rule.get("score") is not None else float(220 - idx * 5)
            if hp_below is not None:
                score += 25.0
            role = "buff"
            tier = 1
            is_fast = True
            weapon_slot = rule.get("weapon_slot")
            desc = rule.get("desc", "")
            buff_debug.append(f"{name}({ab_id}):READY")
        else:
            if stance == "BUFF_BASIC":
                continue
            rot_grace = max(0.45, min(1.5, regen_max * 0.70)) if regen_max > 0 else 0.6
            in_rot_grace = last_ts is not None and (now - last_ts) < rot_grace
            if ab_id in active_buffs or in_rot_grace or in_pending or not ab.get("ready"):
                continue
            rot_match = _find_matching_rule(name_lower, rotation)
            if rot_match is None:
                continue
            idx, rule = rot_match
            if rule.get("boss_only") and not (has_boss or stance == "BOSS_FOCUS"):
                continue
            min_en = int(rule.get("min_enemies", 1))
            if enemy_count < min_en:
                continue
            when_kind = rule.get("when")
            if when_kind and (enemy_kinds is None or when_kind not in enemy_kinds):
                continue
            score = float(rule["score"]) if rule.get("score") is not None else float(200 - idx * 10)
            if min_en >= 2 and enemy_count > min_en:
                score += 5.0 * min(4, enemy_count - min_en)
            if stance == "BOSS_FOCUS":
                if rule.get("boss_only"):
                    score += 25.0
                elif target_mode == 1:
                    score += 10.0
            role = "combat"
            tier = 0
            is_fast = bool(rule.get("fast"))
            weapon_slot = rule.get("weapon_slot")
            desc = rule.get("desc", "")
            if target_mode in (2, 5):
                self_cast_ids.add(ab_id)

        if not is_fast and ab_id in recent_ability_ids:
            score -= 25.0 if recent_ability_ids[-1] == ab_id else 10.0

        candidates.append((
            tier,
            score,
            regen_max,
            {
                "id": ab_id,
                "name": name,
                "role": role,
                "score": round(score, 1),
                "fast": is_fast,
                "aoe": target_mode in (3, 5) and role != "buff",
                "target_mode": target_mode,
                "regen_max": regen_max,
                "weapon_slot": weapon_slot,
                "desc": desc,
            },
        ))

    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [c[3] for c in candidates], self_cast_ids, buff_debug


def select_best_target(
    enriched_enemies: list[dict[str, Any]],
    ability: dict[str, Any] | None = None,
    stance: str = "AGGRESSIVE",
) -> dict[str, Any] | None:
    """Pick optimal tactical target based on AoE clusters, stance, and threat tags."""
    if not enriched_enemies:
        return None
    if ability and ability.get("aoe"):
        return max(
            enriched_enemies,
            key=lambda e: (e.get("cluster", 1), 1 if "boss" in e.get("tags", []) else 0, -e.get("dist", 0.0)),
        )
    if stance == "BOSS_FOCUS":
        return max(
            enriched_enemies,
            key=lambda e: (
                4 if "boss" in e["tags"] else 3 if "champion" in e["tags"] else 2 if "caster" in e["tags"] else 1 if "ranged" in e["tags"] else 0,
                -e.get("hp_pct", 100.0),
                -e.get("dist", 0.0),
            ),
        )
    # Default: focus nearby casters/ranged or low-HP finishers, else nearest
    priority_close = [
        e for e in enriched_enemies
        if e.get("dist", 9999.0) <= 260.0 and ("caster" in e["tags"] or "ranged" in e["tags"] or e.get("hp_pct", 100.0) <= 35.0)
    ]
    if priority_close:
        return max(
            priority_close,
            key=lambda e: (
                2 if "caster" in e["tags"] else 1 if "ranged" in e["tags"] else 0,
                1 if e.get("hp_pct", 100.0) <= 35.0 else 0,
                -e.get("dist", 0.0),
            ),
        )
    return enriched_enemies[0]


def try_idle_prepull_decision(
    state: dict[str, Any],
    guide: dict[str, Any],
    last_cast: dict[int, float],
    blocked: set[int],
    pending_dispatch: dict[int, float] | None = None,
) -> dict[str, Any] | None:
    """Cast prepull=true self-buffs while IDLE when player is not moving."""
    if state.get("mode") != "IDLE":
        return None
    hero = state.get("hero", {})
    if hero.get("player_moving") or str(hero.get("action", "")).lower() in ("ability", "busy"):
        return None
    buff_rules = guide.get("buffs", [])
    if not buff_rules:
        return None

    abilities = state.get("abilities", [])
    if blocked:
        abilities = [a for a in abilities if a.get("id") not in blocked]
    active_buffs = {int(x) for x in state.get("active_buffs", []) if isinstance(x, int)}
    hp = float(hero.get("hp", 0))
    max_hp = max(1.0, float(hero.get("max_hp", 1)))
    hp_pct = round((hp / max_hp) * 100.0, 1)
    now = time.monotonic()

    for ab in abilities:
        ab_id = ab.get("id")
        if ab_id in active_buffs or not ab.get("ready"):
            continue
        last_ts = last_cast.get(ab_id)
        pending_ts = pending_dispatch.get(ab_id) if pending_dispatch else None
        if (last_ts is not None and (now - last_ts) < 2.0) or (pending_ts is not None and (now - pending_ts) < 1.0):
            continue
        match = _find_matching_rule(str(ab.get("name", "")).strip().lower(), buff_rules)
        if match is None:
            continue
        _, rule = match
        if not rule.get("prepull"):
            continue
        hp_below = rule.get("hp_below")
        if hp_below is not None and hp_pct >= float(hp_below):
            continue
        if rule.get("when"):
            continue
        return {
            "type": "command",
            "seq": state.get("seq", 0),
            "ttl": 2.0,
            "action": "cast_ability",
            "target_id": None,
            "ability_id": ab_id,
            "item_id": None,
            "self_cast": True,
            "fast": True,
            "reason": f"prepull:{ab.get('name', ab_id)}"[:28],
        }
    return None


def try_fast_combat_decision(
    state: dict[str, Any],
    guide: dict[str, Any],
    last_cast: dict[int, float],
    blocked: set[int],
    recent_ability_ids: list[int],
    pending_dispatch: dict[int, float] | None = None,
    last_kite_ts: float = 0.0,
    last_potion_ts: dict[str, float] | None = None,
    last_weapon_switch_ts: float = 0.0,
    hp_drop_rate: float = 0.0,
    stance: str = "AGGRESSIVE",
    equipment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Dispatch <1ms Tier-1 command: Buff -> Multi-Potion -> Reflex Kite -> Fast Skill."""
    enemies = state.get("enemies", [])
    if not enemies:
        return None, ""

    hero = state.get("hero", {})
    if hero.get("kiting") is True:
        return None, ""
    if str(hero.get("action", "")).lower() in ("ability", "busy"):
        return None, ""

    abilities = state.get("abilities", [])
    if blocked:
        abilities = [a for a in abilities if a.get("id") not in blocked]
    active_buffs = {int(x) for x in state.get("active_buffs", []) if isinstance(x, int)}

    hp = float(hero.get("hp", 0))
    max_hp = max(1.0, float(hero.get("max_hp", 1)))
    hp_pct = round((hp / max_hp) * 100.0, 1)
    hero_class = str(hero.get("class", "default"))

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
        hero_class=hero_class,
        equipment=equipment,
    )

    now = time.monotonic()
    seq = state.get("seq", 0)
    buffs_str = ", ".join(buff_debug) if buff_debug else "none"

    # 1. Buff priority always goes first
    if ranked_abilities and ranked_abilities[0]["role"] == "buff":
        best = ranked_abilities[0]
        ab_id = best["id"]
        debug_str = (
            f"score={best['score']:.0f} ab={len(ranked_abilities)}/{len(abilities)} "
            f"en={len(enemies)} active={sorted(active_buffs)} buffs=[{buffs_str}]"
        )
        return {
            "type": "command",
            "seq": seq,
            "ttl": 2.4,
            "action": "cast_ability",
            "target_id": None,
            "ability_id": ab_id,
            "item_id": None,
            "self_cast": True,
            "fast": True,
            "reason": "fast-buff",
        }, debug_str

    # 2. Multi-potion (Antidote / Concentration)
    potions = hero.get("potions")
    potion_cfg = guide.get("potions") or _default_potion_config()
    lp = last_potion_ts or {}
    if isinstance(potions, dict):
        if (
            potion_cfg.get("antidote_enabled", True)
            and int(potions.get("antidote", 0)) > 0
            and int(hero.get("foreign_effects", 0)) > 0
            and hp_drop_rate >= 3.0
            and (now - lp.get("antidote", 0.0)) >= 6.0
        ):
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.2,
                "action": "drink_potion",
                "potion_kind": "antidote",
                "target_id": None,
                "ability_id": None,
                "item_id": None,
                "self_cast": True,
                "fast": True,
                "reason": "fast-antidote",
            }, f"hp_drop={hp_drop_rate:.1f}/s foreign={hero.get('foreign_effects', 0)}"

        min_conc_en = int(potion_cfg.get("concentration_min_enemies", 4))
        needs_conc = (potion_cfg.get("concentration_on_boss", True) and has_boss) or len(enemies) >= min_conc_en
        has_long_cd = any(not a.get("ready") and float(a.get("regen", 0.0)) >= 3.0 for a in abilities)
        if (
            int(potions.get("concentration", 0)) > 0
            and needs_conc
            and has_long_cd
            and (now - lp.get("concentration", 0.0)) >= 8.0
        ):
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.2,
                "action": "drink_potion",
                "potion_kind": "concentration",
                "target_id": None,
                "ability_id": None,
                "item_id": None,
                "self_cast": True,
                "fast": True,
                "reason": "fast-concentration",
            }, f"boss={has_boss} en={len(enemies)}"

    # 3. Reflex Kite
    kite_cfg = guide.get("kite") or _default_kite_config(False)
    if kite_cfg.get("enabled"):
        eff_min = float(kite_cfg.get("min_dist", 160.0))
        eff_hp_below = float(kite_cfg.get("hp_below", 70.0))
        kite_cd = float(kite_cfg.get("cooldown", 0.90))
        kite_dur = float(kite_cfg.get("duration", 0.45))
        if stance == "SAFE_KITE":
            eff_min += 30.0
            eff_hp_below = max(eff_hp_below, 95.0)
        elif stance == "AGGRESSIVE":
            eff_hp_below = min(eff_hp_below, 55.0)

        nearest_dist = float(enriched[0].get("dist", 9999.0))
        close_count = sum(1 for e in enriched if e.get("dist", 9999.0) < eff_min)
        cd_ok = (now - last_kite_ts) >= (kite_cd + kite_dur)
        pressured = hp_pct <= eff_hp_below or close_count >= 2 or hp_drop_rate >= 12.0 or stance == "SAFE_KITE"
        if cd_ok and nearest_dist < eff_min and pressured:
            kite_slot = kite_cfg.get("weapon_slot")
            cur_slot = hero.get("weapon_slot")
            if kite_slot and cur_slot and kite_slot != cur_slot and (now - last_weapon_switch_ts) >= 1.5:
                return {
                    "type": "command",
                    "seq": seq,
                    "ttl": 1.2,
                    "action": "use_weapon_slot",
                    "slot": int(kite_slot),
                    "target_id": None,
                    "ability_id": None,
                    "item_id": None,
                    "self_cast": True,
                    "fast": True,
                    "reason": f"kite-slot:{kite_slot}",
                }, f"dist={nearest_dist:.0f} slot={cur_slot}->{kite_slot}"
            return {
                "type": "command",
                "seq": seq,
                "ttl": 1.6,
                "action": "kite",
                "target_id": None,
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "fast": True,
                "reason": "fast-kite",
            }, f"dist={nearest_dist:.0f}<{eff_min:.0f} hp={hp_pct:.0f}% close={close_count}"

    # 4. Fast rotation skill
    if not ranked_abilities:
        return None, ""

    best = ranked_abilities[0]
    if not best.get("fast"):
        return None, ""

    req_slot = best.get("weapon_slot")
    cur_slot = hero.get("weapon_slot")
    if req_slot and cur_slot and req_slot != cur_slot and (now - last_weapon_switch_ts) >= 1.5:
        return {
            "type": "command",
            "seq": seq,
            "ttl": 1.2,
            "action": "use_weapon_slot",
            "slot": int(req_slot),
            "target_id": None,
            "ability_id": None,
            "item_id": None,
            "self_cast": True,
            "fast": True,
            "reason": f"slot:{req_slot}",
        }, f"ab={best['name']} slot={cur_slot}->{req_slot}"

    ab_id = best["id"]
    self_cast = ab_id in self_cast_ids
    target = None if self_cast else select_best_target(enriched, ability=best, stance=stance)
    target_id = None if target is None else target["id"]
    reason = f"fast:{best['name']}"[:28]
    debug_str = (
        f"score={best['score']:.0f} ab={len(ranked_abilities)}/{len(abilities)} "
        f"en={len(enemies)} active={sorted(active_buffs)} buffs=[{buffs_str}]"
    )
    return {
        "type": "command",
        "seq": seq,
        "ttl": 1.8,
        "action": "cast_ability",
        "target_id": target_id,
        "ability_id": ab_id,
        "item_id": None,
        "self_cast": self_cast,
        "fast": True,
        "reason": reason,
    }, debug_str


def _item_usable_by_hero(item: dict[str, Any], hero_class: str) -> bool:
    classes = item.get("classes")
    if not classes:
        return True
    cls_norm = hero_class.strip().lower().replace("_", "")
    return any(str(c).strip().lower().replace("_", "") == cls_norm for c in classes)


def classify_loot(
    state: dict[str, Any],
    guide: dict[str, Any] | None = None,
    equipment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Split LOOT into Tier-1 instant pickup command or Tier-2 candidates for LLM/gear check."""
    seq = state.get("seq", 0)
    items = state.get("items", [])
    hero_class = str(state.get("hero", {}).get("class", "default"))
    loot_cfg = (guide or {}).get("loot") or _default_loot_config()

    min_quality = int(loot_cfg.get("min_quality", 3))
    keep_cats = set(loot_cfg.get("keep_categories", []))
    keep_kws = [k.lower() for k in loot_cfg.get("keep_keywords", [])]
    ignore_kws = [k.lower() for k in loot_cfg.get("ignore_keywords", [])]
    equip_upgrade = bool(loot_cfg.get("equip_upgrade", True))
    has_loot_text = bool(str(loot_cfg.get("text", "")).strip())

    equipped_ranks: dict[int, int] = {}
    if isinstance(equipment, dict):
        for slot_entry in equipment.get("slots", []):
            s_id = slot_entry.get("slot")
            if isinstance(s_id, int):
                equipped_ranks[s_id] = int(slot_entry.get("quality_rank", 1))

    tier2_candidates: list[dict[str, Any]] = []
    for it in items:
        name = str(it.get("name", "Item"))
        name_lower = name.lower()
        cat = str(it.get("category", "")).lower()
        q_rank = int(it.get("quality_rank", 1))
        quality = str(it.get("quality", "normal"))

        if ignore_kws and any(kw in name_lower for kw in ignore_kws):
            continue

        is_instant = (
            bool(it.get("gold"))
            or bool(it.get("quest"))
            or it.get("potion") is not None
            or cat == "rune"
            or q_rank >= min_quality
            or (cat in keep_cats)
            or any(kw in name_lower for kw in keep_kws)
        )
        if is_instant:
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
            }, []

        if not _item_usable_by_hero(it, hero_class):
            continue

        eq_slot = it.get("equip_slot")
        is_upgrade = False
        if equip_upgrade and isinstance(eq_slot, int):
            cur_rank = equipped_ranks.get(eq_slot)
            if cur_rank is None or q_rank > cur_rank:
                is_upgrade = True

        if is_upgrade or (q_rank >= 2 and has_loot_text):
            enriched_item = dict(it)
            enriched_item["_is_upgrade"] = is_upgrade
            enriched_item["_equipped_rank"] = equipped_ranks.get(eq_slot) if isinstance(eq_slot, int) else None
            tier2_candidates.append(enriched_item)

    return None, tier2_candidates


def decide_loot(
    state: dict[str, Any],
    guide: dict[str, Any] | None = None,
    equipment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic loot command (Tier-1 instant rules + gear-upgrade fallback)."""
    seq = state.get("seq", 0)
    items = state.get("items", [])
    fast_cmd, tier2 = classify_loot(state, guide=guide, equipment=equipment)
    if fast_cmd is not None:
        return fast_cmd
    for it in tier2:
        if it.get("_is_upgrade"):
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
                "reason": f"Upgrade {quality}: {name}"[:55],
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
