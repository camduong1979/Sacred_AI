"""Flight Recorder (JSONL) and Offline Replay Evaluator for Sacred AI Brain."""

from collections import defaultdict
import json
import os
import queue
import threading
import time
from typing import Any


class FlightRecorder:
    """Non-blocking background JSONL session logger."""

    def __init__(self, path: str) -> None:
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=4096)
        self._file = open(path, "a", encoding="utf-8")
        self._thread = threading.Thread(target=self._writer_loop, daemon=True)
        self._thread.start()

    def record(self, event: str, **fields: Any) -> None:
        payload = {"ts": round(time.time(), 4), "event": event, **fields}
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            pass

    def _writer_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            try:
                self._file.write(json.dumps(item, ensure_ascii=False) + "\n")
                self._file.flush()
            except OSError:
                pass

    def close(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=1.5)
        try:
            self._file.close()
        except OSError:
            pass


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


def evaluate_session(path: str) -> dict[str, Any]:
    """Analyze a recorded JSONL session and produce latency, cast, and tuning statistics."""
    snapshots = 0
    decisions_by_tier: dict[str, int] = defaultdict(int)
    decisions_by_action: dict[str, int] = defaultdict(int)
    llm_latencies: list[float] = []
    cast_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "fail": 0})
    kite_count = 0
    hp_drop_rates: list[float] = []
    ability_names: dict[int, str] = {}
    llm_cast_counts: dict[str, int] = defaultdict(int)

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue

            ev = rec.get("event")
            if ev == "snapshot":
                snapshots += 1
                if isinstance(rec.get("hp_drop_rate"), (int, float)):
                    hp_drop_rates.append(float(rec["hp_drop_rate"]))
                for ab in rec.get("abilities", []):
                    if isinstance(ab.get("id"), int) and ab.get("name"):
                        ability_names[ab["id"]] = str(ab["name"])
            elif ev == "decision":
                tier = str(rec.get("tier", "unknown"))
                action = str(rec.get("action", "unknown"))
                decisions_by_tier[tier] += 1
                decisions_by_action[action] += 1
                if action == "kite":
                    kite_count += 1
                lat = rec.get("latency_ms")
                if tier == "llm" and isinstance(lat, (int, float)):
                    llm_latencies.append(float(lat))
                if tier == "llm" and action == "cast_ability" and isinstance(rec.get("ability_id"), int):
                    ab_id = rec["ability_id"]
                    label = ability_names.get(ab_id, str(ab_id))
                    llm_cast_counts[label] += 1
            elif ev == "cast_result":
                ab_id = rec.get("ability_id")
                label = ability_names.get(ab_id, str(ab_id)) if isinstance(ab_id, int) else "unknown"
                if rec.get("ok"):
                    cast_stats[label]["ok"] += 1
                else:
                    cast_stats[label]["fail"] += 1

    total_casts = sum(v["ok"] + v["fail"] for v in cast_stats.values())
    total_fails = sum(v["fail"] for v in cast_stats.values())
    fail_rate = round((total_fails / total_casts) * 100.0, 1) if total_casts > 0 else 0.0

    recommendations: list[str] = []
    for label, counts in cast_stats.items():
        attempts = counts["ok"] + counts["fail"]
        if attempts >= 3 and (counts["fail"] / attempts) > 0.25:
            recommendations.append(
                f"Skill '{label}' fail {counts['fail']}/{attempts}: cân nhắc tăng grace hoặc kiểm tra tầm/cooldown trong guide."
            )

    p95 = _percentile(llm_latencies, 95)
    if p95 > 900.0:
        recommendations.append(
            f"LLM p95 latency cao ({p95}ms): cân nhắc dùng model nhỏ hơn (vd qwen2.5:1.5b-instruct) hoặc thêm fast=true cho skill spam."
        )

    for label, cnt in llm_cast_counts.items():
        if cnt >= 8:
            recommendations.append(
                f"Skill '{label}' được LLM chọn {cnt} lần: cân nhắc thêm '| fast=true' vào guide để phản hồi <1ms."
            )

    if not recommendations:
        recommendations.append("Phiên chơi ổn định, chưa phát hiện điểm nghẽn bất thường.")

    return {
        "snapshots": snapshots,
        "decisions_by_tier": dict(decisions_by_tier),
        "decisions_by_action": dict(decisions_by_action),
        "llm_latency_ms": {
            "count": len(llm_latencies),
            "p50": _percentile(llm_latencies, 50),
            "p95": p95,
            "max": round(max(llm_latencies), 1) if llm_latencies else 0.0,
        },
        "cast_stats": {k: dict(v) for k, v in cast_stats.items()},
        "cast_fail_rate_pct": fail_rate,
        "kite_triggers": kite_count,
        "max_hp_drop_rate": round(max(hp_drop_rates), 1) if hp_drop_rates else 0.0,
        "recommendations": recommendations,
    }


def format_evaluation_report(stats: dict[str, Any]) -> str:
    lat = stats["llm_latency_ms"]
    lines = [
        "=== Sacred AI Brain Replay Report ===",
        f"Snapshots: {stats['snapshots']} | Kite triggers: {stats['kite_triggers']} | Max HP drop: {stats['max_hp_drop_rate']}%/s",
        f"Decisions by tier:   {stats['decisions_by_tier']}",
        f"Decisions by action: {stats['decisions_by_action']}",
        f"LLM Latency (n={lat['count']}): p50={lat['p50']}ms | p95={lat['p95']}ms | max={lat['max']}ms",
        f"Cast Fail Rate: {stats['cast_fail_rate_pct']}% | Details: {stats['cast_stats']}",
        "Recommendations:",
    ]
    for rec in stats["recommendations"]:
        lines.append(f"  - {rec}")
    return "\n".join(lines)
