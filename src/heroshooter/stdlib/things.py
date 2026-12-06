"""Things heroes create: projectiles, zones, barriers, walls.

Each is an ordinary entity built from the `entities` block of a hero file.
This module creates them and runs their behaviour each tick.
"""
from ..contracts import Hit
from ..kernel import physics, shapes, vec
from .effects import accepts, apply_effects, pick_on_hit, relation


def entity_def(world, e):
    hero_id, name = e.def_key
    return world.pack.heroes[hero_id]["entities"][name]


def thing_ctx(e):
    return {"hero": e.owner, "source": e.id, "ability": e.state.get("ability"),
            "pos": e.pos, "event": None}


def find_owned(world, hero, name):
    key = (hero.def_key, name)
    for e in world.entities.values():
        if e.def_key == key and e.owner == hero.id:
            return e
    return None


def deploy(world, ctx, body, target=None):
    """Create an entity for a `deploy` step or effect."""
    from .abilities import aim_point

    owner = world.entities.get(ctx["hero"])
    if owner is None:
        return None
    hdef = world.pack.heroes[owner.def_key]
    name = body["entity"]
    edef = hdef["entities"][name]
    key = (owner.def_key, name)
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
        vel = vec.scale(d, float(edef.get("speed", 0.0)))
    elif at == "self":
        pos = owner.pos
    elif at == "aim_point":
        pos = aim_point(world, owner, float(body.get("range", 20.0)))
    elif at == "ground_at_aim":
        p = aim_point(world, owner, float(body.get("range", 20.0)))
        pos = (p[0], world.ground_below(p), p[2])
    elif at == "target" and target is not None:
        pos = target.pos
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
                    or slot not in owner.input["buttons"]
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
        if e.sensor:
            _step_sensor(world, e, edef, owner)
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
        radius = attack.get("radius", body_r) if attack else body_r
        sides = edef.get("affects", ["enemies"])
        hits = world.query_hits(
            p0, d, reach, radius,
            lambda t: t.id != e.id and t.id not in e.state["hit"] and accepts(world, owner, t, sides))
        for t_hit, target, shape_name, tags in hits:
            point = vec.add(p0, vec.scale(d, t_hit))
            if attack:
                apply_effects(world, ctx, pick_on_hit(edef, relation(owner, target)), target,
                              hit=Hit(target.id, shape_name, tuple(tags), point, t_hit), origin=point)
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


def _step_sensor(world, e, edef, owner):
    """A shape that notices who is inside it."""
    sd = e.sensor
    shape = shapes.make(sd, e.pos, e.yaw, based=sd["shape"] != "sphere")
    rs = world.ruleset
    inside = world.query_overlaps(shape, lambda t: t.id != e.id and t.team is not None and rs.is_alive(t))
    prev = e.state["inside"]
    ctx = thing_ctx(e)
    enter = edef.get("on_enter")
    if enter:
        for t in inside:
            if t.id not in prev and accepts(world, owner, t, enter["affects"]):
                apply_effects(world, ctx, enter["effects"], t, hit=Hit(t.id, point=t.pos), origin=e.pos)
    during = edef.get("while_inside")
    if during:
        e.state["timer"] += world.dt
        if e.state["timer"] >= during["every"]:
            e.state["timer"] -= during["every"]
            for t in inside:
                if accepts(world, owner, t, during["affects"]):
                    apply_effects(world, ctx, during["effects"], t, hit=Hit(t.id, point=t.pos), origin=e.pos)
    e.state["inside"] = sorted(t.id for t in inside)
