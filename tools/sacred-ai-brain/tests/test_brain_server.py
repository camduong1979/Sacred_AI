import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import llm_brain_server as brain


class TestBrainServer(unittest.TestCase):
    def test_dark_elf_guide_whitelist_and_buffs(self):
        guide = brain.GUIDES.get_guide("darkelf")
        buff_names = [b["name"] for b in guide["buffs"]]
        rot_names = [r["name"] for r in guide["rotation"]]
        self.assertIn("pak-dain", buff_names)
        self.assertIn("pak-nakor", buff_names)
        self.assertNotIn("attack", rot_names)

        abilities = [
            {"id": 1046, "name": "Pak-Nakor (Magic Deflection)", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1045, "name": "Pak-Dain (Projectile Deflection)", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1053, "name": "Battle Fog", "ready": True, "regen_max": 12.0, "target_mode": 5},
            {"id": 1067, "name": "Rage (Attack)", "ready": True, "regen_max": 2.0, "target_mode": 1},
            {"id": 1052, "name": "Poison Mist", "ready": True, "regen_max": 6.0, "target_mode": 3},
            {"id": 1049, "name": "Explosive Charge", "ready": True, "regen_max": 4.0, "target_mode": 1},
            {"id": 512, "name": "Combo 1", "ready": True, "regen_max": 8.0, "combo": True},
        ]

        ranked, self_cast_ids, buff_debug = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs={1046},
            hp_pct=90.0,
            enemy_count=3,
            guide=guide,
            last_cast={},
            recent_ability_ids=[],
            enemy_kinds={"ranged", "caster"},
        )

        ranked_ids = [a["id"] for a in ranked]
        # Whitelist: Battle Fog (1053), Rage (1067), Combo 1 (512) must be excluded
        self.assertNotIn(1053, ranked_ids)
        self.assertNotIn(1067, ranked_ids)
        self.assertNotIn(512, ranked_ids)
        # Active buff 1046 excluded; 1045 Pak-Dain included as buff
        self.assertNotIn(1046, ranked_ids)
        self.assertIn(1045, ranked_ids)
        self.assertIn(1045, self_cast_ids)
        self.assertEqual(ranked[0]["id"], 1045)
        self.assertEqual(ranked[0]["role"], "buff")
        self.assertTrue(any("(1046):active" in d for d in buff_debug))
        self.assertTrue(any("(1045):READY" in d for d in buff_debug))

    def test_buff_grace_window_and_no_recast_lock(self):
        guide = brain.GUIDES.get_guide("darkelf")
        abilities = [
            {"id": 1045, "name": "Pak-Dain (Projectile Deflection)", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1052, "name": "Poison Mist", "ready": True, "regen_max": 6.0, "target_mode": 3},
            {"id": 1049, "name": "Explosive Charge", "ready": True, "regen_max": 4.0, "target_mode": 1},
        ]
        now = time.monotonic()

        # Inside 1.5s grace window right after cast: buff waits for snapshot update
        ranked_grace, _, debug_grace = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=2,
            guide=guide,
            last_cast={1045: now - 0.6},
            recent_ability_ids=[],
            enemy_kinds={"ranged"},
        )
        self.assertEqual([a["id"] for a in ranked_grace], [1052, 1049])
        self.assertTrue(any("(1045):grace(" in d for d in debug_grace))

        # After 1.5s grace window: if ready=True and NOT in active_buffs, buff is immediately READY (no 20s lock)
        ranked_after, _, debug_after = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=2,
            guide=guide,
            last_cast={1045: now - 2.0},
            recent_ability_ids=[1052],
            enemy_kinds={"ranged"},
        )
        self.assertEqual([a["id"] for a in ranked_after], [1045, 1049, 1052])
        self.assertTrue(any("(1045):READY" in d for d in debug_after))

    def test_when_enemy_kinds_filter(self):
        guide = brain.GUIDES.get_guide("darkelf")
        abilities = [
            {"id": 1045, "name": "Pak-Dain (Projectile Deflection)", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1046, "name": "Pak-Nakor (Magic Deflection)", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1049, "name": "Explosive Charge", "ready": True, "regen_max": 4.0, "target_mode": 1},
        ]

        melee_only = [{"id": 1, "name": "Orc Warrior", "action": "MELEE"}]
        kinds_melee = brain.detect_enemy_kinds(melee_only)
        self.assertEqual(kinds_melee, set())
        ranked_melee, _, debug_melee = brain.rank_abilities_from_guide(
            abilities, set(), 100.0, 1, guide, {}, [], kinds_melee
        )
        self.assertEqual([a["id"] for a in ranked_melee], [1049])
        self.assertTrue(any("(1045):no_ranged" in d for d in debug_melee))
        self.assertTrue(any("(1046):no_caster" in d for d in debug_melee))

        mixed = [
            {"id": 2, "name": "Skeleton", "action": "SHOOT"},
            {"id": 3, "name": "Lich", "action": "STAND"},
        ]
        kinds_mixed = brain.detect_enemy_kinds(mixed)
        self.assertEqual(kinds_mixed, {"ranged", "caster"})
        ranked_mixed, _, debug_mixed = brain.rank_abilities_from_guide(
            abilities, set(), 100.0, 2, guide, {}, [], kinds_mixed
        )
        self.assertEqual([a["id"] for a in ranked_mixed], [1045, 1046, 1049])
        self.assertTrue(any("(1045):READY" in d for d in debug_mixed))
        self.assertTrue(any("(1046):READY" in d for d in debug_mixed))


if __name__ == "__main__":
    unittest.main()
