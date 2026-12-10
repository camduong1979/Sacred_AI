"""Structured Markdown Build Guide parser and hot-reload GuideManager."""

import os
import re
import threading
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDES_DIR = os.path.join(BASE_DIR, "guides")


def _parse_bool(val: str) -> bool | None:
    v = val.strip().lower()
    if v in ("true", "1", "yes", "on"):
        return True
    if v in ("false", "0", "no", "off"):
        return False
    return None


def _default_kite_config(enabled: bool = False) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "min_dist": 160.0,
        "step_dist": 150.0,
        "duration": 0.45,
        "cooldown": 0.90,
    }


def _default_loot_config() -> dict[str, Any]:
    return {
        "min_quality": 3,
        "keep_categories": [],
        "keep_keywords": [],
        "ignore_keywords": [],
        "equip_upgrade": True,
        "text": "",
    }


def _default_potion_config() -> dict[str, Any]:
    return {
        "concentration_on_boss": True,
        "concentration_min_enemies": 4,
        "antidote_enabled": True,
    }


def _parse_csv_list(val: str) -> list[str]:
    return [part.strip().lower() for part in val.split(",") if part.strip()]


def _parse_entry_line(line: str) -> dict[str, Any] | None:
    """Parse '- Name | score=140 | fast=true | min_enemies=2 | hp_below=65 | when=caster'."""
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
        "score": None,
        "fast": False,
        "prepull": False,
        "boss_only": False,
        "weapon_slot": None,
        "desc": "",
    }
    for param in parts[1:]:
        m = re.match(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$", param.strip())
        if not m:
            continue
        k = m.group(1).strip().lower()
        raw_v = m.group(2).strip()
        v = raw_v.lower()
        if k in ("desc", "description"):
            entry["desc"] = raw_v[:100]
            continue
        if k == "when":
            if v in ("caster", "ranged"):
                entry["when"] = v
            continue
        if k in ("fast", "spam"):
            b = _parse_bool(v)
            if b is not None:
                entry["fast"] = b
            continue
        if k in ("prepull", "pre_pull", "idle"):
            b = _parse_bool(v)
            if b is not None:
                entry["prepull"] = b
            continue
        if k in ("boss_only", "boss"):
            b = _parse_bool(v)
            if b is not None:
                entry["boss_only"] = b
            continue
        num_match = re.search(r"[\d.]+", v)
        if not num_match:
            continue
        val = float(num_match.group(0))
        if k in ("min_enemies", "enemies"):
            entry["min_enemies"] = max(1, int(val))
        elif k in ("hp_below", "hp"):
            entry["hp_below"] = val
        elif k in ("score", "priority"):
            entry["score"] = val
        elif k in ("weapon_slot", "slot"):
            slot_num = int(val)
            if 1 <= slot_num <= 5:
                entry["weapon_slot"] = slot_num
    return entry


def _parse_kite_line(line: str, kite_cfg: dict[str, Any]) -> bool:
    """Parse kite settings from '- enabled=true | min_dist=160 | step=150 | duration=0.45 | cooldown=0.90'."""
    cleaned = re.sub(r"^(?:[-*]|\d+\.)\s*", "", line.strip())
    if not cleaned:
        return False
    explicit_enabled = False
    for param in cleaned.split("|"):
        m = re.match(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$", param.strip())
        if not m:
            continue
        k = m.group(1).strip().lower()
        v = m.group(2).strip().lower()
        if k in ("enabled", "enable", "kite"):
            b = _parse_bool(v)
            if b is not None:
                kite_cfg["enabled"] = b
                explicit_enabled = True
            continue
        num_match = re.search(r"[\d.]+", v)
        if not num_match:
            continue
        val = float(num_match.group(0))
        if k in ("min_dist", "trigger_dist", "dist"):
            kite_cfg["min_dist"] = round(max(60.0, min(350.0, val)), 1)
        elif k in ("step", "step_dist"):
            kite_cfg["step_dist"] = round(max(60.0, min(320.0, val)), 1)
        elif k in ("duration", "dur"):
            kite_cfg["duration"] = round(max(0.15, min(1.2, val)), 2)
        elif k in ("cooldown", "cd"):
            kite_cfg["cooldown"] = round(max(0.25, min(4.0, val)), 2)
        elif k in ("hp_below", "hp"):
            kite_cfg["hp_below"] = round(max(10.0, min(100.0, val)), 1)
        elif k in ("weapon_slot", "slot"):
            slot_num = int(val)
            if 1 <= slot_num <= 5:
                kite_cfg["weapon_slot"] = slot_num
    return explicit_enabled


def _parse_loot_line(line: str, loot_cfg: dict[str, Any]) -> None:
    """Parse structured [Loot] parameters and natural-language guidance."""
    cleaned = re.sub(r"^(?:[-*]|\d+\.)\s*", "", line.strip())
    if not cleaned:
        return
    matched_structured = False
    free_parts: list[str] = []
    for param in cleaned.split("|"):
        segment = param.strip()
        m = re.match(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$", segment)
        if not m:
            free_parts.append(segment)
            continue
        k = m.group(1).strip().lower()
        raw_v = m.group(2).strip()
        v = raw_v.lower()
        if k == "min_quality":
            num_match = re.search(r"\d+", v)
            if num_match:
                loot_cfg["min_quality"] = max(1, min(5, int(num_match.group(0))))
                matched_structured = True
                continue
        elif k == "keep_categories":
            loot_cfg["keep_categories"].extend(_parse_csv_list(raw_v))
            matched_structured = True
            continue
        elif k == "keep_keywords":
            loot_cfg["keep_keywords"].extend(_parse_csv_list(raw_v))
            matched_structured = True
            continue
        elif k == "ignore_keywords":
            loot_cfg["ignore_keywords"].extend(_parse_csv_list(raw_v))
            matched_structured = True
            continue
        elif k == "equip_upgrade":
            b = _parse_bool(v)
            if b is not None:
                loot_cfg["equip_upgrade"] = b
                matched_structured = True
                continue
        free_parts.append(segment)

    text_fragment = " ".join(free_parts).strip() if matched_structured else cleaned
    if text_fragment:
        existing = loot_cfg.get("text", "")
        combined = f"{existing} {text_fragment}".strip() if existing else text_fragment
        loot_cfg["text"] = combined[:240]


def _parse_potion_line(line: str, potion_cfg: dict[str, Any]) -> None:
    """Parse [Potions] thresholds and toggles."""
    cleaned = re.sub(r"^(?:[-*]|\d+\.)\s*", "", line.strip())
    if not cleaned:
        return
    for param in cleaned.split("|"):
        m = re.match(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$", param.strip())
        if not m:
            continue
        k = m.group(1).strip().lower()
        v = m.group(2).strip().lower()
        if k == "concentration_on_boss":
            b = _parse_bool(v)
            if b is not None:
                potion_cfg["concentration_on_boss"] = b
        elif k == "concentration_min_enemies":
            num_match = re.search(r"\d+", v)
            if num_match:
                potion_cfg["concentration_min_enemies"] = max(1, int(num_match.group(0)))
        elif k == "antidote_enabled":
            b = _parse_bool(v)
            if b is not None:
                potion_cfg["antidote_enabled"] = b


def parse_guide_markdown(raw_text: str) -> dict[str, Any]:
    """Parse [Buffs], [Rotation], [Kite], [Loot], [Potions], [Ignore], [Playbook] from Markdown."""
    section = None
    buffs: list[dict[str, Any]] = []
    rotation: list[dict[str, Any]] = []
    ignore: list[str] = []
    playbook_lines: list[str] = []
    kite_cfg = _default_kite_config(False)
    loot_cfg = _default_loot_config()
    potion_cfg = _default_potion_config()
    has_kite_section = False
    kite_explicit_enabled = False

    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        header_match = re.match(r"^#{1,6}\s*\[?([a-zA-Z0-9_&\s-]+)\]?", stripped)
        if header_match:
            title = header_match.group(1).strip().lower()
            if "buff" in title:
                section = "buffs"
            elif "rotation" in title:
                section = "rotation"
            elif "kite" in title or "kiting" in title or "hit" in title:
                section = "kite"
                has_kite_section = True
            elif "loot" in title:
                section = "loot"
            elif "potion" in title:
                section = "potions"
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
        elif section == "kite":
            if _parse_kite_line(stripped, kite_cfg):
                kite_explicit_enabled = True
        elif section == "loot":
            _parse_loot_line(stripped, loot_cfg)
        elif section == "potions":
            _parse_potion_line(stripped, potion_cfg)
        elif section == "ignore":
            item = _parse_entry_line(stripped)
            if item:
                ignore.append(item["name"])
        elif section == "playbook":
            playbook_lines.append(stripped)

    playbook_text = " ".join(playbook_lines)[:400]
    if has_kite_section:
        if not kite_explicit_enabled:
            kite_cfg["enabled"] = True
    else:
        pb_lower = playbook_text.lower()
        if any(kw in pb_lower for kw in ("hit & run", "hit and run", "kiting", "thả diều")):
            kite_cfg["enabled"] = True

    return {
        "buffs": buffs,
        "rotation": rotation,
        "ignore": ignore,
        "playbook": playbook_text,
        "kite": kite_cfg,
        "loot": loot_cfg,
        "potions": potion_cfg,
    }


def empty_guide() -> dict[str, Any]:
    return {
        "buffs": [],
        "rotation": [],
        "ignore": [],
        "playbook": "",
        "kite": _default_kite_config(False),
        "loot": _default_loot_config(),
        "potions": _default_potion_config(),
    }


class GuideManager:
    """Maps hero name/class -> guides/<name|class>.md (or .auto.md) and hot-reloads rules."""

    CLASS_ALIASES = {
        "darkelf": "dark_elf",
        "woodelf": "wood_elf",
        "battlemage": "battle_mage",
        "gladiator": "gladiator",
        "seraphim": "seraphim",
        "vampiress": "vampiress",
        "dwarf": "dwarf",
        "daemon": "daemon",
    }

    def __init__(self, guides_dir: str = GUIDES_DIR) -> None:
        self.guides_dir = guides_dir
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._active_key: str | None = None

    @staticmethod
    def _normalize_slug(text: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
        return slug

    @classmethod
    def _normalize_class(cls, hero_class: str) -> str:
        return cls._normalize_slug(hero_class) or "default"

    def _candidate_filenames(self, hero_class: str, hero_name: str = "") -> list[str]:
        candidates: list[str] = []
        if hero_name and hero_name.strip():
            name_slug = self._normalize_slug(hero_name)
            if name_slug:
                candidates.extend([f"{name_slug}.md", f"{name_slug}.txt"])

        slug = self._normalize_class(hero_class)
        alias = self.CLASS_ALIASES.get(slug.replace("_", ""), slug)
        for base in (slug, alias):
            for ext in (".md", ".txt"):
                fname = f"{base}{ext}"
                if fname not in candidates:
                    candidates.append(fname)
        for base in (slug, alias):
            auto_name = f"{base}.auto.md"
            if auto_name not in candidates:
                candidates.append(auto_name)
        return candidates

    def _resolve_guide_path(self, hero_class: str, hero_name: str = "") -> str | None:
        candidates = self._candidate_filenames(hero_class, hero_name)
        candidates.extend(["default.md", "default.txt"])
        for candidate in candidates:
            path = os.path.join(self.guides_dir, candidate)
            if os.path.isfile(path):
                return path
        return None

    def has_dedicated_guide(self, hero_class: str, hero_name: str = "") -> bool:
        """Return True if a hero-specific, class-specific, or .auto.md guide exists."""
        for candidate in self._candidate_filenames(hero_class, hero_name):
            path = os.path.join(self.guides_dir, candidate)
            if os.path.isfile(path):
                return True
        return False

    def has_manual_class_guide(self, hero_class: str, hero_name: str = "") -> bool:
        """Return True only when a non-auto hand-written guide exists for this hero/class."""
        for candidate in self._candidate_filenames(hero_class, hero_name):
            if candidate.endswith(".auto.md"):
                continue
            if candidate in ("default.md", "default.txt"):
                continue
            if os.path.isfile(os.path.join(self.guides_dir, candidate)):
                return True
        return False

    def save_auto_guide(self, hero_class: str, markdown_text: str) -> str | None:
        """Persist synthesized guide to <class>.auto.md without overwriting manual guides."""
        slug = self._normalize_class(hero_class)
        alias = self.CLASS_ALIASES.get(slug.replace("_", ""), slug)
        filename = f"{alias}.auto.md"
        os.makedirs(self.guides_dir, exist_ok=True)
        path = os.path.join(self.guides_dir, filename)
        with open(path, "w", encoding="utf-8") as f:
            f.write(markdown_text.rstrip() + "\n")
        with self._lock:
            self._cache.pop(filename, None)
        print(f"[Guide] Auto-synthesized {filename} for class='{hero_class}'")
        return path

    @staticmethod
    def _fmt_rule(rule: dict[str, Any]) -> str:
        tags: list[str] = []
        if rule.get("score") is not None:
            tags.append(f"{int(rule['score'])}")
        if rule.get("fast"):
            tags.append("fast")
        if rule.get("prepull"):
            tags.append("prepull")
        if rule.get("boss_only"):
            tags.append("boss")
        if tags:
            return f"{rule['raw_name']}({','.join(tags)})"
        return rule["raw_name"]

    def get_guide(self, hero_class: str, hero_name: str = "") -> dict[str, Any]:
        empty = empty_guide()
        path = self._resolve_guide_path(hero_class, hero_name)
        if not path:
            return empty

        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return empty

        guide_name = os.path.basename(path)
        active_key = f"{hero_class}:{hero_name}:{guide_name}"
        with self._lock:
            cached = self._cache.get(guide_name)
            if cached and cached[0] == mtime:
                if self._active_key != active_key:
                    self._active_key = active_key
                    print(f"[Guide] Active: {guide_name} for class='{hero_class}'")
                return cached[1]

        try:
            with open(path, "r", encoding="utf-8") as f:
                parsed = parse_guide_markdown(f.read())
        except OSError:
            return empty

        with self._lock:
            self._cache[guide_name] = (mtime, parsed)
            self._active_key = active_key
        k = parsed["kite"]
        kite_str = (
            f"ON(min={k['min_dist']:.0f},step={k['step_dist']:.0f},dur={k['duration']:.2f}s,cd={k['cooldown']:.2f}s)"
            if k["enabled"]
            else "OFF"
        )
        print(
            f"[Guide] Loaded {guide_name} (class='{hero_class}'): "
            f"Buffs={[self._fmt_rule(b) for b in parsed['buffs']]} | "
            f"Rotation={[self._fmt_rule(r) for r in parsed['rotation']]} | "
            f"Kite={kite_str} | Ignore={parsed['ignore']}"
        )
        return parsed


GUIDES = GuideManager()
