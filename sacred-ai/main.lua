local S = gear.settings

local snapshot_interval = S.get('snapshot_interval') or 0.6
local combat_snapshot_interval = S.get('combat_snapshot_interval') or 0.4
local combat_radius = S.get('combat_radius') or 450
local max_enemies = S.get('max_enemies') or 8
local heal_enabled = S.get('heal_enabled')
if heal_enabled == nil then
    heal_enabled = true
end
local heal_threshold = S.get('heal_threshold') or 55
local heal_cooldown = S.get('heal_cooldown') or 1.5
local yield_grace_sec = S.get('yield_grace_sec') or 0.8
local attack_cooldown = S.get('attack_cooldown') or 0.20
local cast_wait_sec = S.get('cast_wait_sec') or 0.5
local loot_enabled = S.get('loot_enabled')
if loot_enabled == nil then
    loot_enabled = true
end
local loot_radius = S.get('loot_radius') or 250
local max_items = S.get('max_items') or 6

local active = false
local pipe_connected = false
local seq = 0
local tick_accum = 0
local last_reply = nil
local active_cmd = nil

local mode = 'DISABLED'
local current_target = nil
local last_target_dist = nil
local order_cooldown = 0
local heal_cooldown_left = 0
local loot_cooldown = 0
local yield_timer = 0
local cast_wait_elapsed = 0
local ability_name_cache = {}
local loot_ignore_until = {}

gear.toast.options({ seconds = 2 })

local pipe = gear.pipe.open('sacred_ai')

pipe.on_connect = function()
    pipe_connected = true
end

pipe.on_disconnect = function()
    pipe_connected = false
    active_cmd = nil
end

pipe.on_message = function(text)
    local msg, err = gear.json.decode(text)
    if type(msg) == 'table' then
        last_reply = msg
        if msg.type == 'command' then
            local incoming_action = msg.action or 'hold'
            local now = os.clock()
            local pending_cast = active_cmd ~= nil
                and active_cmd.action == 'cast_ability'
                and not active_cmd.ability_used
                and now <= active_cmd.expires_at
            local buff_preempt = pending_cast
                and incoming_action == 'cast_ability'
                and msg.self_cast == true
                and not active_cmd.self_cast
            local keep_pending_cast = pending_cast and not buff_preempt
            if keep_pending_cast then
                if incoming_action == 'cast_ability' then
                    print(string.format('[sacred-ai] cast dropped new=%s (keeping pending=%s)',
                        tostring(msg.ability_id), tostring(active_cmd.ability_id)))
                end
            else
                active_cmd = {
                    action = incoming_action,
                    target_id = msg.target_id,
                    ability_id = msg.ability_id,
                    item_id = msg.item_id,
                    self_cast = msg.self_cast == true,
                    expires_at = now + (tonumber(msg.ttl) or 1.8),
                    reason = msg.reason or '',
                    ability_used = false,
                    retries_left = 1,
                    item_used = false,
                }
                cast_wait_elapsed = 0
            end
        end
    elseif err then
        print('[sacred-ai] JSON decode error: ' .. tostring(err))
    end
end

gear.on('settings.changed', function(id, value)
    if id == 'snapshot_interval' then
        snapshot_interval = value
    elseif id == 'combat_snapshot_interval' then
        combat_snapshot_interval = value
    elseif id == 'combat_radius' then
        combat_radius = value
    elseif id == 'max_enemies' then
        max_enemies = value
    elseif id == 'heal_enabled' then
        heal_enabled = value
    elseif id == 'heal_threshold' then
        heal_threshold = value
    elseif id == 'heal_cooldown' then
        heal_cooldown = value
    elseif id == 'yield_grace_sec' then
        yield_grace_sec = value
    elseif id == 'attack_cooldown' then
        attack_cooldown = value
    elseif id == 'cast_wait_sec' then
        cast_wait_sec = value
    elseif id == 'loot_enabled' then
        loot_enabled = value
    elseif id == 'loot_radius' then
        loot_radius = value
    elseif id == 'max_items' then
        max_items = value
    end
end)

local function reset_state()
    active = false
    mode = 'DISABLED'
    seq = 0
    tick_accum = 0
    last_reply = nil
    active_cmd = nil
    current_target = nil
    last_target_dist = nil
    order_cooldown = 0
    heal_cooldown_left = 0
    loot_cooldown = 0
    yield_timer = 0
    cast_wait_elapsed = 0
    loot_ignore_until = {}
end

gear.on('session.start', reset_state)
gear.on('session.stop', reset_state)
gear.on('savegame.changed', reset_state)

gear.on('unload', function()
    if pipe then
        pipe:close()
    end
end)

gear.keys.on('toggle', function()
    active = not active
    tick_accum = 0
    current_target = nil
    last_target_dist = nil
    order_cooldown = 0
    yield_timer = 0
    cast_wait_elapsed = 0
    active_cmd = nil
    if not active then
        mode = 'DISABLED'
        last_reply = nil
    else
        mode = 'IDLE'
    end

    gear.toast.show({
        title = active and 'Sacred AI: ON' or 'Sacred AI: OFF',
        color = active and 0xFF60E060 or 0xFFE06060,
    })
end)

local function is_valid_target(hero, target, max_radius)
    if not target or not target:exists() or target:is_dead() then
        return false
    end
    if not hero:is_enemy(target) then
        return false
    end
    local dist = hero:distance(target)
    return dist ~= nil and dist <= max_radius
end

local function scan_enemies(hero, x, y, layer)
    local nearby = gear.world.creatures_near(x, y, combat_radius, { layer = layer })
    local list = {}

    for _, creature in ipairs(nearby) do
        if hero:is_enemy(creature) and not creature:is_dead() then
            local dist = hero:distance(creature)
            if dist ~= nil then
                list[#list + 1] = {
                    creature = creature,
                    dist = dist,
                }
            end
        end
    end

    table.sort(list, function(a, b)
        return a.dist < b.dist
    end)

    return list
end

local function find_scanned_by_id(scanned, target_id)
    if type(target_id) ~= 'number' then
        return nil
    end
    for _, entry in ipairs(scanned) do
        if entry.creature.id == target_id then
            return entry.creature
        end
    end
    return nil
end

local function get_ability_name(id)
    local cached = ability_name_cache[id]
    if cached then
        return cached
    end
    local rec = gear.data and gear.data.abilities and gear.data.abilities[id]
    local name = nil
    if rec and rec.name_text and rec.name_text > 0 and gear.text and gear.text.get then
        name = gear.text.get(rec.name_text)
    end
    if not name or name == '' then
        name = 'Ability ' .. tostring(id)
    end
    ability_name_cache[id] = name
    return name
end

local function collect_abilities(hero)
    local abilities = {}
    local raw = hero:abilities()
    if raw then
        for _, ab in ipairs(raw) do
            local total_lvl = (ab.level or 0) + (ab.bonus or 0)
            if total_lvl > 0 then
                local rec = gear.data and gear.data.abilities and gear.data.abilities[ab.id]
                abilities[#abilities + 1] = {
                    id = ab.id,
                    name = get_ability_name(ab.id),
                    art = ab.art == true,
                    ready = ab.ready == true,
                    regen = math.floor((ab.regen or 0) * 10) / 10,
                    regen_max = math.floor((ab.regen_max or 0) * 10) / 10,
                    target_mode = rec and rec.target_mode or nil,
                }
            end
        end
    end

    local combos = hero:combos()
    if combos then
        for _, c in ipairs(combos) do
            if c.arts and #c.arts > 0 then
                local total = c.total or 0
                local charge = c.charge or 0
                abilities[#abilities + 1] = {
                    id = c.id,
                    name = 'Combo ' .. tostring((c.slot or 0) + 1),
                    art = true,
                    combo = true,
                    ready = c.ready == true,
                    regen = math.floor(math.max(0, total - charge) * 10) / 10,
                    regen_max = math.floor(total * 10) / 10,
                }
            end
        end
    end

    return abilities
end

local function collect_active_buffs(hero)
    local entries = hero:effects()
    if not entries then
        return {}
    end

    local linked_to_ab = {}
    local base_to_ab = {}
    local raw_abs = hero:abilities()
    if raw_abs then
        local linked_fn = gear.classes and gear.classes.linked_spell
        local data_abs = gear.data and gear.data.abilities
        for _, ab in ipairs(raw_abs) do
            if type(ab.id) == 'number' then
                if linked_fn then
                    local lid = linked_fn(ab.id)
                    if type(lid) == 'number' and lid > 0 then
                        linked_to_ab[lid] = ab.id
                    end
                end
                local rec = data_abs and data_abs[ab.id]
                if rec and type(rec.base) == 'number' and rec.base > 0 and rec.base ~= ab.id then
                    base_to_ab[rec.base] = ab.id
                end
            end
        end
    end

    local seen = {}
    local active_buffs = {}
    local function push_id(id)
        if type(id) == 'number' and id > 0 and not seen[id] then
            seen[id] = true
            active_buffs[#active_buffs + 1] = id
        end
    end

    for _, entry in ipairs(entries) do
        local src = entry.source
        push_id(src)
        if type(src) == 'number' then
            push_id(linked_to_ab[src])
            push_id(base_to_ab[src])
        end
    end
    return active_buffs
end

local function try_auto_heal(hero)
    if not heal_enabled or heal_cooldown_left > 0 then
        return
    end

    local hp = hero:hp()
    local max_hp = hero:max_hp()
    if not hp or not max_hp or max_hp <= 0 then
        return
    end

    if (hp / max_hp) * 100 < heal_threshold then
        local ok = hero:drink_potion('health')
        heal_cooldown_left = ok and heal_cooldown or 1.0
    end
end

local function update_yield_state(hero, action, dt)
    if action == 'walking' then
        if not is_valid_target(hero, current_target, combat_radius) then
            current_target = nil
            last_target_dist = nil
            yield_timer = yield_grace_sec
            return
        end

        local dist = hero:distance(current_target)
        if last_target_dist ~= nil and dist ~= nil and dist > last_target_dist + 15 then
            current_target = nil
            last_target_dist = nil
            yield_timer = yield_grace_sec
            return
        end

        last_target_dist = dist
    elseif yield_timer > 0 then
        yield_timer = math.max(0, yield_timer - dt)
    end
end

local function scan_items(hero, x, y, layer)
    if not loot_enabled then
        return {}
    end
    local nearby = gear.world.items_near(x, y, loot_radius, { layer = layer })
    local now = os.clock()
    local list = {}

    for _, item in ipairs(nearby) do
        local ignore_ts = loot_ignore_until[item.id]
        if item.on_ground and (not ignore_ts or now > ignore_ts) then
            local dist = hero:distance(item.x, item.y)
            if dist ~= nil then
                list[#list + 1] = {
                    item = item,
                    dist = dist,
                }
            end
        end
    end

    table.sort(list, function(a, b)
        return a.dist < b.dist
    end)

    return list
end

local function send_snapshot(hero, x, y, layer, action, scanned, scanned_items)
    if not pipe or not pipe:connected() then
        return
    end

    local enemies = {}
    local action_enum = gear.classes and gear.classes.action
    local limit = math.min(#scanned, max_enemies)
    for i = 1, limit do
        local c = scanned[i].creature
        local act_str, act_state = c:action()
        local enemy_act = act_str or 'unknown'
        if action_enum then
            if act_state == action_enum.SHOOT then
                enemy_act = 'SHOOT'
            elseif act_state == action_enum.CAST then
                enemy_act = 'CAST'
            elseif act_state == action_enum.MELEE_STRIKE then
                enemy_act = 'MELEE'
            end
        end
        enemies[i] = {
            id = c.id,
            name = c:display_name() or c:name() or c:type_name() or 'Unknown',
            hp = c:hp() or 0,
            max_hp = c:max_hp() or 0,
            dist = math.floor(scanned[i].dist),
            action = enemy_act,
        }
    end

    local items = {}
    if scanned_items then
        local item_limit = math.min(#scanned_items, max_items)
        for i = 1, item_limit do
            local it = scanned_items[i].item
            local item_name = it.type_name or 'Item'
            if it.type and gear.data and gear.data.object_types and gear.data.object_types.display_name then
                item_name = gear.data.object_types:display_name(it.type) or item_name
            end
            items[i] = {
                id = it.id,
                name = item_name,
                category = it.category or 'unknown',
                quality = it.quality or 'normal',
                quality_rank = it.quality_rank or 1,
                gold = it.gold == true,
                quest = it.quest == true,
                potion = it.potion,
                dist = math.floor(scanned_items[i].dist),
            }
        end
    end

    seq = seq + 1
    local snapshot = {
        type = 'state',
        seq = seq,
        ts = os.clock(),
        mode = mode,
        hero = {
            class = hero:class() or hero:type_name() or 'default',
            hp = hero:hp() or 0,
            max_hp = hero:max_hp() or 0,
            x = x,
            y = y,
            layer = layer or 0,
            action = action,
            in_combat = hero:in_combat(),
            player_moving = yield_timer > 0,
        },
        abilities = collect_abilities(hero),
        active_buffs = collect_active_buffs(hero),
        enemies = enemies,
        items = items,
    }

    local ok, payload = pcall(gear.json.encode, snapshot)
    if ok and payload then
        pipe:send(payload)
    end
end

local function send_cast_result(ability_id, ok, err)
    if not pipe or not pipe:connected() then
        return
    end
    local msg = {
        type = 'cast_result',
        ability_id = ability_id,
        ok = ok == true,
        err = err and tostring(err) or nil,
    }
    local encoded_ok, payload = pcall(gear.json.encode, msg)
    if encoded_ok and payload then
        pipe:send(payload)
    end
end

local function resolve_cast_target(hero, scanned, target_id)
    local candidate = find_scanned_by_id(scanned, target_id)
    if candidate then
        local dist = hero:distance(candidate)
        if dist ~= nil and dist <= 300 then
            return candidate
        end
    end
    return scanned[1] and scanned[1].creature or nil
end

local function execute_combat(hero, x, y, layer, action)
    local scanned = scan_enemies(hero, x, y, layer)
    if #scanned == 0 then
        current_target = nil
        last_target_dist = nil
        mode = 'IDLE'
        return scanned
    end

    mode = 'COMBAT'
    local now = os.clock()
    local cmd_valid = active_cmd ~= nil and now <= active_cmd.expires_at

    if cmd_valid and active_cmd.action == 'cast_ability' and not active_cmd.ability_used then
        local waiting_swing = (action == 'attacking') and (cast_wait_elapsed < cast_wait_sec)
        if not waiting_swing and type(active_cmd.ability_id) == 'number' then
            local ab_id = active_cmd.ability_id
            local rec = gear.data and gear.data.abilities and gear.data.abilities[ab_id]
            local tmode = rec and rec.target_mode or nil
            local is_self = active_cmd.self_cast or tmode == 2 or tmode == 5

            local ok, err = false, nil
            local cast_target = nil
            if is_self then
                cast_target = hero
                ok, err = hero:order_ability(ab_id, hero)
            else
                cast_target = resolve_cast_target(hero, scanned, active_cmd.target_id)
                if cast_target then
                    if tmode == 3 then
                        local tx, ty = cast_target:position()
                        if tx and ty then
                            ok, err = hero:order_ability(ab_id, tx, ty)
                        else
                            ok, err = hero:order_ability(ab_id, cast_target)
                        end
                    else
                        ok, err = hero:order_ability(ab_id, cast_target)
                    end
                else
                    err = 'no_target'
                end
            end

            send_cast_result(ab_id, ok, err)

            if ok then
                active_cmd.ability_used = true
                cast_wait_elapsed = 0
                if is_self then
                    order_cooldown = math.max(attack_cooldown, 0.45)
                else
                    if cast_target then
                        current_target = cast_target
                        last_target_dist = hero:distance(cast_target)
                    end
                    order_cooldown = attack_cooldown
                end
                return scanned
            elseif (active_cmd.retries_left or 0) > 0 then
                active_cmd.retries_left = active_cmd.retries_left - 1
            else
                active_cmd.ability_used = true
                cast_wait_elapsed = 0
            end
        end
    end

    local preferred = nil
    if cmd_valid and (active_cmd.action == 'attack' or active_cmd.action == 'cast_ability') then
        preferred = find_scanned_by_id(scanned, active_cmd.target_id)
    end

    local switched = false
    if preferred and preferred ~= current_target then
        current_target = preferred
        switched = true
    elseif not is_valid_target(hero, current_target, combat_radius) then
        current_target = scanned[1].creature
        switched = current_target ~= nil
    end

    if current_target and order_cooldown <= 0 and (switched or action ~= 'attacking') then
        hero:order_attack(current_target)
        order_cooldown = attack_cooldown
        last_target_dist = hero:distance(current_target)
    end

    return scanned
end

local function execute_loot(hero, x, y, layer)
    local scanned_items = scan_items(hero, x, y, layer)
    if #scanned_items == 0 then
        mode = 'IDLE'
        return scanned_items
    end

    mode = 'LOOT'
    local now = os.clock()
    if loot_cooldown <= 0 and active_cmd ~= nil and now <= active_cmd.expires_at
        and active_cmd.action == 'pickup' and not active_cmd.item_used
        and type(active_cmd.item_id) == 'number' then
        active_cmd.item_used = true
        local ok = hero:pickup(active_cmd.item_id)
        loot_ignore_until[active_cmd.item_id] = now + (ok and 2.0 or 10.0)
        loot_cooldown = 0.25
    end

    return scanned_items
end

gear.on('simulation.tick', function(dt)
    if heal_cooldown_left > 0 then
        heal_cooldown_left = math.max(0, heal_cooldown_left - dt)
    end
    if order_cooldown > 0 then
        order_cooldown = math.max(0, order_cooldown - dt)
    end
    if loot_cooldown > 0 then
        loot_cooldown = math.max(0, loot_cooldown - dt)
    end

    if not active then
        mode = 'DISABLED'
        return
    end

    local ui_state = gear.ui.state()
    if ui_state and ui_state.mode ~= 'game' then
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        current_target = nil
        last_target_dist = nil
        mode = 'IDLE'
        return
    end

    local action = hero:action() or 'unknown'
    update_yield_state(hero, action, dt)
    try_auto_heal(hero)

    if active_cmd ~= nil and active_cmd.action == 'cast_ability' and not active_cmd.ability_used then
        local now_tick = os.clock()
        if now_tick > active_cmd.expires_at then
            print(string.format('[sacred-ai] cast expired ability=%s', tostring(active_cmd.ability_id)))
            active_cmd.ability_used = true
            cast_wait_elapsed = 0
        elseif action == 'attacking' then
            cast_wait_elapsed = cast_wait_elapsed + dt
        else
            cast_wait_elapsed = 0
        end
    else
        cast_wait_elapsed = 0
    end

    local x, y, layer = hero:position()
    if not x or not y then
        return
    end

    local scanned = nil
    local scanned_items = nil
    if yield_timer > 0 then
        mode = 'YIELDING'
    elseif action == 'ability' or action == 'busy' then
        mode = is_valid_target(hero, current_target, combat_radius) and 'COMBAT' or 'IDLE'
    else
        scanned = execute_combat(hero, x, y, layer, action)
        if mode == 'IDLE' and loot_enabled then
            scanned_items = execute_loot(hero, x, y, layer)
        end
    end

    local active_interval = (mode == 'COMBAT') and combat_snapshot_interval or snapshot_interval
    tick_accum = tick_accum + dt
    if tick_accum >= active_interval and pipe and pipe:connected() then
        tick_accum = 0
        if not scanned then
            scanned = scan_enemies(hero, x, y, layer)
        end
        if mode == 'LOOT' and not scanned_items then
            scanned_items = scan_items(hero, x, y, layer)
        end
        send_snapshot(hero, x, y, layer, action, scanned, scanned_items)
    end
end)

local MODE_COLORS = {
    DISABLED = 0xFFB0B0B0,
    YIELDING = 0xFFFFB040,
    COMBAT = 0xFF80FF80,
    LOOT = 0xFF60E0FF,
    IDLE = 0xFF80D0FF,
}

gear.on('draw', function(state)
    if state.mode ~= 'game' then
        return
    end

    local is_connected = pipe_connected or (pipe and pipe:connected())
    local key_label = gear.keys.label('toggle')
    local key_hint = key_label ~= '' and (' (' .. key_label .. ')') or ''
    local status_text = string.format(
        'AI: %s%s | Pipe: %s | Seq: %d',
        mode,
        key_hint,
        is_connected and 'Connected' or 'Waiting',
        seq
    )
    local status_color = MODE_COLORS[mode] or 0xFFB0B0B0
    gear.ui.text(status_text, 24, 52, { color = status_color, shadow = true })

    if active and last_reply and last_reply.reason then
        gear.ui.text('AI: ' .. tostring(last_reply.reason), 24, 72, { color = 0xFFE0E0FF, shadow = true })
    end
end)
