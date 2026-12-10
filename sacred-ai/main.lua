local S = gear.settings

local snapshot_interval = S.get('snapshot_interval') or 0.6
local combat_snapshot_interval = S.get('combat_snapshot_interval') or 0.25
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

local function read_bool_setting(key, default_val)
    local v = S.get(key)
    if v == nil then
        return default_val
    end
    return v == true
end

local prepull_buff_enabled = read_bool_setting('prepull_buff_enabled', true)
local multi_potion_enabled = read_bool_setting('multi_potion_enabled', true)
local weapon_switch_enabled = read_bool_setting('weapon_switch_enabled', false)
local party_support_enabled = read_bool_setting('party_support_enabled', true)

local STANCES = { 'AGGRESSIVE', 'SAFE_KITE', 'BUFF_BASIC', 'BOSS_FOCUS' }
local stance_index = 1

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
local buff_guard_cooldown = 0
local heal_cooldown_left = 0
local special_potion_cd = { antidote = 0, concentration = 0 }
local weapon_switch_cd = 0
local loot_cooldown = 0
local yield_timer = 0
local cast_wait_elapsed = 0
local prev_action = nil
local ability_name_cache = {}
local ability_desc_cache = {}
local loot_ignore_until = {}
local last_hero_key = nil
local last_ability_sig = nil
local equipment_dirty = true
local hero_changed_pending = false
local potion_cache = { ts = -10, counts = { health = 0, concentration = 0, antidote = 0 }, ids = {} }
local party_heal_cd = {}
local party_revive_cd = {}

local kite_cfg = {
    enabled = false,
    min_dist = 160,
    step_dist = 150,
    duration = 0.45,
    cooldown = 0.90,
}
local kite_timer = 0
local kite_cooldown_left = 0
local kite_elapsed = 0
local kite_dest_x = nil
local kite_dest_y = nil
local kite_last_dest_dist = nil
local kite_start_x = nil
local kite_start_y = nil
local kite_angle = nil
local last_stuck_angle = nil
local last_stuck_until = 0

local function clamp(val, min_v, max_v)
    if val < min_v then
        return min_v
    elseif val > max_v then
        return max_v
    end
    return val
end

local function stop_kite(cd_sec)
    kite_timer = 0
    kite_elapsed = 0
    kite_dest_x = nil
    kite_dest_y = nil
    kite_last_dest_dist = nil
    kite_start_x = nil
    kite_start_y = nil
    kite_angle = nil
    if cd_sec and cd_sec > kite_cooldown_left then
        kite_cooldown_left = cd_sec
    end
end

gear.toast.options({ seconds = 2 })

local pipe = gear.pipe.open('sacred_ai')

local function send_json(tbl)
    if not pipe or not pipe:connected() then
        return false
    end
    local ok, payload = pcall(gear.json.encode, tbl)
    if ok and payload then
        pipe:send(payload)
        return true
    end
    return false
end

pipe.on_connect = function()
    pipe_connected = true
    equipment_dirty = true
    last_ability_sig = nil
    hero_changed_pending = true
end

pipe.on_disconnect = function()
    pipe_connected = false
    active_cmd = nil
    kite_cfg.enabled = false
    stop_kite(0)
end

pipe.on_message = function(text)
    local msg, err = gear.json.decode(text)
    if type(msg) == 'table' then
        if msg.type == 'guide_config' and type(msg.kite) == 'table' then
            local k = msg.kite
            kite_cfg.enabled = k.enabled == true
            kite_cfg.min_dist = clamp(tonumber(k.min_dist) or 160, 60, 350)
            kite_cfg.step_dist = clamp(tonumber(k.step_dist) or 150, 60, 320)
            kite_cfg.duration = clamp(tonumber(k.duration) or 0.45, 0.15, 1.2)
            kite_cfg.cooldown = clamp(tonumber(k.cooldown) or 0.90, 0.25, 4.0)
            if not kite_cfg.enabled then
                stop_kite(0)
            end
            print(string.format(
                '[sacred-ai] kite_cfg: enabled=%s min=%.0f step=%.0f dur=%.2fs cd=%.2fs',
                tostring(kite_cfg.enabled),
                kite_cfg.min_dist,
                kite_cfg.step_dist,
                kite_cfg.duration,
                kite_cfg.cooldown
            ))
        elseif msg.type == 'command' then
            last_reply = msg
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
                    slot = msg.slot,
                    potion_kind = msg.potion_kind,
                    self_cast = msg.self_cast == true,
                    expires_at = now + (tonumber(msg.ttl) or 1.8),
                    reason = msg.reason or '',
                    ability_used = false,
                    retries_left = 1,
                    kite_used = false,
                    item_used = false,
                    slot_used = false,
                    potion_used = false,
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
    elseif id == 'prepull_buff_enabled' then
        prepull_buff_enabled = value == true
    elseif id == 'multi_potion_enabled' then
        multi_potion_enabled = value == true
    elseif id == 'weapon_switch_enabled' then
        weapon_switch_enabled = value == true
    elseif id == 'party_support_enabled' then
        party_support_enabled = value == true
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
    buff_guard_cooldown = 0
    heal_cooldown_left = 0
    special_potion_cd.antidote = 0
    special_potion_cd.concentration = 0
    weapon_switch_cd = 0
    loot_cooldown = 0
    yield_timer = 0
    cast_wait_elapsed = 0
    prev_action = nil
    loot_ignore_until = {}
    last_hero_key = nil
    last_ability_sig = nil
    equipment_dirty = true
    hero_changed_pending = true
    potion_cache.ts = -10
    party_heal_cd = {}
    party_revive_cd = {}
    kite_cfg.enabled = false
    kite_cooldown_left = 0
    last_stuck_angle = nil
    last_stuck_until = 0
    stop_kite(0)
end

gear.on('session.start', reset_state)
gear.on('session.stop', reset_state)
gear.on('savegame.changed', reset_state)

gear.on('party.control', function()
    current_target = nil
    last_target_dist = nil
    active_cmd = nil
    last_hero_key = nil
    last_ability_sig = nil
    equipment_dirty = true
    hero_changed_pending = true
    potion_cache.ts = -10
end)

gear.on('item.equip', function(e)
    local hero = gear.world.hero()
    if hero and e and e.creature and e.creature.id == hero.id then
        equipment_dirty = true
    end
end)

gear.on('item.unequip', function(e)
    local hero = gear.world.hero()
    if hero and e and e.creature and e.creature.id == hero.id then
        equipment_dirty = true
    end
end)

gear.on('item.use', function()
    potion_cache.ts = -10
end)

gear.keys.on('stance', function()
    stance_index = (stance_index % #STANCES) + 1
    local stance_name = STANCES[stance_index]
    send_json({ type = 'stance_change', stance = stance_name })
    gear.toast.show({
        title = 'AI Stance: ' .. stance_name,
        color = 0xFF80D0FF,
    })
end)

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
    buff_guard_cooldown = 0
    yield_timer = 0
    cast_wait_elapsed = 0
    prev_action = nil
    active_cmd = nil
    kite_cooldown_left = 0
    stop_kite(0)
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

local function get_ability_desc(id)
    local cached = ability_desc_cache[id]
    if cached ~= nil then
        return cached
    end
    local rec = gear.data and gear.data.abilities and gear.data.abilities[id]
    local desc = ''
    if rec and rec.description_text and rec.description_text > 0 and gear.text and gear.text.get then
        desc = gear.text.get(rec.description_text) or ''
    end
    if #desc > 160 then
        desc = string.sub(desc, 1, 160)
    end
    ability_desc_cache[id] = desc
    return desc
end

local function rec_has_damage(rec)
    if not rec then
        return nil
    end
    local p = rec.damage_physical_base or 0
    local f = rec.damage_fire_base or 0
    local m = rec.damage_magic_base or 0
    local po = rec.damage_poison_base or 0
    return (p + f + m + po) > 0
end

local function rec_has_buff_mods(rec)
    if not rec then
        return nil
    end
    local sum = math.abs(rec.attack_mod_base or 0)
        + math.abs(rec.defense_mod_base or 0)
        + math.abs(rec.res_physical_base or 0)
        + math.abs(rec.res_fire_base or 0)
        + math.abs(rec.res_magic_base or 0)
        + math.abs(rec.res_poison_base or 0)
        + math.abs(rec.speed_mod_base or 0)
    return sum > 0
end

local function collect_abilities(hero)
    local abilities = {}
    local raw = hero:abilities()
    if raw then
        for _, ab in ipairs(raw) do
            local total_lvl = (ab.level or 0) + (ab.bonus or 0)
            if total_lvl > 0 then
                local rec = gear.data and gear.data.abilities and gear.data.abilities[ab.id]
                local linked_fn = gear.classes and gear.classes.linked_spell
                local linked_id = linked_fn and linked_fn(ab.id) or nil
                local linked_rec = (linked_id and gear.data and gear.data.abilities) and gear.data.abilities[linked_id] or nil
                local has_dmg = rec_has_damage(linked_rec)
                if has_dmg == nil then
                    has_dmg = rec_has_damage(rec)
                end
                local has_mods = rec_has_buff_mods(linked_rec)
                if has_mods == nil then
                    has_mods = rec_has_buff_mods(rec)
                end
                abilities[#abilities + 1] = {
                    id = ab.id,
                    name = get_ability_name(ab.id),
                    art = ab.art == true,
                    level = total_lvl,
                    ready = ab.ready == true,
                    regen = math.floor((ab.regen or 0) * 10) / 10,
                    regen_max = math.floor((ab.regen_max or 0) * 10) / 10,
                    target_mode = rec and rec.target_mode or nil,
                    has_damage = has_dmg,
                    has_buff_mods = has_mods,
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
    if kite_timer > 0 then
        if action == 'walking' and kite_dest_x and kite_dest_y then
            local d_dest = hero:distance(kite_dest_x, kite_dest_y)
            if kite_last_dest_dist ~= nil and d_dest ~= nil and d_dest > kite_last_dest_dist + 20 then
                stop_kite(0)
                current_target = nil
                last_target_dist = nil
                yield_timer = yield_grace_sec
                return
            end
            kite_last_dest_dist = d_dest
        end
        return
    end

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

local function count_foreign_effects(hero)
    local entries = hero:effects()
    if not entries then
        return 0
    end
    local known = {}
    local raw_abs = hero:abilities()
    if raw_abs then
        local linked_fn = gear.classes and gear.classes.linked_spell
        local data_abs = gear.data and gear.data.abilities
        for _, ab in ipairs(raw_abs) do
            if type(ab.id) == 'number' then
                known[ab.id] = true
                if linked_fn then
                    local lid = linked_fn(ab.id)
                    if type(lid) == 'number' and lid > 0 then
                        known[lid] = true
                    end
                end
                local rec = data_abs and data_abs[ab.id]
                if rec and type(rec.base) == 'number' and rec.base > 0 then
                    known[rec.base] = true
                end
            end
        end
    end
    local foreign = 0
    for _, entry in ipairs(entries) do
        local src = entry.source
        if type(src) ~= 'number' or not known[src] then
            foreign = foreign + 1
        end
    end
    return foreign
end

local function scan_backpack_potions(hero)
    local now = os.clock()
    if (now - potion_cache.ts) < 1.5 then
        return potion_cache.counts, potion_cache.ids
    end
    local counts = { health = 0, concentration = 0, antidote = 0 }
    local ids = {}
    if gear.inv and gear.inv.container then
        local bp = gear.inv.container('backpack')
        if bp then
            local items = bp:items() or {}
            for _, it in ipairs(items) do
                if it.category == 'potion' or it.potion ~= nil then
                    if it.potion == 'health' or it.potion_color == 'red' then
                        counts.health = counts.health + 1
                        if not ids.health then
                            ids.health = it.id
                        end
                    elseif it.potion_color == 'yellow' then
                        counts.concentration = counts.concentration + 1
                        if not ids.concentration then
                            ids.concentration = it.id
                        end
                    elseif it.potion_color == 'green' then
                        counts.antidote = counts.antidote + 1
                        if not ids.antidote then
                            ids.antidote = it.id
                        end
                    end
                end
            end
        end
    end
    potion_cache.ts = now
    potion_cache.counts = counts
    potion_cache.ids = ids
    return counts, ids
end

local function try_drink_special_potion(hero, kind)
    if not multi_potion_enabled then
        return false
    end
    if kind == 'health' then
        if heal_cooldown_left > 0 then
            return false
        end
        local ok = hero:drink_potion('health')
        heal_cooldown_left = ok and heal_cooldown or 1.0
        return ok == true
    end
    local cd = special_potion_cd[kind] or 0
    if cd > 0 then
        return false
    end
    local _, ids = scan_backpack_potions(hero)
    local item_id = ids[kind]
    if not item_id then
        return false
    end
    local ok = hero:use_item(item_id)
    special_potion_cd[kind] = ok and 5.0 or 2.0
    if ok then
        potion_cache.ts = -10
    end
    return ok == true
end

local function send_equipment_snapshot(hero)
    if not pipe or not pipe:connected() then
        return
    end
    local slots = {}
    local eq = hero:equipment()
    if eq then
        for _, entry in ipairs(eq) do
            local it = entry.item
            if it then
                slots[#slots + 1] = {
                    slot = entry.slot,
                    category = it.category or 'unknown',
                    quality = it.quality or 'normal',
                    quality_rank = it.quality_rank or 1,
                    name = it.type_name or 'Item',
                }
            end
        end
    end
    local active_ws = nil
    local ws = hero:weapon_slots()
    if ws then
        active_ws = ws.active
    end
    if send_json({
        type = 'equipment_snapshot',
        slots = slots,
        active_weapon_slot = active_ws,
    }) then
        equipment_dirty = false
    end
end

local function maybe_send_ability_catalog(hero)
    if not pipe or not pipe:connected() then
        return
    end
    local raw = hero:abilities()
    if not raw then
        return
    end
    local parts = {}
    local catalog = {}
    local linked_fn = gear.classes and gear.classes.linked_spell
    local data_abs = gear.data and gear.data.abilities
    for _, ab in ipairs(raw) do
        local total_lvl = (ab.level or 0) + (ab.bonus or 0)
        if total_lvl > 0 then
            parts[#parts + 1] = tostring(ab.id)
            local rec = data_abs and data_abs[ab.id]
            local lid = linked_fn and linked_fn(ab.id) or nil
            local lrec = (lid and data_abs) and data_abs[lid] or nil
            local has_dmg = rec_has_damage(lrec)
            if has_dmg == nil then
                has_dmg = rec_has_damage(rec)
            end
            local has_mods = rec_has_buff_mods(lrec)
            if has_mods == nil then
                has_mods = rec_has_buff_mods(rec)
            end
            catalog[#catalog + 1] = {
                id = ab.id,
                name = get_ability_name(ab.id),
                description = get_ability_desc(ab.id),
                kind = ab.art and 'combat_art' or 'spell',
                target_mode = rec and rec.target_mode or nil,
                regen_max = math.floor((ab.regen_max or 0) * 10) / 10,
                level = total_lvl,
                has_damage = has_dmg,
                has_buff_mods = has_mods,
                approach_distance = rec and rec.approach_distance or nil,
            }
        end
    end
    table.sort(parts)
    local sig = table.concat(parts, ',')
    if sig ~= last_ability_sig and #catalog > 0 then
        if send_json({
            type = 'ability_catalog',
            hero_class = hero:class() or hero:type_name() or 'default',
            hero_name = hero:name() or '',
            abilities = catalog,
        }) then
            last_ability_sig = sig
        end
    end
end

local function collect_party_summary(hero)
    if not party_support_enabled or not gear.party or not gear.party.available() then
        return {}
    end
    local list = {}
    local comps = gear.party.companions() or {}
    for _, c in ipairs(comps) do
        if c:exists() then
            list[#list + 1] = {
                id = c.id,
                name = c:name() or c:display_name() or 'Companion',
                class = c:class() or c:type_name() or 'default',
                hp = c:hp() or 0,
                max_hp = c:max_hp() or 0,
                dead = c:is_dead(),
                dist = math.floor(hero:distance(c) or 0),
            }
        end
    end
    return list
end

local function update_party_support(hero, dt)
    if not party_support_enabled or not gear.party or not gear.party.available() then
        return
    end
    for k, v in pairs(party_heal_cd) do
        if v > 0 then
            party_heal_cd[k] = math.max(0, v - dt)
        end
    end
    for k, v in pairs(party_revive_cd) do
        if v > 0 then
            party_revive_cd[k] = math.max(0, v - dt)
        end
    end
    local comps = gear.party.companions() or {}
    for _, c in ipairs(comps) do
        if c:exists() then
            local cid = c.id
            if c:is_dead() then
                if (party_revive_cd[cid] or 0) <= 0 then
                    local ok = c:revive()
                    party_revive_cd[cid] = ok and 5.0 or 1.5
                    if ok then
                        gear.toast.show({
                            title = 'Revived ' .. (c:name() or 'Companion'),
                            color = 0xFF80FF80,
                        })
                    end
                end
            elseif (party_heal_cd[cid] or 0) <= 0 then
                local chp = c:hp()
                local cmax = c:max_hp()
                if chp and cmax and cmax > 0 and ((chp / cmax) * 100) < heal_threshold then
                    local ok = c:drink_potion('health')
                    party_heal_cd[cid] = ok and heal_cooldown or 1.5
                end
            end
        end
    end
end

local function send_snapshot(hero, x, y, layer, action, scanned, scanned_items)
    if not pipe or not pipe:connected() then
        return
    end

    local enemies = {}
    local action_enum = gear.classes and gear.classes.action
    local flags_tbl = gear.world and gear.world.FLAGS
    local boss_bit = flags_tbl and flags_tbl.behavior and flags_tbl.behavior.BOSS or 0x80000
    local champ_bit = flags_tbl and flags_tbl.rank and flags_tbl.rank.CHAMPION or 0x400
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
        local ex, ey = c:position()
        local beh_flags = c:flags('behavior') or 0
        local rank_flags = c:flags('rank') or 0
        local is_boss = bit and bit.band(beh_flags, boss_bit) ~= 0 or false
        local is_champ = bit and bit.band(rank_flags, champ_bit) ~= 0 or false
        enemies[i] = {
            id = c.id,
            name = c:display_name() or c:name() or c:type_name() or 'Unknown',
            hp = c:hp() or 0,
            max_hp = c:max_hp() or 0,
            dist = math.floor(scanned[i].dist),
            x = ex,
            y = ey,
            action = enemy_act,
            is_boss = is_boss,
            is_champion = is_champ,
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
                potion_color = it.potion_color,
                classes = it.classes,
                equip_slot = hero:equip_slot(it),
                dist = math.floor(scanned_items[i].dist),
            }
        end
    end

    local potion_counts = scan_backpack_potions(hero)
    local ws = hero:weapon_slots()
    local active_ws = ws and ws.active or nil

    seq = seq + 1
    local snapshot = {
        type = 'state',
        seq = seq,
        ts = os.clock(),
        mode = mode,
        stance = STANCES[stance_index],
        hero = {
            class = hero:class() or hero:type_name() or 'default',
            name = hero:name() or '',
            hp = hero:hp() or 0,
            max_hp = hero:max_hp() or 0,
            x = x,
            y = y,
            layer = layer or 0,
            action = action,
            in_combat = hero:in_combat(),
            player_moving = yield_timer > 0,
            kiting = kite_timer > 0,
            weapon_slot = active_ws,
            potions = potion_counts,
            foreign_effects = count_foreign_effects(hero),
        },
        abilities = collect_abilities(hero),
        active_buffs = collect_active_buffs(hero),
        enemies = enemies,
        items = items,
        party = collect_party_summary(hero),
    }

    send_json(snapshot)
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

local function angle_diff(a, b)
    local d = math.abs(a - b) % (2 * math.pi)
    if d > math.pi then
        d = (2 * math.pi) - d
    end
    return d
end

local function pick_kite_destination(hero, x, y, scanned)
    local pts = {}
    local limit = math.min(#scanned, 8)
    for i = 1, limit do
        local ex, ey = scanned[i].creature:position()
        if ex and ey then
            pts[#pts + 1] = { x = ex, y = ey }
        end
    end
    if #pts == 0 then
        return nil, nil, nil
    end

    local step = kite_cfg.step_dist
    local now = os.clock()
    local best_score = nil
    local best_x = nil
    local best_y = nil
    local best_angle = nil
    local best_min_dist = nil

    for i = 0, 7 do
        local ang = i * (math.pi / 4)
        local cx = x + math.cos(ang) * step
        local cy = y + math.sin(ang) * step

        local min_d = nil
        local repulsion = 0
        for _, p in ipairs(pts) do
            local dx = cx - p.x
            local dy = cy - p.y
            local d = math.sqrt(dx * dx + dy * dy)
            if min_d == nil or d < min_d then
                min_d = d
            end
            if d < 350 then
                repulsion = repulsion + (1 / math.max(30, d))
            end
        end

        local stuck_pen = 0
        if last_stuck_angle ~= nil and now < last_stuck_until and angle_diff(ang, last_stuck_angle) < 0.9 then
            stuck_pen = 500
        end

        local score = (min_d or 0) - (12000 * repulsion) - stuck_pen
        if best_score == nil or score > best_score then
            best_score = score
            best_x = cx
            best_y = cy
            best_angle = ang
            best_min_dist = min_d
        end
    end

    if best_min_dist == nil or best_min_dist <= (scanned[1].dist + 15) then
        return nil, nil, nil
    end
    return best_x, best_y, best_angle
end

local function try_start_kite(hero, x, y, scanned)
    local bx, by, ba = pick_kite_destination(hero, x, y, scanned)
    if not bx or not by then
        return false
    end

    local ok = hero:order_move(bx, by)
    if ok then
        kite_timer = kite_cfg.duration
        kite_elapsed = 0
        kite_dest_x = bx
        kite_dest_y = by
        kite_angle = ba
        kite_start_x = x
        kite_start_y = y
        kite_last_dest_dist = hero:distance(bx, by)
        return true
    end
    return false
end

local function update_kite_state(hero, x, y, dt)
    kite_timer = math.max(0, kite_timer - dt)
    kite_elapsed = kite_elapsed + dt

    if kite_elapsed >= 0.25 and kite_start_x and kite_start_y then
        local dx = x - kite_start_x
        local dy = y - kite_start_y
        if (dx * dx + dy * dy) < (18 * 18) then
            last_stuck_angle = kite_angle
            last_stuck_until = os.clock() + 3.0
            stop_kite(0.35)
            return false
        end
    end

    local d_dest = (kite_dest_x and kite_dest_y) and hero:distance(kite_dest_x, kite_dest_y) or 0
    if d_dest <= 25 or kite_timer <= 0 then
        stop_kite(kite_cfg.cooldown)
        return false
    end
    return true
end

local function execute_combat(hero, x, y, layer, action, finished_swing)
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
        local eff_cast_wait = active_cmd.self_cast
            and math.min(cast_wait_sec, 0.15) or cast_wait_sec
        local waiting_swing = (action == 'attacking') and (cast_wait_elapsed < eff_cast_wait)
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
                    buff_guard_cooldown = 0.45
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

    if cmd_valid and active_cmd.action == 'use_weapon_slot' and not active_cmd.slot_used then
        active_cmd.slot_used = true
        if weapon_switch_enabled and weapon_switch_cd <= 0
            and type(active_cmd.slot) == 'number'
            and gear.world.can_change() then
            local ok = hero:use_weapon_slot(active_cmd.slot)
            if ok then
                weapon_switch_cd = 1.5
                equipment_dirty = true
            end
        end
    end

    if cmd_valid and active_cmd.action == 'drink_potion' and not active_cmd.potion_used then
        active_cmd.potion_used = true
        try_drink_special_potion(hero, tostring(active_cmd.potion_kind or 'health'))
    end

    if cmd_valid and active_cmd.action == 'kite' and not active_cmd.kite_used then
        active_cmd.kite_used = true
        if kite_cooldown_left <= 0
            and kite_timer <= 0
            and action ~= 'ability'
            and action ~= 'busy' then
            if try_start_kite(hero, x, y, scanned) then
                return scanned
            end
        end
    end

    if cmd_valid and active_cmd.action == 'attack' then
        local preferred = find_scanned_by_id(scanned, active_cmd.target_id)
        local target_lost = false
        if not is_valid_target(hero, current_target, combat_radius) then
            current_target = preferred or (scanned[1] and scanned[1].creature) or nil
            target_lost = current_target ~= nil
        elseif preferred and preferred ~= current_target and action ~= 'attacking' then
            current_target = preferred
        end

        local can_attack = (order_cooldown <= 0) or (finished_swing and buff_guard_cooldown <= 0)
        if current_target and can_attack and (target_lost or action ~= 'attacking') then
            hero:order_attack(current_target)
            order_cooldown = attack_cooldown
            last_target_dist = hero:distance(current_target)
        end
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
    if loot_cooldown <= 0 and active_cmd ~= nil and now <= active_cmd.expires_at then
        if active_cmd.action == 'pickup' and not active_cmd.item_used
            and type(active_cmd.item_id) == 'number' then
            active_cmd.item_used = true
            local ok = hero:pickup(active_cmd.item_id)
            loot_ignore_until[active_cmd.item_id] = now + (ok and 2.0 or 10.0)
            loot_cooldown = 0.25
        elseif active_cmd.action == 'hold' and not active_cmd.item_used then
            active_cmd.item_used = true
            local limit = math.min(#scanned_items, max_items)
            for i = 1, limit do
                loot_ignore_until[scanned_items[i].item.id] = now + 8.0
            end
            loot_cooldown = 0.25
        end
    end

    return scanned_items
end

local function execute_idle_prepull(hero, action)
    if not prepull_buff_enabled or action == 'ability' or action == 'busy' then
        return
    end
    local now = os.clock()
    if active_cmd ~= nil and now <= active_cmd.expires_at
        and active_cmd.action == 'cast_ability'
        and active_cmd.self_cast
        and not active_cmd.ability_used
        and type(active_cmd.ability_id) == 'number' then
        local ok, err = hero:order_ability(active_cmd.ability_id, hero)
        send_cast_result(active_cmd.ability_id, ok, err)
        active_cmd.ability_used = true
        if ok then
            buff_guard_cooldown = 0.45
            order_cooldown = math.max(attack_cooldown, 0.45)
        end
    end
end

gear.on('simulation.tick', function(dt)
    if heal_cooldown_left > 0 then
        heal_cooldown_left = math.max(0, heal_cooldown_left - dt)
    end
    if special_potion_cd.antidote > 0 then
        special_potion_cd.antidote = math.max(0, special_potion_cd.antidote - dt)
    end
    if special_potion_cd.concentration > 0 then
        special_potion_cd.concentration = math.max(0, special_potion_cd.concentration - dt)
    end
    if weapon_switch_cd > 0 then
        weapon_switch_cd = math.max(0, weapon_switch_cd - dt)
    end
    if order_cooldown > 0 then
        order_cooldown = math.max(0, order_cooldown - dt)
    end
    if buff_guard_cooldown > 0 then
        buff_guard_cooldown = math.max(0, buff_guard_cooldown - dt)
    end
    if loot_cooldown > 0 then
        loot_cooldown = math.max(0, loot_cooldown - dt)
    end
    if kite_cooldown_left > 0 then
        kite_cooldown_left = math.max(0, kite_cooldown_left - dt)
    end

    if not active then
        mode = 'DISABLED'
        prev_action = nil
        return
    end

    local ui_state = gear.ui.state()
    if ui_state and ui_state.mode ~= 'game' then
        prev_action = nil
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        current_target = nil
        last_target_dist = nil
        prev_action = nil
        mode = 'IDLE'
        return
    end

    local h_class = hero:class() or hero:type_name() or 'default'
    local h_name = hero:name() or ''
    local h_key = h_class .. ':' .. h_name .. ':' .. tostring(hero.id)
    if last_hero_key ~= h_key then
        last_hero_key = h_key
        last_ability_sig = nil
        equipment_dirty = true
        hero_changed_pending = true
    end

    if pipe and pipe:connected() then
        if hero_changed_pending then
            if send_json({ type = 'hero_changed', hero_class = h_class, hero_name = h_name }) then
                hero_changed_pending = false
            end
        end
        if equipment_dirty then
            send_equipment_snapshot(hero)
        end
        maybe_send_ability_catalog(hero)
    end

    local raw_action, _, move_raw = hero:action()
    local is_ranged_firing = (raw_action == 'walking' and move_raw == 5)
    local action = is_ranged_firing and 'attacking' or (raw_action or 'unknown')
    local finished_swing = ((prev_action == 'attacking' or prev_action == 'ability') and action == 'idle')
    prev_action = action
    update_yield_state(hero, action, dt)
    try_auto_heal(hero)
    update_party_support(hero, dt)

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
        stop_kite(0)
        mode = 'YIELDING'
    elseif action == 'ability' or action == 'busy' then
        mode = is_valid_target(hero, current_target, combat_radius) and 'COMBAT' or 'IDLE'
    else
        local kiting_now = false
        if kite_timer > 0 then
            kiting_now = update_kite_state(hero, x, y, dt)
        end

        if kiting_now then
            scanned = scan_enemies(hero, x, y, layer)
            if #scanned == 0 then
                stop_kite(0)
                mode = 'IDLE'
            else
                mode = 'COMBAT'
            end
        else
            scanned = execute_combat(hero, x, y, layer, action, finished_swing)
            if mode == 'IDLE' and loot_enabled then
                scanned_items = execute_loot(hero, x, y, layer)
            end
            if mode == 'IDLE' then
                execute_idle_prepull(hero, action)
            end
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
    local display_mode = (mode == 'COMBAT' and kite_timer > 0) and 'COMBAT (KITE)' or mode
    local status_text = string.format(
        'AI: %s%s | Stance: %s | Pipe: %s | Seq: %d',
        display_mode,
        key_hint,
        STANCES[stance_index],
        is_connected and 'Connected' or 'Waiting',
        seq
    )
    local status_color = (mode == 'COMBAT' and kite_timer > 0) and 0xFFFFFF60 or (MODE_COLORS[mode] or 0xFFB0B0B0)
    gear.ui.text(status_text, 24, 52, { color = status_color, shadow = true })

    if active and last_reply and last_reply.reason then
        gear.ui.text('AI: ' .. tostring(last_reply.reason), 24, 72, { color = 0xFFE0E0FF, shadow = true })
    end
end)
