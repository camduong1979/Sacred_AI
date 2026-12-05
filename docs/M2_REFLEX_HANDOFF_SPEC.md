# Đặc tả Chi tiết Giai đoạn M2: Reflex & Control Handoff

Tài liệu này chi tiết hóa **Milestone M2** từ [AI_COPILOT_SPEC.md](AI_COPILOT_SPEC.md), kế thừa nền tảng kết nối từ [M1_PIPE_ECHO_SPEC.md](M1_PIPE_ECHO_SPEC.md) để hoàn thiện **tầng phản xạ tức thời (Reflex Layer)** và **cơ chế nhường quyền điều khiển (Control Handoff)** trong mod Lua `sacred-ai`.

---

## 1. Mục tiêu & Phạm vi M2

### 1.1 Trong phạm vi (In-Scope)
- **Auto-Heal phản xạ:** Tự động uống bình máu (`hero:drink_potion('health')`) khi HP tụt dưới ngưỡng `heal_threshold` (hoạt động cả khi đang chiến đấu lẫn khi đang di chuyển `YIELDING`).
- **Control Handoff (`YIELDING`):** Phát hiện khi người chơi chủ động điều khiển di chuyển (`hero:action() == 'walking'`) để lập tức nhường quyền, không giật chuột hay ngắt lệnh chạy của người chơi.
- **Auto-Attack Fallback:** Khi AI đang bật, không trong trạng thái `YIELDING`, và có quái trong `combat_radius`, Lua tự động chọn quái gần nhất và thực thi `hero:order_attack(target)` (kết hợp `order_cooldown` tương tự [auto-attack/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/auto-attack/main.lua)).
- **Cập nhật `StateSnapshot` & HUD:** Gửi trạng thái `mode` thực tế (`IDLE`, `YIELDING`, `COMBAT`) và `player_moving` sang Python; hiển thị rõ trạng thái trên HUD.

### 1.2 Ngoài phạm vi (Out-of-Scope)
- Chưa gọi Local LLM (Ollama / llama.cpp) — vẫn giữ `pipe_echo_server.py` (hoặc phản hồi `hold`) để kiểm chứng state.
- Chưa thực thi `order_ability` (xả skill/combo) và `pickup` (nhặt đồ) — thuộc **M3** và **M4**.

---

## 2. Cấu hình bổ sung trong `mods/sacred-ai/mod.lua`

Bổ sung các `settings` sau vào `mod.lua` (giữ nguyên `pipes`, `keys`, và các setting M1):

| ID | Kiểu | Mặc định | Min / Max / Step | Mô tả |
|---|---|---|---|---|
| `heal_enabled` | `boolean` | `true` | — | Bật/tắt tự động uống bình máu |
| `heal_threshold` | `number` | `55` | `15 / 95 / 5` | Ngưỡng % HP kích hoạt uống bình máu |
| `heal_cooldown` | `number` | `1.5` | `0.5 / 5.0 / 0.25` | Thời gian chờ tối thiểu giữa 2 lần uống bình (giây) |
| `yield_grace_sec` | `number` | `0.8` | `0.2 / 3.0 / 0.1` | Thời gian chờ sau khi người chơi ngừng di chuyển trước khi AI tiếp quản đánh |
| `attack_cooldown` | `number` | `0.35` | `0.15 / 1.5 / 0.05` | Cooldown giữa các lệnh `order_attack` |

---

## 3. Đặc tả Máy trạng thái & Control Handoff (`main.lua`)

### 3.1 Các trạng thái (`mode`)
- `DISABLED`: Mod đang tắt (`active == false`).
- `YIELDING`: Người chơi đang di chuyển hoặc đang trong khoảng chờ `yield_timer > 0`.
- `COMBAT`: `active == true`, không `YIELDING`, và có ít nhất 1 quái hợp lệ trong `combat_radius`.
- `IDLE`: `active == true`, không `YIELDING`, và không có quái trong `combat_radius`.

### 3.2 Logic phát hiện người chơi di chuyển (Phân biệt với AI chase)
Dựa trên dữ liệu thực tế từ M1: `hero:action()` trả về `'walking'` khi di chuyển và `'idle'` khi đứng yên (ngoài ra có `'ability'` / `'busy'` khi đang tung chiêu).

Để tránh nhầm lẫn giữa **người chơi click di chuyển** và **nhân vật tự bước tới đánh quái do `hero:order_attack(target)`**:
1. Khi Lua gọi `hero:order_attack(target)`, lưu lại `current_target = target` và `last_target_dist = hero:distance(target)`.
2. Ở mỗi `simulation.tick(dt)`:
   - Nếu `hero:action() == 'walking'`:
     - **Trường hợp A (Không có mục tiêu AI):** `current_target == nil` hoặc không hợp lệ → Chắc chắn người chơi đang tự di chuyển → đặt `yield_timer = yield_grace_sec`.
     - **Trường hợp B (Người chơi chạy thoát khỏi quái):** `current_target` có tồn tại, nhưng khoảng cách `hero:distance(current_target)` **tăng lên** so với `last_target_dist + 15` (người chơi click chạy hướng khác) → xóa `current_target = nil`, đặt `yield_timer = yield_grace_sec`.
     - **Trường hợp C (AI đang chase):** Khoảng cách tới `current_target` đang giảm dần → cập nhật `last_target_dist` và không kích hoạt `YIELDING`.
   - Nếu `yield_timer > 0`:
     - Nếu `hero:action() == 'walking'`, giữ nguyên/gia hạn `yield_timer = yield_grace_sec`.
     - Ngược lại, giảm `yield_timer = math.max(0, yield_timer - dt)`.

---

## 4. Đặc tả Vòng lặp `simulation.tick(dt)`

Thứ tự ưu tiên thực thi trong mỗi tick khi `active == true` và `hero` còn sống:

1. **Cập nhật bộ đếm thời gian:**
   - Giảm `heal_cooldown_left`, `order_cooldown`, và cập nhật logic `yield_timer` (mục 3.2).
2. **Tầng 1 — Auto-Heal (Luôn chạy cả khi `YIELDING`):**
   - Nếu `heal_enabled` và `heal_cooldown_left <= 0`:
     - Đọc `hp = hero:hp()`, `max_hp = hero:max_hp()`.
     - Nếu `(hp / max_hp) * 100 < heal_threshold`:
       - Gọi `local ok = hero:drink_potion('health')` (theo [auto-heal/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/auto-heal/main.lua)).
       - Đặt `heal_cooldown_left = ok and heal_cooldown or 1.0`.
3. **Tầng 2 — Kiểm tra Nhường quyền (`YIELDING`):**
   - Nếu `yield_timer > 0`:
     - Đặt `mode = 'YIELDING'`.
     - **Dừng tại đây** (không gọi `order_attack`), chỉ cho phép gửi `StateSnapshot` lên Python nếu pipe đang kết nối.
4. **Tầng 3 — Combat Fallback (`order_attack`):**
   - Bỏ qua nếu `action == 'ability'` hoặc `action == 'busy'`.
   - Kiểm tra `is_valid_target(hero, current_target, combat_radius)`. Nếu không hợp lệ, tìm quái gần nhất trong `combat_radius` (cùng `layer`).
   - Nếu có `current_target`:
     - Đặt `mode = 'COMBAT'`.
     - Nếu vừa đổi mục tiêu (`switched`) hoặc (`action == 'idle'` và `order_cooldown <= 0`):
       - Gọi `hero:order_attack(current_target)`.
       - Đặt `order_cooldown = attack_cooldown`, `last_target_dist = hero:distance(current_target)`.
   - Ngược lại: đặt `mode = 'IDLE'`.
5. **Tầng 4 — Gửi `StateSnapshot` (nếu `pipe:connected()`):**
   - Bổ sung trường `player_moving = (yield_timer > 0)` vào `snapshot.hero` và `snapshot.mode = mode` trước khi gửi qua `pipe:send`.

---

## 5. Đặc tả HUD Overlay (`draw`)

Cập nhật dòng 1 HUD ở `(24, 52)` để phản ánh đúng trạng thái M2:
- Khi `active == false`: `AI: OFF (F9) | Pipe: <Connected/Waiting>` (màu xám `0xFFB0B0B0`).
- Khi `active == true`:
  - `mode == 'YIELDING'` → màu vàng cam `0xFFFFB040`, text: `AI: YIELDING (F9) | Pipe: ... | Seq: ...`
  - `mode == 'COMBAT'` → màu xanh lá `0xFF80FF80`
  - `mode == 'IDLE'` → màu xanh dương nhạt `0xFF80D0FF`

---

## 6. Kịch bản Kiểm thử & Tiêu chí Nghiệm thu (Test Plan M2)

| ID | Kịch bản kiểm thử | Kết quả kỳ vọng |
|---|---|---|
| **TC-M2-01** | Bật `F9`, click chuột chạy qua bãi quái | HUD chuyển `AI: YIELDING`; nhân vật chạy mượt theo chuột người chơi, không bị quay đầu lại đánh quái. |
| **TC-M2-02** | Đứng yên lại trong bãi quái > `0.8s` (`yield_grace_sec`) | HUD chuyển `AI: COMBAT`; nhân vật tự động chọn quái gần nhất và đánh cho đến khi hết quái trong tầm. |
| **TC-M2-03** | Đang đánh quái (`COMBAT`), người chơi click chuột chạy ra xa | Phát hiện khoảng cách tới `current_target` tăng → lập tức chuyển `YIELDING`, ngừng đánh và chạy theo hướng người chơi click. |
| **TC-M2-04** | HP tụt dưới `55%` (cả lúc đang `COMBAT` lẫn đang chạy `YIELDING`) | Tự động uống bình máu (`drink_potion('health')`) và tuân thủ `heal_cooldown`. |
| **TC-M2-05** | Tắt Python Server, chỉ bật game + `F9` | Toàn bộ Auto-Heal, `YIELDING`, và Auto-Attack fallback vẫn hoạt động bình thường không phụ thuộc Pipe. |
