local radius = gear.settings.get('radius')
local active = false
local current_target = nil
local order_cooldown = 0

gear.toast.options({ seconds = 2 })

gear.on('settings.changed', function(id, value)
    if id == 'radius' then
        radius = value
    end
end)

local function reset_state()
    active = false
    current_target = nil
    order_cooldown = 0
end

gear.on('session.start', reset_state)
gear.on('session.stop', reset_state)
gear.on('savegame.changed', reset_state)

local function is_valid_target(hero, target, max_radius)
    if not target or not target:exists() then
        return false
    end
    if not hero:is_enemy(target) then
        return false
    end
    local dist = hero:distance(target)
    return dist ~= nil and dist <= max_radius
end

local function find_nearest_enemy(hero, max_radius)
    local x, y, layer = hero:position()
    if not x or not y then
        return nil
    end

    local nearby = gear.world.creatures_near(x, y, max_radius, { layer = layer })
    for _, creature in ipairs(nearby) do
        if hero:is_enemy(creature) then
            return creature
        end
    end
    return nil
end

gear.keys.on('toggle', function()
    active = not active
    if not active then
        current_target = nil
        order_cooldown = 0
    end

    gear.toast.show({
        title = active and 'Auto Attack: ON' or 'Auto Attack: OFF',
        color = active and 0xFF60E060 or 0xFFE06060,
    })
end)

gear.on('simulation.tick', function(dt)
    if order_cooldown > 0 then
        order_cooldown = math.max(0, order_cooldown - dt)
    end

    if not active then
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        current_target = nil
        return
    end

    local action = hero:action()
    if action == 'ability' or action == 'busy' then
        return
    end

    local switched = false
    if not is_valid_target(hero, current_target, radius) then
        current_target = find_nearest_enemy(hero, radius)
        switched = true
    end

    if current_target and (switched or (action == 'idle' and order_cooldown <= 0)) then
        hero:order_attack(current_target)
        order_cooldown = 0.4
    end
end)

gear.on('draw', function(state)
    if state.mode ~= 'game' or not active then
        return
    end

    local key_label = gear.keys.label('toggle')
    local text = key_label ~= '' and ('Auto Attack: ON (' .. key_label .. ')') or 'Auto Attack: ON'
    gear.ui.text(text, 24, 24, { color = 0xFF80FF80, shadow = true })
end)
