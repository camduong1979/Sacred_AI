local active = false
local target = nil
local cooldown = 0
local attack_elapsed = 0
local prequeued = false
local last_status = 'Press F10 to toggle pre-queue test'
local prev_action = nil

local pipe = gear.pipe.open('sacred_ai')

gear.toast.options({ seconds = 2 })

local function send_telemetry(event_name, fields)
    if not pipe or not pipe:connected() then
        return
    end
    local payload = {
        type = 'telemetry',
        event = event_name,
        ts = os.clock(),
    }
    if fields then
        for k, v in pairs(fields) do
            payload[k] = v
        end
    end
    local ok, encoded = pcall(gear.json.encode, payload)
    if ok and encoded then
        pipe:send(encoded)
    end
end

local function reset_state()
    active = false
    target = nil
    cooldown = 0
    attack_elapsed = 0
    prequeued = false
    prev_action = nil
    last_status = 'Press F10 to toggle pre-queue test'
end

gear.on('session.start', reset_state)
gear.on('session.stop', reset_state)
gear.on('savegame.changed', reset_state)
gear.on('unload', function()
    if pipe then
        pipe:close()
    end
end)

local function is_valid_target(hero, t, max_radius)
    if not t or not t:exists() or t:is_dead() or not hero:is_enemy(t) then
        return false
    end
    local dist = hero:distance(t)
    return dist ~= nil and dist <= max_radius
end

local function find_nearest_enemy(hero, max_radius)
    local x, y, layer = hero:position()
    if not x or not y then
        return nil
    end

    local nearby = gear.world.creatures_near(x, y, max_radius, { layer = layer })
    local best = nil
    local best_dist = nil

    for _, creature in ipairs(nearby) do
        if hero:is_enemy(creature) and not creature:is_dead() then
            local dist = hero:distance(creature)
            if dist ~= nil and (best_dist == nil or dist < best_dist) then
                best = creature
                best_dist = dist
            end
        end
    end

    return best
end

gear.keys.on('trigger', function()
    active = not active
    cooldown = 0
    attack_elapsed = 0
    prequeued = false
    prev_action = nil
    if not active then
        target = nil
        last_status = 'OFF'
        send_telemetry('toggle', { active = false })
    else
        last_status = 'ON (prequeue 0.55s)'
        send_telemetry('toggle', { active = true })
    end

    gear.toast.show({
        title = active and 'PreQueue Test: ON' or 'PreQueue Test: OFF',
        color = active and 0xFF60E060 or 0xFFE06060,
    })
end)

gear.on('simulation.tick', function(dt)
    if cooldown > 0 then
        cooldown = math.max(0, cooldown - dt)
    end

    local ui_state = gear.ui.state()
    if ui_state and ui_state.mode ~= 'game' then
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        target = nil
        return
    end

    local action = hero:action() or 'unknown'
    local dist = (target and target:exists()) and math.floor(hero:distance(target) or -1) or -1
    if action ~= prev_action then
        send_telemetry('action_change', {
            from = prev_action or 'none',
            to = action,
            dist = dist,
        })
        prev_action = action
        if action == 'attacking' then
            attack_elapsed = 0
            prequeued = false
        else
            attack_elapsed = 0
            prequeued = false
        end
    elseif action == 'attacking' then
        attack_elapsed = attack_elapsed + dt
    end

    if not active then
        return
    end

    if action == 'ability' or action == 'busy' then
        return
    end

    local switched = false
    if not is_valid_target(hero, target, 600) then
        target = find_nearest_enemy(hero, 600)
        switched = target ~= nil
    end

    if not target then
        return
    end

    local should_attack = false
    local reason = nil

    if switched then
        should_attack = true
        reason = 'switched'
    elseif action == 'attacking' and not prequeued and attack_elapsed >= 0.55 then
        should_attack = true
        reason = 'prequeue'
        prequeued = true
    elseif action ~= 'attacking' and cooldown <= 0 then
        should_attack = true
        reason = action
    end

    if should_attack then
        local ok, err = hero:order_attack(target)
        local t_dist = math.floor(hero:distance(target) or -1)
        send_telemetry('order_attack', {
            reason = reason,
            action = action,
            dist = t_dist,
            ok = ok == true,
            err = err and tostring(err) or nil,
        })
        if not ok then
            last_status = 'order_attack err: ' .. tostring(err)
        else
            last_status = 'ON (prequeue 0.55s)'
        end
        cooldown = 0.20
    end
end)

gear.on('draw', function(state)
    if state.mode ~= 'game' then
        return
    end

    local hero = gear.world.hero()
    local action = hero and (hero:action() or 'unknown') or 'none'
    local target_info = 'none'
    if target and target:exists() then
        local hp = target:hp() or 0
        local max_hp = target:max_hp() or 0
        target_info = string.format('%d/%d%s', hp, max_hp, target:is_dead() and ' (DEAD)' or '')
    end

    local pipe_status = (pipe and pipe:connected()) and 'Pipe:OK' or 'Pipe:Wait'
    gear.ui.text(
        string.format('[PreQueue] %s | %s | Action: %s | HP: %s', last_status, pipe_status, action, target_info),
        24,
        96,
        { color = active and 0xFF80FF80 or 0xFFFFE080, shadow = true }
    )
end)
