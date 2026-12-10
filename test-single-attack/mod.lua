---@type GearModManifest
return {
    id = 'test-single-attack',
    name = 'Test Attack Benchmark',
    version = '2.0',
    author = 'Custom',
    description = 'Benchmark normal attack speed: HOLD_LMB vs FRAME_FAST vs TICK_10HZ vs MANUAL_OBSERVE (logs to attack_benchmark.txt).',
    pipes = { 'sacred_bench' },
    keys = {
        { id = 'trigger', label = 'Start / Stop Benchmark & Save Log', default = 'f10' },
        { id = 'cycle_mode', label = 'Cycle Mode (HOLD_LMB / FRAME / TICK / MANUAL)', default = 'f8' },
    },
    settings = {
        { id = 'radius', type = 'number', label = 'Scan Radius', min = 200, max = 1000, step = 50, default = 500 },
        { id = 'frame_cooldown', type = 'number', label = 'Frame Order Cooldown (s)', min = 0.0, max = 0.30, step = 0.01, default = 0.04 },
        { id = 'tick_cooldown', type = 'number', label = 'Tick Order Cooldown (s)', min = 0.05, max = 0.50, step = 0.05, default = 0.20 },
    },
}
