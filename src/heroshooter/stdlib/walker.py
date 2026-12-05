"""The default walker: how heroes walk, jump and get pushed around.

Movement rules live here, in the standard library, written on top of one
kernel primitive (physics.collide_move). The numbers come from each hero's
`movement` block and the ruleset's `movement` defaults.
"""
import math

from ..kernel import physics, vec

LAUNCH_TIME = 0.25     # seconds after a push during which ground friction is off


def aim_system(world):
    """Heroes look where their controller points, before anything else acts."""
    for hero in world.heroes():
        if hero.state.get("alive", True):
            hero.yaw = hero.input["yaw"]
            hero.pitch = hero.input["pitch"]


def walker_system(world):
    rs = world.ruleset
    dt = world.dt
    g = world.gravity
    defaults = rs.cfg.get("movement") or {}
    accel = float(defaults.get("acceleration", 10.0))
    friction = float(defaults.get("friction", 8.0))
    stop_speed = float(defaults.get("stop_speed", 2.0))
    step_height = float(defaults.get("step_height", 0.4))
    playing = rs.phase(world) == "playing"
    alive = []
    for hero in world.heroes():
        st = hero.state
        if not st.get("alive", True):
            continue
        alive.append(hero)
        inp = hero.input
        mv = hero.movement
        vx, vy, vz = hero.vel
        forced = st.get("forced")
        if forced:
            # a pull or similar: the hero is carried, input is ignored
            vx, vy, vz = forced["vel"]
            forced["time"] -= dt
            if forced["time"] <= 0:
                st["forced"] = None
                vx, vz = vx * 0.2, vz * 0.2
                vy = min(vy, 2.0)
        else:
            wish_x = wish_z = 0.0
            can_move = playing and rs.can_move(hero)
            if can_move:
                mx, mz = inp["move_x"], inp["move_z"]
                n = math.hypot(mx, mz)
                if n > 1.0:
                    mx, mz = mx / n, mz / n
                s, c = math.sin(hero.yaw), math.cos(hero.yaw)
                wish_x = mx * c + mz * s
                wish_z = -mx * s + mz * c
            speed = mv["walk_speed"] * rs.move_speed_scale(hero)
            launch = st.get("launch", 0.0)
            if launch > 0:
                st["launch"] = launch - dt
            if hero.grounded:
                if launch <= 0:
                    cur = math.hypot(vx, vz)
                    if cur > 1e-6:
                        drop = max(cur, stop_speed) * friction * dt
                        k = max(cur - drop, 0.0) / cur
                        vx, vz = vx * k, vz * k
                vx, vz = _accelerate(vx, vz, wish_x, wish_z, speed, accel, dt)
                if can_move and "jump" in inp["buttons"]:
                    vy = math.sqrt(2.0 * g * mv["jump_height"])
                    hero.grounded = False
                    world.emit("jumped", hero=hero.id)
            else:
                air = accel * float(mv.get("air_control", defaults.get("air_control", 0.3)))
                vx, vz = _accelerate(vx, vz, wish_x, wish_z, speed, air, dt)
            vy -= g * dt
        body = hero.body
        was_grounded = hero.grounded
        grounded, wall, ceiling = physics.collide_move(
            world, hero, vx * dt, vy * dt, vz * dt, body["radius"], body["height"], step_height)
        if grounded and vy < 0:
            vy = 0.0
        if ceiling and vy > 0:
            vy = 0.0
        if wall is not None:
            into = vx * wall[0] + vz * wall[2]
            if into < 0:
                vx -= wall[0] * into
                vz -= wall[2] * into
        if grounded and not was_grounded:
            world.emit("landed", hero=hero.id)
        hero.grounded = grounded
        hero.vel = (vx, vy, vz)
        hero.animation_time += dt
    if (rs.cfg.get("collision") or {}).get("enemies_block", True):
        _separate(world, alive, step_height)


def _accelerate(vx, vz, wx, wz, wish_speed, accel, dt):
    """Speed up toward the wish direction without capping existing momentum."""
    if wx == 0.0 and wz == 0.0:
        return vx, vz
    current = vx * wx + vz * wz
    add = wish_speed - current
    if add <= 0:
        return vx, vz
    gain = min(accel * dt * wish_speed, add)
    return vx + wx * gain, vz + wz * gain


def _separate(world, heroes, step_height):
    """Enemy heroes cannot stand inside each other."""
    for i, a in enumerate(heroes):
        for b in heroes[i + 1:]:
            if a.team == b.team:
                continue
            if a.pos[1] >= b.pos[1] + b.body["height"] or b.pos[1] >= a.pos[1] + a.body["height"]:
                continue
            dx, dz = b.pos[0] - a.pos[0], b.pos[2] - a.pos[2]
            reach = a.body["radius"] + b.body["radius"]
            d2 = dx * dx + dz * dz
            if d2 >= reach * reach:
                continue
            d = math.sqrt(d2)
            if d < 1e-6:
                dx, dz, d = 1.0, 0.0, 1.0
            push = (reach - d) / 2 + 1e-3
            ux, uz = dx / d, dz / d
            for hero, sign in ((a, -1.0), (b, 1.0)):
                physics.collide_move(world, hero, ux * push * sign, 0.0, uz * push * sign,
                                     hero.body["radius"], hero.body["height"], step_height)


def apply_move(world, eff, target):
    """Carry out a move effect the ruleset has let through."""
    data = eff.data
    kind = data.get("kind")
    st = target.state
    own = eff.instigator == eff.target
    if kind == "push":
        direction = data.get("direction", "away")
        if direction == "aim":
            d = data.get("aim", (0.0, 0.0, 1.0))
        elif direction == "back":
            f = vec.forward(target.yaw)
            d = (-f[0], 0.0, -f[2])
        elif direction == "up":
            d = (0.0, 1.0, 0.0)
        else:                                   # away from where the effect came from
            o = data.get("origin", target.pos)
            d = vec.norm((target.pos[0] - o[0], 0.0, target.pos[2] - o[2]))
            if d == (0.0, 0.0, 0.0):
                a = data.get("aim", (0.0, 0.0, 1.0))
                d = vec.norm((a[0], 0.0, a[2]))
        speed = float(data.get("speed", 0.0))
        lift = float(data.get("lift", 0.0))
        if not own:
            k = vec.clamp(80.0 / max(target.mass, 1.0), 0.3, 1.5)    # heavy heroes move less
            speed *= k
            lift *= k
        vy = d[1] * speed + lift
        target.vel = (d[0] * speed, vy, d[2] * speed)
        if vy > 0:
            target.grounded = False
        st["launch"] = LAUNCH_TIME
        st["forced"] = None
        return {"amount": speed}
    if kind == "pull":
        toward = data.get("toward", "owner")
        if toward == "centre":
            point = data.get("origin", target.pos)
        elif toward == "target":
            point = data.get("hit_pos", target.pos)
        else:
            point = data.get("instigator_pos", target.pos)
        delta = vec.sub(point, target.pos)
        distance = vec.length(delta)
        travel = distance - float(data.get("stop_distance", 0.0))
        speed = float(data.get("speed", 10.0))
        if travel < 0.2 or speed <= 0:
            return {"amount": 0.0}
        d = vec.scale(delta, 1.0 / distance)
        st["forced"] = {"vel": (d[0] * speed, d[1] * speed + 1.5, d[2] * speed),
                        "time": min(travel / speed, 1.5)}
        target.grounded = False
        return {"amount": travel}
    if kind == "teleport":
        point = data.get("to_point")
        if point is None:
            return {"blocked": True, "reason": "teleport needs to_point"}
        target.pos = tuple(point)
        target.vel = (0.0, 0.0, 0.0)
        return {"amount": 1.0}
    return {"blocked": True, "reason": f"unknown move kind {kind}"}
