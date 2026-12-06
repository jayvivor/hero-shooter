"""Turning the effect lists in a hero file into Effect requests."""
from ..contracts import Effect, submit
from ..kernel import vec

HELPFUL_STATUSES = {"regenerating", "damage_boost", "damage_resist", "invulnerable", "hasted", "unstoppable"}


def item(d):
    """A YAML step or effect is a one-key mapping: {kind: body}."""
    (kind, body), = d.items()
    return kind, body


def relation(a, b):
    """How entity a sees entity b: 'self', 'allies', 'enemies' or 'neutral'."""
    if a.id == b.id:
        return "self"
    if a.team is None or b.team is None:
        return "neutral"
    return "allies" if a.team == b.team else "enemies"


def accepts(world, instigator, target, sides):
    """May an action by `instigator` that affects `sides` touch `target`?"""
    if not world.ruleset.is_alive(target):
        return False
    rel = relation(instigator, target)
    if rel == "neutral":
        return False
    if "all" not in sides and rel not in sides:
        return False
    allowed = target.hittable_by
    if allowed is not None and "all" not in allowed and rel not in allowed:
        return False
    return True


def pick_on_hit(body, rel):
    """The effect list for a hit, allowing a split by side."""
    if "on_hit" in body:
        return body["on_hit"]
    if rel == "enemies":
        return body.get("on_hit_enemy", ())
    return body.get("on_hit_ally", ())


def is_helpful(effects):
    """Rough guess at whether an effect list helps its target (used for
    colours in the view and for bot decisions, never for rules)."""
    for it in effects or ():
        kind, data = item(it)
        if kind == "resource" and data.get("resource") == "health" and data.get("delta", 0) > 0:
            return True
        if kind == "status" and data.get("status") in HELPFUL_STATUSES and not data.get("remove"):
            return True
    return False


def all_effect_lists(body):
    out = []
    for key in ("on_hit", "on_hit_ally", "on_hit_enemy"):
        out += list(body.get(key, ()))
    return out


def apply_effects(world, ctx, effects, target, hit=None, scale=1.0, origin=None):
    """Request each effect in the list. `target` is the default target; an
    effect can redirect itself with `to: self | owner | attached`."""
    hero = world.entities.get(ctx["hero"])
    results = []
    for it in effects:
        kind, data = item(it)
        data = dict(data)
        to = data.pop("to", None)
        tags = set(data.pop("tags", ()))
        tid = target.id if target is not None else None
        if to == "self":
            tid = ctx["hero"]
        elif to == "owner":
            src = world.entities.get(ctx["source"])
            tid = src.owner if src is not None and src.owner else ctx["hero"]
        elif to == "attached":
            src = world.entities.get(ctx["source"])
            tid = src.attached_to if src is not None else None
        if tid is None or tid not in world.entities:
            continue
        if kind == "damage":
            data["amount"] = data["amount"] * scale
        elif kind == "move":
            src = world.entities.get(ctx["source"])
            if origin is not None:
                data["origin"] = origin
            elif src is not None:
                data["origin"] = src.pos
            if hero is not None:
                data["aim"] = vec.forward(hero.yaw, hero.pitch)
                data["instigator_pos"] = hero.pos
            if target is not None:
                data["hit_pos"] = target.pos
        results.append(submit(world, Effect(
            type=kind, source=ctx["source"], instigator=ctx["hero"], target=tid,
            ability=ctx.get("ability"), tags=tags, hit=hit, data=data)))
    return results
