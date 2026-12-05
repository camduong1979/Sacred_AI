# Đặc tả Chi tiết Giai đoạn M1: Pipe Echo Prototype

Tài liệu này chi tiết hóa **Milestone M1** từ [AI_COPILOT_SPEC.md](AI_COPILOT_SPEC.md), làm cơ sở để lập trình và nghiệm thu kết nối 2 chiều giữa **Sacred Gold (Mod Lua)** và **Python Brain Server** qua `gear.pipe`.

---

## 1. Mục tiêu & Phạm vi M1

### 1.1 Trong phạm vi (In-Scope)
- Tạo khung mod `mods/sacred-ai/` (`mod.lua`, `main.lua`) nạp thành công trên `SacredGear.dll`.
- Thiết lập kết nối Named Pipe `\\.\pipe\sacred_ai` (16-bit Little-Endian length-prefixed UTF-8 JSON) theo chuẩn `gear.pipe` trong [GearApi.md](GearApi.md).
- Mod Lua đọc trạng thái Hero + danh sách quái lân cận, gửi `StateSnapshot` định kỳ sang Python.
- Python Server nhận `StateSnapshot`, log ra terminal, và trả về `TacticalCommand` giả lập (`action = "hold"`).
- Mod Lua hiển thị trạng thái kết nối và chuỗi `reason` nhận được lên HUD trong game.

### 1.2 Ngoài phạm vi (Out-of-Scope)
- Chưa gọi Local LLM (Ollama / llama.cpp).
- Chưa thực thi hành động chiến đấu/nhặt đồ (`order_attack`, `order_ability`, `pickup`).
- Chưa cài đặt Auto-Heal và cơ chế nhường quyền `YIELDING`.

---

## 2. Cấu trúc File bàn giao (Deliverables)

```text
mods/
├── sacred-ai/
│   ├── mod.lua                  # Khai báo manifest, pipes, keys, settings
│   └── main.lua                 # Pipe client, state collector, HUD overlay
└── docs/
    └── M1_PIPE_ECHO_SPEC.md     # Tài liệu này

tools/sacred-ai-brain/           # (Đặt ngoài thư mục mods/ hoặc repo riêng)
├── requirements.txt             # pywin32
└── pipe_echo_server.py          # Windows Named Pipe Server & Echo responder
```

---

## 3. Đặc tả Mod Lua (`mods/sacred-ai/`)

### 3.1 `mod.lua`
Manifest tuân thủ `GearModManifest`:
- `id = 'sacred-ai'`
- `name = 'Sacred AI Co-pilot'`
- `version = '0.1.0'`
- `pipes = { 'sacred_ai' }` *(Bắt buộc: `gear.pipe.open('sacred_ai')` sẽ báo lỗi nếu không khai báo ở đây)*
- `keys`:
  - `{ id = 'toggle', label = 'Toggle AI Co-pilot', default = 'f9' }`
- `settings`:
  - `snapshot_interval`: `{ type = 'number', min = 0.2, max = 5.0, step = 0.1, default = 0.6 }`
  - `combat_radius`: `{ type = 'number', min = 200, max = 1200, step = 50, default = 450 }`
  - `max_enemies`: `{ type = 'number', min = 1, max = 16, step = 1, default = 8 }`

### 3.2 `main.lua` — Quản lý Pipe & Vòng đời
1. **Khởi tạo Pipe:**
   - Gọi `local pipe = gear.pipe.open('sacred_ai')` khi load mod.
   - Đăng ký các callback:
     - `pipe.on_connect`: đặt `pipe_connected = true`, ghi log/cập nhật trạng thái HUD.
     - `pipe.on_disconnect`: đặt `pipe_connected = false`, xóa `last_reason` hoặc đổi thành `'Pipe disconnected'`.
     - `pipe.on_message(text)`: giải mã `local msg, err = gear.json.decode(text)`. Nếu hợp lệ và `type(msg) == 'table'`, lưu `last_reply = msg`.
2. **Dọn dẹp vòng đời (Lifecycle):**
   - `session.start`, `session.stop`, `savegame.changed`: reset `active = false`, `seq = 0`, `tick_accum = 0`, `last_reply = nil`.
   - `unload`: gọi `pipe:close()` nếu `pipe` tồn tại.
3. **Bật/Tắt (`gear.keys.on('toggle', ...)`):**
   - Đảo trạng thái `active`.
   - Hiển thị thông báo bằng `gear.toast.show({ title = active and 'Sacred AI: ON' or 'Sacred AI: OFF', ... })`.

### 3.3 `main.lua` — Thu thập & Gửi `StateSnapshot`
Trong `gear.on('simulation.tick', function(dt) ... end)`:
1. Nếu `not active` hoặc `not pipe:connected()` → `return`.
2. Cộng dồn `tick_accum = tick_accum + dt`. Nếu `tick_accum < snapshot_interval` → `return`.
3. Đặt lại `tick_accum = 0`.
4. Lấy `local hero = gear.world.hero()`. Nếu `not hero` hoặc `hero:is_dead()` → `return`.
5. Đọc thông số Hero (dùng API từ [GearApi.md](GearApi.md)):
   - `local x, y, layer = hero:position()`
   - `local hp, max_hp = hero:hp(), hero:max_hp()`
   - `local action = hero:action() or 'unknown'`
   - `local in_combat = hero:in_combat()`
6. Quét quái gần nhất:
   - Gọi `gear.world.creatures_near(x, y, combat_radius, { layer = layer })`.
   - Lọc các creature thỏa `hero:is_enemy(c)` và `not c:is_dead()`.
   - Tạo mảng `enemies` (tối đa `max_enemies` phần tử; `creatures_near` trả về danh sách gần trước hoặc sắp xếp lại theo `dist` tăng dần):
     - `id = c.id` *(lưu ý: `id` là field của `Creature`, không phải method)*
     - `name = c:display_name() or c:name() or c:type_name() or 'Unknown'`
     - `hp = c:hp() or 0`, `max_hp = c:max_hp() or 0`
     - `dist = math.floor(hero:distance(c) or 0)`
7. Tăng `seq = seq + 1`, đóng gói table `snapshot` và gọi:
   ```lua
   local ok_json, payload = pcall(gear.json.encode, snapshot)
   if ok_json and payload then
       pipe:send(payload)
   end
   ```

### 3.4 `main.lua` — HUD Overlay (`draw`)
Trong `gear.on('draw', function(state) ... end)`:
- Nếu `state.mode ~= 'game'` → `return`.
- Vẽ tối đa 2 dòng chữ bằng `gear.ui.text(text, x, y, { color = ..., shadow = true })` (tọa độ đề xuất `x = 24, y = 52` để không đè lên chữ của `auto-attack` ở `y = 24`):
  - **Dòng 1 (Trạng thái):** `AI: ON/OFF | Pipe: Connected/Waiting | Seq: <seq>`
  - **Dòng 2 (Phản hồi Echo):** `Echo: <last_reply.reason>` (chỉ hiện khi `active` và có `last_reply`).

---

## 4. Đặc tả Python Pipe Echo Server (`pipe_echo_server.py`)

### 4.1 Yêu cầu môi trường
- Python 3.10+ trên Windows.
- Thư viện: `pywin32` (`pip install pywin32`).

### 4.2 Khởi tạo Named Pipe & Framing
- **Tên Pipe:** `r'\\.\pipe\sacred_ai'`
- **Cấu hình `win32pipe.CreateNamedPipe`:**
  - `openMode`: `win32pipe.PIPE_ACCESS_DUPLEX`
  - `pipeMode`: `win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT`
  - `nMaxInstances`: `1`
  - `nOutBufferSize`: `65536`, `nInBufferSize`: `65536`
- **Hàm `read_exact(handle, n)`:** Đọc lặp cho tới khi đủ `n` bytes (tránh trường hợp `ReadFile` trả về mảnh nhỏ).
- **Hàm `read_frame(handle)`:**
  1. Đọc 2 bytes header: `length = struct.unpack('<H', read_exact(handle, 2))[0]`.
  2. Nếu `length == 0` → trả về `None`.
  3. Đọc `length` bytes payload → `json.loads(payload.decode('utf-8'))`.
- **Hàm `write_frame(handle, data_dict)`:**
  1. `body = json.dumps(data_dict, ensure_ascii=False).encode('utf-8')`
  2. Kiểm tra `len(body) <= 65535` (giới hạn 16-bit unsigned).
  3. `frame = struct.pack('<H', len(body)) + body`
  4. `win32file.WriteFile(handle, frame)`

### 4.3 Vòng lặp xử lý & Echo Logic
1. Server chạy vòng lặp vô tận (`while True`):
   - Tạo pipe instance → `win32pipe.ConnectNamedPipe(pipe, None)` (chờ Sacred.exe kết nối).
   - Khi có kết nối, đọc từng frame `StateSnapshot`:
     - In tóm tắt ra terminal: `[seq=42] HP=420/600 | Enemies=3 | Action=idle`.
     - Tạo phản hồi Echo:
       ```python
       reply = {
           "type": "command",
           "seq": state.get("seq", 0),
           "ttl": 1.5,
           "action": "hold",
           "ability_id": None,
           "target_id": None,
           "item_id": None,
           "reason": f"Echo #{state.get('seq', 0)}: {len(state.get('enemies', []))} enemies, HP {hero.get('hp')}/{hero.get('max_hp')}",
       }
       ```
     - Gọi `write_frame(pipe, reply)`.
   - Khi client ngắt kết nối (`pywintypes.error` mã `109` `ERROR_BROKEN_PIPE` hoặc `232` `ERROR_NO_DATA`):
     - Log `Client disconnected`, đóng handle (`win32file.CloseHandle(pipe)`), quay lại đầu vòng lặp chờ client mới.

---

## 5. Kịch bản Kiểm thử & Tiêu chí Nghiệm thu (Test Plan)

| ID | Kịch bản kiểm thử | Kết quả kỳ vọng |
|---|---|---|
| **TC-01** | Chạy `pipe_echo_server.py` trước → mở `Sacred.exe` vào game → bấm `F9` bật mod | HUD hiển thị `AI: ON \| Pipe: Connected`; console Python in `StateSnapshot` mỗi `0.6s`; dòng 2 HUD cập nhật `Echo #<seq>: ...`. |
| **TC-02** | Mở `Sacred.exe` vào game trước (`Pipe: Waiting`) → sau đó mới chạy `pipe_echo_server.py` | Trong vòng vài giây, `gear.pipe` tự reconnect thành công, HUD chuyển sang `Pipe: Connected` và bắt đầu nhận Echo. |
| **TC-03** | Tắt nóng `pipe_echo_server.py` (`Ctrl+C`) khi đang bật AI trong game | Game không bị đơ/crash; HUD chuyển về `Pipe: Waiting`; FPS vẫn bình thường. |
| **TC-04** | Bấm `F9` tắt AI (`AI: OFF`) | Mod ngừng gửi `StateSnapshot` lên Python; hiện Toast `Sacred AI: OFF`. |
| **TC-05** | Đứng gần nhóm quái (`>= 2` enemies) và bật AI | `enemies` trong JSON chứa đúng `id`, `name`, `hp`, `max_hp`, `dist`; không có lỗi Lua trong `SacredGear.log`. |
