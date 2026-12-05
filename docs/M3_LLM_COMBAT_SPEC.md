# Đặc tả Chi tiết Giai đoạn M3: Local LLM Tactical Combat

Tài liệu này chi tiết hóa **Milestone M3** từ [AI_COPILOT_SPEC.md](AI_COPILOT_SPEC.md), nâng cấp từ tầng phản xạ Lua (M2) sang **điều khiển chiến thuật bằng Local LLM qua Ollama** (`qwen2.5-coder:3b` / `7b`), cho phép AI chọn mục tiêu ưu tiên và tung Combat Art / Spell theo tình huống trận đấu.

---

## 1. Mục tiêu & Phạm vi M3

### 1.1 Trong phạm vi (In-Scope)
- **Đồng bộ tối ưu đánh thường:** Áp dụng `action ~= 'attacking'` (`attack_cooldown = 0.20s`) và kiểm tra `gear.ui.state().mode == 'game'` vào [mods/sacred-ai/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/sacred-ai/main.lua).
- **Thu thập kỹ năng & Combo (`abilities` + `combos`):** Đọc `hero:abilities()` và `hero:combos()`, lấy tên hiển thị từ `gear.data.abilities[id].name_text` + `gear.text.get(...)`, gửi kèm `ready`, `regen`, `regen_max`, `target_mode` trong `StateSnapshot`.
- **Cẩm nang kỹ năng & Vai trò (`guides/<hero_class>.md`):** Cho phép người chơi cấu hình danh sách `[Buffs]`, `[Rotation]`, `[Ignore]` và `[Playbook]` theo class nhân vật, tự động reload khi chỉnh sửa file.
- **Python LLM Brain Server (`llm_brain_server.py`):** Kết nối Ollama (`http://127.0.0.1:11434/api/chat` với JSON schema `format`), lọc & xếp hạng ứng viên theo guide (whitelist `[Buffs]` + `[Rotation]`), trả về `TacticalCommand` (kèm cờ `self_cast` cho buff hoặc `target_mode` 2/5).
- **Thực thi `order_ability` & `order_attack`:** Mod Lua giải mã `TacticalCommand`, kiểm tra `ttl`, nếu `self_cast == true` thì cast lên `hero`, ngược lại kiểm tra `target_id` còn sống (`exists()` & `not is_dead()`) rồi gọi `hero:order_ability(ability_id, target)` hoặc `hero:order_attack(target)`.

### 1.2 Ngoài phạm vi (Out-Scope)
- Chưa nhặt đồ tự động (`hero:pickup` / `gear.world.items_near`) — thuộc **M4**.
- Chưa giữ chuột trái cấp Windows.

---

## 2. Mở rộng Giao thức IPC cho M3

### 2.1 `StateSnapshot` (Lua → Python)
Bổ sung mảng `abilities` (chỉ gồm các kỹ năng đã học `ab.level + ab.bonus > 0`):

```json
{
  "type": "state",
  "seq": 42,
  "ts": 123.45,
  "mode": "COMBAT",
  "hero": {
    "hp": 420,
    "max_hp": 600,
    "x": 12450,
    "y": 8930,
    "layer": 0,
    "action": "idle",
    "in_combat": true,
    "player_moving": false
  },
  "abilities": [
    { "id": 1062, "name": "Hard Hit", "art": true, "ready": true, "regen": 0.0, "regen_max": 3.5, "target_mode": 1 },
    { "id": 42, "name": "Recuperation", "art": false, "ready": true, "regen": 0.0, "regen_max": 12.0, "target_mode": 0 },
    { "id": 512, "name": "Combo 1", "art": true, "combo": true, "ready": true, "regen": 0.0, "regen_max": 8.0 }
  ],
  "enemies": [
    { "id": 10841, "name": "Goblin Shaman", "hp": 180, "max_hp": 200, "dist": 190 }
  ]
}
```

### 2.2 `TacticalCommand` (Python → Lua)
- `action`: `"cast_ability"` | `"attack"` | `"hold"`
- `target_id`: `integer | null`
- `ability_id`: `integer | null`
- `self_cast`: `boolean` (`true` nếu là chiêu buff/hồi máu cast lên chính `hero`)
- `ttl`: `number` (mặc định `1.8` giây)
- `reason`: `string` (ngắn gọn `< 55` ký tự để vẽ lên HUD)

---

## 3. Đặc tả Mod Lua (`mods/sacred-ai/main.lua`)

### 3.1 Thu thập `abilities` và `combos`
1. Duyệt `local abs = hero:abilities() or {}`, chỉ giữ kỹ năng có `(ab.level or 0) + (ab.bonus or 0) > 0`.
2. Lấy tên bằng helper có cache `ability_name_cache[id]` và đọc `regen_max`, `target_mode` từ `gear.data.abilities[id]`.
3. Duyệt `local combos = hero:combos() or {}` (chỉ giữ combo có `#c.arts > 0`), đóng gói với `id = c.id` (`0x200 + slot`), `name = 'Combo ' .. (c.slot + 1)`, `combo = true`, `ready = c.ready == true`, `regen_max = c.total`.

### 3.2 Quản lý & Thực thi `TacticalCommand`
Khi `pipe.on_message` nhận được `TacticalCommand`:
- Lưu `active_cmd = { action = msg.action, target_id = msg.target_id, ability_id = msg.ability_id, self_cast = msg.self_cast == true, expires_at = os.clock() + (msg.ttl or 1.8), reason = msg.reason, ability_used = false }`.

Trong `simulation.tick(dt)` (khi `active == true`, `yield_timer <= 0`, và `action ~= 'ability' and action ~= 'busy'`):
1. Nếu `active_cmd` còn hạn (`os.clock() <= active_cmd.expires_at`):
   - **Nếu `active_cmd.action == 'cast_ability'` và `not active_cmd.ability_used`:**
     - Nếu `active_cmd.self_cast == true`: truyền `cast_target = hero`! Ngược lại tìm `target` theo `active_cmd.target_id` trong danh sách quái hợp lệ (fallback quái gần nhất).
     - Gọi `local ok, err = hero:order_ability(active_cmd.ability_id, cast_target)`.
     - Đặt `active_cmd.ability_used = true` (dù `ok` hay `err` để tránh spam cùng 1 lệnh mỗi tick).
     - Nếu `ok`, cập nhật `current_target` (nếu là enemy) và kết thúc tick để nhân vật tung chiêu.
   - **Nếu `active_cmd.action == 'attack'` (hoặc sau khi đã tung skill xong):**
     - Tìm `target` theo `active_cmd.target_id`; nếu hợp lệ thì đặt `current_target = target`.
2. **Vòng lặp giữ nhịp đánh (`order_attack`):**
   - Kiểm tra `current_target` (nếu không hợp lệ thì fallback chọn quái gần nhất).
   - Khi `current_target` hợp lệ và `(switched or (action ~= 'attacking' and order_cooldown <= 0))`:
     - Gọi `hero:order_attack(current_target)`, đặt `order_cooldown = attack_cooldown`.

---

## 4. Đặc tả Python LLM Brain Server (`tools/sacred-ai-brain/llm_brain_server.py`)

### 4.1 Kiến trúc đa luồng (Non-blocking Pipe + Latest-State Worker)
- **Pipe Thread:** Đọc/ghi Named Pipe `\\.\pipe\sacred_ai` (tái sử dụng framing `FILE_FLAG_OVERLAPPED` từ M1 để `Ctrl+C` thoát ngay).
- **Fast-Path:** Nếu `mode ~= 'COMBAT'` hoặc `len(enemies) == 0` → không gọi Ollama, trả ngay `{"type": "command", "seq": seq, "ttl": 1.0, "action": "hold", "reason": "Standby (" + mode + ")"}`.
- **LLM Worker Thread:**
  - Dùng `threading.Lock` + biến `pending_state` (size = 1). Khi Pipe nhận `COMBAT` state mới, ghi đè `pending_state` và báo `threading.Event`.
  - Worker lấy `pending_state`, gọi `http://127.0.0.1:11434/api/chat` (`urllib.request`, timeout `5s`), và đẩy `TacticalCommand` vào hàng đợi gửi về Pipe.

### 4.2 Cấu hình Ollama, Guide & Prompt
- **Model mặc định:** `qwen2.5:1.5b-instruct` (hỗ trợ chỉnh qua CLI `--model`), `format` dùng JSON schema ép cấu trúc `TacticalCommand`, `keep_alive = "10m"`, `options = { "temperature": 0.1, "num_predict": 40, "num_ctx": 1024 }`.
- **Guide theo Class (`tools/sacred-ai-brain/guides/<hero_class>.md`):** Tự động nạp lại khi file thay đổi (hot-reload), gồm `[Buffs]`, `[Rotation]`, `[Ignore]`, `[Playbook]`.
- **Bộ lọc & Xếp hạng trước khi gọi LLM:**
  - Whitelist: chỉ giữ kỹ năng khớp `[Buffs]` hoặc `[Rotation]` (loại chiêu ngoài guide và `[Ignore]`).
  - Lọc bỏ buff đã có trong `active_buffs`, chưa đủ `recast`, hoặc không thỏa `hp_below` / `min_enemies`.
  - Nếu LLM chọn kỹ năng có `role` là `buff` hoặc `target_mode` là `2`/`5`, server tự gắn `self_cast = true` để Lua cast lên `hero`.

---

## 5. Kịch bản Kiểm thử & Tiêu chí Nghiệm thu (Test Plan M3)

| ID | Kịch bản kiểm thử | Kết quả kỳ vọng |
|---|---|---|
| **TC-M3-01** | Khởi động `ollama` + `llm_brain_server.py` → vào game bật `F9` đứng ngoài bãi quái (`IDLE`) | Fast-path trả `Standby (IDLE)`, không gọi Ollama gây tốn GPU. |
| **TC-M3-02** | Chạy vào bãi quái rồi dừng lại (`COMBAT`) | Python gọi `qwen2.5-coder:3b`, nhận JSON hợp lệ 100%, in lệnh lên terminal và gửi về game. |
| **TC-M3-03** | Hero có skill `ready = true` | Nhân vật thực thi `hero:order_ability(ability_id, target)` đúng kỹ năng LLM chọn; HUD hiện `AI: <reason>`. |
| **TC-M3-04** | Skill đang cooldown (`ready = false`) | LLM trả `action = "attack"`, Lua giữ nhịp `order_attack` mượt mà theo `action ~= 'attacking'`. |
| **TC-M3-05** | Người chơi click chạy khi LLM vừa trả lệnh | `YIELDING` vẫn ưu tiên cao nhất, không thực thi `order_ability` hay `order_attack` lúc đang chạy. |
