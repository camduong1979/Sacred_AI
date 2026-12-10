import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bench_hold_server
import pipe_echo_server
from sacred_brain import cli
from sacred_brain.guide import parse_guide_markdown
from sacred_brain.llm_client import LLMClient
from sacred_brain.recorder import FlightRecorder, evaluate_session, format_evaluation_report


class _FakeResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body


class TestBackendsAndRecorder(unittest.TestCase):
    def test_openai_backend_and_json_object_fallback(self):
        client = LLMClient(backend="openai", model="local-model")
        guide = parse_guide_markdown("## [Rotation]\n1. Fireball\n## [Playbook]\nCast Fireball.")
        state = {
            "seq": 10,
            "mode": "COMBAT",
            "hero": {"class": "battle_mage", "hp": 100, "max_hp": 100, "action": "idle"},
            "active_buffs": [],
            "abilities": [{"id": 7, "name": "Fireball", "ready": True, "regen_max": 3.0, "target_mode": 1}],
            "enemies": [{"id": 55, "name": "Goblin", "hp": 50, "max_hp": 50, "dist": 120, "action": "MELEE"}],
        }

        calls = {"n": 0}

        def fake_urlopen(req, timeout=15.0):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(b""))
            return _FakeResp(
                json.dumps({
                    "choices": [{
                        "message": {
                            "content": json.dumps({
                                "action": "cast_ability",
                                "target_id": 55,
                                "ability_id": 7,
                                "reason": "fireball goblin",
                            })
                        }
                    }]
                }).encode("utf-8")
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            cmd = client.query_combat(state, guide, {}, [])

        self.assertEqual(calls["n"], 2)
        self.assertEqual(cmd["action"], "cast_ability")
        self.assertEqual(cmd["ability_id"], 7)
        self.assertEqual(cmd["target_id"], 55)

    def test_no_llm_mode_and_auto_guide_synthesis_fallback(self):
        client = LLMClient(backend="none")
        guide = parse_guide_markdown("## [Rotation]\n1. Hard Hit\n")
        state = {
            "seq": 12,
            "mode": "COMBAT",
            "hero": {"class": "gladiator", "hp": 100, "max_hp": 100, "action": "idle"},
            "active_buffs": [],
            "abilities": [{"id": 1062, "name": "Hard Hit", "ready": True, "regen_max": 3.0, "target_mode": 1}],
            "enemies": [{"id": 88, "name": "Goblin Shaman", "hp": 40, "max_hp": 100, "dist": 150, "action": "CAST"}],
        }
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Must not call HTTP in --no-llm mode")):
            cmd = client.query_combat(state, guide, {}, [])
        self.assertEqual(cmd["action"], "cast_ability")
        self.assertEqual(cmd["ability_id"], 1062)
        self.assertEqual(cmd["target_id"], 88)

        md = client.synthesize_auto_guide_markdown(
            "custom_mage",
            [
                {"id": 1, "name": "Arcane Barrier", "target_mode": 2, "regen_max": 10.0, "has_damage": False, "has_buff_mods": True},
                {"id": 2, "name": "Arcane Blast", "target_mode": 3, "regen_max": 4.0, "has_damage": True, "has_buff_mods": False},
            ],
        )
        parsed = parse_guide_markdown(md)
        self.assertEqual([b["name"] for b in parsed["buffs"]], ["arcane barrier"])
        self.assertEqual([r["name"] for r in parsed["rotation"]], ["arcane blast"])

    def test_flight_recorder_and_replay_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "session.jsonl")
            rec = FlightRecorder(log_path)
            rec.record("snapshot", mode="COMBAT", seq=1, hp_drop_rate=5.0, abilities=[{"id": 1049, "name": "Explosive Charge"}])
            rec.record("decision", tier="fast", mode="COMBAT", seq=1, action="kite", latency_ms=0.2)
            for idx in range(8):
                rec.record("decision", tier="llm", mode="COMBAT", seq=idx + 2, action="cast_ability", ability_id=1049, latency_ms=950.0)
            rec.record("cast_result", ability_id=1049, ok=True)
            rec.record("cast_result", ability_id=1049, ok=False, err="cooldown")
            rec.close()

            stats = evaluate_session(log_path)
            self.assertEqual(stats["snapshots"], 1)
            self.assertEqual(stats["kite_triggers"], 1)
            self.assertEqual(stats["llm_latency_ms"]["p95"], 950.0)
            self.assertGreater(len(stats["recommendations"]), 0)
            report = format_evaluation_report(stats)
            self.assertIn("Sacred AI Brain Replay Report", report)
            self.assertEqual(cli.main(["--replay", log_path]), 0)

    def test_legacy_server_wrappers_import_cleanly(self):
        reply = pipe_echo_server.build_echo_reply({"seq": 5, "hero": {"hp": 10, "max_hp": 20}, "enemies": [1]})
        self.assertEqual(reply["action"], "hold")
        ctrl = bench_hold_server.HoldController(start_watchdog=False)
        self.assertFalse(ctrl.held)


if __name__ == "__main__":
    unittest.main()
