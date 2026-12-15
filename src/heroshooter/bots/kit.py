"""Reading a hero file: what each ability is for, and what kind of hero it is.

Nothing here plays. It turns a hero's YAML into `Profile`s (one per ability:
how a bot would use it) and a guess at the hero's sub-role, so that every hero
can be played with no code written for it.
"""
from dataclasses import dataclass, field

SLOT_ORDER = ["ultimate", "ability_8", "ability_7", "ability_6", "ability_5", "ability_4", "ability_3",
              "ability_2", "ability_1", "secondary", "melee", "primary", "interact", "reload"]
DEFENSIVE = {"damage_resist", "regenerating", "unstoppable", "rooted", "invulnerable"}
HELPFUL = DEFENSIVE | {"damage_boost", "hasted", "inspired", "flying"}
STOPS = {"stunned", "rooted", "silenced", "asleep", "frozen", "pacified", "charmed", "blinded"}


def item(d):
    """A YAML step or effect is a one-key mapping: {kind: body}."""
    (kind, body), = d.items()
    return kind, body


def effect_lists(body):
    out = []
    for key in ("on_hit", "on_hit_ally", "on_hit_enemy"):
        out += list(body.get(key, ()))
    return out


def helps(effects):
    for e in effects or ():
        kind, d = item(e)
        if kind == "resource" and d.get("resource") == "health" and d.get("delta", 0) > 0:
            return True
        if kind == "status" and d.get("status") in HELPFUL and not d.get("remove"):
            return True
    return False


def heals(effects):
    for e in effects or ():
        kind, d = item(e)
        if kind == "resource" and d.get("resource") == "health" and d.get("delta", 0) > 0:
            return True
        if kind == "status" and d.get("status") == "regenerating":
            return True
    return False


def stops(effects):
    """Does this stop its target doing things (a stun, a root, a shove)?"""
    for e in effects or ():
        kind, d = item(e)
        if kind == "status" and d.get("status") in STOPS and not d.get("remove"):
            return True
        if kind == "move":
            return True
    return False


@dataclass
class Profile:
    """How a bot uses one ability."""
    name: str
    slot: str
    trigger: str
    cost: dict
    kind: str = "self_buff"     # enemy_aim, ally_aim, either_aim, enemies_near, allies_near, self_buff,
                                # engage, escape, reload, hold_barrier, zone_self, zone_ally, wall
    range: float = 0.0
    radius: float = 0.0
    lob: tuple = None           # (speed, gravity scale) of a shot that arcs
    heal: bool = False
    defensive: bool = False
    feet: bool = False          # aimed at the ground under the target
    cone: float = 0.1           # how well lined up the aim must be, radians
    near: float = 0.0
    far: float = 0.0
    min: int = 1                # how many must be in reach before an area ability is worth it
    draw: float = None          # a charged ability: seconds to hold before letting go
    area: bool = False          # it covers ground: a deployable or a blast where it lands
    stop: bool = False          # it stops an enemy acting
    melee: bool = False
    option: bool = False        # one of several a slot can hold: usable only while it is the one chosen


def entity_tone(hdef, edef, depth=0):
    """(helps, harms, stops): what a deployable does to the people it touches."""
    lists = effect_lists(edef)
    for key in ("on_enter", "while_inside", "on_tick"):
        if key in edef:
            for rule in (edef[key] if isinstance(edef[key], list) else (edef[key],)):
                lists += list(rule.get("effects", ()))
    strike = (edef.get("behaviour") or {}).get("strike")
    if strike:
        lists += list(strike.get("effects", ()))
    good = helps(lists)
    bad = any(item(e)[0] in ("damage", "move") for e in lists) or any(
        item(e)[0] == "status" and item(e)[1].get("status") not in HELPFUL for e in lists)
    stop = stops(lists)
    for step in edef.get("on_end", ()):
        kind, body = item(step)
        if kind == "burst":
            sub = effect_lists(body)
            good = good or helps(sub)
            bad = bad or (any(item(e)[0] in ("damage", "move", "status") for e in sub) and not helps(sub))
            stop = stop or stops(sub)
        elif kind == "deploy" and depth < 3 and body.get("entity") in hdef.get("entities", {}):
            g2, b2, s2 = entity_tone(hdef, hdef["entities"][body["entity"]], depth + 1)
            good, bad, stop = good or g2, bad or b2, stop or s2
    return good, bad, stop


def classify(hdef, name, ab):
    """Guess how a bot should use one ability, from its first step."""
    slot = ab["slot"]
    p = Profile(name=name, slot=slot, trigger=ab["trigger"], cost=ab.get("cost") or {},
                min=2 if slot == "ultimate" else 1, option=bool(ab.get("option")))
    steps = [item(s) for s in ab["do"]]
    kind, body = steps[0]
    while kind == "if":                 # an ability that starts with a choice is judged by its first branch
        steps = [item(s) for s in (body.get("do") or body.get("else") or [{"wait": 0.0}])]
        kind, body = steps[0]
    if ab.get("charge"):
        p.draw = float(ab["charge"]["max"]) * 0.7
    if kind == "self":
        effects = [item(e) for e in body]
        moves = [d for k, d in effects if k == "move"]
        if moves and len(steps) > 1 and steps[1][0] in ("swing", "burst", "wait_for"):
            p.kind, p.near, p.far = "engage", 3.0, 11.0
        elif moves and moves[0].get("direction") == "back":
            p.kind = "escape"
        elif moves:
            p.kind, p.near, p.far = "engage", 5.0, 14.0
        elif slot == "reload":
            p.kind = "reload"
        else:
            statuses = [d.get("status") for k, d in effects if k == "status"]
            p.defensive = bool(statuses) and all(s in DEFENSIVE for s in statuses)
    elif kind == "ray":
        effects = effect_lists(body)
        if "enemies" in body["affects"]:
            p.kind, p.range, p.cone = "enemy_aim", body["range"] * 0.9, 0.06 + body.get("radius", 0.0) * 0.15
            p.stop = stops(effects)
        else:
            p.kind, p.range, p.cone, p.heal = "ally_aim", body["range"] * 0.9, 0.15, heals(effects)
    elif kind == "cone":
        effects = effect_lists(body)
        both = "enemies" in body["affects"] and "allies" in body["affects"]
        p.kind = "either_aim" if both else "enemy_aim" if "enemies" in body["affects"] else "ally_aim"
        p.range, p.cone, p.heal, p.stop = body["range"] * 0.9, 0.25, heals(effects), stops(effects)
    elif kind == "swing":
        sh = body["shape"]
        at = body.get("at", (0.0, 1.0, 1.0))
        reach = at[2] + (sh["size"][2] / 2 if sh["shape"] == "box" else sh["radius"])
        p.kind, p.range, p.cone, p.melee = "enemy_aim", reach * 0.85, 0.5, True
        p.stop = stops(effect_lists(body))
    elif kind == "burst":
        effects = effect_lists(body)
        if body.get("at", "self") == "self":
            p.kind = "allies_near" if helps(effects) else "enemies_near"
            p.radius, p.heal, p.stop = body["radius"], heals(effects), stops(effects)
        else:
            p.kind, p.range, p.cone, p.area = "enemy_aim", body.get("range", 20.0) * 0.9, 0.2, True
            p.stop = stops(effects)
    elif kind == "deploy":
        edef = hdef["entities"][body["entity"]]
        at = body.get("at", "muzzle")
        good, bad, stop = entity_tone(hdef, edef)
        p.stop = stop
        lasting = float(edef.get("lifetime", 0.0)) >= 2.0 and "sensor" in edef
        if body.get("while_held"):
            p.kind = "hold_barrier"
        elif at == "muzzle":
            speed = float(edef.get("speed", 20.0))
            gs = float(edef.get("gravity_scale", 1.0))
            if gs > 0.05:
                p.lob = (speed, gs)
                reach = min(0.8 * speed * speed / (18.0 * gs), 30.0)
                p.area = True
            else:
                reach = min(speed * float(edef.get("lifetime", 2.0)), 40.0) * 0.9
            p.kind = "either_aim" if good and bad else "ally_aim" if good else "enemy_aim"
            p.range, p.cone, p.heal = reach, 0.08, good
        elif at in ("ground_at_aim", "aim_point"):
            reach = float(body.get("range", 20.0))
            if good:
                p.kind, p.range, p.feet, p.cone = "zone_ally", reach, True, 0.3
            elif bad:
                p.kind, p.range, p.feet, p.cone, p.area = "enemy_aim", reach, True, 0.25, True
            else:
                p.kind, p.range, p.feet, p.cone = "wall", reach, True, 0.3
        else:
            p.kind = "zone_self"
            p.area = bad and lasting
    return p


@dataclass
class Kit:
    """Everything a bot knows about one hero file (one form of it)."""
    key: str
    role: str
    profiles: list
    reach: float                # the distance it likes to fight at
    subrole: str = ""
    flags: set = field(default_factory=set)     # barrier, engage, escape, area, stop, heal, melee, fly, long


def read(hdef, key):
    found = [classify(hdef, name, ab) for name, ab in hdef["abilities"].items()
             if ab["slot"] != "passive" and name not in hdef.get("_inactive", ())]
    found.sort(key=lambda p: SLOT_ORDER.index(p.slot) if p.slot in SLOT_ORDER else 99)
    primary = next((p for p in found if p.slot == "primary"), None)
    if primary is not None and primary.kind == "enemy_aim":
        reach = min(max(primary.range * 0.7, 1.2), 22.0)
    else:
        reach = 12.0
    flags = set()
    for p in found:
        if p.kind == "hold_barrier":
            flags.add("barrier")
        if p.kind in ("engage", "escape"):
            flags.add(p.kind)
        if p.area:
            flags.add("area")
        if p.stop:
            flags.add("stop")
        if p.heal:
            flags.add("heal")
    if primary is not None and primary.melee:
        flags.add("melee")
    if primary is not None and primary.kind == "enemy_aim" and primary.range >= 45.0 and (
            primary.draw or float(hdef["abilities"][primary.name].get("cooldown", 0.0)) >= 0.7):
        flags.add("long")
    text = str(hdef.get("abilities")) + str(hdef.get("forms", ""))
    if "flying" in text:
        flags.add("fly")
    kit = Kit(key=key, role=hdef.get("role", "dps"), profiles=found, reach=reach, flags=flags)
    kit.subrole = guess_subrole(kit, primary)
    return kit


def guess_subrole(kit, primary):
    """Which of the ten sub-roles a hero most looks like. A guess from the
    kit: `playbook.SUBROLE_OF` overrides it for a hero where it is wrong."""
    f = kit.flags
    areas = sum(1 for p in kit.profiles if p.area)
    if kit.role == "tank":
        if "barrier" in f:
            return "shield_tank"
        if areas >= 2:
            return "denial_tank"
        if "engage" in f and any(p.kind == "engage" and p.far >= 12.0 for p in kit.profiles):
            return "dive_tank"
        return "brawl_tank"
    if kit.role == "healer":
        if primary is not None and primary.kind == "enemy_aim":
            return "hybrid_healer"
        return "main_healer"
    if "long" in f:
        return "sniper_dps"
    if "fly" in f:
        return "flight_dps"
    if "melee" in f or (kit.reach <= 8.0 and ("engage" in f or "escape" in f)):
        return "flank_dps"
    return "midrange_dps"
