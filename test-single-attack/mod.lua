---@type GearModManifest
return {
    id = 'test-single-attack',
    name = 'Test Single Attack',
    version = '1.0',
    author = 'Custom',
    description = 'Diagnostic mod: auto-attack loop with pipe telemetry.',
    pipes = { 'sacred_ai' },
    keys = {
        {
            id = 'trigger',
            label = 'Attack Nearest Enemy Once',
            default = 'f10',
        },
    },
}
