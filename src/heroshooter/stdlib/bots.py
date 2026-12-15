"""A basic bot: enough to make every hero walk, aim and use its whole kit.

Bots only fill in a hero's input (move, aim, buttons), exactly as a player
would. They read each ability's steps to guess what it is for; they are not
clever and are not meant to be.

Everything a bot remembers is in hero.state["bot"].
"""
import math

from ..kernel import vec
from .abilities import in_use
from .effects import all_effect_lists, is_helpful, item
from .nav import NavGrid

SLOT_ORDER = ["ultimate", "ability_8", "ability_7", "ability_6", "ability_5", "ability_4", "ability_3",
              "ability_2", "ability_1", "secondary", "melee", "primary", "interact", "reload"]
DEFENSIVE = {"damage_resist", "regenerating", "unstoppable", "rooted", "invulnerable"}
AIM_ERROR = 0.035        # radians of random aim error, re-rolled a few times a second
TURN_RATE = 7.0          # radians per second


def init_hero(world, hero, hdef):
    hero.state["bot"] = {
        "think": world.rng.uniform(0.0, 0.2), "aim": None, "feet": False, "lob": None,
        "aim_off": (0.0, 0.0), "hold": [], "tap": {}, "jump": 0,
        "mode": "hold", "goal": None, "path": [], "repath": 0.0,
        "strafe": 1.0, "strafe_t": 0.0, "stuck": 0.0, "last": hero.pos,
        "unstick": 0.0, "unstick_dir": (0.0, 0.0),
    }


# ------------------------------------------------------- reading the kit

def _entity_tone(hdef, edef, depth=0):
    """(helps, harms): what an entity does to the people it touches."""
    lists = all_effect_lists(edef)
    for key in ("on_enter", "while_inside", "on_tick"):
        if key in edef:
            for rule in (edef[key] if isinstance(edef[key], list) else (edef[key],)):
                lists += list(rule.get("effects", ()))
    strike = (edef.get("behaviour") or {}).get("strike")
    if strike:                          # something that goes and hits people
        lists += list(strike.get("effects", ()))
    helps = is_helpful(lists)
    harms = any(item(e)[0] in ("damage", "move") for e in lists) or any(
        item(e)[0] == "status" and item(e)[1].get("status") not in DEFENSIVE | {"damage_boost", "hasted"}
        for e in lists)
    for step in edef.get("on_end", ()):
        kind, body = item(step)
        if kind == "burst":
            sub = all_effect_lists(body)
            helps = helps or is_helpful(sub)
            harms = harms or any(item(e)[0] in ("damage", "move", "status") for e in sub) and not is_helpful(sub)
        elif kind == "deploy" and depth < 3:
            h2, m2 = _entity_tone(hdef, hdef["entities"][body["entity"]], depth + 1)
            helps, harms = helps or h2, harms or m2
    return helps, harms


def _classify(hdef, name, ab):
    """Guess how a bot should use one ability."""
    slot = ab["slot"]
    p = {"name": name, "slot": slot, "trigger": ab["trigger"], "cost": ab.get("cost") or {},
         "kind": "self_buff", "range": 0.0, "radius": 0.0, "lob": None, "heal": False,
         "defensive": False, "feet": False, "cone": 0.1, "near": 0.0, "far": 0.0,
         "min": 2 if slot == "ultimate" else 1}
    steps = [item(s) for s in ab["do"]]
    kind, body = steps[0]
    while kind == "if":                 # judge an ability that starts with a choice by its first branch
        steps = [item(s) for s in (body.get("do") or body.get("else") or [{"wait": 0.0}])]
        kind, body = steps[0]
    if ab.get("charge"):                # held to draw: a bot holds it for most of the draw
        p["draw"] = float(ab["charge"]["max"]) * 0.7
    if kind == "self":
        effects = [item(e) for e in body]
        moves = [d for k, d in effects if k == "move"]
        if moves and len(steps) > 1 and steps[1][0] in ("swing", "burst", "wait_for"):
            p.update(kind="engage", near=3.0, far=11.0)
        elif moves and moves[0].get("direction") == "back":
            p["kind"] = "escape"
        elif moves:
            p.update(kind="engage", near=5.0, far=14.0)
        elif slot == "reload":
            p["kind"] = "reload"
        else:
            statuses = [d.get("status") for k, d in effects if k == "status"]
            p["defensive"] = bool(statuses) and all(s in DEFENSIVE for s in statuses)
    elif kind == "ray":
        if "enemies" in body["affects"]:
            p.update(kind="enemy_aim", range=body["range"] * 0.9, cone=0.06 + body.get("radius", 0.0) * 0.15)
        else:
            p.update(kind="ally_aim", range=body["range"] * 0.9, cone=0.15,
                     heal=_heals(all_effect_lists(body)))
    elif kind == "cone":
        both = "enemies" in body["affects"] and "allies" in body["affects"]
        p.update(kind="either_aim" if both else "enemy_aim" if "enemies" in body["affects"] else "ally_aim",
                 range=body["range"] * 0.9, cone=0.25, heal=_heals(all_effect_lists(body)))
    elif kind == "swing":
        sh = body["shape"]
        at = body.get("at", (0.0, 1.0, 1.0))
        reach = at[2] + (sh["size"][2] / 2 if sh["shape"] == "box" else sh["radius"])
        p.update(kind="enemy_aim", range=reach * 0.85, cone=0.5)
    elif kind == "burst":
        effects = all_effect_lists(body)
        if body.get("at", "self") == "self":
            helpful = is_helpful(effects)
            p.update(kind="allies_near" if helpful else "enemies_near", radius=body["radius"],
                     heal=_heals(effects))
        else:
            p.update(kind="enemy_aim", range=body.get("range", 20.0) * 0.9, cone=0.2)
    elif kind == "deploy":
        edef = hdef["entities"][body["entity"]]
        at = body.get("at", "muzzle")
        helps, harms = _entity_tone(hdef, edef)
        if body.get("while_held"):
            p["kind"] = "hold_barrier"
        elif at == "muzzle":
            speed = float(edef.get("speed", 20.0))
            gs = float(edef.get("gravity_scale", 1.0))
            if gs > 0.05:
                p["lob"] = (speed, gs)
                reach = min(0.8 * speed * speed / (18.0 * gs), 30.0)
            else:
                reach = min(speed * float(edef.get("lifetime", 2.0)), 40.0) * 0.9
            p.update(kind="either_aim" if helps and harms else "ally_aim" if helps else "enemy_aim",
                     range=reach, cone=0.08, heal=helps)
        elif at in ("ground_at_aim", "aim_point"):
            reach = float(body.get("range", 20.0))
            if helps:
                p.update(kind="zone_ally", range=reach, feet=True, cone=0.3)
            elif harms:
                p.update(kind="enemy_aim", range=reach, feet=True, cone=0.25)
            else:
                p.update(kind="wall", range=reach, feet=True, cone=0.3)
        else:
            p["kind"] = "zone_self"
    return p


def _heals(effects):
    for e in effects:
        kind, d = item(e)
        if kind == "resource" and d.get("resource") == "health" and d.get("delta", 0) > 0:
            return True
        if kind == "status" and d.get("status") == "regenerating":
            return True
    return False


def profiles(world, def_id):
    cache = world.cache.setdefault("bot_profiles", {})
    if def_id not in cache:
        hdef = world.pack.heroes[def_id]
        found = [_classify(hdef, name, ab) for name, ab in hdef["abilities"].items()
                 if ab["slot"] != "passive"]
        found.sort(key=lambda p: SLOT_ORDER.index(p["slot"]))
        primary = next((p for p in found if p["slot"] == "primary"), None)
        if primary and primary["kind"] == "enemy_aim":
            pref = min(max(primary["range"] * 0.7, 1.2), 22.0)
        else:
            pref = 12.0
        cache[def_id] = (found, pref)
    return cache[def_id]


def nav(world):
    grid = world.cache.get("nav")
    if grid is None:
        grid = world.cache["nav"] = NavGrid(world)
    return grid


# ------------------------------------------------------------- thinking

def think(world, hero):
    st = hero.state["bot"]
    inp = hero.input
    if not hero.state.get("alive", True) or world.ruleset.phase(world) != "playing":
        inp["buttons"] = []
        inp["move_x"] = inp["move_z"] = 0.0
        st["hold"], st["tap"] = [], {}
        return
    st["think"] -= world.dt
    if st["think"] <= 0:
        interval = 0.12 + world.rng.random() * 0.06
        st["think"] = interval
        _decide(world, hero, st, interval)
    _steer(world, hero, st)


def _chest(h):
    return (h.pos[0], h.pos[1] + h.body["height"] * 0.6, h.pos[2])


def _aim_angles(world, hero, target, feet, lob):
    eye = hero.eye()
    if feet:
        p = (target.pos[0], target.pos[1] + 0.05, target.pos[2])
    else:
        p = _chest(target)
    yaw, pitch = vec.yaw_pitch_to(eye, p)
    if target.id == hero.id:
        yaw = hero.input["yaw"]
    if lob:
        # the launch angle that lands an arcing shot on the target (low arc)
        speed, gs = lob
        g = world.gravity * gs
        dx = vec.dist_xz(eye, p)
        dy = p[1] - eye[1]
        if g > 0 and speed > 0 and dx > 0.5:
            v2 = speed * speed
            disc = v2 * v2 - g * (g * dx * dx + 2.0 * dy * v2)
            pitch = math.atan2(v2 - math.sqrt(disc), g * dx) if disc >= 0 else math.pi / 4
    return yaw, pitch


def _decide(world, hero, st, interval):
    rs = world.ruleset
    rng = world.rng
    profs, pref = profiles(world, hero.def_key)
    eye = hero.eye()
    enemies = [h for h in world.heroes() if h.team != hero.team and h.state.get("alive", True)]
    if rs.has_status(hero, "blinded"):
        enemies = []                    # sees nobody
    else:
        hidden = rs.hidden_from(world, hero.team)
        if hidden:
            enemies = [h for h in enemies if h.id not in hidden]
    allies = [h for h in world.heroes()
              if h.team == hero.team and h.id != hero.id and h.state.get("alive", True)]
    revealed = hero.team in world.state["match"]["reveals"]
    seen = {}

    def sees(h):
        if h.id not in seen:
            seen[h.id] = world.los(eye, _chest(h))
        return seen[h.id]

    def dist(h):
        return vec.dist(hero.pos, h.pos)

    enemy, best = None, 1e9
    for h in enemies:
        score = dist(h) if (sees(h) or revealed) else dist(h) + 25.0
        if score < best:
            enemy, best = h, score
    enemy_dist = dist(enemy) if enemy else 1e9
    enemy_vis = bool(enemy) and sees(enemy)
    in_combat = enemy_vis and enemy_dist < 30.0

    needy, worst = None, 0.85
    for h in allies:
        f = rs.fraction(h, "health")
        if f < worst and dist(h) < 30.0 and sees(h):
            needy, worst = h, f
    my_hp = rs.fraction(hero, "health")

    def want(p):
        """Should this ability be used now? Returns (use it, aim target)."""
        kind = p["kind"]
        if kind == "enemy_aim":
            return (enemy_vis and enemy_dist <= p["range"], enemy)
        if kind == "ally_aim":
            if p["heal"]:
                return (needy is not None and dist(needy) <= p["range"], needy)
            ally = min(allies, key=dist) if allies else None
            return (in_combat and ally is not None and dist(ally) <= p["range"] and sees(ally), ally)
        if kind == "either_aim":
            if needy is not None and dist(needy) <= p["range"]:
                return (True, needy)
            return (enemy_vis and enemy_dist <= p["range"], enemy)
        if kind == "enemies_near":
            n = sum(1 for h in enemies if dist(h) <= p["radius"] * 0.85)
            return (n >= p["min"], None)
        if kind == "allies_near":
            group = [h for h in allies if dist(h) <= p["radius"] * 0.9]
            if p["heal"]:
                hurt = sum(1 for h in group if rs.fraction(h, "health") < 0.75) + (my_hp < 0.75)
                return (hurt >= p["min"], None)
            return (in_combat and len(group) >= 1, None)
        if kind == "self_buff":
            if p["defensive"]:
                return (in_combat and my_hp < 0.65, None)
            return (in_combat and enemy_dist < 25.0, None)
        if kind == "escape":
            return (enemy_vis and enemy_dist < 6.0, None)
        if kind == "engage":
            return (enemy_vis and p["near"] < enemy_dist < p["far"], enemy)
        if kind == "reload":
            pool = rs.pool(hero, "ammo")
            if pool is None or pool["value"] >= pool["max"]:
                return (False, None)
            return (pool["value"] <= 0 or (pool["value"] < pool["max"] * 0.35 and not in_combat), None)
        if kind == "hold_barrier":
            pool = rs.pool(hero, "barrier")
            return (in_combat and (pool is None or pool["value"] > pool["max"] * 0.15), None)
        if kind == "zone_self":
            return (in_combat and enemy_dist < 20.0, None)
        if kind == "zone_ally":
            who = needy if needy is not None and dist(needy) <= p["range"] else None
            if who is None and my_hp < 0.6 and in_combat:
                who = hero
            return (who is not None, who)
        if kind == "wall":
            return (enemy_vis and 5.0 < enemy_dist < p["range"] + 5.0 and rng.random() < 0.3, enemy)
        return (False, None)

    aim, feet, lob = None, False, None
    hold = []
    pressed = False
    busy = hero.state["seq"] is not None
    hdef = world.pack.heroes[hero.def_key]
    for p in profs:
        if not in_use(hero, hdef, p["name"], hdef["abilities"][p["name"]]):
            continue                    # not in this form, or not the option chosen for its slot
        a = hero.state["ab"][p["name"]]
        if a["cd"] > 0.05:
            continue
        if any(rs.resource(hero, res) < amount for res, amount in p["cost"].items()):
            continue
        use, target = want(p)
        if not use:
            continue
        if target is not None:
            if aim is not None and aim.id != target.id:
                continue                         # already turning toward someone else
            if aim is None:
                aim, feet, lob = target, p["feet"], p["lob"]
            yaw, pitch = _aim_angles(world, hero, target, p["feet"], p["lob"])
            off = abs(vec.angle_diff(yaw, hero.input["yaw"])) + abs(pitch - hero.input["pitch"])
            if off > p["cone"] + 0.05:
                continue                         # not lined up yet; keep turning
        if p["trigger"] == "hold":
            hold.append(p["slot"])
        elif not pressed and not busy:
            st["tap"][p["slot"]] = max(3, int(p["draw"] / world.dt)) if "draw" in p else 3
            pressed = True
    if aim is None and enemy is not None:
        aim = enemy
    st["aim"] = aim.id if aim is not None else None
    st["feet"], st["lob"] = feet, lob
    st["hold"] = hold
    st["aim_off"] = (rng.gauss(0.0, AIM_ERROR), rng.gauss(0.0, AIM_ERROR * 0.6))

    # ---- where to go
    hdef = world.pack.heroes[hero.def_key]
    goal, mode = None, "hold"
    if hdef["role"] == "healer" and allies:
        anchor = needy or min(allies, key=dist)
        if dist(anchor) > 9.0 or not sees(anchor):
            goal, mode = anchor.pos, "path"
        elif enemy_vis and enemy_dist < 5.0:
            mode = "retreat"
        else:
            mode = "strafe"
    elif enemy is not None:
        if not enemy_vis or enemy_dist > pref:
            goal, mode = enemy.pos, "path"
        elif pref > 6.0 and enemy_dist < pref * 0.45:
            mode = "retreat"
        else:
            mode = "strafe"
    # the game mode may want this bot somewhere (a flag, a hill): it walks there, still
    # shooting at whatever it sees, and once there it fights without wandering off
    want_at = rs.bot_goal(world, hero)
    if want_at is not None and not (hdef["role"] == "healer" and allies and mode == "path"):
        ox, oz, near = want_at
        if math.hypot(hero.pos[0] - ox, hero.pos[2] - oz) > near:
            goal, mode = (ox, 0.0, oz), "path"
        elif mode in ("path", "retreat"):
            mode = "strafe" if enemy_vis else "hold"
    st["mode"] = mode

    here = (hero.pos[0], hero.pos[2])
    st["repath"] -= interval
    if mode == "path":
        target_xz = (goal[0], goal[2])
        old = st["goal"]
        if old is None or st["repath"] <= 0 or math.hypot(old[0] - target_xz[0], old[1] - target_xz[1]) > 3.0:
            st["goal"] = target_xz
            st["repath"] = 0.6
            grid = nav(world)
            st["path"] = [target_xz] if grid.clear_line(here, target_xz) else grid.path(here, target_xz)
        path = st["path"]
        while len(path) > 1 and math.hypot(path[0][0] - here[0], path[0][1] - here[1]) < 0.9:
            path.pop(0)
        grid = nav(world)                           # skip ahead to the furthest waypoint in a straight line
        for i in range(min(4, len(path)) - 1, 0, -1):
            if grid.clear_line(here, path[i]):
                del path[:i]
                break
        moved = math.hypot(hero.pos[0] - st["last"][0], hero.pos[2] - st["last"][2])
        st["stuck"] = st["stuck"] + interval if moved < interval * 1.0 else 0.0
        if st["stuck"] > 0.6:                       # walked into something: hop and sidestep
            st["stuck"] = 0.0
            st["jump"] = 3
            angle = rng.uniform(0.0, 2.0 * math.pi)
            st["unstick"] = 0.5
            st["unstick_dir"] = (math.cos(angle), math.sin(angle))
    else:
        st["goal"] = None
        st["stuck"] = 0.0
    st["last"] = hero.pos
    st["strafe_t"] -= interval
    if st["strafe_t"] <= 0:
        st["strafe_t"] = rng.uniform(0.6, 1.8)
        st["strafe"] = rng.choice((-1.0, 1.0))
    if in_combat and rng.random() < 0.02:
        st["jump"] = 2


def _steer(world, hero, st):
    """Every tick: turn toward the aim target, set the move axes and buttons."""
    inp = hero.input
    dt = world.dt
    target = world.entities.get(st["aim"]) if st["aim"] is not None else None
    path = st["path"]
    move = (0.0, 0.0)
    here = (hero.pos[0], hero.pos[2])
    mode = st["mode"]
    if st["unstick"] > 0:
        st["unstick"] -= dt
        move = st["unstick_dir"]
    elif mode == "path" and path:
        dx, dz = path[0][0] - here[0], path[0][1] - here[1]
        n = math.hypot(dx, dz)
        if n > 0.05:
            move = (dx / n, dz / n)

    if target is not None and target.state.get("alive", True):
        yaw, pitch = _aim_angles(world, hero, target, st["feet"], st["lob"])
        yaw += st["aim_off"][0]
        pitch += st["aim_off"][1]
    elif move != (0.0, 0.0):
        yaw, pitch = math.atan2(move[0], move[1]), 0.0
    else:
        yaw, pitch = inp["yaw"], 0.0
    turn = TURN_RATE * dt
    inp["yaw"] += vec.clamp(vec.angle_diff(yaw, inp["yaw"]), -turn, turn)
    inp["pitch"] = vec.clamp(inp["pitch"] + vec.clamp(pitch - inp["pitch"], -turn, turn), -1.4, 1.4)

    s, c = math.sin(inp["yaw"]), math.cos(inp["yaw"])
    if st["unstick"] <= 0:
        if mode == "strafe":
            move = (c * st["strafe"], -s * st["strafe"])
        elif mode == "retreat":
            move = (-s + c * st["strafe"] * 0.5, -c - s * st["strafe"] * 0.5)
    inp["move_x"] = move[0] * c - move[1] * s
    inp["move_z"] = move[0] * s + move[1] * c

    buttons = list(st["hold"])
    for slot in list(st["tap"]):
        buttons.append(slot)
        st["tap"][slot] -= 1
        if st["tap"][slot] <= 0:
            del st["tap"][slot]
    if st["jump"] > 0:
        st["jump"] -= 1
        buttons.append("jump")
    inp["buttons"] = buttons
