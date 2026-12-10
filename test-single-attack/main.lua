local S = gear.settings

local radius = S.get('radius') or 500
local frame_cooldown = S.get('frame_cooldown')
if frame_cooldown == nil then
    frame_cooldown = 0.04
end
local tick_cooldown = S.get('tick_cooldown') or 0.20

local MODES = { 'HOLD_LMB', 'FRAME_FAST', 'TICK_10HZ', 'MANUAL_OBSERVE' }
local MAX_LOG_LINES = 6000
local VOLLEY_WINDOW_SEC = 0.06

local mode_index = 1
local active = false
local pipe_connected = false
local run_seq = 0
local current_run = nil
local completed_runs = {}
local last_summary = nil

local current_target = nil
local scanned_target = nil
local ordered_this_target = false
local first_shot_ordered = false
local first_shot_ts = nil
local lmb_held = false
local frame_cd = 0
local tick_cd = 0
local frame_count = 0

local prev_obs_act = nil
local prev_obs_raw = nil
local prev_obs_move = nil
local prev_frame_act = nil
local prev_tick_act = nil

local swing_start_ts = nil
local last_swing_start_ts = nil
local idle_after_swing_ts = nil
local last_order_ts = nil
local last_order_matched = true
local last_volley_ts = nil

gear.toast.options({ seconds = 2 })

local pipe = gear.pipe.open('sacred_bench')

pipe.on_connect = function()
    pipe_connected = true
end

pipe.on_disconnect = function()
    pipe_connected = false
    lmb_held = false
end

gear.on('settings.changed', function(id, value)
    if id == 'radius' then
        radius = value
    elseif id == 'frame_cooldown' then
        frame_cooldown = value
    elseif id == 'tick_cooldown' then
        tick_cooldown = value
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

local function calc_stats(arr)
    local n = #arr
    if n == 0 then
        return { count = 0, avg = 0, min = 0, max = 0 }
    end
    local sum = 0
    local min_v = arr[1]
    local max_v = arr[1]
    for i = 1, n do
        local v = arr[i]
        sum = sum + v
        if v < min_v then
            min_v = v
        end
        if v > max_v then
            max_v = v
        end
    end
    return {
        count = n,
        avg = sum / n,
        min = min_v,
        max = max_v,
    }
end

local function append_log(now, fmt, ...)
    if not current_run then
        return
    end
    if #current_run.lines >= MAX_LOG_LINES then
        return
    end
    local rel = now - current_run.start_ts
    current_run.lines[#current_run.lines + 1] = string.format('[+%7.3fs] ' .. fmt, rel, ...)
end

local function compute_run_summary(run, duration, avg_fps, stop_reason)
    local sw_st = calc_stats(run.swing_durations)
    local iw_st = calc_stats(run.idle_before_orders)
    local ig_st = calc_stats(run.idle_gaps)
    local ol_st = calc_stats(run.order_to_atk_lags)
    local cy_st = calc_stats(run.cycles)
    local vl_st = calc_stats(run.volley_intervals)
    local oi_st = calc_stats(run.order_intervals)

    return {
        id = run.id,
        mode = run.mode,
        hero_class = run.hero_class,
        started_at = run.started_at_str,
        stop_reason = stop_reason,
        duration = duration,
        avg_fps = avg_fps,
        swings = run.swing_count,
        orders = run.order_count,
        raw_hits = run.raw_hits,
        volleys = run.volley_count,
        swings_per_sec = run.swing_count / duration,
        volleys_per_sec = run.volley_count / duration,
        swing_ms = sw_st,
        idle_wait_ms = iw_st,
        idle_gap_ms = ig_st,
        ord_lag_ms = ol_st,
        cycle_ms = cy_st,
        volley_dt_ms = vl_st,
        order_dt_ms = oi_st,
    }
end

local function format_stat_line(label, st)
    return string.format(
        '  %-20s n=%-4d avg=%7.1fms  min=%7.1fms  max=%7.1fms',
        label,
        st.count,
        st.avg,
        st.min,
        st.max
    )
end

local function save_benchmark_file()
    if #completed_runs == 0 then
        return
    end

    local out = {}
    local first_run = completed_runs[1]
    local latest_run = completed_runs[#completed_runs]
    out[#out + 1] = '================================================================================'
    out[#out + 1] = string.format(
        'Sacred Gear Attack Benchmark | Hero: %s | Updated: %s | Runs: %d',
        tostring(latest_run.hero_class or first_run.hero_class),
        tostring(os.date('%Y-%m-%d %H:%M:%S')),
        #completed_runs
    )
    out[#out + 1] = '================================================================================'
    out[#out + 1] = ''
    out[#out + 1] = 'COMPARISON SUMMARY TABLE:'
    out[#out + 1] = 'Run | Mode           | Dur(s) | Swings | AvgSwing(ms) | AvgIdleWait(ms) | AvgIdleGap(ms) | AvgOrdLag(ms) | AvgCycle(ms) | Swings/s | Volleys | AvgVolDt(ms) | Volleys/s | RawHits | Orders'
    out[#out + 1] = string.rep('-', 174)

    for _, run in ipairs(completed_runs) do
        local s = run.summary
        out[#out + 1] = string.format(
            '#%-2d | %-14s | %6.2f | %6d | %12.1f | %15.1f | %14.1f | %13.1f | %12.1f | %8.2f | %7d | %12.1f | %9.2f | %7d | %6d',
            s.id,
            s.mode,
            s.duration,
            s.swings,
            s.swing_ms.avg,
            s.idle_wait_ms.avg,
            s.idle_gap_ms.avg,
            s.ord_lag_ms.avg,
            s.cycle_ms.avg,
            s.swings_per_sec,
            s.volleys,
            s.volley_dt_ms.avg,
            s.volleys_per_sec,
            s.raw_hits,
            s.orders
        )
    end

    out[#out + 1] = ''
    for _, run in ipairs(completed_runs) do
        local s = run.summary
        out[#out + 1] = '--------------------------------------------------------------------------------'
        out[#out + 1] = string.format(
            'RUN #%d | Mode=%s | Hero=%s | Started=%s | Stop=%s | Dur=%.2fs | AvgFPS=%.1f',
            s.id,
            s.mode,
            s.hero_class,
            s.started_at,
            s.stop_reason,
            s.duration,
            s.avg_fps
        )
        out[#out + 1] = format_stat_line('Swing Duration', s.swing_ms)
        out[#out + 1] = format_stat_line('Idle Before Order', s.idle_wait_ms)
        out[#out + 1] = format_stat_line('Idle Gap (Atk->Atk)', s.idle_gap_ms)
        out[#out + 1] = format_stat_line('Order -> Attack Lag', s.ord_lag_ms)
        out[#out + 1] = format_stat_line('Order Interval', s.order_dt_ms)
        out[#out + 1] = format_stat_line('Full Attack Cycle', s.cycle_ms)
        out[#out + 1] = format_stat_line('Damage Volley Dt', s.volley_dt_ms)
        out[#out + 1] = string.format('  Event Trace (%d lines):', #run.lines)
        for i = 1, #run.lines do
            out[#out + 1] = '    ' .. run.lines[i]
        end
        if #run.lines >= MAX_LOG_LINES then
            out[#out + 1] = string.format('    [TRUNCATED at %d lines; numeric stats above include all events]', MAX_LOG_LINES)
        end
        out[#out + 1] = ''
    end

    local content = table.concat(out, '\n') .. '\n'
    local ok, err = gear.save('attack_benchmark.txt', content)
    if ok then
        print(string.format('[bench] Saved attack_benchmark.txt (%d bytes, %d run(s))', #content, #completed_runs))
    else
        print('[bench] Failed to save attack_benchmark.txt: ' .. tostring(err))
    end
end

local function reset_transient_trackers()
    current_target = nil
    scanned_target = nil
    ordered_this_target = false
    first_shot_ordered = false
    first_shot_ts = nil
    lmb_held = false
    frame_cd = 0
    tick_cd = 0
    frame_count = 0

    prev_obs_act = nil
    prev_obs_raw = nil
    prev_obs_move = nil
    prev_frame_act = nil
    prev_tick_act = nil

    swing_start_ts = nil
    last_swing_start_ts = nil
    idle_after_swing_ts = nil
    last_order_ts = nil
    last_order_matched = true
    last_volley_ts = nil
end

local function start_run(hero)
    run_seq = run_seq + 1
    local now = gear.time()
    local hero_class = hero and (hero:class() or hero:type_name()) or 'unknown'
    local mode_name = MODES[mode_index]

    reset_transient_trackers()

    current_run = {
        id = run_seq,
        mode = mode_name,
        started_at_str = tostring(os.date('%Y-%m-%d %H:%M:%S')),
        start_ts = now,
        hero_class = hero_class,
        lines = {},
        swing_count = 0,
        order_count = 0,
        raw_hits = 0,
        volley_count = 0,
        swing_durations = {},
        idle_gaps = {},
        idle_before_orders = {},
        order_to_atk_lags = {},
        cycles = {},
        volley_intervals = {},
        order_intervals = {},
    }
    active = true

    local header = string.format(
        '=== START RUN #%d mode=%s class=%s radius=%d frame_cd=%.2f tick_cd=%.2f ===',
        current_run.id,
        mode_name,
        hero_class,
        radius,
        frame_cooldown,
        tick_cooldown
    )
    append_log(now, '%s', header)
    print('[bench] ' .. header)
end

local function send_lmb(down, reason, now)
    local target_state = (down == true)
    if target_state == lmb_held then
        return false
    end

    local sent = false
    if pipe and pipe:connected() then
        local ok, encoded = pcall(gear.json.encode, {
            cmd = target_state and 'lmb_down' or 'lmb_up',
            reason = tostring(reason or ''),
        })
        if ok and encoded then
            sent = pipe:send(encoded) == true
        end
    end

    lmb_held = target_state
    if current_run then
        append_log(
            now or gear.time(),
            'LMB_%s reason=%s pipe_ok=%s',
            target_state and 'DOWN' or 'UP',
            tostring(reason or ''),
            tostring(sent)
        )
    end
    return sent
end

local function finish_run(reason)
    if not active or not current_run then
        return
    end

    local now = gear.time()
    if lmb_held then
        send_lmb(false, reason, now)
    end

    local duration = math.max(0.001, now - current_run.start_ts)
    local avg_fps = frame_count / duration

    append_log(now, '=== STOP RUN #%d reason=%s dur=%.2fs ===', current_run.id, tostring(reason), duration)

    local summary = compute_run_summary(current_run, duration, avg_fps, tostring(reason))
    current_run.summary = summary
    last_summary = summary
    completed_runs[#completed_runs + 1] = current_run

    print(string.format(
        '[bench] STOP #%d [%s] dur=%.2fs swings=%d (%.2f/s) avg_idle_gap=%.1fms avg_cycle=%.1fms volleys=%d (%.2f/s)',
        summary.id,
        summary.mode,
        summary.duration,
        summary.swings,
        summary.swings_per_sec,
        summary.idle_gap_ms.avg,
        summary.cycle_ms.avg,
        summary.volleys,
        summary.volleys_per_sec
    ))

    active = false
    current_run = nil
    reset_transient_trackers()

    save_benchmark_file()
end

local function on_session_cleanup(event_name)
    if active then
        finish_run(event_name)
    else
        if lmb_held then
            send_lmb(false, event_name, gear.time())
        end
        reset_transient_trackers()
    end
end

gear.on('session.start', function()
    if lmb_held then
        send_lmb(false, 'session.start', gear.time())
    end
    active = false
    current_run = nil
    reset_transient_trackers()
end)

gear.on('session.stop', function()
    on_session_cleanup('session.stop')
end)

gear.on('savegame.changed', function()
    on_session_cleanup('savegame.changed')
end)

gear.on('unload', function()
    on_session_cleanup('unload')
    if pipe then
        pipe:close()
    end
end)

gear.keys.on('trigger', function()
    if active then
        finish_run('user_stop')
        gear.toast.show({
            title = 'Bench OFF - Saved attack_benchmark.txt',
            color = 0xFFE06060,
        })
    else
        start_run(gear.world.hero())
        gear.toast.show({
            title = 'Bench ON: ' .. MODES[mode_index],
            color = 0xFF60E060,
        })
    end
end)

gear.keys.on('cycle_mode', function()
    if active then
        finish_run('mode_switch')
    end
    mode_index = (mode_index % #MODES) + 1
    gear.toast.show({
        title = 'Bench Mode: ' .. MODES[mode_index],
        color = 0xFF80D0FF,
    })
end)

gear.on('damage', function(hit)
    if not active or not current_run then
        return
    end
    local hero = gear.world.hero()
    if not hero or hit.attacker ~= hero.id then
        return
    end

    local now = gear.time()
    current_run.raw_hits = current_run.raw_hits + 1

    if last_volley_ts == nil or (now - last_volley_ts) >= VOLLEY_WINDOW_SEC then
        local v_dt_ms = last_volley_ts and ((now - last_volley_ts) * 1000) or -1
        if v_dt_ms >= 0 and v_dt_ms <= 3000 then
            current_run.volley_intervals[#current_run.volley_intervals + 1] = v_dt_ms
        end
        current_run.volley_count = current_run.volley_count + 1
        last_volley_ts = now
        append_log(
            now,
            'HIT_VOLLEY #%d dmg=%d victim=%d dt=%.1fms',
            current_run.volley_count,
            hit.damage or 0,
            hit.victim or 0,
            v_dt_ms
        )
    else
        local sub_ms = (now - last_volley_ts) * 1000
        append_log(
            now,
            'HIT_EXTRA dmg=%d victim=%d +%.1fms',
            hit.damage or 0,
            hit.victim or 0,
            sub_ms
        )
    end
end)

local function issue_order_attack(hero, target, mode_tag, reason, act, act_raw, now)
    local idle_wait_ms = idle_after_swing_ts and ((now - idle_after_swing_ts) * 1000) or -1
    if idle_wait_ms >= 0 then
        current_run.idle_before_orders[#current_run.idle_before_orders + 1] = idle_wait_ms
    end

    local ord_dt_ms = last_order_ts and ((now - last_order_ts) * 1000) or -1
    if ord_dt_ms >= 0 and ord_dt_ms <= 3000 then
        current_run.order_intervals[#current_run.order_intervals + 1] = ord_dt_ms
    end

    local ok, err = hero:order_attack(target)
    current_run.order_count = current_run.order_count + 1
    last_order_ts = now
    last_order_matched = false

    local dist = math.floor(hero:distance(target) or -1)
    append_log(
        now,
        'ORDER [%s] reason=%s act=%s(%d) target=%d dist=%d ok=%s err=%s idle_wait=%.1fms ord_dt=%.1fms',
        mode_tag,
        reason,
        act,
        act_raw,
        target.id or -1,
        dist,
        tostring(ok == true),
        tostring(err),
        idle_wait_ms,
        ord_dt_ms
    )

    return ok, err
end

gear.on('simulation.tick', function(dt)
    if tick_cd > 0 then
        tick_cd = math.max(0, tick_cd - dt)
    end

    if not active or not current_run then
        return
    end

    local ui_state = gear.ui.state()
    if ui_state and ui_state.mode ~= 'game' then
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        current_target = nil
        scanned_target = nil
        return
    end

    scanned_target = find_nearest_enemy(hero, radius)

    if current_run.mode ~= 'TICK_10HZ' then
        return
    end

    local act, act_raw = hero:action()
    act = act or 'unknown'
    act_raw = act_raw or -1

    local finished_swing = (prev_tick_act == 'attacking' and act == 'idle')
    prev_tick_act = act

    if act == 'ability' or act == 'busy' then
        return
    end

    local switched = false
    if not is_valid_target(hero, current_target, radius) then
        current_target = scanned_target
        switched = current_target ~= nil
    end

    local can_attack = (tick_cd <= 0) or finished_swing
    if current_target and can_attack and (switched or act ~= 'attacking') then
        local reason = switched and 'switched' or (finished_swing and 'finished_swing' or act)
        issue_order_attack(hero, current_target, 'TICK_10HZ', reason, act, act_raw, gear.time())
        tick_cd = tick_cooldown
    end
end)

local function is_atk_like(a)
    return a == 'attacking' or a == 'ability'
end

gear.on('frame', function(dt)
    if frame_cd > 0 then
        frame_cd = math.max(0, frame_cd - dt)
    end

    if not active or not current_run then
        return
    end

    local ui_state = gear.ui.state()
    if ui_state and ui_state.mode ~= 'game' then
        if lmb_held then
            send_lmb(false, 'ui_not_game', gear.time())
        end
        return
    end

    local hero = gear.world.hero()
    if not hero or hero:is_dead() then
        if lmb_held then
            send_lmb(false, 'hero_dead_or_nil', gear.time())
        end
        current_target = nil
        return
    end

    frame_count = frame_count + 1
    local now = gear.time()

    local act, act_raw, move_raw = hero:action()
    act = act or 'unknown'
    act_raw = act_raw or -1
    move_raw = move_raw or -1

    if act ~= prev_obs_act or act_raw ~= prev_obs_raw or move_raw ~= prev_obs_move then
        local entering_atk = (not is_atk_like(prev_obs_act)) and is_atk_like(act)
        local leaving_atk_to_idle = is_atk_like(prev_obs_act) and act == 'idle'
        local detail = ''

        if entering_atk then
            swing_start_ts = now
            current_run.swing_count = current_run.swing_count + 1
            local parts = {}

            if idle_after_swing_ts ~= nil then
                local gap_ms = (now - idle_after_swing_ts) * 1000
                if gap_ms <= 2000 then
                    current_run.idle_gaps[#current_run.idle_gaps + 1] = gap_ms
                end
                parts[#parts + 1] = string.format('idle_gap=%.1fms', gap_ms)
                idle_after_swing_ts = nil
            end

            if last_order_ts ~= nil and not last_order_matched then
                local lag_ms = (now - last_order_ts) * 1000
                if lag_ms <= 2000 then
                    current_run.order_to_atk_lags[#current_run.order_to_atk_lags + 1] = lag_ms
                end
                parts[#parts + 1] = string.format('ord_lag=%.1fms', lag_ms)
                last_order_matched = true
            end

            if last_swing_start_ts ~= nil then
                local cyc_ms = (now - last_swing_start_ts) * 1000
                if cyc_ms <= 3000 then
                    current_run.cycles[#current_run.cycles + 1] = cyc_ms
                end
                parts[#parts + 1] = string.format('cycle=%.1fms', cyc_ms)
            end

            last_swing_start_ts = now
            if #parts > 0 then
                detail = ' | ' .. table.concat(parts, ' ')
            end
        elseif leaving_atk_to_idle then
            if swing_start_ts ~= nil then
                local sw_ms = (now - swing_start_ts) * 1000
                if sw_ms <= 3000 then
                    current_run.swing_durations[#current_run.swing_durations + 1] = sw_ms
                end
                detail = string.format(' | swing=%.1fms', sw_ms)
                swing_start_ts = nil
            end
            idle_after_swing_ts = now
        elseif act == 'walking' then
            swing_start_ts = nil
            idle_after_swing_ts = nil
            last_swing_start_ts = nil
        end

        append_log(
            now,
            'STATE %s(%d,%d) -> %s(%d,%d)%s',
            tostring(prev_obs_act or 'none'),
            prev_obs_raw or -1,
            prev_obs_move or -1,
            act,
            act_raw,
            move_raw,
            detail
        )
        prev_obs_act = act
        prev_obs_raw = act_raw
        prev_obs_move = move_raw
    end

    local just_finished = (prev_frame_act == 'attacking' or prev_frame_act == 'ability') and act == 'idle'
    prev_frame_act = act

    if current_run.mode == 'HOLD_LMB' then
        if not is_valid_target(hero, current_target, radius) then
            if lmb_held then
                send_lmb(false, 'target_lost', now)
            end
            first_shot_ordered = false
            first_shot_ts = nil
            current_target = is_valid_target(hero, scanned_target, radius) and scanned_target or find_nearest_enemy(hero, radius)
        end

        if current_target then
            if not first_shot_ordered then
                if act ~= 'ability' and act ~= 'busy' and frame_cd <= 0 then
                    issue_order_attack(hero, current_target, 'HOLD_LMB', 'first_shot', act, act_raw, now)
                    first_shot_ordered = true
                    first_shot_ts = now
                    frame_cd = frame_cooldown
                end
            elseif not lmb_held then
                local in_ranged_shot = (act == 'walking' and move_raw == 5)
                local in_melee_or_windup = (act == 'attacking' and first_shot_ts ~= nil and (now - first_shot_ts) >= 0.30)
                if in_ranged_shot or in_melee_or_windup then
                    send_lmb(true, in_ranged_shot and 'entered_ranged_0_5' or 'attacking_0.30s', now)
                elseif first_shot_ts ~= nil and (now - first_shot_ts) > 1.2 and act == 'idle' then
                    first_shot_ordered = false
                    first_shot_ts = nil
                end
            end
        end
    elseif current_run.mode == 'FRAME_FAST' and act ~= 'ability' and act ~= 'busy' then
        local switched = false
        if not is_valid_target(hero, current_target, radius) then
            local next_t = is_valid_target(hero, scanned_target, radius) and scanned_target or find_nearest_enemy(hero, radius)
            current_target = next_t
            switched = (current_target ~= nil)
            ordered_this_target = false
        end

        if current_target and act ~= 'attacking' then
            local reason = nil
            if switched and frame_cd <= 0 then
                reason = 'switched'
            elseif act == 'idle' and just_finished then
                reason = 'just_finished'
            elseif act == 'idle' and frame_cd <= 0 then
                reason = 'idle_cd'
            elseif act == 'walking' and not ordered_this_target and frame_cd <= 0 then
                reason = 'walk_kick'
            end

            if reason then
                issue_order_attack(hero, current_target, 'FRAME_FAST', reason, act, act_raw, now)
                ordered_this_target = true
                frame_cd = frame_cooldown
            end
        end
    end
end)

gear.on('draw', function(state)
    if state.mode ~= 'game' then
        return
    end

    local hero = gear.world.hero()
    local act, act_raw = 'none', -1
    if hero then
        local a, r = hero:action()
        act = a or 'unknown'
        act_raw = r or -1
    end

    local trig_lbl = gear.keys.label('trigger')
    if trig_lbl == '' then
        trig_lbl = 'F10'
    end
    local mode_lbl = gear.keys.label('cycle_mode')
    if mode_lbl == '' then
        mode_lbl = 'F8'
    end

    local mode_name = MODES[mode_index]
    local hold_info = ''
    if mode_name == 'HOLD_LMB' then
        local is_conn = pipe_connected or (pipe and pipe:connected())
        hold_info = string.format(' | Pipe: %s | LMB: %s', is_conn and 'OK' or 'Wait', lmb_held and 'HELD' or 'UP')
    end
    local line1 = string.format(
        '[Bench: %s] %s (%s:Start/Stop, %s:Mode) | Act: %s(%d)%s',
        mode_name,
        active and 'ON' or 'OFF',
        trig_lbl,
        mode_lbl,
        act,
        act_raw,
        hold_info
    )
    local color1 = active and 0xFF80FF80 or 0xFFFFE080
    gear.ui.text(line1, 24, 96, { color = color1, shadow = true })

    local line2 = nil
    local color2 = 0xFFD0E8FF
    if active and current_run then
        local elapsed = math.max(0.001, gear.time() - current_run.start_ts)
        local ig_st = calc_stats(current_run.idle_gaps)
        local cy_st = calc_stats(current_run.cycles)
        line2 = string.format(
            'Run #%d (%.1fs) | Swings: %d | AvgIdleGap: %.1fms | AvgCycle: %.1fms | Volleys: %d (%.2f/s)',
            current_run.id,
            elapsed,
            current_run.swing_count,
            ig_st.avg,
            cy_st.avg,
            current_run.volley_count,
            current_run.volley_count / elapsed
        )
    elseif last_summary then
        line2 = string.format(
            'Last #%d [%s] | Swings: %d (%.2f/s) | AvgIdleGap: %.1fms | AvgCycle: %.1fms | Volleys: %.2f/s | Saved: attack_benchmark.txt',
            last_summary.id,
            last_summary.mode,
            last_summary.swings,
            last_summary.swings_per_sec,
            last_summary.idle_gap_ms.avg,
            last_summary.cycle_ms.avg,
            last_summary.volleys_per_sec
        )
        color2 = 0xFFB8FFB8
    end

    if line2 then
        gear.ui.text(line2, 24, 114, { color = color2, shadow = true })
    end
end)
