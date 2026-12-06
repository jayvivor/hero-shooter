"""The standard library: shorthands written on top of the kernel.

Nothing here is privileged. A ruleset pack can subclass or replace any of it.
"""


def install(world):
    """Register the standard systems, in the order they run each tick."""
    from . import abilities, bots, things, walker

    def controllers(w):
        for hero in w.heroes():
            if hero.controller == "bot":
                bots.think(w, hero)

    def rules(w):
        w.ruleset.tick(w)

    def rules_listener(w, event):
        w.ruleset.on_event(w, event)

    world.systems = [
        controllers,                 # bots decide what to press
        walker.aim_system,           # heroes turn to where their controller points
        abilities.abilities_system,  # buttons and timers become effects
        walker.walker_system,        # heroes move
        things.things_system,        # projectiles, zones, barriers
        abilities.swings_system,     # melee shapes that stay out for a while
        rules,                       # statuses, resources, respawns, win check
    ]
    world.listeners = [rules_listener, abilities.on_event]
