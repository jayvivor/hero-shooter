"""Things heroes create: projectiles, zones, barriers, walls.

Each is an ordinary entity built from the `entities` block of a hero file.
This module creates them and runs their behaviour each tick.
"""
import math

from ..contracts import Hit
from ..kernel import physics, shapes, vec
from .effects import accepts, apply_effects, pick_on_hit, relation
from .forms import input_of


def entity_def(world, e):
    hero_id, name = e.def_key
    return world.pack.heroes[hero_id]["entities"][name]


def thing_ctx(e):
    ctx = {"hero": e.owner, "source": e.id, "ability": e.state.get("ability"),
           "pos": e.pos, "event": None}
    if "scale" in e.state:              # thrown by a charged ability: it hits as hard as it was drawn
        ctx["scale"] = e.state["scale"]
    return ctx


def find_owned(world, hero, name):
    key = (world.pack.heroes[hero.def_key]["root"], name)
    for e in world.entities.values():
        if e.def_key == key and e.owner == hero.id:
            return e
    return None


def deploy(world, ctx, body, target=None):
    """Create an entity for a `deploy` step or effect. With `grid: {count:
    [across, deep], spacing: metres}` it lays out that many, centred on the place."""
    grid = body.get("grid")
    if not grid:
        return _deploy_one(world, ctx, body, target, body.get("offset"))
    across, deep = int(grid["count"][0]), int(grid["count"][1])
    gap = float(grid.get("spacing", 2.0))
    ox, oy, oz = body.get("offset") or (0.0, 0.0, 0.0)
    made = None
    for iz in range(deep):
        for ix in range(across):
            off = (ox + (ix - (across - 1) / 2.0) * gap, oy, oz + (iz - (deep - 1) / 2.0) * gap)
            made = _deploy_one(world, ctx, body, target, off) or made
    return made


def _deploy_one(world, ctx, body, target, step_offset):
    from .abilities import aim_point

    owner = world.entities.get(ctx["hero"])
    if owner is None:
        return None
    hdef = world.pack.heroes[owner.def_key]
    name = body["entity"]
    edef = hdef["entities"][name]
    key = (hdef["root"], name)          # the hero file it comes from, whatever form the hero is in
    held = bool(body.get("while_held"))
    mine = sorted((e for e in world.entities.values() if e.def_key == key and e.owner == owner.id),
                  key=lambda e: e.id)
    if held and mine:
        return mine[0]
    limit = edef.get("limit")
    while limit and len(mine) >= limit:
        end_entity(world, mine.pop(0), run_on_end=False)

    at = body.get("at", "muzzle")
    src = world.entities.get(ctx["source"])
    yaw = owner.yaw
    vel = (0.0, 0.0, 0.0)
    static = edef.get("motion", "static") == "static"
    if at == "muzzle":
        d = vec.forward(owner.yaw, owner.pitch)
        eye = owner.eye()
        blocked, _ = world.raycast_solids(eye, d, 0.6)      # do not start on the far side of a wall
        pos = vec.add(eye, vec.scale(d, 0.6 if blocked is None else max(blocked - 0.15, 0.0)))
        vel = vec.scale(d, float(edef.get("speed", 0.0)) * ctx.get("speed", 1.0))
    elif at == "self":
        pos = owner.pos
    elif at == "aim_point":
        pos = aim_point(world, owner, float(body.get("range", 20.0)))
    elif at == "ground_at_aim":
        p = aim_point(world, owner, float(body.get("range", 20.0)))
        pos = (p[0], world.ground_below(p), p[2])
    elif at == "target" and target is not None:
        pos = target.pos
    elif at == "attacker" and (ctx.get("event") or {}).get("attacker") in world.entities:
        pos = world.entities[ctx["event"]["attacker"]].pos
    else:                               # here: where the source entity ended
        p = ctx.get("pos") or (src.pos if src is not None else owner.pos)
        if src is not None and src.id != owner.id:
            yaw = src.yaw
        pos = (p[0], world.ground_below((p[0], p[1] + 0.3, p[2])), p[2]) if static else p

    attach = edef.get("attached_to")
    attached_to = None
    if attach == "owner":
        attached_to = owner.id
    elif attach == "target" and target is not None:
        attached_to = target.id
    offset = edef.get("offset")
    if offset and attached_to is None:
        pos = vec.local_to_world(pos, yaw, offset)
    if step_offset:                     # the step's own offset: one square of a grid, say
        p = vec.local_to_world(pos, yaw, step_offset)
        pos = (p[0], world.ground_below((p[0], p[1] + 0.3, p[2])), p[2]) if static else p

    e = world.spawn(
        kind="thing", def_key=key, name=name, owner=owner.id, team=owner.team,
        pos=pos, yaw=yaw, attached_to=attached_to, offset=offset,
        body=edef.get("body_shape"),
        hit_shapes={n: dict(sd) for n, sd in (edef.get("hit_shapes") or {}).items()},
        solid=bool(edef.get("solid")), solid_to=edef.get("solid_to"),
        sensor=edef.get("sensor"), hittable_by=edef.get("hittable_by"),
        motion=edef.get("motion", "static"), vel=vel,
        gravity_scale=float(edef.get("gravity_scale", 1.0)), drag=float(edef.get("drag", 0.0)),
        bounce=float(edef.get("bounce", 0.0)), on_contact=edef.get("on_contact"),
        lifetime=edef.get("lifetime"), model=edef.get("model"), color=edef.get("color"),
        state={"ability": ctx.get("ability"), "inside": [], "timer": 0.0, "tick_timer": 0.0,
               "hit": [], "age": 0.0},
    )
    if held:
        e.state["held_slot"] = hdef["abilities"][ctx["ability"]]["slot"]
    if "scale" in ctx:
        e.state["scale"] = ctx["scale"]
    if edef.get("parry_window"):
        e.state["parry_window"] = float(edef["parry_window"])
    if edef.get("veil"):
        e.state["veil"] = True
    if edef.get("motion") == "seeker":
        e.state.update(seek=0.0, strike=0.0, path=[], quarry=None)
    if edef.get("attack_shape") and e.motion == "ballistic":
        wider = world.ruleset.aim_change(owner)[0]
        if wider:
            e.state["wider"] = wider      # thrown by a steadied hand: a little easier to land
    if edef.get("absorbs_into"):
        e.state["absorbs_into"] = edef["absorbs_into"]
    if edef.get("resources"):
        world.ruleset.init_resources(e, edef["resources"])
    world.emit("entity_spawned", id=e.id, def_key=key, owner=owner.id)
    return e


def end_entity(world, e, run_on_end=True):
    """Remove an entity, optionally running its `on_end` steps where it was."""
    if e.id not in world.entities:
        return
    world.remove(e.id)
    if run_on_end:
        steps = entity_def(world, e).get("on_end")
        if steps:
            from .abilities import run_steps
            run_steps(world, thing_ctx(e), steps)


def things_system(world):
    rs = world.ruleset
    dt = world.dt
    for e in world.things():
        if e.id not in world.entities:          # removed earlier this tick
            continue
        edef = entity_def(world, e)
        owner = world.entities.get(e.owner)
        st = e.state
        st["age"] += dt
        if e.attached_to is not None:
            parent = world.entities.get(e.attached_to)
            if parent is None or not rs.is_alive(parent):
                end_entity(world, e, run_on_end=False)
                continue
            e.yaw = parent.yaw
            e.pos = vec.local_to_world(parent.pos, parent.yaw, e.offset) if e.offset else parent.pos
        slot = st.get("held_slot")
        if slot:
            pool = st.get("absorbs_into")
            if (owner is None or not rs.is_alive(owner) or not rs.can_act(owner)
                    or slot not in input_of(world, owner)["buttons"]
                    or (pool and rs.resource(owner, pool) <= 0)):
                end_entity(world, e, run_on_end=False)
                continue
        if e.lifetime is not None:
            e.lifetime -= dt
            if e.lifetime <= 0:
                end_entity(world, e)
                continue
        if e.motion == "ballistic" and _step_projectile(world, e, edef, owner):
            continue
        if e.motion == "seeker":
            _step_seeker(world, e, edef, owner)
            if e.id not in world.entities:
                continue
        if e.sensor and _step_sensor(world, e, edef, owner):
            continue
        noise = edef.get("noise")
        if noise:                       # a sound it keeps making (a decoy's footsteps)
            st["noise"] = st.get("noise", 0.0) + dt
            if st["noise"] >= noise["every"]:
                st["noise"] -= noise["every"]
                world.emit("noise", id=e.id, pos=e.pos, sound=noise["sound"])
        tick = edef.get("on_tick")
        if tick:
            st["tick_timer"] += dt
            if st["tick_timer"] >= tick["every"]:
                st["tick_timer"] -= tick["every"]
                target = world.entities.get(e.attached_to) if e.attached_to is not None else owner
                apply_effects(world, thing_ctx(e), tick["effects"], target)


def _step_projectile(world, e, edef, owner):
    """Move a ballistic entity one tick. Returns True if it ended."""
    move = physics.integrate_ballistic(world, e, world.dt)
    length = vec.length(move)
    if length < 1e-9:
        return False
    d = (move[0] / length, move[1] / length, move[2] / length)
    p0 = e.pos
    body_r = (e.body or {}).get("radius", 0.1)
    t_world, normal = world.raycast_solids(p0, d, length + body_r)
    contact = None if t_world is None else max(t_world - body_r, 0.0)
    reach = length if contact is None else contact
    attack = edef.get("attack_shape")
    mode = e.on_contact or "destroy"
    ctx = thing_ctx(e)

    if attack or mode == "destroy":
        # with an attack shape it hits what it affects; without one it still
        # goes off when it runs into an enemy
        radius = (attack.get("radius", body_r) if attack else body_r) + e.state.get("wider", 0.0)
        sides = edef.get("affects", ["enemies"])
        hits = world.query_hits(
            p0, d, reach, radius,
            lambda t: t.id != e.id and t.id not in e.state["hit"] and accepts(world, owner, t, sides))
        for t_hit, target, shape_name, tags in hits:
            point = vec.add(p0, vec.scale(d, t_hit))
            if attack:
                apply_effects(world, ctx, pick_on_hit(edef, relation(owner, target)), target,
                              hit=Hit(target.id, shape_name, tuple(tags), point, t_hit),
                              scale=e.state.get("scale", 1.0), origin=point)
                if edef.get("after_hit", "destroy") != "destroy" and target.kind == "hero":
                    e.state["hit"].append(target.id)     # pierces heroes, stops at objects
                    continue
            e.pos = point
            end_entity(world, e)
            return True

    if contact is not None:
        e.pos = vec.add(p0, vec.scale(d, contact))
        if mode == "destroy":
            end_entity(world, e)
            return True
        if mode == "bounce":
            v = physics.reflect(e.vel, normal, e.bounce)
            e.pos = vec.add(e.pos, vec.scale(normal, 0.02))
            if vec.length(v) < 1.0:
                e.vel, e.motion = (0.0, 0.0, 0.0), "static"
            else:
                e.vel = v
            return False
        e.vel, e.motion = (0.0, 0.0, 0.0), "static"       # stop or stick
        return False
    e.pos = vec.add(p0, move)
    return False


def _step_seeker(world, e, edef, owner):
    """An entity that moves by itself. Its `behaviour` says how:

        mode: hunt      go after the nearest enemy and strike it when in reach
        mode: mirror    move the opposite way to its owner (a false image)
        speed           metres per second
        targets         hunt: what to go for, in order: [things, heroes]
        leash           hunt: how far from itself it looks for something to hunt
        reach           hunt: how close it has to be to strike
        strike          hunt: {every: seconds, effects: [...]}
        hover           metres above the ground it floats

    It walks round walls the way bots do, on the same grid.
    """
    b = edef.get("behaviour") or {}
    st = e.state
    dt = world.dt
    speed = float(b.get("speed", 5.0))
    body = e.body or {}
    r, h = float(body.get("radius", 0.4)), float(body.get("height", 1.6))
    hover = float(b.get("hover", 0.0))
    if owner is None:
        return
    if b.get("mode") == "mirror":
        dx, dz = -owner.vel[0] * dt, -owner.vel[2] * dt
        if dx != 0.0 or dz != 0.0:
            physics.collide_move(world, e, dx, 0.0, dz, r, h, 0.4)
            e.yaw = math.atan2(dx, dz)
        return
    from .bots import nav
    st["strike"] = max(0.0, st["strike"] - dt)
    st["seek"] -= dt
    quarry = world.entities.get(st["quarry"]) if st["quarry"] is not None else None
    if quarry is not None and not world.ruleset.is_alive(quarry):
        quarry = None
    if st["seek"] <= 0 or quarry is None:
        st["seek"] = 0.4
        quarry = _pick_quarry(world, e, owner, b)
        st["quarry"] = quarry.id if quarry is not None else None
        goal = quarry.pos if quarry is not None else owner.pos
        st["path"] = nav(world).path((e.pos[0], e.pos[2]), (goal[0], goal[2]))
    reach = float(b.get("reach", 2.0))
    if quarry is not None and vec.dist_xz(e.pos, quarry.pos) <= reach:
        strike = b.get("strike")
        if strike and st["strike"] <= 0:
            st["strike"] = float(strike["every"])
            apply_effects(world, thing_ctx(e), strike["effects"], quarry, hit=Hit(quarry.id, point=quarry.pos), origin=e.pos)
        return
    if quarry is None and vec.dist_xz(e.pos, owner.pos) <= 3.0:
        return                          # nothing to hunt: wait beside its owner
    path = st["path"]
    while path and math.hypot(path[0][0] - e.pos[0], path[0][1] - e.pos[2]) < 0.5:
        path.pop(0)
    if not path:
        return
    dx, dz = path[0][0] - e.pos[0], path[0][1] - e.pos[2]
    d = math.hypot(dx, dz)
    step = min(speed * dt, d)
    physics.collide_move(world, e, dx / d * step, 0.0, dz / d * step, r, h, 0.4)
    e.pos = (e.pos[0], world.ground_below((e.pos[0], e.pos[1] + 0.5, e.pos[2])) + hover, e.pos[2])
    e.yaw = math.atan2(dx, dz)


def _pick_quarry(world, e, owner, b):
    """What a hunting entity goes for: the nearest of the first kind in its
    `targets` list that has anything in range."""
    leash = float(b.get("leash", 15.0))
    hidden = world.ruleset.hidden_from(world, e.team)
    for kind in b.get("targets") or ("heroes",):
        best, best_d = None, leash
        pool = world.heroes() if kind == "heroes" else world.things()
        for t in pool:
            if t.id == e.id or t.id in hidden or not accepts(world, owner, t, ("enemies",)):
                continue
            if kind == "things" and world.ruleset.pool(t, "health") is None and not t.state.get("absorbs_into"):
                continue                # only things that can be broken
            d = vec.dist_xz(e.pos, t.pos)
            if d < best_d:
                best, best_d = t, d
        if best is not None:
            return best
    return None


def _step_sensor(world, e, edef, owner):
    """A shape that notices who is inside it. Returns True if that ended the
    entity (an `on_enter` rule with `then: destroy`)."""
    sd = e.sensor
    shape = shapes.make(sd, e.pos, e.yaw, based=sd["shape"] != "sphere")
    rs = world.ruleset
    inside = world.query_overlaps(shape, lambda t: t.id != e.id and t.team is not None and rs.is_alive(t))
    prev = e.state["inside"]
    ctx = thing_ctx(e)
    enter = edef.get("on_enter")
    spent = False
    if enter:                           # one rule, or a list of them (one per side, say)
        for rule in (enter if isinstance(enter, list) else (enter,)):
            for t in inside:
                if t.id not in prev and accepts(world, owner, t, rule["affects"]):
                    apply_effects(world, ctx, rule["effects"], t, hit=Hit(t.id, point=t.pos), origin=e.pos)
                    if rule.get("then") == "destroy":
                        spent = True
        if spent:
            end_entity(world, e, run_on_end=False)
            return True
    during = edef.get("while_inside")
    if during:
        e.state["timer"] += world.dt
        if e.state["timer"] >= during["every"]:
            e.state["timer"] -= during["every"]
            for t in inside:
                if accepts(world, owner, t, during["affects"]):
                    apply_effects(world, ctx, during["effects"], t, hit=Hit(t.id, point=t.pos), origin=e.pos)
    e.state["inside"] = sorted(t.id for t in inside)
    return False
