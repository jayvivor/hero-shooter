"""Python hooks for Brute."""


def lifesteal(ctx):
    """Bloodthirst: heal for 20% of the damage just dealt to an enemy hero."""
    dealt = ctx.event.get("amount", 0.0)
    target = ctx.entity(ctx.event.get("target"))
    if dealt <= 0 or target is None or target.kind != "hero":
        return
    ctx.request({"resource": {"resource": "health", "delta": 0.2 * dealt}})
