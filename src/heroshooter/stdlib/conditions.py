"""Conditions: the `when:` on an `if` step, on an effect, or on a loadout.

A condition is a mapping, and every line of it has to be true. Each line is
one of the questions below, asked about the hero doing the thing and, where
there is one, the target it is being done to.

    form: bear                 the hero is in this form (`base` for none)
    self_has: status           self_lacks: status
    target_has: status         target_lacks: status
    self_health_below: 0.5     (a fraction of the maximum)
    self_health_full: true
    target_health_below: 0.5
    cooldowns_ready: true      none of the hero's abilities is cooling down
    resource_at_least: {ki: 1}
    airborne: true
    looking_down: true         aiming steeply at the floor
    turning: true              spinning round fast
    target_moving: true
    target_sees_me: false      the target is facing away, or something is in the way
    has_mark: true             some living hero carries this hero's `marked` status
    los_to_mark: false         ... and can (or cannot) be seen from here
    target_is_mark: true

The same list is in the Rust kernel (conditions.rs). A question that is not
here does not exist; the checker refuses it.
"""
import math

from ..kernel import vec

KEYS = {
    "form", "self_has", "self_lacks", "target_has", "target_lacks", "self_health_below", "self_health_full",
    "target_health_below", "cooldowns_ready", "resource_at_least", "airborne", "looking_down", "turning",
    "target_moving", "target_sees_me", "has_mark", "los_to_mark", "target_is_mark",
    "ally_on_team", "ally_near", "riding", "carrying",
}
LOOK_DOWN = -0.7        # radians of pitch that count as looking down
TURN_RATE = 5.0         # radians per second that count as turning
MOVING = 0.5            # metres per second that count as moving
VIEW_COS = 0.5          # a hero sees what is within 60 degrees of where it faces


def chest(e):
    return (e.pos[0], e.pos[1] + 1.0, e.pos[2])


def mark_of(world, hero):
    """The living hero that carries this hero's mark, or None."""
    for h in world.heroes():
        if h.state.get("alive", True):
            m = h.state["statuses"].get("marked")
            if m is not None and m["source"] == hero.id:
                return h
    return None


def sees(world, viewer, other):
    """Is `other` in front of `viewer`, with nothing solid between them?"""
    dx, dz = other.pos[0] - viewer.pos[0], other.pos[2] - viewer.pos[2]
    d = math.hypot(dx, dz)
    if d > 1e-6:
        f = vec.forward(viewer.yaw)
        if (dx * f[0] + dz * f[2]) / d < VIEW_COS:
            return False
    return world.los(viewer.eye(), chest(other))


def holds(world, hero, target, when):
    """True if every line of `when` is true (an empty or missing one always is)."""
    if not when:
        return True
    rs = world.ruleset
    for key, want in when.items():
        if key == "form":
            ok = (world.pack.heroes[hero.def_key].get("form") or "base") == want
        elif key == "self_has":
            ok = rs.has_status(hero, want)
        elif key == "self_lacks":
            ok = not rs.has_status(hero, want)
        elif key == "target_has":
            ok = target is not None and rs.has_status(target, want)
        elif key == "target_lacks":
            ok = target is None or not rs.has_status(target, want)
        elif key == "self_health_below":
            ok = rs.fraction(hero, "health") < want
        elif key == "self_health_full":
            ok = (rs.fraction(hero, "health") >= 1.0) == bool(want)
        elif key == "target_health_below":
            ok = target is not None and rs.fraction(target, "health") < want
        elif key == "cooldowns_ready":
            ok = all(a["cd"] <= 0 for a in hero.state["ab"].values()) == bool(want)
        elif key == "resource_at_least":
            ok = all(rs.resource(hero, name) >= amount for name, amount in want.items())
        elif key == "airborne":
            ok = (not hero.grounded) == bool(want)
        elif key == "looking_down":
            ok = (hero.pitch <= LOOK_DOWN) == bool(want)
        elif key == "turning":
            ok = (abs(hero.state.get("turn_rate", 0.0)) >= TURN_RATE) == bool(want)
        elif key == "target_moving":
            ok = target is not None and (math.hypot(target.vel[0], target.vel[2]) > MOVING) == bool(want)
        elif key == "target_sees_me":
            ok = (target is not None and target.kind == "hero" and sees(world, target, hero)) == bool(want)
        elif key == "has_mark":
            ok = (mark_of(world, hero) is not None) == bool(want)
        elif key == "los_to_mark":
            m = mark_of(world, hero)
            ok = (m is not None and world.los(hero.eye(), chest(m))) == bool(want)
        elif key == "target_is_mark":
            m = target.state.get("statuses", {}).get("marked") if target is not None else None
            ok = (m is not None and m["source"] == hero.id) == bool(want)
        elif key == "ally_on_team":
            allies = {h.state["base_def"] for h in world.heroes() if h.id != hero.id and h.team == hero.team}
            ok = all(name in allies for name in (want if isinstance(want, list) else [want]))
        elif key == "ally_near":
            who, reach = (want.get("hero"), want["range"]) if isinstance(want, dict) else (None, want)
            ok = any(h.id != hero.id and h.team == hero.team and h.state.get("alive", True)
                     and (who is None or h.state["base_def"] == who) and vec.dist(h.pos, hero.pos) <= reach
                     for h in world.heroes())
        elif key == "riding":
            ok = (hero.state.get("riding") is not None) == bool(want)
        elif key == "carrying":
            ok = any(h.state.get("riding") == hero.id for h in world.heroes()) == bool(want)
        else:
            ok = False
        if not ok:
            return False
    return True
