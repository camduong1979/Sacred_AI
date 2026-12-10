# Bản ghi nhớ Kỹ thuật: Hiện trạng, Mâu thuẫn & Lộ trình Nâng cấp `sacred-ai-brain`

- **Ngày lập:** 2026-12-10
- **Phạm vi:** [tools/sacred-ai-brain](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain), giao tiếp IPC với [sacred-ai/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua), đối chiếu đặc tả [AI_COPILOT_SPEC.md](file:///D:/GOG%20Games/sacred%20mod/mods/docs/AI_COPILOT_SPEC.md), [M3_LLM_COMBAT_SPEC.md](file:///D:/GOG%20Games/sacred%20mod/mods/docs/M3_LLM_COMBAT_SPEC.md), [M4_GUIDE_LOOT_SPEC.md](file:///D:/GOG%20Games/sacred%20mod/mods/docs/M4_GUIDE_LOOT_SPEC.md) và bản Rust [tools/sacred-ai-brain-rs](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain-rs).
- **Mục đích:** Làm rõ vai trò thực sự của AI Local, ghi nhận đầy đủ các mâu thuẫn hiện tại và chốt lộ trình thực thi cho cả **Giai đoạn 1 (Vá lỗi & Đồng bộ)** và **Giai đoạn 2 (Tái cấu trúc & Nâng cao)**.

---

## 1. Làm rõ vai trò thực tế của AI Local

Theo thiết kế ban đầu, hệ thống gồm 3 tầng: **Người chơi** (di chuyển) → **Lua Mod** (phản xạ thời gian thực) → **Python Server + Local LLM** (bộ não chiến thuật). Tuy nhiên, trong triển khai hiện tại của [llm_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py), quyền quyết định đã dồn phần lớn về phía **Rule Engine xác định (deterministic)**:

1. **Lua (`sacred-ai/main.lua`):** Đảm nhận auto-heal (`try_auto_heal`), nhường chuột (`YIELDING`), giữ nhịp đánh thường (`order_attack`), chờ kết thúc swing (`cast_wait_sec`), thực thi lệnh `cast_ability` / `kite` / `pickup`, thu thập snapshot & gửi `cast_result`.
2. **Python Rule Engine (`llm_brain_server.py`):**
   - Parse và hot-reload `guides/<hero_class>.md` (`[Buffs]`, `[Rotation]`, `[Kite]`, `[Ignore]`, `[Playbook]`).
   - Lọc và chấm điểm toàn bộ kỹ năng (`rank_abilities_from_guide`).
   - Xử lý **100% `LOOT` mode** không qua LLM (`decide_loot`).
   - Xử lý **Fast-path < 1ms** không qua LLM (`try_fast_combat_decision`) cho mọi skill `[Buffs]` và mọi skill `[Rotation]` gắn cờ `fast=true`.
3. **Local LLM (`query_ollama`, mặc định `qwen2.5:1.5b-instruct`):**
   - Chỉ được gọi khi ở `COMBAT`, có `enemies`, hero không `ability`/`busy`, và ứng viên đứng đầu **không** phải `buff` hay `fast=true`.
   - Nhận `compact_prompt` đã bị rút gọn mạnh (`playbook` ≤ 220 ký tự, `hp_pct`, top 3 `abilities` đã xếp hạng sẵn, top 3 `enemies` chỉ có `{id, hp, dist}`).
   - Bị guard rail ở `query_ollama` cưỡng bức chọn `cast_ability` nếu có skill ready, và cưỡng bức `top_abilities[0]` nếu là `buff`.

**Kết luận về vai trò:** Hiện tại **Python Rule Engine mới là bộ não thật sự**; Local LLM gần như chỉ còn làm nhiệm vụ chọn `target_id` trong 3 quái gần nhất (khi thiếu thông tin nhận diện) và sinh chuỗi `reason` ≤ 28 ký tự cho HUD. Cần tách bạch rõ: **việc phản xạ/rule cứng để Python/Lua lo (<1ms); việc đánh giá ngữ cảnh, ưu tiên mục tiêu và tình huống chiến thuật mới giao cho AI Local**.

---

## 2. Danh sách các vấn đề & mâu thuẫn hiện tại

### Mâu thuẫn 1: Local LLM bị "mù ngữ cảnh" và tước quyền nhưng vẫn tốn độ trễ inference
- **Vị trí:** [sacred-ai/main.lua#L493-L564](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua#L493-L564) vs [llm_brain_server.py#L653-L668](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L653-L668), [L717-L731](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L717-L731).
- **Mô tả:** Lua gửi đầy đủ `enemies[*].name`, `action` (`SHOOT`/`CAST`/`MELEE`), `max_hp`, `abilities[*].target_mode`, `regen`, `combo`, `hero.kiting`, `active_buffs`. Nhưng `query_ollama` cắt bỏ `name`, `max_hp`, `action` khỏi `compact_enemies` (chỉ giữ `id`, `hp`, `dist`) và bỏ `target_mode`/`regen_max` khỏi `prompt_abilities`.
- **Hệ quả:** LLM không phân biệt được pháp sư/cung thủ, quái máu giấy hay boss, cũng không biết skill nào là AoE hay đơn mục tiêu, trong khi mỗi lượt vẫn mất ~300–1500ms suy luận.

### Mâu thuẫn 2: Tính năng `kite` (Thả diều) bị đứt gãy hoàn toàn ở bản Python
- **Vị trí:** [sacred-ai/main.lua#L783-L793](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua#L783-L793) vs [llm_brain_server.py#L50-L60](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L50-L60), [L572-L628](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L572-L628), [L923-L926](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L923-L926).
- **Mô tả:** Lua chỉ kích hoạt `try_start_kite()` khi nhận lệnh `active_cmd.action == 'kite'` từ server. Python vẫn parse `## [Kite]` từ [dark_elf.md](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/guides/dark_elf.md) / [wood_elf.md](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/guides/wood_elf.md) và gửi `guide_config` xuống Lua, **nhưng**:
  - `DECISION_SCHEMA` chỉ cho phép `["cast_ability", "attack", "hold"]` (thiếu `"kite"`).
  - `SYSTEM_PROMPT` không đề cập `"kite"`.
  - `try_fast_combat_decision` không bao giờ trả về `"kite"`.
- **Hệ quả:** Toàn bộ hệ thống kite được bật trong guide hiện **không bao giờ chạy** khi dùng server Python.

### Mâu thuẫn 3: Xung đột ưu tiên `Buff` vs `Rotation` & Test suite đang FAIL (4/10)
- **Vị trí:** [llm_brain_server.py#L527](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L527), [dark_elf.md#L3-L14](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/guides/dark_elf.md#L3-L14), [test_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/tests/test_brain_server.py).
- **Bằng chứng thực nghiệm (`unittest`):** Chạy `python -m unittest discover -s tests -v` ghi nhận **4/10 test FAIL**:
  1. `test_dark_elf_guide_whitelist_and_buffs`: kỳ vọng `Pak-Dain (1045)` đứng đầu nhưng thực tế ra `Explosive Charge (1049)`.
  2. `test_buff_grace_window_and_no_recast_lock`: kỳ vọng `[1052, 1049]` (`Poison Mist` trước `Explosive Charge`) nhưng thực tế ra `[1049, 1052]`.
  3. `test_when_enemy_kinds_filter`: kỳ vọng `[1045, 1046, 1049]` nhưng thực tế ra `[1049, 1045, 1046]`.
  4. `test_parse_score_fast_and_kite_section`: kỳ vọng `dark_elf.md` có `kite.enabled == False` nhưng file hiện đặt `enabled=true`.
- **Nguyên nhân gốc:** `rank_abilities_from_guide` sort chung cả `[Buffs]` và `[Rotation]` chỉ theo `(score, regen_max)`. Vì `dark_elf.md` đặt `Explosive Charge | score=180 | fast=true` cao hơn `Pak-Dain | score=100` và `Pak-Nakor | score=100`, skill tấn công đã **đè lên buff**, mâu thuẫn trực tiếp với Rule #2 của `SYSTEM_PROMPT` (*"If 'abilities' has any item with role='buff', you MUST pick 'cast_ability' for it"*) và làm `try_fast_combat_decision` / guard rail bỏ sót buff khi `ranked[0]` không phải buff.

### Mâu thuẫn 4: Race condition giữa `BrainWorker`, Fast-Path và trạng thái Lua
- **Vị trí:** [llm_brain_server.py#L585](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L585), [L784-L810](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L784-L810), [L871-L895](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L871-L895) vs [sacred-ai/main.lua#L891-L950](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua#L891-L950).
- **Mô tả:**
  - `BrainWorker._run()` chỉ drop kết quả LLM khi `cmd.seq < self._last_fast_seq`, **chưa kiểm tra chuyển mode** (`COMBAT` → `LOOT` / `IDLE` / `YIELDING`). Lệnh LLM cũ có thể gửi về sau khi trận đánh đã kết thúc.
  - `try_fast_combat_decision` và `BrainWorker` **không kiểm tra `hero.get("kiting")`**, dù Lua vẫn gửi snapshot `mode == 'COMBAT'` trong lúc đang kite.
  - Python cập nhật `_last_cast` ngay lúc gửi lệnh qua pipe, trong khi Lua có thể chờ tối đa `cast_wait_sec` (0.5s) để hết đòn đánh thường rồi mới `order_ability`, gây lệch cửa sổ `grace` (`0.45s–1.5s`).

### Mâu thuẫn 5: `LOOT` mode chưa đúng đặc tả M4 và thiếu cấu hình theo Guide
- **Vị trí:** [M4_GUIDE_LOOT_SPEC.md#L76](file:///D:/GOG%20Games/sacred%20mod/mods/docs/M4_GUIDE_LOOT_SPEC.md#L76) vs [llm_brain_server.py#L162-L228](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L162-L228), [L531-L569](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py#L531-L569).
- **Mô tả:** `decide_loot()` dùng 100% hard-rule và trả `hold` ngay cho mọi item `normal`/`magic`, không hỗ trợ section `[Loot]` trong guide và cũng không bao giờ tham vấn LLM cho các trường hợp cần đánh giá theo build.

### Mâu thuẫn 6: Trùng lặp code nội bộ & trôi lệch giữa bản Python và bản Rust
- **Trùng lặp:** [pipe_echo_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/pipe_echo_server.py), [bench_hold_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/bench_hold_server.py), và [llm_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py) lặp lại nguyên cụm Win32 Named Pipe (`wait_overlapped`, `read_exact`, `read_frame`, `write_frame`). `llm_brain_server.py` đang là file đơn 1056 dòng gộp mọi trách nhiệm.
- **Trôi lệch Python vs Rust:** Bản Rust ([tools/sacred-ai-brain-rs](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain-rs)) đã đi theo hướng "Pure AI" (bỏ fast-path, bỏ `force-*`, có `"kite"`, có `[Loot]` + LLM loot, có `sync_mode` và guard `hero.kiting`), trong khi bản Python đi theo hướng Hybrid nhưng bị kẹt nửa chừng và chưa đồng bộ các bản vá runtime.

---

## 3. Kế hoạch triển khai song song (Giai đoạn 1 & Giai đoạn 2)

### Giai đoạn 1: Vá các mâu thuẫn cốt lõi & ổn định runtime (Quick Wins, an toàn tuyệt đối)
Mục tiêu: Làm cho bản Python hiện tại hoạt động nhất quán, không bug logic ngầm và **100% unit test PASS**.

1. **Sửa thứ tự ưu tiên Buff trong `rank_abilities_from_guide`:**
   - Tách tầng xếp hạng: `(tier, score, regen_max)` với `tier = 1` cho `role == "buff"` và `tier = 0` cho `role == "combat"` (hoặc đảm bảo `buff` luôn đứng trước `combat` khi thỏa điều kiện `active_buffs`/`grace`/`hp_below`/`when`).
2. **Mở khóa và nối mạch `kite` cho bản Python:**
   - Thêm `"kite"` vào `DECISION_SCHEMA` và `SYSTEM_PROMPT`.
   - Bổ sung fast-trigger cho `kite` (tôn trọng `kite.enabled`, `min_dist`, `cooldown` và điều kiện áp sát/HP thấp) để không bị trễ nhịp khi phản xạ né đòn.
3. **Sửa race condition & đồng bộ trạng thái với `sacred-ai/main.lua`:**
   - Thêm `sync_mode` trong `BrainWorker`: tự động hủy/drop lệnh LLM nếu `mode` hiện tại khác `state.mode` lúc gửi đi hoặc `seq < latest_mode_seq`.
   - Bỏ qua dispatch (`fast_cmd` và `worker.submit`) khi `hero.kiting == true`.
   - Tinh chỉnh ghi nhận `_last_cast` tránh trùng lặp/lệch nhịp với `cast_wait_sec` của Lua (phân biệt `pending_dispatch_until` ngắn lúc vừa gửi và `cast_ok` khi nhận `cast_result`).
4. **Chuẩn hóa lại `guides/dark_elf.md` và `tests/test_brain_server.py`:**
   - Thống nhất quy chuẩn guide (xác định rõ Dark Elf có bật kite mặc định hay tách riêng preset melee vs bomb-kite) và cập nhật/bổ sung unit test cho `buff > combat`, `kite`, `sync_mode`, `hero.kiting`.

### Giai đoạn 2: Tái cấu trúc kiến trúc & Phát triển tính năng nâng cao
Mục tiêu: Tách module sạch sẽ, trả lại đúng vai trò chiến thuật cho AI Local và khai thác sâu `Sacred Gear API`.

1. **Tái cấu trúc `tools/sacred-ai-brain` thành package module hóa:**
   - Tách thành:
     - `pipe_io.py`: Win32 Overlapped Named Pipe framing dùng chung cho mọi server.
     - `guide.py`: Parser Markdown chuẩn hóa (hỗ trợ `[Buffs]`, `[Rotation]`, `[Kite]`, `[Loot]`, `[Ignore]`, `[Playbook]`, hot-reload).
     - `tactical_context.py`: Feature engineering (tính `hp_pct`, `hp_drop_rate`, `enemy_tags` `caster`/`ranged`/`boss`, `cluster_count`, lọc skill & grace).
     - `llm_client.py`: Hỗ trợ đa backend (Ollama `/api/chat` + OpenAI-compatible `/v1/chat/completions` cho `llama.cpp`/LM Studio) và flag `--no-llm` (Pure Rule Mode).
     - `recorder.py`: Flight Recorder ghi JSONL + script replay offline đánh giá độ trễ và tỷ lệ `Cast FAIL`.
     - `cli.py` / entrypoints: gộp `--mode brain | echo | bench` giữ tương thích ngược với các script hiện có.
2. **Nâng cấp Prompt & Ngữ cảnh chiến thuật cho AI Local:**
   - Gửi compact context giàu ngữ nghĩa hơn (`name`/`tag`, `hp_pct`, `action` của quái; `role`, `aoe`/`single`, `regen_max` của skill; `hp_drop_rate`, `kite_min_dist`), giảm cưỡng bức cứng để LLM thực sự chọn mục tiêu ưu tiên (`caster`/`ranged`/yếu máu) và quyết định `kite` vs `burst` vs `AoE`.
3. **Smart Loot nhận thức Guide & Trang bị (`[Loot]` + `hero:equipment()`):**
   - Hỗ trợ rule trong `## [Loot]` (vd: giữ/bỏ theo `category`, `quality_rank`, từ khóa) kết hợp thông tin slot đang mặc từ Lua khi cần LLM phân loại đồ `magic`/`normal`.
4. **Mở rộng năng lực Co-pilot trong game (đồng bộ cùng `sacred-ai/main.lua`):**
   - **Pre-pull Buff & Multi-potion:** tùy chọn giữ buff ở `IDLE`, uống Antidote/Concentration potion theo hiệu ứng và cooldown.
   - **Combo & Weapon Slot Switching:** hỗ trợ điều kiện xả Combo cho Boss/Pack đông và chuyển `hero:weapon_slots()` (`use_weapon_slot`) theo stance/khoảng cách.
   - **HUD Stance Switch:** cho phép bấm hotkey trên game để đổi stance (`Aggressive` / `Safe-Kite` / `Buff+Basic` / `Loot Focus`) gửi trực tiếp qua pipe về server.

---

## 4. Tiêu chí nghiệm thu tổng thể
- **Sau Giai đoạn 1:**
  - `unittest` đạt **100% PASS** (0 fail) kèm test mới cho `sync_mode`, `hero.kiting`, `kite` action và ưu tiên `buff > rotation`.
  - Khi test thực tế với `sacred-ai`: buff luôn kích hoạt trước fast-skill; `kite` thực sự kích hoạt được từ Python server; không xảy ra lệnh `COMBAT` rơi trễ sang pha `LOOT`.
- **Sau Giai đoạn 2:**
  - Không còn code trùng lặp pipe I/O giữa các file server.
  - Chạy được cả 2 chế độ: Hybrid Tactical (có LLM với context đầy đủ + Flight Recorder) và `--no-llm` (Pure Rule <1ms).
  - Hỗ trợ `[Loot]` guide và tối thiểu 1 tính năng nâng cao phía Lua (Stance / Weapon Slot / Multi-potion).

---

## 5. Quyết định thiết kế đã chốt (Sau phỏng vấn kỹ thuật)

1. **Triết lý vận hành:** **Smart Hybrid** — Phản xạ `<1ms` cho Buff, skill `fast=true`, reflex `kite`, và loot giá trị cao (`gold`/`quest`/`rune`/`quality >= 3`); gọi Local LLM (bỏ `force-skill`) cho chọn mục tiêu, AoE vs burst vs kite, và phân loại đồ `magic`/`normal`; bổ sung cờ `--no-llm`.
2. **Hạ tầng LLM & Nhịp chơi game:** Ưu tiên **không làm giảm nhịp chơi game** — giữ mọi đường nóng ở `<1ms` và cho LLM chạy bất đồng bộ với model nhẹ `1.5B–3B` (hỗ trợ Ollama `/api/chat` + OpenAI-compatible `/v1/chat/completions`), payload gọn nhưng giàu ngữ nghĩa.
3. **Cơ chế `Kite` & `dark_elf.md`:** Kích hoạt `kite` từ cả **Fast-Path** (khi áp sát nguy hiểm) lẫn **LLM** (thêm `"kite"` vào `DECISION_SCHEMA` & `SYSTEM_PROMPT`). Giữ `Kite ON` trong [dark_elf.md](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/guides/dark_elf.md), ép `buff` luôn ưu tiên trên `combat`, và đồng bộ lại [test_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/tests/test_brain_server.py).
4. **Phạm vi codebase:** Tập trung vào [tools/sacred-ai-brain](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain) và [sacred-ai](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai) (Giai đoạn 1 giữ tương thích giao thức Lua; Giai đoạn 2 mở rộng có kiểm soát `main.lua` & `mod.lua`). Giữ nguyên [tools/sacred-ai-brain-rs](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain-rs) và giữ wrapper tương thích ngược cho [pipe_echo_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/pipe_echo_server.py) & [bench_hold_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/bench_hold_server.py).
5. **7 tính năng nâng cao chốt cho Giai đoạn 2:**
   - Rich Tactical Context (tag `caster`/`ranged`/`boss`, `hp_pct`, cluster AoE, `hp_drop_rate`) + bỏ `force-skill`.
   - Smart Loot `## [Loot]` + Gear-aware (`hero:equipment()`).
   - Pre-pull Buff (`IDLE`) + Multi-Potion (Antidote / Concentration).
   - Flight Recorder (JSONL) + Replay Evaluator offline.
   - Weapon Slot Switching (`hero:use_weapon_slot`) + Combo theo Boss/Pack đông.
   - HUD Stance Switch trong game (`Aggressive` / `Safe-Kite` / `Buff+Basic` / `Boss Focus`).
6. **Mở rộng Zero-Interrupt Multi-Class (chốt bổ sung):**
   - Engine Auto-Discovery (`<1ms`) khi class chưa có guide (hoặc skill mới học), Background Auto-Guide Synthesis lưu `<class>.auto.md` không đè guide tay, bộ preset đủ 8 class gốc + ưu tiên theo tên nhân vật (`<hero_name>.md`), và sự kiện `hero_changed` khi đổi savegame/đổi companion (`party.control`).

---

## 6. Kết quả Triển khai & Kiểm chứng

- **Kiến trúc mới (`tools/sacred-ai-brain/sacred_brain/`):**
  - [pipe_io.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/pipe_io.py): Win32 Overlapped Named Pipe dùng chung cho cả [llm_brain_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/llm_brain_server.py), [pipe_echo_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/pipe_echo_server.py), và [bench_hold_server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/bench_hold_server.py).
  - [guide.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/guide.py): Hỗ trợ 7 section (`[Buffs]`, `[Rotation]`, `[Kite]`, `[Loot]`, `[Potions]`, `[Ignore]`, `[Playbook]`), tra cứu `<hero_name>.md` → `<class>.md` → `<class>.auto.md` → `default.md`.
  - [tactical_context.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/tactical_context.py): Feature engineering (`hp_drop_rate`, `boss`/`champion`/`caster`/`ranged` tags, AoE `cluster`), Engine Auto-Discovery, tầng ưu tiên `Buff > Combat`, Reflex Kite, Pre-pull Buff, Multi-Potion (`antidote`/`concentration`), Weapon Slot switch, Gear-aware `[Loot]`.
  - [llm_client.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/llm_client.py): Hỗ trợ `--backend ollama|openai|none` (`--no-llm`), mở khóa `"kite"`, gỡ `force-skill`, và `synthesize_auto_guide_markdown`.
  - [recorder.py](file:///D:/GOG Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/recorder.py): Flight Recorder (`--record <jsonl>`) + Replay Evaluator (`--replay <jsonl>`).
  - [server.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/server.py) & [cli.py](file:///D:/GOG%20Games/sacred%20mod/mods/tools/sacred-ai-brain/sacred_brain/cli.py): `BrainWorker` với `sync_mode`, `hero.kiting` guard, `pending_dispatch`, và CLI hợp nhất (`--mode brain|echo|bench`).
- **Bộ Guide 8 Class (`tools/sacred-ai-brain/guides/`):** `dark_elf.md`, `wood_elf.md`, `gladiator.md`, `seraphim.md`, `battle_mage.md`, `vampiress.md`, `dwarf.md`, `daemon.md`, và `default.md`.
- **Mod Lua ([sacred-ai/mod.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/mod.lua) & [sacred-ai/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua)):** Nâng lên `0.5.0`, thêm phím `F10` đổi Stance, `equipment_snapshot`, `ability_catalog`, `hero_changed`, `prepull` IDLE buff, `use_weapon_slot`, `drink_potion` (`antidote`/`concentration`), và Party/Companion auto-heal + auto-revive.
- **Kết quả kiểm thử:**
  - `python -m unittest discover -s tests -v`: **24/24 tests PASS** (`0` failures, `0` errors).
  - `python llm_brain_server.py --help`: exit code `0`, hiển thị đầy đủ flags mới.
  - Kiểm tra tĩnh Lua trên `mod.lua` (175 dòng) và `main.lua` (1494 dòng, `250 opens == 250 ends`): 0 toán tử Lua 5.4 không tương thích LuaJIT.


