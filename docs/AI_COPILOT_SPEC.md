# Đặc tả Kỹ thuật: Sacred AI Co-pilot (Spec-Driven Design)

Tài liệu này mô tả đặc tả kỹ thuật cho dự án **Sacred AI Co-pilot** — hệ thống trợ lý AI chơi game **Sacred Gold** sử dụng mô hình ngôn ngữ cục bộ (Local LLM 3B–9B) làm bộ não chiến thuật, kết hợp với mod Lua chạy trên nền **Sacred Gear** (`SacredGear.dll`) để đọc môi trường và thực thi hành động thời gian thực.

---

## 1. Tổng quan & Phạm vi (Overview & Scope)

### 1.1 Mô hình phối hợp (Hybrid Tactical Co-pilot)
Hệ thống vận hành theo nguyên tắc chia tách rõ ràng giữa **Điều hướng (Người chơi)**, **Phản xạ tức thời (Lua)** và **Chiến thuật (Local LLM)**:

| Thành phần | Trách nhiệm chính | Tần suất / Độ trễ |
|---|---|---|
| **Người chơi** | Điều khiển di chuyển, khám phá bản đồ, dẫn đường làm quest, chạy thoát khi nguy hiểm | Thời gian thực (chủ động) |
| **Mod Lua (`sacred-ai`)** | Đọc trạng thái game, phát hiện người chơi đang di chuyển để nhường quyền, bơm máu khẩn cấp, giữ buff, đánh thường nối nhịp, thực thi lệnh từ AI, vẽ HUD | Mỗi `simulation.tick` (~16–33ms) |
| **Python Brain Server + Local LLM** | Phân tích bối cảnh chiến trận, chọn mục tiêu ưu tiên, chọn Combat Art / Spell / Combo phù hợp, lọc và ra lệnh nhặt đồ giá trị | Bất đồng bộ (~300–1500ms / lượt) |

### 1.2 Ràng buộc kỹ thuật (Technical Constraints)
- **Không chặn luồng game (Non-blocking):** Toàn bộ Lua mod chạy trên main engine thread của `Sacred.exe` (xem [Gear.md](Gear.md)). Tuyệt đối không thực hiện tác vụ chờ đồng bộ; mọi giao tiếp với AI đi qua `gear.pipe` bất đồng bộ.
- **Sandbox Lua:** Mod không có `io`, `os.execute`, `socket`, `ffi`. Mọi trao đổi dữ liệu ra ngoài bắt buộc thông qua `gear.pipe.open(name)` và `gear.json`.
- **Phạm vi chế độ chơi:** Ưu tiên Single-player (`gear.world.can_change()` / `gear.inv.can_change()`).

---

## 2. Kiến trúc Hệ thống (System Architecture)

```mermaid
flowchart LR
    subgraph Game["Sacred.exe + SacredGear.dll"]
        Tick["Lua: simulation.tick\n(Reflex & Handoff)"]
        Snap["Lua: State Collector\n(gear.world / gear.inv)"]
        Exec["Lua: Tactical Executor\n(order_attack / order_ability / pickup)"]
        HUD["Lua: draw\n(gear.ui.text / gear.toast)"]
        PipeClient["gear.pipe.open('sacred_ai')"]
    end

    subgraph External["Tiến trình ngoài (Python Brain Server)"]
        PipeSrv["Named Pipe Server\n(\\\\.\\pipe\\sacred_ai)"]
        StateMgr["Context & Rate Limiter"]
        LLM["Ollama / llama.cpp\n(3B-9B JSON Output)"]
    end

    Tick --> Snap
    Snap --> PipeClient
    PipeClient <-->|"16-bit LE Length + UTF-8 JSON"| PipeSrv
    PipeSrv --> StateMgr
    StateMgr --> LLM
    LLM --> StateMgr
    StateMgr --> PipeSrv
    PipeClient --> Exec
    Exec --> HUD
```

---

## 3. Đặc tả Giao thức IPC (`gear.pipe`)

### 3.1 Lớp truyền tải (Transport Layer)
- **Kênh giao tiếp:** Windows Named Pipe `\\.\pipe\sacred_ai` (khai báo `pipes = { 'sacred_ai' }` trong `mod.lua`).
- **Đóng gói (Framing):** Theo chuẩn của `gear.pipe` trong [GearApi.md](GearApi.md): mỗi thông điệp gồm **2 bytes header** (số nguyên không dấu 16-bit Little-Endian biểu thị độ dài payload) theo sau bởi **chuỗi UTF-8 JSON**.
- **Quản lý kết nối:** `gear.pipe` tự động reconnect khi Python Server khởi động hoặc ngắt kết nối. Mod Lua phải hoạt động an toàn ở chế độ **Reflex-only** khi pipe chưa kết nối.

### 3.2 Thông điệp `StateSnapshot` (Lua → Python)
Mod Lua gửi bản chụp trạng thái định kỳ mỗi `snapshot_interval` (mặc định `0.6s`) hoặc ngay lập tức khi có biến cố lớn (máu tụt sâu, xuất hiện quái mới) nếu không có request nào đang chờ quá lâu.

```json
{
  "type": "state",
  "seq": 42,
  "ts": 1733396659.12,
  "mode": "COMBAT",
  "hero": {
    "hp": 420,
    "max_hp": 600,
    "x": 12450,
    "y": 8930,
    "layer": 0,
    "action": "idle",
    "casting": 0,
    "player_moving": false
  },
  "abilities": [
    { "id": 512, "name": "Meteor", "ready": true, "cooldown_left": 0.0 },
    { "id": 513, "name": "Ice Shards", "ready": false, "cooldown_left": 2.4 }
  ],
  "enemies": [
    { "id": 10841, "name": "Goblin Shaman", "hp": 180, "max_hp": 200, "dist": 190, "x": 12610, "y": 8990 },
    { "id": 10845, "name": "Goblin Warrior", "hp": 240, "max_hp": 240, "dist": 110, "x": 12520, "y": 8960 }
  ],
  "items": [
    { "id": 9021, "name": "Ring of Fire", "kind": "RING", "rarity": "rare", "dist": 85 }
  ]
}
```

**Quy tắc tối giản payload (Token Optimization):**
- Chỉ gửi tối đa `N` quái gần nhất (mặc định `8`, sắp xếp theo `dist` tăng dần) trong bán kính chiến đấu (`combat_radius`).
- Chỉ gửi tối đa `M` vật phẩm rơi gần nhất (mặc định `6`) trong bán kính nhặt đồ (`loot_radius`).
- Không gửi lịch sử cũ; Python Server tự giữ bộ nhớ ngắn hạn nếu cần.

### 3.3 Thông điệp `TacticalCommand` (Python → Lua)
Local LLM trả về quyết định chiến thuật dạng JSON tuân thủ schema sau:

```json
{
  "type": "command",
  "seq": 42,
  "ttl": 1.5,
  "action": "cast_ability",
  "ability_id": 512,
  "target_id": 10841,
  "item_id": null,
  "reason": "Cast Meteor on Goblin Shaman + nearby pack"
}
```

| Trường | Kiểu | Mô tả |
|---|---|---|
| `action` | `string` | Một trong các giá trị: `"attack"`, `"cast_ability"`, `"pickup"`, `"hold"` |
| `target_id` | `integer \| null` | ID sinh vật mục tiêu cho `"attack"` hoặc `"cast_ability"` |
| `ability_id` | `integer \| null` | ID kỹ năng từ `hero:abilities()` cho `"cast_ability"` |
| `item_id` | `integer \| null` | ID vật phẩm mặt đất cho `"pickup"` |
| `ttl` | `number` | Thời gian hiệu lực của quyết định (giây) trước khi hết hạn |
| `reason` | `string` | Lý do ngắn gọn (< 60 ký tự) để hiển thị lên HUD Overlay |

---

## 4. Đặc tả Mod Lua (`mods/sacred-ai/`)

### 4.1 Cấu trúc thư mục
```text
mods/sacred-ai/
├── mod.lua       # Manifest: id, pipes, settings, keys
└── main.lua      # State machine, reflex layer, pipe client, HUD
```

### 4.2 Manifest (`mod.lua`)
- `id = 'sacred-ai'`
- `pipes = { 'sacred_ai' }`
- **Key binds (`keys`):**
  - `toggle`: Bật/tắt toàn bộ AI Co-pilot (mặc định phím tùy chọn trong Mods screen).
- **Settings (`settings`):**
  - `combat_radius` (số, mặc định `450`): Bán kính quét quái.
  - `loot_radius` (số, mặc định `250`): Bán kính quét đồ rơi.
  - `heal_threshold` (số %, mặc định `55`): Ngưỡng HP tự động uống bình máu.
  - `yield_grace_sec` (số giây, mặc định `0.8`): Thời gian chờ sau khi người chơi ngừng di chuyển trước khi AI tiếp quản đánh/nhặt đồ.

### 4.3 Máy trạng thái & Nhường quyền (State Machine & Control Handoff)

```mermaid
stateDiagram-v2
    [*] --> DISABLED
    DISABLED --> IDLE: Hotkey Toggle ON
    IDLE --> DISABLED: Hotkey Toggle OFF
    COMBAT --> DISABLED: Hotkey Toggle OFF
    LOOT --> DISABLED: Hotkey Toggle OFF
    YIELDING --> DISABLED: Hotkey Toggle OFF

    IDLE --> YIELDING: Phát hiện người chơi di chuyển
    COMBAT --> YIELDING: Phát hiện người chơi di chuyển
    LOOT --> YIELDING: Phát hiện người chơi di chuyển

    YIELDING --> IDLE: Người chơi dừng > yield_grace_sec
    IDLE --> COMBAT: Có quái trong combat_radius
    COMBAT --> LOOT: Hết quái & có đồ trong loot_radius
    LOOT --> IDLE: Hết đồ hoặc AI trả "hold"
    COMBAT --> IDLE: Hết quái & không có đồ
```

**Cơ chế phát hiện người chơi đang di chuyển (`player_moving`):**
- Mod theo dõi vị trí `(x, y)` và `hero:action()` giữa các tick.
- Nếu nhân vật đang di chuyển (`MOVE`) mà **không phải** do lệnh `order_attack` / `pickup` gần nhất của AI ban ra, hệ thống ghi nhận người chơi đang chủ động điều khiển và đặt bộ đếm `yield_timer = yield_grace_sec`.
- Trong trạng thái `YIELDING`:
  - **Được phép:** Bơm máu (`hero:drink_potion('health')`), duy trì buff (nếu không làm khựng di chuyển).
  - **Cấm:** Gọi `order_attack`, `order_ability`, `pickup`, `order_move` để tuyệt đối không giành chuột của người chơi.

### 4.4 Tầng Phản xạ & Thực thi (Reflex & Execution Layer)
Chạy trong `gear.on('simulation.tick', function(dt) ... end)`:
1. **Auto-Heal (Ưu tiên cao nhất):** Nếu `(hp / max_hp) * 100 < heal_threshold` và hết potion cooldown → gọi `hero:drink_potion('health')`.
2. **Kiểm tra trạng thái `active` và `YIELDING`:** Nếu tắt hoặc đang nhường quyền, kết thúc tick.
3. **Thực thi `TacticalCommand` hiện tại (nếu còn `ttl`):**
   - `"cast_ability"`: Kiểm tra `target` còn tồn tại & chưa chết, gọi `hero:order_ability(ability_id, target)`. Nếu cast thành công, đánh dấu lệnh đã tiêu thụ để tránh spam.
   - `"attack"`: Gọi `hero:order_attack(target)` với cooldown tối thiểu (`0.35s`) tương tự [auto-attack/main.lua](file:///D:/GOG%20Games/sacred%20mod/mods/auto-attack/main.lua).
   - `"pickup"`: Gọi `hero:pickup(item)`.
4. **Fallback khi chờ LLM / mất kết nối:** Nếu đang ở `COMBAT` mà chưa có lệnh từ LLM (hoặc lệnh đã hết hạn), Lua tự động đánh thường vào quái gần nhất trong `combat_radius`.

### 4.5 Giao diện HUD Overlay (`draw`)
Chạy trong `gear.on('draw', function(state) ... end)` khi `state.mode == 'game'`:
- Hiển thị ở góc màn hình bằng `gear.ui.text`:
  - Dòng 1: Trạng thái AI (`AI: COMBAT`, `AI: YIELDING`, `AI: LOOT`, `AI: IDLE`) + trạng thái Pipe (`Pipe: OK` / `Pipe: Wait`).
  - Dòng 2: Quyết định mới nhất từ LLM (`reason`).
- Khi bấm phím tắt bật/tắt: gọi `gear.toast.show(...)`.

---

## 5. Đặc tả Python Brain Server & Local LLM

### 5.1 Thành phần Python Server
- **Pipe Server:** Tạo `\\.\pipe\sacred_ai` (sử dụng `pywin32` / `win32pipe`), hỗ trợ đọc/ghi frame 16-bit LE + UTF-8 JSON.
- **Rate Limiter & Deduplication:**
  - Nếu `mode == "IDLE"` hoặc `"YIELDING"` và không có quái/đồ xung quanh → bỏ qua gọi LLM, trả ngay `{"action": "hold", "reason": "Standby"}`.
  - Nếu đang có một request gửi tới Ollama chưa xong → drop snapshot mới đến để tránh dồn hàng đợi (queue buildup).

### 5.2 Hợp đồng Prompt & Structured Output (Ollama / llama.cpp)
- Sử dụng API `/api/chat` (Ollama) hoặc `/v1/chat/completions` (llama.cpp) với tham số `format` (JSON Schema) ép model chỉ trả về đúng cấu trúc `TacticalCommand`.
- **System Prompt định hướng:**
  - Chọn `"cast_ability"` khi có từ 2+ quái gần nhau (ưu tiên skill AoE) hoặc gặp quái HP cao/Boss khi skill sẵn sàng.
  - Chọn `"attack"` vào quái HP thấp nhất hoặc tầm xa/pháp sư nếu skill đang cooldown.
  - Chọn `"pickup"` chỉ khi hết quái (`enemies` rỗng) và vật phẩm có phẩm chất tốt (Unique, Set, Rare, Rune, Potion); bỏ qua đồ trắng rác.
  - Luôn giữ `reason` dưới 60 ký tự.

---

## 6. Lộ trình Triển khai & Tiêu chí Nghiệm thu (Milestones)

| Giai đoạn | Mục tiêu | Tiêu chí nghiệm thu (Acceptance Criteria) |
|---|---|---|
| **M1: Pipe Echo Prototype** | Kết nối 2 chiều `gear.pipe` ↔ Python | Mod `sacred-ai` load không lỗi; Python nhận được `StateSnapshot` JSON từ game; HUD trong game hiển thị được chuỗi phản hồi test từ Python. |
| **M2: Reflex & Handoff** | Hoàn thiện vòng lặp an toàn trong Lua | Người chơi click chạy không bị AI giật lại (`YIELDING` hoạt động); đứng yên trong bãi quái thì tự đánh & tự uống máu dưới ngưỡng HP. |
| **M3: LLM Tactical Combat** | Tích hợp Ollama/llama.cpp (3B–9B) | LLM nhận state và trả `TacticalCommand` hợp lệ 100% (JSON schema); nhân vật thực thi được `order_ability` và `order_attack` theo chỉ định của LLM với độ trễ chấp nhận được (< 1.5s). |
| **M4: Smart Looting & Tuning** | Nhặt đồ thông minh & tối ưu prompt | Khi hết quái, AI chọn nhặt đúng đồ giá trị (`hero:pickup`) và bỏ qua đồ rác; tinh chỉnh prompt giảm token thừa. |
