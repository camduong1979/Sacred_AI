# Đặc tả Chi tiết Giai đoạn M4: Build Guide Playbook & Smart Looting

Tài liệu này chi tiết hóa **Milestone M4** từ [AI_COPILOT_SPEC.md](AI_COPILOT_SPEC.md), bổ sung 2 năng lực hoàn thiện AI Co-pilot:
1. **Build Guide Playbook (`guides/`):** Cho phép người chơi viết cẩm nang chiến thuật trực tiếp cho từng class/nhân vật (`hero_class`); Python parse trực tiếp các mục có cấu trúc (hot-reload) làm Playbook và danh sách kỹ năng whitelist cho Local LLM.
2. **Smart Looting (`LOOT` mode):** Khi hết quái xung quanh, Lua quét vật phẩm mặt đất bằng `gear.world.items_near` để AI lọc và nhặt đồ giá trị bằng `hero:pickup(item)`.

---

## 1. Mục tiêu & Phạm vi M4

### 1.1 Build Guide Playbook (`tools/sacred-ai-brain/guides/`)
- Mod Lua gửi thêm `hero.class` (`hero:class()`) trong `StateSnapshot`.
- Python tự động ánh xạ `hero.class` tới file hướng dẫn tương ứng trong `guides/` (`darkelf` → `dark_elf.md`, `woodelf` → `wood_elf.md`, fallback `default.md`).
- **Parser trực tiếp có cấu trúc (Zero-hallucination, Hot-reload):** Python đọc trực tiếp 4 mục từ file `.md` (không qua LLM tóm tắt để tránh rơi chữ):
  - `## [Buffs]`: Danh sách chiêu tự buff kèm điều kiện ngữ cảnh `hp_below=<N>`, `when=caster|ranged` (tự động `self_cast = true` lên `hero`). Kiểm tra theo đúng 2 điều kiện thật từ engine: hết cooldown (`ready == true`) và chưa có hiệu ứng trên người (`hero:effects()`).
  - `## [Rotation]`: Thứ tự chiêu tấn công ưu tiên, hỗ trợ `min_enemies=<N>` và `when=caster|ranged`; AI tự xoay vòng theo cooldown thật (`ready`) và lịch sử chiêu gần nhất (`recent_ability_ids`).
  - `## [Ignore]`: Danh sách chiêu/Combo cấm dùng (vd: `Combo 1`).
  - `## [Playbook]`: Ghi chú chiến thuật ngắn gọn gửi trực tiếp cho LLM.
- **In danh sách kỹ năng thật khi kết nối:** Console Python in 1 lần `[Hero] Abilities: <id>=<name>, ...` để đối chiếu chuẩn 100% tên skill trong game.

### 1.2 Smart Looting (`LOOT` mode)
- Bổ sung settings trong `mod.lua`:
  - `loot_enabled` (`bool`, mặc định `true`)
  - `loot_radius` (`number`, mặc định `250`, min `100`, max `600`)
  - `max_items` (`number`, mặc định `6`, min `1`, max `12`)
- Trong `simulation.tick`, khi `active == true`, không `YIELDING`, và **không có quái trong `combat_radius`**:
  - Quét `gear.world.items_near(x, y, loot_radius, { layer = layer })`.
  - Bỏ qua các item đã từng bị từ chối nhặt gần đây (`loot_ignore_cache` có TTL `10s`, tránh lặp vô tận khi túi đồ đầy).
  - Nếu có item → chuyển `mode = 'LOOT'` và gửi `items` trong `StateSnapshot`.
- Khi nhận `TacticalCommand` có `action == 'pickup'` và `item_id`:
  - Kiểm tra `loot_enabled`, không trong `COMBAT`/`YIELDING`, gọi `hero:pickup(item_id)`.
  - Nếu `pickup` thất bại (vd: túi đầy) hoặc sau khi nhặt, đưa `item_id` vào `loot_ignore_cache` trong `10s`.

---

## 2. Mở rộng Giao thức IPC

### 2.1 `StateSnapshot` (Lua → Python)
- `hero.class`: `string` (lấy từ `hero:type_name()`, vd `"Dark Elf"`, `"Wood Elf"`, `"Gladiator"`).
- `items`: Mảng tối đa `max_items` vật phẩm gần nhất (chỉ gửi khi `mode == 'LOOT'`):
  ```json
  {
    "id": 9021,
    "name": "Elven Bow",
    "category": "weapon",
    "quality": "rare",
    "quality_rank": 3,
    "gold": false,
    "quest": false,
    "potion": null,
    "dist": 85
  }
  ```

### 2.2 `TacticalCommand` (Python → Lua)
- Bổ sung `action = "pickup"` và `item_id`:
  ```json
  {
    "type": "command",
    "seq": 120,
    "ttl": 1.8,
    "action": "pickup",
    "target_id": null,
    "ability_id": null,
    "item_id": 9021,
    "self_cast": false,
    "reason": "Loot rare weapon (Elven Bow)"
  }
  ```

---

## 3. Logic Python cho `LOOT` & Guide

1. **Khi `mode == 'LOOT'` và có `items`:**
   - **Fast-rule (0ms):** Tự động ưu tiên nhặt ngay `gold == true`, `quest == true`, `quality_rank >= 3` (`rare`, `unique`, `set`), hoặc `potion ~= nil` mà không cần chờ LLM; nếu chỉ có đồ `normal`/`magic`, gọi LLM đối chiếu với phần hướng dẫn nhặt đồ trong Guide hoặc bỏ qua (`action = "hold"`).
2. **Khi `mode == 'COMBAT'`:**
   - Lua gửi snapshot theo chu kỳ `combat_snapshot_interval` (mặc định `0.4s`, tách riêng với `snapshot_interval = 0.6s` cho `IDLE`/`LOOT`), kèm `active_buffs` (đọc từ `hero:effects()`, có ánh xạ `linked_spell` và `base`), `target_mode` của từng ability, và `action` của từng quái (`SHOOT`, `CAST`, `MELEE`, ...).
   - Python suy ra `enemy_kinds` (`ranged`/`caster`) từ `action` của quái và fallback từ khóa tên quái.
   - Python **whitelist** chỉ giữ `[Buffs]` và `[Rotation]`, lọc `[Ignore]`, kiểm tra 2 điều kiện thật từ game (`ready` và `active_buffs`), cửa sổ chống trễ snapshot `1.5s` sau `[Cast] OK`, cùng `min_enemies`, `hp_below`, `when=caster|ranged`; in log debug trạng thái từng buff rồi đưa vào top 3 ứng viên cho LLM (kèm guard rail ép buff/skill nếu model nhỏ bỏ qua, và `recent_ability_ids` để xoay vòng chiêu tự nhiên).
   - Khi LLM chọn chiêu trong `[Buffs]` hoặc có `target_mode` là `2` (self/friend) / `5` (self-centred), Python gắn `self_cast = true`.
   - **Phản hồi thực thi (`cast_result`):** Sau mỗi lần gọi `hero:order_ability`, Lua gửi `{"type":"cast_result","ability_id":..,"ok":..,"err":..}` về Python; `last_cast` (dùng cho cửa sổ `1.5s`) chỉ cập nhật khi `ok == true`.
   - **Giữ lệnh, ưu tiên buff & chống cắt ngang (`main.lua` + `mod.lua`):** Lệnh `cast_ability` chưa thực thi được giữ tới hết `ttl` (bỏ qua lệnh mới kèm log `[sacred-ai] cast dropped/expired`, ngoại trừ lệnh buff `self_cast == true` được phép chen lên trước chiêu tấn công đang chờ) và thử lại tối đa 1 lần nếu fail. Nếu hero đang `attacking`, Lua chờ tối đa `cast_wait_sec` (mặc định `0.5s`) rồi mới cast. Sau khi self-buff `order_ability` thành công, đặt `order_cooldown >= 0.45s` và không cho `switched` gọi `order_attack` vượt `order_cooldown`. Đích cast chọn theo `target_mode` (`2`/`5` → `hero`, `3` → tọa độ mục tiêu, `1` → mục tiêu trong `300` units hoặc quái gần nhất).

---

## 4. Tiêu chí Nghiệm thu M4

| ID | Kịch bản kiểm thử | Kết quả kỳ vọng |
|---|---|---|
| **TC-M4-01** | Đổi nhân vật (vd: Dark Elf) có file `guides/dark_elf.md` | Python tự nhận `hero.class`, biên dịch & cache playbook 1 lần, in `[Guide] Active: dark_elf.md`. |
| **TC-M4-02** | Đánh xong hết quái, xung quanh có vàng/đồ `rare`/`unique`/`potion` | HUD chuyển `AI: LOOT`, nhân vật tự nhặt đồ giá trị (`hero:pickup`) và bỏ qua đồ trắng rác. |
| **TC-M4-03** | Túi đồ đầy (`pickup` trả `nil, err`) | Item được đưa vào `loot_ignore_cache` trong `10s`, không bị kẹt vòng lặp nhặt đồ. |
