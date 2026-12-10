import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sacred_brain.guide import GUIDES, GuideManager, parse_guide_markdown
from sacred_brain.tactical_context import (
    HeroVitalsTracker,
    build_auto_discovered_guide,
    classify_loot,
    decide_loot,
    enrich_enemies,
    rank_abilities_from_guide,
    try_fast_combat_decision,
    try_idle_prepull_decision,
)


class TestTacticalAndLoot(unittest.TestCase):
    def test_all_eight_class_guides_parse_cleanly(self):
        classes = (
            "dark_elf",
            "wood_elf",
            "gladiator",
            "seraphim",
            "battle_mage",
            "vampiress",
            "dwarf",
            "daemon",
        )
        for cls in classes:
            guide = GUIDES.get_guide(cls)
            self.assertTrue(len(guide["buffs"]) > 0, f"{cls} missing buffs")
            self.assertTrue(len(guide["rotation"]) > 0, f"{cls} missing rotation")
            self.assertTrue(len(guide["playbook"]) > 0, f"{cls} missing playbook")

    def test_per_character_override_and_auto_guide_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = GuideManager(guides_dir=tmp)
            with open(os.path.join(tmp, "default.md"), "w", encoding="utf-8") as f:
                f.write("## [Playbook]\nDefault.\n")
            with open(os.path.join(tmp, "dark_elf.md"), "w", encoding="utf-8") as f:
                f.write("## [Buffs]\n- Testosterone\n## [Rotation]\n- Poison Mist\n")
            with open(os.path.join(tmp, "shadow_blade.md"), "w", encoding="utf-8") as f:
                f.write("## [Buffs]\n- Adrenaline\n## [Rotation]\n- Explosive Charge\n")

            self.assertTrue(mgr.has_manual_class_guide("darkelf"))
            g_char = mgr.get_guide("darkelf", hero_name="Shadow Blade")
            self.assertEqual([b["name"] for b in g_char["buffs"]], ["adrenaline"])
            self.assertEqual([r["name"] for r in g_char["rotation"]], ["explosive charge"])

            # Auto-guide saved for unconfigured class does not overwrite manual guides
            self.assertFalse(mgr.has_dedicated_guide("custom_paladin"))
            mgr.save_auto_guide("custom_paladin", "## [Buffs]\n- Holy Aura | prepull=true\n## [Rotation]\n1. Smite\n")
            self.assertTrue(mgr.has_dedicated_guide("custom_paladin"))
            self.assertFalse(mgr.has_manual_class_guide("custom_paladin"))
            g_auto = mgr.get_guide("custom_paladin")
            self.assertEqual([b["name"] for b in g_auto["buffs"]], ["holy aura"])

    def test_engine_auto_discovery_for_unconfigured_class(self):
        empty_default = parse_guide_markdown("## [Playbook]\nFallback.")
        abilities = [
            {"id": 10, "name": "Holy Shield", "ready": True, "regen_max": 12.0, "target_mode": 2, "has_damage": False, "has_buff_mods": True, "level": 3},
            {"id": 11, "name": "Meteor", "ready": True, "regen_max": 8.0, "target_mode": 3, "has_damage": True, "has_buff_mods": False, "level": 5},
            {"id": 12, "name": "Raise Corpse", "ready": True, "regen_max": 5.0, "target_mode": 4, "has_damage": False, "has_buff_mods": False, "level": 2},
        ]
        discovered = build_auto_discovered_guide(abilities, hero_class="battle_mage")
        self.assertTrue(discovered["kite"]["enabled"])
        self.assertEqual([b["raw_name"] for b in discovered["buffs"]], ["Holy Shield"])
        self.assertEqual([r["raw_name"] for r in discovered["rotation"]], ["Meteor"])

        ranked, self_cast, _ = rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=2,
            guide=empty_default,
            last_cast={},
            recent_ability_ids=[],
            hero_class="battle_mage",
        )
        self.assertEqual([a["id"] for a in ranked], [10, 11])
        self.assertIn(10, self_cast)

    def test_vitals_and_enemy_enrichment(self):
        tracker = HeroVitalsTracker()
        self.assertEqual(tracker.record(100.0, now=1.0), 0.0)
        rate = tracker.record(70.0, now=2.0)
        self.assertEqual(rate, 30.0)

        enemies = [
            {"id": 1, "name": "Orc Warrior", "hp": 100, "max_hp": 100, "dist": 80, "x": 100, "y": 100, "action": "MELEE"},
            {"id": 2, "name": "Goblin Shaman", "hp": 30, "max_hp": 100, "dist": 140, "x": 140, "y": 120, "action": "CAST", "is_boss": True},
            {"id": 3, "name": "Orc Archer", "hp": 80, "max_hp": 100, "dist": 200, "x": 150, "y": 130, "action": "SHOOT"},
        ]
        enriched = enrich_enemies(enemies, aoe_radius=120.0)
        self.assertIn("boss", enriched[1]["tags"])
        self.assertIn("caster", enriched[1]["tags"])
        self.assertEqual(enriched[1]["hp_pct"], 30.0)
        self.assertEqual(enriched[1]["cluster"], 3)

    def test_stance_prepull_potion_weapon_slot_and_boss_combo(self):
        guide = parse_guide_markdown(
            """
            ## [Buffs]
            - Heroic Courage | score=200 | prepull=true
            ## [Rotation]
            1. Combo 2 | score=220 | boss_only=true | fast=true
            2. Hard Hit | score=150 | fast=true | weapon_slot=2
            ## [Kite]
            - enabled=true | min_dist=160 | step=150 | duration=0.45 | cooldown=0.90
            ## [Potions]
            - concentration_on_boss=true | antidote_enabled=true
            """
        )
        idle_state = {
            "seq": 1,
            "mode": "IDLE",
            "hero": {"class": "gladiator", "hp": 100, "max_hp": 100, "action": "idle", "player_moving": False},
            "active_buffs": [],
            "abilities": [{"id": 1060, "name": "Heroic Courage", "ready": True, "regen_max": 12.0, "target_mode": 5}],
            "enemies": [],
        }
        prepull = try_idle_prepull_decision(idle_state, guide, {}, set())
        self.assertIsNotNone(prepull)
        self.assertEqual(prepull["ability_id"], 1060)
        self.assertTrue(prepull["self_cast"])

        # BUFF_BASIC stance suppresses rotation skills
        combat_state = {
            "seq": 2,
            "mode": "COMBAT",
            "hero": {"class": "gladiator", "hp": 100, "max_hp": 100, "action": "idle", "weapon_slot": 1, "potions": {"health": 2, "concentration": 1, "antidote": 1}, "foreign_effects": 0},
            "active_buffs": [1060],
            "abilities": [
                {"id": 513, "name": "Combo 2", "ready": True, "regen_max": 10.0, "target_mode": 1, "combo": True},
                {"id": 1062, "name": "Hard Hit", "ready": True, "regen_max": 3.0, "target_mode": 1},
            ],
            "enemies": [{"id": 9, "name": "Dragon", "hp": 500, "max_hp": 500, "dist": 250, "is_boss": True}],
        }
        ranked_basic, _, _ = rank_abilities_from_guide(
            combat_state["abilities"], {1060}, 100.0, 1, guide, {}, [], stance="BUFF_BASIC", has_boss=True
        )
        self.assertEqual(ranked_basic, [])

        # BOSS_FOCUS enables boss_only Combo 2 over Hard Hit
        cmd_boss, _ = try_fast_combat_decision(combat_state, guide, {}, set(), [], stance="BOSS_FOCUS")
        self.assertEqual(cmd_boss["action"], "cast_ability")
        self.assertEqual(cmd_boss["ability_id"], 513)

        # Without boss, Hard Hit (weapon_slot=2) triggers use_weapon_slot when active slot is 1
        no_boss_state = dict(
            combat_state,
            enemies=[{"id": 10, "name": "Goblin", "hp": 80, "max_hp": 80, "dist": 220, "is_boss": False}],
        )
        cmd_slot, _ = try_fast_combat_decision(no_boss_state, guide, {}, set(), [], stance="AGGRESSIVE")
        self.assertEqual(cmd_slot["action"], "use_weapon_slot")
        self.assertEqual(cmd_slot["slot"], 2)

        # Antidote triggers on foreign_effects + hp_drop_rate
        poison_state = dict(
            no_boss_state,
            hero=dict(no_boss_state["hero"], foreign_effects=1),
        )
        cmd_anti, _ = try_fast_combat_decision(poison_state, guide, {}, set(), [], hp_drop_rate=6.0)
        self.assertEqual(cmd_anti["action"], "drink_potion")
        self.assertEqual(cmd_anti["potion_kind"], "antidote")

    def test_gear_aware_loot_tier1_and_tier2(self):
        guide = parse_guide_markdown(
            """
            ## [Loot]
            - min_quality=3 | keep_keywords=ring of speed | ignore_keywords=rusty | equip_upgrade=true
            - Keep magic bows and rings.
            """
        )
        equipment = {"slots": [{"slot": 12, "quality_rank": 1, "category": "weapon"}]}
        state_magic = {
            "seq": 88,
            "mode": "LOOT",
            "hero": {"class": "woodelf"},
            "items": [
                {"id": 1, "name": "Rusty Sword", "category": "weapon", "quality": "magic", "quality_rank": 2, "equip_slot": 12, "classes": ["woodelf"]},
                {"id": 2, "name": "Elven Shortbow", "category": "weapon", "quality": "magic", "quality_rank": 2, "equip_slot": 12, "classes": ["woodelf"]},
                {"id": 3, "name": "Heavy Plate", "category": "armor", "quality": "magic", "quality_rank": 2, "equip_slot": 1, "classes": ["gladiator"]},
            ],
        }
        fast_cmd, t2 = classify_loot(state_magic, guide=guide, equipment=equipment)
        self.assertIsNone(fast_cmd)
        self.assertEqual([it["id"] for it in t2], [2])
        self.assertTrue(t2[0]["_is_upgrade"])

        loot_cmd = decide_loot(state_magic, guide=guide, equipment=equipment)
        self.assertEqual(loot_cmd["action"], "pickup")
        self.assertEqual(loot_cmd["item_id"], 2)


if __name__ == "__main__":
    unittest.main()
