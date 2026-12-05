"""Abilities: turning a hero file's `abilities` block into effects.

An ability is a trigger, a cost, a cooldown and a list of steps. Steps find
targets (ray, swing, burst), create entities (deploy) or act on the hero
(self). Whatever they do to anyone is requested as an effect and goes through
the ruleset.

Everything an ability needs to remember between ticks (cooldowns, where it is
in its step list, an active swing) is kept in hero.state, not in Python
variables, so the world can be snapshotted mid-ability.
"""
import math

from ..contracts import Effect, Hit, submit
from ..kernel import shapes, vec
from . import things
from .effects import accepts, all_effect_lists, apply_effects, is_helpful, item, pick_on_hit, relation

BUFFER = 0.2      # seconds a button press is remembered if the ability is not ready yet


def init_hero(world, hero, hdef):
    hero.state["ab"] = {name: {"cd": 0.0, "timer": 0.0} for name in hdef["abilities"]}
    hero.state["seq"] = None           # the ability currently running its steps
    hero.state["swing"] = None         # an attack shape currently held out
    hero.state["buffer"] = {}
    hero.state["prev_buttons"] = []


def make_ctx(hero, ability, event=None):
    """Who is acting. `hero` gets the credit; `source` delivers the effect."""
    return {"hero": hero.id, "source": hero.id, "ability": ability, "pos": None, "event": event}


# ------------------------------------------------------------------ systems

def abilities_system(world):
    rs = world.ruleset
    dt = world.dt
    playing = rs.phase(world) == "playing"
    for hero in world.heroes():
        st = hero.state
        hdef = world.pack.heroes[hero.def_key]
        for a in st["ab"].values():
            if a["cd"] > 0:
                a["cd"] = max(0.0, a["cd"] - dt)
        buttons = hero.input["buttons"]
        if not playing or not st.get("alive", True):
            st["prev_buttons"] = list(buttons)
            st["buffer"] = {}
            continue
        can_act = rs.can_act(hero)
        if not can_act:                 # a stun interrupts whatever was running
            st["seq"] = None
            st["swing"] = None
        if st["seq"]:
            _advance(world, hero, hdef, st["seq"], tick=True)
        prev = st["prev_buttons"]
        buf = st["buffer"]
        for name, ab in hdef["abilities"].items():
            slot, trig = ab["slot"], ab["trigger"]
            if slot == "passive":
                if isinstance(trig, dict) and "every" in trig:
                    a = st["ab"][name]
                    a["timer"] += dt
                    if a["timer"] >= trig["every"]:
                        a["timer"] -= trig["every"]
                        run_steps(world, make_ctx(hero, name), ab["do"])
                continue
            if not can_act:
                continue
            down, was = slot in buttons, slot in prev
            if trig == "press":
                if down and not was:
                    buf[slot] = BUFFER
                want = slot in buf
            elif trig == "hold":                # fires again for as long as the button is down
                if down and not was and not ab.get("_held"):
                    buf[slot] = BUFFER          # a tap just before it is ready still counts
                want = down or slot in buf
            else:                       # release
                want = was and not down
            if want and try_activate(world, hero, hdef, name, ab):
                buf.pop(slot, None)
        for slot in list(buf):
            buf[slot] -= dt
            if buf[slot] <= 0:
                del buf[slot]
        st["prev_buttons"] = list(buttons)


def try_activate(world, hero, hdef, name, ab):
    """Start an ability if it is ready and its cost can be paid."""
    st = hero.state
    rs = world.ruleset
    held = ab.get("_held")              # name of an entity that exists only while held
    if held and things.find_owned(world, hero, held):
        return True
    if st["seq"] is not None:
        return False
    a = st["ab"][name]
    if a["cd"] > 0:
        return False
    cost = ab.get("cost") or {}
    for res, amount in cost.items():
        if rs.resource(hero, res) < amount:
            if res == "ammo":
                _auto_reload(world, hero, hdef)
            return False
    if held:
        pool = hdef["entities"][held].get("absorbs_into")
        if pool and rs.resource(hero, pool) <= 0:
            return False
    for res, amount in cost.items():    # a cost is a request too
        submit(world, Effect(type="resource", source=hero.id, instigator=hero.id, target=hero.id,
                             ability=name, tags={"cost"}, data={"resource": res, "delta": -amount}))
    a["cd"] = float(ab.get("cooldown", 0.0))
    hero.animation = ab.get("animation")
    hero.animation_time = 0.0
    world.emit("ability_used", hero=hero.id, ability=name, slot=ab["slot"])
    seq = {"ability": name, "i": 0, "wait": float(ab.get("cast_time", 0.0)),
           "cond": None, "air": False, "timeout": 0.0}
    st["seq"] = seq
    _advance(world, hero, hdef, seq, tick=False)
    return True


def _auto_reload(world, hero, hdef):
    for name, ab in hdef["abilities"].items():
        if ab["slot"] == "reload":
            if hero.state["seq"] is None and hero.state["ab"][name]["cd"] <= 0:
                try_activate(world, hero, hdef, name, ab)
            return


def _advance(world, hero, hdef, seq, tick):
    """Run an ability's steps until one of them has to wait."""
    st = hero.state
    if tick:
        if seq["wait"] > 0:
            seq["wait"] -= world.dt
        if seq["cond"] == "landed":
            seq["timeout"] -= world.dt
            if not hero.grounded:
                seq["air"] = True
            elif seq["air"]:
                seq["cond"] = None
            if seq["timeout"] <= 0:
                seq["cond"] = None
    steps = hdef["abilities"][seq["ability"]]["do"]
    ctx = make_ctx(hero, seq["ability"])
    while seq["wait"] <= 1e-9 and seq["cond"] is None:
        if seq["i"] >= len(steps):
            st["seq"] = None
            return
        index = seq["i"]
        seq["i"] += 1
        kind, body = item(steps[index])
        if kind == "wait":
            seq["wait"] = float(body)
        elif kind == "wait_for":
            seq["cond"] = body
            seq["air"] = False
            seq["timeout"] = 3.0
        elif kind == "swing":
            st["swing"] = {"ability": seq["ability"], "index": index,
                           "time": float(body["active"]), "hit": []}
            seq["wait"] = float(body["active"])
        else:
            exec_step(world, ctx, kind, body)
        if st["seq"] is not seq:        # defeated or interrupted by its own step
            return


def run_steps(world, ctx, steps):
    """Run steps that cannot wait (passives, an entity's on_end)."""
    for step in steps:
        kind, body = item(step)
        if kind in ("wait", "wait_for", "swing"):
            continue
        exec_step(world, ctx, kind, body)


def exec_step(world, ctx, kind, body):
    if kind == "ray":
        do_ray(world, ctx, body)
    elif kind == "burst":
        do_burst(world, ctx, body)
    elif kind == "deploy":
        things.deploy(world, ctx, body)
    elif kind == "self":
        hero = world.entities.get(ctx["hero"])
        if hero is not None:
            apply_effects(world, ctx, body, hero)
    elif kind == "script":
        run_script(world, ctx, body)


def swings_system(world):
    """Attack shapes held out in front of a hero for a short while."""
    for hero in world.heroes():
        sw = hero.state.get("swing")
        if not sw:
            continue
        if not hero.state.get("alive", True):
            hero.state["swing"] = None
            continue
        hdef = world.pack.heroes[hero.def_key]
        body = hdef["abilities"][sw["ability"]]["do"][sw["index"]]["swing"]
        shape = shapes.make(body["shape"], hero.pos, hero.yaw, at=body.get("at", (0.0, 1.0, 1.0)))
        sides = body["affects"]
        ctx = make_ctx(hero, sw["ability"])
        eye = hero.eye()
        for target in world.query_overlaps(
                shape, lambda e: e.id not in sw["hit"] and accepts(world, hero, e, sides)):
            point = _centre_of(world, target)
            if not target.solid and not world.los(eye, point):
                continue
            sw["hit"].append(target.id)
            apply_effects(world, ctx, pick_on_hit(body, relation(hero, target)), target,
                          hit=Hit(target.id, None, (), point, vec.dist(eye, point)), origin=hero.pos)
            if hero.state.get("swing") is not sw:
                break
        sw["time"] -= world.dt
        if sw["time"] <= 0 and hero.state.get("swing") is sw:
            hero.state["swing"] = None


def on_event(world, event):
    """Passive abilities that react to an event."""
    index = world.cache.get("passives")
    if index is None:
        index = {}
        for def_id in {h.def_key for h in world.heroes()}:
            for name, ab in world.pack.heroes[def_id]["abilities"].items():
                trig = ab["trigger"]
                if isinstance(trig, dict) and "event" in trig:
                    index.setdefault(trig["event"], []).append((def_id, name, trig.get("where") or {}))
        world.cache["passives"] = index
    entries = index.get(event["name"])
    if not entries or world.ruleset.phase(world) != "playing":
        return
    for hero in world.heroes():
        if not hero.state.get("alive", True):
            continue
        for def_id, name, where in entries:
            if hero.def_key != def_id:
                continue
            if all(event.get(k) == (hero.id if v == "self" else v) for k, v in where.items()):
                ab = world.pack.heroes[def_id]["abilities"][name]
                run_steps(world, make_ctx(hero, name, event), ab["do"])


# -------------------------------------------------------------------- steps

def aim_point(world, hero, max_range):
    """The point the hero is looking at, stopped by the world."""
    o = hero.eye()
    d = vec.forward(hero.yaw, hero.pitch)
    t, _ = world.raycast_solids(o, d, max_range)
    t = max_range if t is None else max(t - 0.05, 0.0)
    return vec.add(o, vec.scale(d, t))


def _centre_of(world, e):
    shapes_now = world.hit_shapes_of(e)
    if shapes_now:
        return shapes.centre(shapes_now[0][2])
    return (e.pos[0], e.pos[1] + 0.9, e.pos[2])


def _falloff(spec, distance):
    if not spec:
        return 1.0
    start, end, low = spec["start"], spec["end"], spec.get("min", 0.0)
    if distance <= start:
        return 1.0
    if distance >= end:
        return low
    return 1.0 + (low - 1.0) * (distance - start) / (end - start)


def do_ray(world, ctx, body):
    """An instant line from the hero's eye: hitscan."""
    hero = world.entities.get(ctx["hero"])
    if hero is None:
        return
    origin = hero.eye()
    max_range = float(body["range"])
    radius = float(body.get("radius", 0.0))
    spread = math.radians(body.get("spread", 0.0))
    sides = body["affects"]
    pierce = body.get("pierce", False)
    for _ in range(int(body.get("count", 1))):
        yaw, pitch = hero.yaw, hero.pitch
        if spread > 0:
            angle = world.rng.uniform(0.0, 2.0 * math.pi)
            off = spread * math.sqrt(world.rng.random())
            yaw += math.cos(angle) * off
            pitch += math.sin(angle) * off
        d = vec.forward(yaw, pitch)
        t_world, _ = world.raycast_solids(origin, d, max_range)
        reach = max_range if t_world is None else t_world
        hits = world.query_hits(origin, d, reach + 1e-3, radius,
                                lambda e: accepts(world, hero, e, sides))
        if hits and not pierce:
            hits = hits[:1]
            reach = hits[0][0]
        for t, target, shape_name, tags in hits:
            point = vec.add(origin, vec.scale(d, t))
            apply_effects(world, ctx, pick_on_hit(body, relation(hero, target)), target,
                          hit=Hit(target.id, shape_name, tuple(tags), point, t),
                          scale=_falloff(body.get("falloff"), t), origin=hero.pos)
            if target.kind != "hero":       # a piercing shot goes through heroes, not through objects
                reach = t
                break
        world.emit("ray", hero=hero.id, team=hero.team, start=origin,
                   end=vec.add(origin, vec.scale(d, reach)), radius=radius, hit=bool(hits),
                   helpful=is_helpful(all_effect_lists(body)), ability=ctx["ability"])


def do_burst(world, ctx, body):
    """A one-tick sphere: an explosion, a shout, a pulse of healing."""
    hero = world.entities.get(ctx["hero"])
    if hero is None:
        return
    at = body.get("at") or ("self" if ctx["source"] == ctx["hero"] else "here")
    if at == "self":
        c = (hero.pos[0], hero.pos[1] + 1.0, hero.pos[2])
    elif at == "aim_point":
        c = aim_point(world, hero, float(body.get("range", 20.0)))
    elif at == "ground_at_aim":
        p = aim_point(world, hero, float(body.get("range", 20.0)))
        c = (p[0], world.ground_below(p) + 0.3, p[2])
    else:                               # here: where the source entity is
        p = ctx.get("pos") or hero.pos
        c = (p[0], p[1] + 0.2, p[2])
    radius = float(body["radius"])
    sides = body["affects"]
    sphere = ("sphere", c[0], c[1], c[2], radius)
    for target in world.query_overlaps(sphere, lambda e: accepts(world, hero, e, sides)):
        point = _centre_of(world, target)
        if target.id != hero.id and not target.solid and not world.los(c, point):
            continue                    # walls block explosions
        apply_effects(world, ctx, pick_on_hit(body, relation(hero, target)), target,
                      hit=Hit(target.id, None, (), point, vec.dist(c, point)), origin=c)
    world.emit("burst", hero=hero.id, team=hero.team, at=c, radius=radius,
               helpful=is_helpful(all_effect_lists(body)), ability=ctx["ability"])


# ------------------------------------------------------------------ scripts

class ScriptContext:
    """What a pack's Python hook is handed. Scripts request effects like
    everything else; they cannot write to an entity directly."""

    def __init__(self, world, ctx):
        self._world = world
        self._ctx = ctx
        self.hero = world.entities[ctx["hero"]]
        self.event = ctx.get("event") or {}
        self.time = world.time

    def resource(self, name):
        return self._world.ruleset.resource(self.hero, name)

    def entity(self, eid):
        return self._world.entities.get(eid)

    def request(self, effect, target=None):
        """effect is one mapping shaped like the YAML, e.g.
        {"resource": {"resource": "health", "delta": 10}}"""
        return apply_effects(self._world, self._ctx, [effect], target or self.hero)


def run_script(world, ctx, ref):
    module_name, _, func_name = ref.rpartition(".")
    module = world.pack.scripts.get(module_name)
    func = getattr(module, func_name, None) if module else None
    if func is None:
        raise LookupError(f"script {ref!r} not found in the pack's scripts folder")
    func(ScriptContext(world, ctx))
