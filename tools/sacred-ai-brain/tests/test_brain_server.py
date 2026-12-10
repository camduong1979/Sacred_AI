import os
import sys
import threading
import time
import unittest
from unittest import mock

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
        # In dark_elf.md: Explosive Charge (1049, score=180) ranks above Poison Mist (1052, score=140)
        self.assertEqual([a["id"] for a in ranked_grace], [1049, 1052])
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

    def test_parse_entry_line_comparison_operators(self):
        e1 = brain._parse_entry_line("1. Multiple Shot | enemies>=2")
        self.assertEqual(e1["name"], "multiple shot")
        self.assertEqual(e1["min_enemies"], 2)

        e2 = brain._parse_entry_line("- Poison Mist | min_enemies=3")
        self.assertEqual(e2["min_enemies"], 3)

        e3 = brain._parse_entry_line("- Heal | hp<55")
        self.assertEqual(e3["hp_below"], 55.0)

        e4 = brain._parse_entry_line("- Heal | hp_below=65")
        self.assertEqual(e4["hp_below"], 65.0)

        e5 = brain._parse_entry_line("- Pak-Dain | when=ranged")
        self.assertEqual(e5["when"], "ranged")

    def test_wood_elf_rotation_min_enemies_and_active_effects(self):
        guide = brain.parse_guide_markdown(
            """
            # Wood Elf
            ## [Buffs]
            - Quick as a Flash
            ## [Rotation]
            1. Multiple Shot | enemies>=2
            2. Penetrating Arrow
            3. Hard Hit
            4. Call of the Ancestors
            ## [Ignore]
            - Companion
            """
        )
        mult = next(r for r in guide["rotation"] if r["name"] == "multiple shot")
        self.assertEqual(mult["min_enemies"], 2)

        abilities = [
            {"id": 1005, "name": "Multiple Shot", "ready": True, "regen_max": 8.0, "target_mode": 1},
            {"id": 1008, "name": "Penetrating Arrow", "ready": True, "regen_max": 4.0, "target_mode": 1},
            {"id": 1062, "name": "Hard Hit", "ready": True, "regen_max": 3.0, "target_mode": 1},
            {"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5},
        ]

        # enemy_count=1: Multiple Shot (1005) excluded, Penetrating Arrow (1008) ranked #1
        ranked_1, _, _ = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=1,
            guide=guide,
            last_cast={},
            recent_ability_ids=[],
        )
        ranked_1_ids = [a["id"] for a in ranked_1]
        self.assertNotIn(1005, ranked_1_ids)
        self.assertEqual(ranked_1_ids[0], 1008)

        # enemy_count=2: Multiple Shot (1005) included and ranked #1
        ranked_2, _, _ = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=2,
            guide=guide,
            last_cast={},
            recent_ability_ids=[],
        )
        ranked_2_ids = [a["id"] for a in ranked_2]
        self.assertEqual(ranked_2_ids[0], 1005)

        # active_buffs={41, 1005}: both excluded even when ready=True and enemy_count=3
        ranked_active, _, _ = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs={41, 1005},
            hp_pct=100.0,
            enemy_count=3,
            guide=guide,
            last_cast={},
            recent_ability_ids=[],
        )
        ranked_active_ids = [a["id"] for a in ranked_active]
        self.assertNotIn(1005, ranked_active_ids)
        self.assertNotIn(41, ranked_active_ids)
        self.assertEqual(ranked_active_ids, [1008, 1062])

    def test_dispatch_sets_last_cast_grace_before_cast_result(self):
        guide = brain.parse_guide_markdown(
            """
            # Wood Elf
            ## [Buffs]
            - Quick as a Flash
            ## [Rotation]
            1. Call of the Ancestors
            2. Thorn Bush
            """
        )
        dispatched = []
        second_done = threading.Event()

        def fake_write_frame(_pipe, cmd, _lock):
            dispatched.append(cmd)
            if len(dispatched) >= 2:
                second_done.set()

        def fake_ollama(_url, _model, state, g, last_cast, recent_ids):
            ranked, _, _ = brain.rank_abilities_from_guide(
                abilities=state.get("abilities", []),
                active_buffs=set(state.get("active_buffs", [])),
                hp_pct=100.0,
                enemy_count=len(state.get("enemies", [])),
                guide=g,
                last_cast=last_cast,
                recent_ability_ids=recent_ids,
            )
            if ranked:
                return {
                    "type": "command",
                    "seq": state["seq"],
                    "ttl": 1.8,
                    "action": "cast_ability",
                    "target_id": state["enemies"][0]["id"],
                    "ability_id": ranked[0]["id"],
                    "item_id": None,
                    "self_cast": False,
                    "reason": "force-skill",
                }
            return {
                "type": "command",
                "seq": state["seq"],
                "ttl": 1.8,
                "action": "attack",
                "target_id": state["enemies"][0]["id"],
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "reason": "attack",
            }

        snap_template = {
            "seq": 100,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 100, "max_hp": 100},
            "active_buffs": [37, 41],
            "abilities": [
                {"id": 37, "name": "Quick as a Flash", "ready": True, "regen_max": 10.0, "target_mode": 5},
                {"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5},
                {"id": 38, "name": "Thorn Bush", "ready": True, "regen_max": 4.0, "target_mode": 1},
            ],
            "enemies": [{"id": 4498, "name": "Goblin", "hp": 100, "dist": 120}],
        }

        with mock.patch.object(brain.GUIDES, "get_guide", return_value=guide), \
             mock.patch.object(brain, "query_ollama", side_effect=fake_ollama), \
             mock.patch.object(brain, "write_frame", side_effect=fake_write_frame):
            worker = brain.BrainWorker(None, threading.Lock(), "http://unused", "unused")
            try:
                worker.submit(dict(snap_template, seq=100))
                # Wait briefly until first dispatch completes, then submit stale snapshot before any cast_result
                deadline = time.monotonic() + 2.0
                while len(dispatched) < 1 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(dispatched), 1)
                self.assertIn(38, worker._last_cast)

                worker.submit(dict(snap_template, seq=101))
                self.assertTrue(second_done.wait(timeout=2.0))
            finally:
                worker.stop()

        self.assertEqual(dispatched[0]["action"], "cast_ability")
        self.assertEqual(dispatched[0]["ability_id"], 38)
        self.assertEqual(dispatched[1]["action"], "attack")
        self.assertIsNone(dispatched[1]["ability_id"])

    def test_parse_score_fast_and_kite_section(self):
        single_line = brain.parse_guide_markdown(
            """
            ## [Buffs]
            - Quick as a Flash | score=300
            ## [Rotation]
            1. Call of the Ancestors | priority=180
            2. Thorn Bush | score=140 | fast=true
            3. Hard Hit | spam=yes
            ## [Kite]
            - enabled=true | min_dist=180 | step=140 | duration=0.4 | cooldown=1.0
            """
        )
        self.assertEqual(single_line["buffs"][0]["score"], 300.0)
        self.assertEqual(single_line["rotation"][0]["score"], 180.0)
        self.assertTrue(single_line["rotation"][1]["fast"])
        self.assertEqual(single_line["rotation"][1]["score"], 140.0)
        self.assertTrue(single_line["rotation"][2]["fast"])
        self.assertEqual(
            single_line["kite"],
            {"enabled": True, "min_dist": 180.0, "step_dist": 140.0, "duration": 0.4, "cooldown": 1.0},
        )

        multi_line_default_enabled = brain.parse_guide_markdown(
            """
            ## [Hit & Run]
            - min_dist=170
            - step=130
            """
        )
        self.assertTrue(multi_line_default_enabled["kite"]["enabled"])
        self.assertEqual(multi_line_default_enabled["kite"]["min_dist"], 170.0)
        self.assertEqual(multi_line_default_enabled["kite"]["step_dist"], 130.0)

        explicit_disabled = brain.parse_guide_markdown(
            """
            ## [Kite]
            - enabled=false | min_dist=200
            ## [Playbook]
            Use hit & run to survive.
            """
        )
        self.assertFalse(explicit_disabled["kite"]["enabled"])

        playbook_fallback = brain.parse_guide_markdown(
            """
            ## [Playbook]
            Bắn kết hợp thả diều để giữ khoảng cách.
            """
        )
        self.assertTrue(playbook_fallback["kite"]["enabled"])

        dark_elf_guide = brain.GUIDES.get_guide("darkelf")
        self.assertTrue(dark_elf_guide["kite"]["enabled"])
        melee_guide = brain.GUIDES.get_guide("gladiator")
        self.assertFalse(melee_guide["kite"]["enabled"])

    def test_custom_score_priority_and_dynamic_grace(self):
        guide = brain.parse_guide_markdown(
            """
            ## [Buffs]
            - Quick as a Flash | score=300
            ## [Rotation]
            1. Hard Hit | score=100
            2. Thorn Bush | score=250 | fast=true
            """
        )
        abilities = [
            {"id": 37, "name": "Quick as a Flash", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1062, "name": "Hard Hit", "ready": True, "regen_max": 3.0, "target_mode": 1},
            {"id": 38, "name": "Thorn Bush", "ready": True, "regen_max": 0.6, "target_mode": 1},
        ]
        now = time.monotonic()

        # At 0.5s: buff (37) is still in 1.5s grace, while Thorn Bush (regen_max=0.6 -> grace=0.45s) is unlocked!
        # Also Thorn Bush (score=250, fast=True) beats Hard Hit (score=100) and ignores recent_ability_ids penalty.
        ranked, _, buff_dbg = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=1,
            guide=guide,
            last_cast={37: now - 0.5, 38: now - 0.5},
            recent_ability_ids=[38, 38],
        )
        self.assertTrue(any("(37):grace(" in d for d in buff_dbg))
        self.assertEqual([a["id"] for a in ranked], [38, 1062])
        self.assertEqual(ranked[0]["score"], 250.0)
        self.assertTrue(ranked[0]["fast"])

    def test_fast_path_and_stale_ollama_drop(self):
        guide = brain.parse_guide_markdown(
            """
            ## [Buffs]
            - Quick as a Flash | score=300
            ## [Rotation]
            1. Call of the Ancestors | score=180
            2. Thorn Bush | score=140 | fast=true
            """
        )
        abilities = [
            {"id": 37, "name": "Quick as a Flash", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 38, "name": "Thorn Bush", "ready": True, "regen_max": 0.6, "target_mode": 1},
        ]
        state_buff = {
            "seq": 10,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 100, "max_hp": 100},
            "active_buffs": [],
            "abilities": abilities,
            "enemies": [{"id": 500, "hp": 100, "dist": 120}],
        }
        cmd_buff, _ = brain.try_fast_combat_decision(state_buff, guide, {}, set(), [])
        self.assertIsNotNone(cmd_buff)
        self.assertEqual(cmd_buff["ability_id"], 37)
        self.assertEqual(cmd_buff["ttl"], 2.4)
        self.assertTrue(cmd_buff["self_cast"])
        self.assertTrue(cmd_buff["fast"])

        # While hero is mid-spell ('ability' / 'busy'), Fast-Path waits to avoid cast_expired
        state_busy = dict(state_buff, hero={"class": "woodelf", "hp": 100, "max_hp": 100, "action": "ability"})
        cmd_busy, _ = brain.try_fast_combat_decision(state_busy, guide, {}, set(), [])
        self.assertIsNone(cmd_busy)

        state_fast_skill = dict(state_buff, seq=11, active_buffs=[37, 41])
        cmd_fast, _ = brain.try_fast_combat_decision(state_fast_skill, guide, {}, set(), [])
        self.assertIsNotNone(cmd_fast)
        self.assertEqual(cmd_fast["ability_id"], 38)
        self.assertEqual(cmd_fast["ttl"], 1.8)
        self.assertFalse(cmd_fast["self_cast"])
        self.assertTrue(cmd_fast["fast"])

        # Non-fast skill (Call of the Ancestors 41, fast=False) when buffs active -> returns None (uses LLM)
        state_normal = dict(
            state_buff,
            seq=12,
            active_buffs=[37],
            abilities=[
                {"id": 37, "name": "Quick as a Flash", "ready": True, "regen_max": 10.0, "target_mode": 5},
                {"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5},
                {"id": 38, "name": "Thorn Bush", "ready": False, "regen_max": 0.6, "target_mode": 1},
            ],
        )
        cmd_normal, _ = brain.try_fast_combat_decision(state_normal, guide, {}, set(), [])
        self.assertIsNone(cmd_normal)

        # Verify BrainWorker drops stale Ollama reply when cmd.seq < _last_fast_seq
        written = []
        ollama_called = threading.Event()

        def fake_write(_pipe, cmd, _lock):
            written.append(cmd)

        def slow_stale_ollama(_url, _model, state, _g, _lc, _rec):
            ollama_called.set()
            time.sleep(0.05)
            return {
                "type": "command",
                "seq": state["seq"],
                "ttl": 1.8,
                "action": "attack",
                "target_id": 500,
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "fast": False,
                "reason": "stale",
            }

        with mock.patch.object(brain.GUIDES, "get_guide", return_value=guide), \
             mock.patch.object(brain, "query_ollama", side_effect=slow_stale_ollama), \
             mock.patch.object(brain, "write_frame", side_effect=fake_write):
            worker = brain.BrainWorker(None, threading.Lock(), "http://unused", "unused")
            try:
                worker.submit(dict(state_normal, seq=12))
                self.assertTrue(ollama_called.wait(timeout=2.0))
                worker.record_fast_dispatch(38, seq=15)
                time.sleep(0.10)
            finally:
                worker.stop()

        self.assertEqual(written, [])

    def test_query_ollama_clears_spurious_ability_id_on_attack(self):
        guide = brain.parse_guide_markdown("## [Playbook]\nAttack nearest enemy.")
        state = {
            "seq": 200,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 100, "max_hp": 100, "action": "ability"},
            "active_buffs": [],
            "abilities": [],
            "enemies": [{"id": 500, "hp": 100, "dist": 120}],
        }
        fake_http_body = b'{"message": {"content": "{\\"action\\": \\"attack\\", \\"target_id\\": 500, \\"ability_id\\": 1, \\"reason\\": \\"attack\\"}"}}'

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return fake_http_body

        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            cmd = brain.query_ollama("http://unused", "unused", state, guide, {}, [])

        self.assertIsInstance(cmd, dict)
        self.assertEqual(cmd["action"], "attack")
        self.assertIsNone(cmd["ability_id"])

    def test_buff_always_beats_higher_score_rotation(self):
        guide = brain.parse_guide_markdown(
            """
            ## [Buffs]
            - Pak-Dain | score=100 | when=ranged
            ## [Rotation]
            1. Explosive Charge | score=180 | fast=true
            """
        )
        abilities = [
            {"id": 1045, "name": "Pak-Dain", "ready": True, "regen_max": 10.0, "target_mode": 5},
            {"id": 1049, "name": "Explosive Charge", "ready": True, "regen_max": 4.0, "target_mode": 1},
        ]
        ranked, self_cast_ids, _ = brain.rank_abilities_from_guide(
            abilities=abilities,
            active_buffs=set(),
            hp_pct=100.0,
            enemy_count=2,
            guide=guide,
            last_cast={},
            recent_ability_ids=[],
            enemy_kinds={"ranged"},
        )
        self.assertEqual([a["id"] for a in ranked], [1045, 1049])
        self.assertIn(1045, self_cast_ids)

    def test_fast_kite_and_llm_kite_action(self):
        guide = brain.parse_guide_markdown(
            """
            ## [Rotation]
            1. Call of the Ancestors | score=180
            ## [Kite]
            - enabled=true | min_dist=160 | step=150 | duration=0.45 | cooldown=0.90
            """
        )
        state = {
            "seq": 20,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 50, "max_hp": 100, "action": "idle", "kiting": False},
            "active_buffs": [],
            "abilities": [{"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5}],
            "enemies": [{"id": 900, "name": "Orc", "hp": 100, "max_hp": 100, "dist": 90, "action": "MELEE"}],
        }
        cmd_fast, _ = brain.try_fast_combat_decision(state, guide, {}, set(), [])
        self.assertIsNotNone(cmd_fast)
        self.assertEqual(cmd_fast["action"], "kite")
        self.assertTrue(cmd_fast["fast"])

        # While kiting, fast-path must skip dispatch
        kiting_state = dict(state, hero=dict(state["hero"], kiting=True))
        cmd_skip, _ = brain.try_fast_combat_decision(kiting_state, guide, {}, set(), [])
        self.assertIsNone(cmd_skip)

        # LLM can also return 'kite' directly without being overridden by force-skill
        fake_http = b'{"message": {"content": "{\\"action\\": \\"kite\\", \\"target_id\\": null, \\"ability_id\\": null, \\"reason\\": \\"kite melee\\"}"}}'

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return fake_http

        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            cmd_llm = brain.query_ollama("http://unused", "unused", state, guide, {}, [])
        self.assertEqual(cmd_llm["action"], "kite")
        self.assertIsNone(cmd_llm["ability_id"])
        self.assertIsNone(cmd_llm["target_id"])

    def test_no_force_skill_override_on_valid_llm_attack(self):
        guide = brain.parse_guide_markdown(
            """
            ## [Rotation]
            1. Call of the Ancestors | score=180
            """
        )
        state = {
            "seq": 30,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 100, "max_hp": 100, "action": "idle"},
            "active_buffs": [],
            "abilities": [{"id": 41, "name": "Call of the Ancestors", "ready": True, "regen_max": 10.0, "target_mode": 5}],
            "enemies": [{"id": 500, "name": "Goblin", "hp": 15, "max_hp": 100, "dist": 80}],
        }
        fake_http = b'{"message": {"content": "{\\"action\\": \\"attack\\", \\"target_id\\": 500, \\"ability_id\\": null, \\"reason\\": \\"finish low hp\\"}"}}'

        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return fake_http

        with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
            cmd = brain.query_ollama("http://unused", "unused", state, guide, {}, [])
        self.assertEqual(cmd["action"], "attack")
        self.assertEqual(cmd["target_id"], 500)
        self.assertIsNone(cmd["ability_id"])

    def test_worker_sync_mode_drops_stale_combat_reply(self):
        guide = brain.parse_guide_markdown("## [Rotation]\n1. Call of the Ancestors")
        written = []
        called = threading.Event()

        def fake_write(_pipe, cmd, _lock):
            written.append(cmd)

        def slow_combat(_url, _model, state, _g, _lc, _rec):
            called.set()
            time.sleep(0.06)
            return {
                "type": "command",
                "seq": state["seq"],
                "ttl": 1.8,
                "action": "attack",
                "target_id": 500,
                "ability_id": None,
                "item_id": None,
                "self_cast": False,
                "fast": False,
                "reason": "late combat",
            }

        combat_state = {
            "seq": 50,
            "mode": "COMBAT",
            "hero": {"class": "woodelf", "hp": 100, "max_hp": 100},
            "active_buffs": [],
            "abilities": [],
            "enemies": [{"id": 500, "hp": 100, "dist": 100}],
        }

        with mock.patch.object(brain.GUIDES, "get_guide", return_value=guide), \
             mock.patch.object(brain, "query_ollama", side_effect=slow_combat), \
             mock.patch.object(brain, "write_frame", side_effect=fake_write):
            worker = brain.BrainWorker(None, threading.Lock(), "http://unused", "unused")
            try:
                worker.submit(combat_state)
                self.assertTrue(called.wait(timeout=2.0))
                worker.sync_mode("LOOT", seq=51)
                time.sleep(0.10)
            finally:
                worker.stop()

        self.assertEqual(written, [])


if __name__ == "__main__":
    unittest.main()
