"""Python hooks for Beefy Boi.

A hero file calls a hook with a `script: module.function` step when plain
YAML cannot express something. The hook gets a context with the hero, the
event that triggered it, and `request()`, which submits an effect the same
way YAML does. Hooks cannot change anything directly.
"""


def lifesteal(ctx):
    """Bulk Up: heal for 20% of the damage just dealt to an enemy hero."""
    dealt = ctx.event.get("amount", 0.0)
    target = ctx.entity(ctx.event.get("target"))
    if dealt <= 0 or target is None or target.kind != "hero":
        return
    ctx.request({"resource": {"resource": "health", "delta": 0.2 * dealt}})
