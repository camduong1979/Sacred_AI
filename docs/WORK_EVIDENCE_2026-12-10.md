# Bằng chứng Công việc & Kiểm chứng (`sacred-ai-brain` + `sacred-ai`)

- **Ngày ghi nhận:** 2026-12-10
- **Nhánh Git:** `main`
- **Commit nền (base):** `98a9e70` (`Initial commit: Sacred AI Co-pilot Lua mod, Python LLM brain, guides, and specs`)
- **Remote:** `origin` (`https://github.com/camduong1979/Sacred_AI.git`)
- **Tài liệu liên quan:** [SACRED_AI_BRAIN_MEMO.md](file:///D:/GOG%20Games/sacred%20mod/mods/docs/SACRED_AI_BRAIN_MEMO.md)

---

## 1. Bảng đối chiếu Mâu thuẫn đã xử lý (Giai đoạn 1)

| # | Vấn đề / Mâu thuẫn trước đây | Cách giải quyết đã triển khai | Vị trí mã nguồn |
|---|---|---|---|
| 1 | Local LLM thiếu ngữ cảnh (`name`, `action`, `max_hp`, `aoe`) nhưng vẫn bị `force-skill` ghi đè | Làm giàu prompt với `tags`, `action`, `hp_pct`, `cluster`, `hp_drop_rate`, `nearest_dist`, `kite_min_dist`; gỡ bỏ `force-skill` (chỉ giữ `force-buff` khi có buff bắt buộc) | [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py) |
| 2 | Tính năng `kite` bị đứt mạch giữa Python và Lua | Thêm `"kite"` vào `DECISION_SCHEMA` & `SYSTEM_PROMPT`; thêm Reflex Kite `<1ms` trong `try_fast_combat_decision` | [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py) |
| 3 | Buff `score=100` bị skill `score=180` đè & 4/10 unit test FAIL | Xếp hạng theo `(tier, score, regen_max)` với `buff` (`tier=1`) luôn trên `combat` (`tier=0`); đồng bộ [dark_elf.md](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/guides/dark_elf.md) với [test_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/tests/test_brain_server.py) | [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [test_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/tests/test_brain_server.py) |
| 4 | Race condition `BrainWorker` khi đổi mode, bỏ qua `hero.kiting`, lệch `_last_cast` | Thêm `sync_mode(mode, seq)`, bỏ qua dispatch khi `hero.kiting == True`, tách `pending_dispatch` và `cast_result` | [server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/server.py), [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py) |
| 5 | `LOOT` mode thuần rule cứng, thiếu `[Loot]` guide và đánh giá đồ `magic` | Hỗ trợ section `## [Loot]`, phân tầng Tier-1 (nhặt tức thì) vs Tier-2 (Gear-aware LLM / upgrade rule) | [guide.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/guide.py), [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py) |
| 6 | Trùng lặp Win32 Named Pipe ở 3 server Python | Tách module dùng chung `sacred_brain.pipe_io`, giữ wrapper tương thích ngược | [pipe_io.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/pipe_io.py), [llm_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py), [pipe_echo_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/pipe_echo_server.py), [bench_hold_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/bench_hold_server.py) |

---

## 2. Bảng đối chiếu 7 Tính năng Nâng cao & Zero-Interrupt Multi-Class (Giai đoạn 2)

| Thành phần / Tính năng | Mô tả triển khai | Vị trí mã nguồn |
|---|---|---|
| **1. Rich Tactical Context + Bỏ `force-skill`** | `HeroVitalsTracker` (`hp_drop_rate`), `enrich_enemies` (`boss`, `champion`, `caster`, `ranged`, `cluster`, `hp_pct`), `select_best_target` | [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py) |
| **2. Smart Loot `[Loot]` + Gear-aware** | Lua gửi `equipment_snapshot` (`hero:equipment()`) và `equip_slot`/`classes`; Python đối chiếu slot đang mặc + `[Loot]` guide | [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), [guide.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/guide.py), [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py) |
| **3. Pre-pull Buff (`IDLE`) + Multi-Potion** | `try_idle_prepull_decision` cast buff `prepull=true` ở `IDLE`; quét backpack và uống `antidote`/`concentration` | [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), [mod.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/mod.lua) |
| **4. Flight Recorder + Replay Evaluator** | `--record <jsonl>` ghi bất đồng bộ `snapshot`/`decision`/`cast_result`; `--replay <jsonl>` tính `p50`/`p95`, tỷ lệ fail & gợi ý chỉnh guide | [recorder.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/recorder.py), [cli.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/cli.py) |
| **5. Weapon Slot Switching + Combo Boss/Pack** | `use_weapon_slot` (single-player, opt-in `weapon_switch_enabled=false`); lọc `boss_only` & `min_enemies` cho Combo | [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), [mod.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/mod.lua), [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py) |
| **6. HUD Stance Switch (`F10`)** | Xoay vòng `AGGRESSIVE` / `SAFE_KITE` / `BUFF_BASIC` / `BOSS_FOCUS`, hiển thị trên HUD & gửi `stance_change` qua pipe | [mod.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/mod.lua), [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), [server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/server.py) |
| **7. Party / Companion Co-pilot** | Theo dõi `gear.party.companions()`, tự `revive()` trước mốc 25s và `drink_potion('health')` theo ngưỡng HP | [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), [mod.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/mod.lua) |
| **8. Đa Backend + `--no-llm`** | `--backend ollama\|openai\|none` (hỗ trợ `/v1/chat/completions` + `--no-llm`) | [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py), [cli.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/cli.py) |
| **9. Zero-Interrupt Multi-Class (4 lớp)** | Engine Auto-Discovery `<1ms`, Background Auto-Guide Synthesis (`.auto.md`), 8 class preset + `<hero_name>.md`, sự kiện `hero_changed` / `ability_catalog` | [guide.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/guide.py), [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py), [server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/server.py), [main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua) |

---

## 3. Danh sách File tạo mới & chỉnh sửa trong Commit này

### Tạo mới (`[NEW]`)
- `docs/SACRED_AI_BRAIN_MEMO.md`
- `docs/WORK_EVIDENCE_2026-12-10.md`
- `tools/sacred-ai-brain/sacred_brain/__init__.py`
- `tools/sacred-ai-brain/sacred_brain/pipe_io.py`
- `tools/sacred-ai-brain/sacred_brain/guide.py`
- `tools/sacred-ai-brain/sacred_brain/tactical_context.py`
- `tools/sacred-ai-brain/sacred_brain/llm_client.py`
- `tools/sacred-ai-brain/sacred_brain/recorder.py`
- `tools/sacred-ai-brain/sacred_brain/server.py`
- `tools/sacred-ai-brain/sacred_brain/cli.py`
- `tools/sacred-ai-brain/guides/battle_mage.md`
- `tools/sacred-ai-brain/guides/daemon.md`
- `tools/sacred-ai-brain/guides/dwarf.md`
- `tools/sacred-ai-brain/guides/gladiator.md`
- `tools/sacred-ai-brain/guides/seraphim.md`
- `tools/sacred-ai-brain/guides/vampiress.md`
- `tools/sacred-ai-brain/tests/test_tactical_and_loot.py`
- `tools/sacred-ai-brain/tests/test_backends_and_recorder.py`
- `tools/sacred-ai-brain/bench_hold_server.py` *(tái cấu trúc dùng `sacred_brain.pipe_io`, đưa vào quản lý Git cùng bộ server)*

### Chỉnh sửa (`[MODIFY]`)
- `sacred-ai/mod.lua` (`0.4.0` → `0.5.0`)
- `sacred-ai/main.lua` (`984` dòng → `1494` dòng)
- `tools/sacred-ai-brain/llm_brain_server.py`
- `tools/sacred-ai-brain/pipe_echo_server.py`
- `tools/sacred-ai-brain/guides/dark_elf.md`
- `tools/sacred-ai-brain/guides/wood_elf.md`
- `tools/sacred-ai-brain/guides/default.md`
- `tools/sacred-ai-brain/tests/test_brain_server.py`

### Thành phần có sẵn trước đó không thuộc phạm vi commit này (giữ nguyên ngoài working tree)
- `.gitignore`, `test-single-attack/*`, `tools/sacred-ai-brain-rs/`

---

## 4. Bằng chứng Kiểm chứng (Verbatim Output)

### 4.1. Python Unit Tests (`24/24 PASS`)
**Lệnh chạy:**
```powershell
& "D:\GOG Games\sacred mod\mods\tools\sacred-ai-brain\venv\Scripts\python.exe" -m unittest discover -s "D:\GOG Games\sacred mod\mods\tools\sacred-ai-brain\tests" -v
```
**Kết quả (exit code `0`):**
```text
test_flight_recorder_and_replay_cli (test_backends_and_recorder.TestBackendsAndRecorder.test_flight_recorder_and_replay_cli) ... ok
test_legacy_server_wrappers_import_cleanly (test_backends_and_recorder.TestBackendsAndRecorder.test_legacy_server_wrappers_import_cleanly) ... ok
test_no_llm_mode_and_auto_guide_synthesis_fallback (test_backends_and_recorder.TestBackendsAndRecorder.test_no_llm_mode_and_auto_guide_synthesis_fallback) ... ok
test_openai_backend_and_json_object_fallback (test_backends_and_recorder.TestBackendsAndRecorder.test_openai_backend_and_json_object_fallback) ... ok
test_buff_always_beats_higher_score_rotation (test_brain_server.TestBrainServer.test_buff_always_beats_higher_score_rotation) ... ok
test_buff_grace_window_and_no_recast_lock (test_brain_server.TestBrainServer.test_buff_grace_window_and_no_recast_lock) ... ok
test_custom_score_priority_and_dynamic_grace (test_brain_server.TestBrainServer.test_custom_score_priority_and_dynamic_grace) ... ok
test_dark_elf_guide_whitelist_and_buffs (test_brain_server.TestBrainServer.test_dark_elf_guide_whitelist_and_buffs) ... ok
test_dispatch_sets_last_cast_grace_before_cast_result (test_brain_server.TestBrainServer.test_dispatch_sets_last_cast_grace_before_cast_result) ... ok
test_fast_kite_and_llm_kite_action (test_brain_server.TestBrainServer.test_fast_kite_and_llm_kite_action) ... ok
test_fast_path_and_stale_ollama_drop (test_brain_server.TestBrainServer.test_fast_path_and_stale_ollama_drop) ... ok
test_no_force_skill_override_on_valid_llm_attack (test_brain_server.TestBrainServer.test_no_force_skill_override_on_valid_llm_attack) ... ok
test_parse_entry_line_comparison_operators (test_brain_server.TestBrainServer.test_parse_entry_line_comparison_operators) ... ok
test_parse_score_fast_and_kite_section (test_brain_server.TestBrainServer.test_parse_score_fast_and_kite_section) ... ok
test_query_ollama_clears_spurious_ability_id_on_attack (test_brain_server.TestBrainServer.test_query_ollama_clears_spurious_ability_id_on_attack) ... ok
test_when_enemy_kinds_filter (test_brain_server.TestBrainServer.test_when_enemy_kinds_filter) ... ok
test_wood_elf_rotation_min_enemies_and_active_effects (test_brain_server.TestBrainServer.test_wood_elf_rotation_min_enemies_and_active_effects) ... ok
test_worker_sync_mode_drops_stale_combat_reply (test_brain_server.TestBrainServer.test_worker_sync_mode_drops_stale_combat_reply) ... ok
test_all_eight_class_guides_parse_cleanly (test_tactical_and_loot.TestTacticalAndLoot.test_all_eight_class_guides_parse_cleanly) ... ok
test_engine_auto_discovery_for_unconfigured_class (test_tactical_and_loot.TestTacticalAndLoot.test_engine_auto_discovery_for_unconfigured_class) ... ok
test_gear_aware_loot_tier1_and_tier2 (test_tactical_and_loot.TestTacticalAndLoot.test_gear_aware_loot_tier1_and_tier2) ... ok
test_per_character_override_and_auto_guide_isolation (test_tactical_and_loot.TestTacticalAndLoot.test_per_character_override_and_auto_guide_isolation) ... ok
test_stance_prepull_potion_weapon_slot_and_boss_combo (test_tactical_and_loot.TestTacticalAndLoot.test_stance_prepull_potion_weapon_slot_and_boss_combo) ... ok
test_vitals_and_enemy_enrichment (test_tactical_and_loot.TestTacticalAndLoot.test_vitals_and_enemy_enrichment) ... ok

----------------------------------------------------------------------
Ran 24 tests in 0.264s

OK
```

### 4.2. CLI Smoke Check
**Lệnh chạy:**
```powershell
& "D:\GOG Games\sacred mod\mods\tools\sacred-ai-brain\venv\Scripts\python.exe" "D:\GOG Games\sacred mod\mods\tools\sacred-ai-brain\llm_brain_server.py" --help
```
**Kết quả (exit code `0`):**
```text
usage: llm_brain_server.py [-h] [--mode {brain,echo,bench}]
                           [--backend {ollama,openai,none}] [--no-llm]
                           [--model MODEL] [--url URL] [--pipe PIPE]
                           [--record RECORD] [--replay REPLAY]

Sacred AI Co-pilot Brain Server (Smart Hybrid)
```

### 4.3. Kiểm tra tĩnh LuaJIT (`sacred-ai/mod.lua` & `sacred-ai/main.lua`)
**Kết quả (exit code `0`):**
```text
OK D:\GOG Games\sacred mod\mods\sacred-ai\mod.lua: lines=175 opens=0 ends=0
OK D:\GOG Games\sacred mod\mods\sacred-ai\main.lua: lines=1494 opens=250 ends=250
```
- Đã kiểm tra cân bằng dấu ngoặc `()`, `{}`, `[]`, cân bằng block `function`/`if`/`for`/`while` vs `end`, và xác nhận không chứa toán tử Lua 5.4 (`//`, `&`, `|`).

---

## 5. Hạng mục cần kiểm thử thủ công trong game (`Sacred.exe`)
1. Chạy `python llm_brain_server.py --record session.jsonl`, bật `F9` trong game: xác nhận buff ưu tiên trước `Explosive Charge`, nhịp đánh mượt `<1ms`.
2. Nhấn `F10` chuyển Stance (`AGGRESSIVE` → `SAFE_KITE` → `BUFF_BASIC` → `BOSS_FOCUS`): xác nhận HUD và console Python cập nhật tức thì.
3. Để quái cận chiến áp sát hoặc bật `SAFE_KITE`: xác nhận `COMBAT (KITE)` hoạt động không bị ngắt.
4. Dọn bãi quái có đồ rơi: xác nhận không tràn lệnh `COMBAT` sang `LOOT`, nhặt đồ giá trị + lọc đồ `magic` theo trang bị.
5. Chạy thử nhân vật chưa có guide (hoặc class mới) để kiểm chứng Engine Auto-Discovery + `.auto.md` sinh chạy nền.
6. Kiểm tra `python llm_brain_server.py --no-llm` và `python llm_brain_server.py --replay session.jsonl`.
