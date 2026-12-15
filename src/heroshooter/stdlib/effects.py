"""Turning the effect lists in a hero file into Effect requests."""
from ..contracts import Effect, submit
from ..kernel import vec
from .conditions import holds, mark_of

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
    if a.team != b.team and a.kind == "hero":
        # a charmed hero treats the one who charmed it as a friend
        charm = a.state["statuses"].get("charmed")
        if charm is not None and charm["source"] == b.id:
            return "allies"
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


def aim_spot(world, hero, max_range, room):
    """Where a hero looking this way could stand: the ground under the point
    it aims at, kept `room` back from whatever the aim runs into."""
    o = hero.eye()
    d = vec.forward(hero.yaw, hero.pitch)
    t, _ = world.raycast_solids(o, d, max_range)
    t = max_range if t is None else max(t - room, 0.0)
    p = vec.add(o, vec.scale(d, t))
    return (p[0], world.ground_below(p), p[2])


def apply_effects(world, ctx, effects, target, hit=None, scale=1.0, origin=None, scale_all=False):
    """Request each effect in the list. `target` is the default target; an
    effect can redirect itself with `to: self | owner | attached | attacker |
    mark`, and can carry a `when:` condition. `scale` multiplies damage (and
    health changes too, with `scale_all`)."""
    hero = world.entities.get(ctx["hero"])
    results = []
    for it in effects:
        kind, data = item(it)
        data = dict(data)
        to = data.pop("to", None)
        tags = set(data.pop("tags", ()))
        when = data.pop("when", None)
        if when and (hero is None or not holds(world, hero, target, when)):
            continue
        tid = target.id if target is not None else None
        if to == "self":
            tid = ctx["hero"]
        elif to == "owner":
            src = world.entities.get(ctx["source"])
            tid = src.owner if src is not None and src.owner else ctx["hero"]
        elif to == "attached":
            src = world.entities.get(ctx["source"])
            tid = src.attached_to if src is not None else None
        elif to == "attacker":
            tid = (ctx.get("event") or {}).get("attacker")
        elif to == "mark":
            marked = mark_of(world, hero) if hero is not None else None
            tid = marked.id if marked is not None else None
        if tid is None or tid not in world.entities:
            continue
        if kind == "damage":
            data["amount"] = data["amount"] * scale
        elif kind == "resource" and scale_all:
            data["delta"] = data["delta"] * scale
        elif kind == "move":
            if data.get("point") == "aim" and hero is not None:     # a teleport to where the hero is looking
                mover = world.entities[tid]
                room = (mover.body or {}).get("radius", 0.4) + 0.1
                data["to_point"] = aim_spot(world, hero, float(data.get("range", 12.0)), room)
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
