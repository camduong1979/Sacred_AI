---@type GearModManifest
return {
    id = 'auto-attack',
    name = 'Auto Attack',
    version = '1.0',
    author = 'Custom',
    description = 'Toggle auto-targeting and left-click attacking nearby enemies with a hotkey.',
    keys = {
        {
            id = 'toggle',
            label = 'Toggle Auto Attack',
            default = 'd',
        },
    },
    settings = {
        {
            id = 'radius',
            type = 'number',
            label = 'Search Radius',
            min = 200,
            max = 2000,
            step = 50,
            default = 800,
            tooltip = 'Maximum distance (in world units) to search for enemies around the hero.',
        },
    },
}
