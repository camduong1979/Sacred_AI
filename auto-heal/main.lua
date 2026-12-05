local S = gear.settings

local enabled = S.get('enabled')
local threshold = S.get('threshold')
local cooldown = S.get('cooldown')
local cooldown_left = 0

gear.on('settings.changed', function(id, value)
    if id == 'enabled' then
        enabled = value
    elseif id == 'threshold' then
        threshold = value
    elseif id == 'cooldown' then
        cooldown = value
    end
end)

local function reset_cooldown()
    cooldown_left = 0
end

gear.on('session.start', reset_cooldown)
gear.on('savegame.changed', reset_cooldown)

gear.on('simulation.tick', function(dt)
    if cooldown_left > 0 then
        cooldown_left = math.max(0, cooldown_left - dt)
    end

    if not enabled or cooldown_left > 0 then
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        return
    end

    local hp = hero:hp()
    local max_hp = hero:max_hp()
    if not hp or not max_hp or max_hp <= 0 then
        return
    end

    if (hp / max_hp) * 100 < threshold then
        local ok = hero:drink_potion('health')
        cooldown_left = ok and cooldown or 1.0
    end
end)
