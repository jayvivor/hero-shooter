"""Loading content: a build file names a ruleset, a map and the heroes on
each team, and can carry tweaks that rebalance heroes without editing them.

    builds/default.yaml
    packs/heroes/<hero>.yaml          one file per hero
    packs/heroes/scripts/<name>.py    Python hooks hero files can call
    packs/rulesets/<id>/ruleset.yaml  numbers, plus a Python class for behaviour
    packs/maps/<id>.yaml
"""
import copy
import importlib.util
import math
from pathlib import Path

import yaml

from .check import check_hero
from .kernel.world import World

VECTOR_KEYS = {"at", "size", "offset"}


class PackError(Exception):
    """Something in the content does not fit. Carries every problem found."""

    def __init__(self, problems):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("\n".join(self.problems))


class Pack:
    """Everything static that a build provides."""

    def __init__(self):
        self.root = None
        self.build_path = None          # the build file this came from
        self.build = {}
        self.heroes = {}
        self.teams = {}
        self.map = {}
        self.ruleset_cfg = {}
        self.ruleset = None
        self.scripts = {}
        self.notices = []


def load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise PackError(f"file not found: {path}")
    except yaml.YAMLError as exc:
        raise PackError(f"{path}: not valid YAML: {exc}")


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------ tweaks

def deep_merge(base, over):
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)


def set_path(data, dotted, value):
    """Set a value by a dotted path; numbers index into lists.
    e.g. abilities.long_shot.do.0.ray.on_hit.0.damage.amount"""
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    last = parts[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def apply_tweaks(hdef, tweaks, label):
    """The build's balance layer. Plain keys are merged in; keys containing a
    dot are treated as a path to one value."""
    plain = {k: v for k, v in tweaks.items() if "." not in k}
    deep_merge(hdef, plain)
    for key, value in tweaks.items():
        if "." in key:
            try:
                set_path(hdef, key, value)
            except (KeyError, IndexError, ValueError, TypeError):
                raise PackError(f"{label}: tweak path {key!r} does not exist")


# -------------------------------------------------------------- normalizing

def _tuples(node):
    """Turn [x, y, z] lists into tuples wherever a vector is expected."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in VECTOR_KEYS and isinstance(value, list):
                node[key] = tuple(float(v) for v in value)
            else:
                _tuples(value)
    elif isinstance(node, list):
        for value in node:
            _tuples(value)


def normalize_hero(hdef):
    _tuples(hdef)
    for ab in hdef["abilities"].values():
        ab["_held"] = None
        for step in ab["do"]:
            if isinstance(step, dict) and "deploy" in step and step["deploy"].get("while_held"):
                ab["_held"] = step["deploy"]["entity"]
        if isinstance(ab.get("form"), str):
            ab["form"] = [ab["form"]]
    hdef.setdefault("entities", {})
    return hdef


def expand_forms(hid, hdef):
    """A hero file as hero definitions: the hero itself under its id, and one
    more per form under "id@form". A form's definition is the hero's with the
    form's body, hit shapes and movement laid over it, and a different set of
    abilities switched on (`_inactive` names the ones that are off).

    Which abilities a form has:
      - an ability that names forms (`form: [bear]`) exists only in those
        (`base` is the hero in no form);
      - any other ability exists in every form, unless the form's `keeps`
        list leaves its slot out, or a form-only ability uses the same slot.
    """
    forms = hdef.get("forms") or {}
    abilities = hdef["abilities"]

    def inactive(fname, fdef):
        keeps = fdef.get("keeps", "all")
        taken = {ab["slot"] for ab in abilities.values()
                 if ab["slot"] != "passive" and fname in (ab.get("form") or ())}
        off = set()
        for name, ab in abilities.items():
            only = ab.get("form")
            if only is not None:
                if fname not in only:
                    off.add(name)
            elif (keeps != "all" and ab["slot"] not in keeps) or ab["slot"] in taken:
                off.add(name)
        return frozenset(off)

    hdef["root"] = hid
    hdef["form"] = None
    hdef["form_def"] = {}
    hdef["_inactive"] = inactive("base", {})
    out = {hid: hdef}
    for fname, fdef in forms.items():
        d = dict(hdef)
        d["id"] = f"{hid}@{fname}"
        d["form"] = fname
        d["form_def"] = fdef
        d["_inactive"] = inactive(fname, fdef)
        d["movement"] = dict(hdef["movement"], **(fdef.get("movement") or {}))
        d["body"] = dict(hdef["body"], **(fdef.get("body") or {}))
        if fdef.get("hit_shapes"):
            d["hit_shapes"] = fdef["hit_shapes"]
        out[d["id"]] = d
    return out


def _turn(yaw_deg, x, z):
    """An offset turned by a yaw, the same way the kernel turns local offsets."""
    a = math.radians(yaw_deg)
    s, c = math.sin(a), math.cos(a)
    return (x * c + z * s, -x * s + z * c)


def _grid_map(path, data):
    """Turn a map drawn as a grid of squares (schema map/2) into what a box map
    gives the kernel (solids, spawns, bounds) plus `scenery` for the view."""
    import random
    path = Path(path)
    kit_id = data.get("kit")
    kit_dir = path.parent / "kits" / str(kit_id)
    kit = load_yaml(kit_dir / "kit.yaml")
    pieces = kit.get("pieces") or {}
    cell = float(kit.get("cell", 4.0))
    rows = [r.rstrip() for r in str(data.get("layout", "")).rstrip("\n").split("\n")]
    if not rows or not any(rows):
        raise PackError(f"{path}: `layout` is empty")
    width = max(len(r) for r in rows)
    rows = [r.ljust(width) for r in rows]
    height = len(rows)
    legend = data.get("legend") or {}
    problems = []
    for iz, row in enumerate(rows):
        for ix, ch in enumerate(row):
            if ch not in " #" and ch not in legend:
                problems.append(f"{path.name}: layout row {iz + 1}, column {ix + 1}: {ch!r} is not in the legend")
    # `symmetry: half-turn` promises both teams the same map: the far half is the near half turned
    # half a circle. The layout must agree, and pieces in the far half are turned to match.
    symmetric = data.get("symmetry") == "half-turn"
    if symmetric and not problems:
        for iz, row in enumerate(rows):
            for ix, ch in enumerate(row):
                twin = rows[height - 1 - iz][width - 1 - ix]
                a, b = legend.get(ch) or {}, legend.get(twin) or {}
                both_spawns = ch not in " #" and twin not in " #" and (
                    (a.get("spawn") and b.get("spawn"))
                    or (a.get("zone") and b.get("zone") and a["zone"].get("name") == b["zone"].get("name")))
                if ch != twin and not both_spawns and not (ch in " #" and twin in " #"):
                    problems.append(f"{path.name}: layout row {iz + 1}, column {ix + 1} is {ch!r} but its twin "
                                    f"(row {height - iz}, column {width - ix}) is {twin!r}")
    if problems:
        raise PackError(problems)

    def is_floor(ix, iz):
        return 0 <= ix < width and 0 <= iz < height and rows[iz][ix] not in " #"

    def centre(ix, iz):
        return ((ix - (width - 1) / 2.0) * cell, ((height - 1) / 2.0 - iz) * cell)

    model_root = f"maps/kits/{kit_id}/models/"
    solids, scenery, spawns, zones = [], [], {}, []

    def place(name, x, y, z, yaw, where):
        piece = pieces.get(name)
        if piece is None:
            problems.append(f"{path.name}: {where}: the kit has no piece named {name!r}")
            return
        scale = float(piece.get("scale", 1.0))
        entry = {"piece": name, "model": model_root + piece["model"], "at": (x, y + float(piece.get("lift", 0.0)), z),
                 "yaw": yaw, "scale": scale}
        if piece.get("light"):
            light = dict(piece["light"])
            lx, ly, lz = light.get("at", (0.0, 0.0, 0.0))
            dx, dz = _turn(yaw, lx, lz)
            light["at"] = (x + dx, y + ly, z + dz)
            entry["light"] = light
        scenery.append(entry)
        for box in piece.get("solids") or ():
            bx, by, bz = box.get("at", (0.0, 0.0, 0.0))
            dx, dz = _turn(yaw, bx, bz)
            size = tuple(float(v) for v in box["size"])
            solids.append({"at": (x + dx, y + by, z + dz), "size": size, "yaw": float(yaw), "name": name,
                           "color": piece.get("color") or ((112, 114, 124) if size[1] >= 3.0 else (150, 130, 100))})

    wall_cfg = data.get("walls") or {}
    # `walls.barrier`: an unseen wall this many metres tall along every edge of the floor, so nothing
    # leaps over the walls or stands on top of them. Left out or 0: the walls are as tall as they look.
    barrier = float(wall_cfg.get("barrier") or 0.0)

    def seal(x, z, yaw, wide):
        if barrier > 0.0:
            solids.append({"at": (x, 0.0, z), "size": (wide, barrier, 1.0 if wide > 1.5 else wide), "yaw": float(yaw),
                           "name": "barrier", "color": None, "unseen": True})

    seed = wall_cfg.get("seed", 1)
    wall_names = wall_cfg.get("pieces") or ["wall"]
    torch_every = int(wall_cfg.get("torch_every", 0))
    banners = wall_cfg.get("banners") or {}
    # neighbour offset (columns, rows), where the wall sits, and the yaw that turns its front to the floor
    sides = (((0, -1), (0.0, cell / 2), 180.0), ((0, 1), (0.0, -cell / 2), 0.0),
             ((1, 0), (cell / 2, 0.0), -90.0), ((-1, 0), (-cell / 2, 0.0), 90.0))
    opposite = (1, 0, 3, 2)
    for iz in range(height):
        for ix in range(width):
            if not is_floor(ix, iz):
                continue
            ch = rows[iz][ix]
            spec = legend.get(ch) or {}
            cx, cz = centre(ix, iz)
            floor = spec.get("floor", "floor")
            if floor:
                place(floor, cx, 0.0, cz, 0.0, f"legend {ch!r}")
            far_half = symmetric and (iz, ix) > (height - 1 - iz, width - 1 - ix)
            for item in spec.get("place") or ():
                ax, ay, az = item.get("at", (0.0, 0.0, 0.0))
                yaw = float(item.get("yaw", 0.0))
                if far_half:
                    ax, az, yaw = -ax, -az, yaw + 180.0
                place(item["piece"], cx + ax, ay, cz + az, yaw, f"legend {ch!r}")
            if spec.get("zone"):
                zones.append(dict(spec["zone"], at=(cx, cz)))
            spawn = spec.get("spawn")
            if spawn:
                for dz in (-cell / 4, cell / 4):
                    spawns.setdefault(spawn["team"], []).append({"at": (cx, 0.0, cz + dz), "yaw": float(spawn.get("yaw", 0.0))})
            for k, ((dx_i, dz_i), (ox, oz), yaw) in enumerate(sides):
                if is_floor(ix + dx_i, iz + dz_i):
                    continue
                wx, wz = cx + ox, cz + oz
                # a wall and its twin on the far side of the map get the same dice, so both teams see the same map
                twin = min((ix, iz, k), (width - 1 - ix, height - 1 - iz, opposite[k]))
                rng = random.Random(f"{seed}:{twin}")
                place(rng.choice(wall_names), wx, 0.0, wz, yaw, "walls.pieces")
                seal(wx, wz, yaw, cell)
                team = (spawn or {}).get("team")
                if team in banners:
                    place(banners[team], wx, 0.0, wz, yaw, "walls.banners")
                elif torch_every and rng.random() < 1.0 / torch_every and "torch" in pieces:
                    fx, fz = _turn(yaw, 0.0, 0.5)
                    place("torch", wx + fx, float(wall_cfg.get("torch_height", 2.3)), wz + fz, yaw, "torch")
    corner = wall_cfg.get("corner")
    if corner:
        for vz in range(height + 1):
            for vx in range(width + 1):
                around = [is_floor(vx - 1, vz - 1), is_floor(vx, vz - 1), is_floor(vx - 1, vz), is_floor(vx, vz)]
                n = sum(around)
                diagonal = n == 2 and around[0] == around[3]
                if n in (1, 3) or diagonal:
                    place(corner, (vx - width / 2.0) * cell, 0.0, (height / 2.0 - vz) * cell, 0.0, "walls.corner")
                    seal((vx - width / 2.0) * cell, (height / 2.0 - vz) * cell, 0.0, 1.5)
    rock_height = float(wall_cfg.get("height", 4.0))
    for iz in range(-1, height + 1):                  # solid rock behind the walls, so nobody sees into a hollow
        for ix in range(-1, width + 1):
            if is_floor(ix, iz):
                continue
            if any(is_floor(ix + a, iz + b) for a in (-1, 0, 1) for b in (-1, 0, 1)):
                cx, cz = centre(ix, iz)
                scenery.append({"piece": "rock", "box": (cell, rock_height, cell), "at": (cx, 0.0, cz),
                                "yaw": 0.0, "color": tuple(wall_cfg.get("rock_color", (44, 42, 50)))})
    if problems:
        raise PackError(problems)
    data["solids"] = solids
    data["scenery"] = scenery
    data["spawns"] = spawns
    data["zones"] = _zones(path, zones + list(data.get("zones") or []))
    data["bounds"] = {"min": (-width * cell / 2.0, -height * cell / 2.0), "max": (width * cell / 2.0, height * cell / 2.0)}
    data["floor"] = False                # the scenery brings its own floor
    # which squares have floor, for telling whether a hero has left the map (see inside_map)
    data["squares"] = {"cell": cell, "width": width, "height": height,
                       "floor": [[is_floor(ix, iz) for ix in range(width)] for iz in range(height)]}
    return data


OUTSIDE_MARGIN = 1.5      # metres past the last square of floor (or the bounds) before a hero counts as outside


def inside_map(map_data, x, z):
    """Whether a spot on the ground is in the map: on a square of floor, or
    within a step of one (walls stand on the edges of squares). A map made of
    boxes has no squares, so its bounds are used. Height does not matter."""
    squares = map_data.get("squares")
    if squares is None:
        (x0, z0), (x1, z1) = map_data["bounds"]["min"], map_data["bounds"]["max"]
        return x0 - OUTSIDE_MARGIN <= x <= x1 + OUTSIDE_MARGIN and z0 - OUTSIDE_MARGIN <= z <= z1 + OUTSIDE_MARGIN
    cell, width, height, floor = squares["cell"], squares["width"], squares["height"], squares["floor"]
    for dx in (0.0, -OUTSIDE_MARGIN, OUTSIDE_MARGIN):
        for dz in (0.0, -OUTSIDE_MARGIN, OUTSIDE_MARGIN):
            ix = math.floor((x + dx) / cell + width / 2.0)
            iz = math.floor(height / 2.0 - (z + dz) / cell)
            if 0 <= ix < width and 0 <= iz < height and floor[iz][ix]:
                return True
    return False


def _zones(path, zones):
    """Named areas for game modes: [{name, at: (x, z), radius, team}]."""
    out = []
    for i, z in enumerate(zones):
        try:
            at = tuple(float(v) for v in z["at"])
            out.append({"name": str(z["name"]), "at": (at[0], at[-1]), "radius": float(z.get("radius", 4.0)),
                        "team": z.get("team")})
        except (KeyError, TypeError, ValueError):
            raise PackError(f"{Path(path).name}: zones[{i}] needs a `name` and `at`")
    return out


def load_map(path):
    data = load_yaml(path)
    if isinstance(data, dict) and "layout" in data:
        return _grid_map(path, data)
    if not isinstance(data, dict) or "solids" not in data or "spawns" not in data:
        raise PackError(f"{path}: a map needs `solids` and `spawns`")
    solids = []
    for i, s in enumerate(data["solids"]):
        try:
            at = tuple(float(v) for v in s["at"])
            size = tuple(float(v) for v in s["size"])
        except (KeyError, TypeError, ValueError):
            raise PackError(f"{path}: solids[{i}] needs `at` and `size` as [x, y, z]")
        yaw = float(s.get("yaw", 0.0))
        entry = {"at": at, "size": size, "yaw": yaw, "color": s.get("color"), "name": s.get("name", "")}
        solids.append(entry)
        if s.get("mirror"):         # a second copy, turned half a circle around the centre
            solids.append(dict(entry, at=(-at[0], at[1], -at[2]), yaw=yaw + 180.0))
    data["solids"] = solids
    for team, spots in data["spawns"].items():
        for spot in spots:
            spot["at"] = tuple(float(v) for v in spot["at"])
    b = data.get("bounds") or {}
    if "min" not in b or "max" not in b:
        xs = [s["at"][0] for s in solids]
        zs = [s["at"][2] for s in solids]
        b = {"min": [min(xs), min(zs)], "max": [max(xs), max(zs)]}
    data["bounds"] = {"min": tuple(b["min"]), "max": tuple(b["max"])}
    data["zones"] = _zones(path, data.get("zones") or [])
    return data


# ------------------------------------------------------------------ loading

def load_build(build_path):
    build_path = Path(build_path).resolve()
    build = load_yaml(build_path)
    if not isinstance(build, dict):
        raise PackError(f"{build_path}: empty build file")
    pack = Pack()
    pack.build = build
    pack.build_path = build_path
    pack.root = (build_path.parent / build.get("packs", "../packs")).resolve()
    problems = []

    # ruleset: numbers in YAML, behaviour in a Python class next to it
    rid = build.get("ruleset", "standard")
    rdir = pack.root / "rulesets" / rid
    cfg, family = load_ruleset_cfg(pack.root, rid)
    pack.ruleset_cfg = cfg
    script = cfg.get("script")
    if script:
        # the script belongs to whichever ruleset in the family has it: a ruleset that only
        # extends another (new numbers and statuses, the same rules) brings no script of its own
        rdir = next((pack.root / "rulesets" / r for r in family if (pack.root / "rulesets" / r / script).exists()), rdir)
        module = load_module(rdir / script, f"ruleset_{rid}")
        cls = getattr(module, cfg.get("class", "PackRuleset"), None)
        if cls is None:
            raise PackError(f"{rdir / script}: no class named {cfg.get('class', 'PackRuleset')}")
    else:
        from .stdlib.ruleset import Ruleset as cls
    pack.ruleset = cls(cfg)

    # hero scripts
    sdir = pack.root / "heroes" / "scripts"
    if sdir.is_dir():
        for path in sorted(sdir.glob("*.py")):
            pack.scripts[path.stem] = load_module(path, f"hero_script_{path.stem}")

    # heroes
    sounds = set(load_sound_list(pack.root)) or None
    teams = build.get("teams") or {}
    if len(teams) < 2:
        problems.append(f"{build_path.name}: a build needs at least two teams")
    tweaks = build.get("tweaks") or {}
    for team, ids in teams.items():
        pack.teams[team] = list(ids)
        for hid in ids:
            if hid in pack.heroes:
                continue
            path = pack.root / "heroes" / f"{hid}.yaml"
            try:
                hdef = load_yaml(path)
            except PackError as exc:
                problems += exc.problems
                continue
            if hid in tweaks:
                try:
                    apply_tweaks(hdef, tweaks[hid], f"tweaks.{hid}")
                except PackError as exc:
                    problems += exc.problems
            errors = check_hero(path.name, hdef, cfg, pack.scripts, sounds)
            if errors:
                problems += errors
                continue
            if hdef.get("id") != hid:
                problems.append(f"{path.name}: id {hdef.get('id')!r} does not match the file name")
            tuned = (hdef.get("tuned_for") or {}).get("ruleset")
            if tuned and tuned not in family:
                pack.notices.append(f"{hid} was tuned for ruleset {tuned!r}, not {rid!r}")
            pack.heroes.update(expand_forms(hid, normalize_hero(hdef)))
    for hid in tweaks:
        if hid not in pack.heroes:
            pack.notices.append(f"tweaks for {hid!r} ignored: that hero is not in this build")

    # map
    try:
        pack.map = load_map(pack.root / "maps" / f"{build.get('map', 'arena')}.yaml")
        for team in teams:
            if team not in pack.map["spawns"]:
                problems.append(f"map has no spawns for team {team!r}")
        problems += pack.ruleset.check_map(pack.map, list(teams))
    except PackError as exc:
        problems += exc.problems

    if problems:
        raise PackError(problems)
    return pack


def load_ruleset_cfg(pack_root, rid):
    """A ruleset's settings. `extends: other` starts from another ruleset's
    settings and changes only what this one names. Returns (settings, the ids
    of this ruleset and everything it extends)."""
    family, layers = [], []
    while rid:
        if rid in family:
            raise PackError(f"ruleset {rid!r} extends itself")
        cfg = load_yaml(Path(pack_root) / "rulesets" / rid / "ruleset.yaml") or {}
        family.append(rid)
        layers.append(cfg)
        rid = cfg.get("extends")
    merged = {}
    for cfg in reversed(layers):
        deep_merge(merged, cfg)
    merged.pop("extends", None)
    return merged, family


def load_sound_list(pack_root):
    """The sound list (packs/sounds/sounds.yaml) as a dict, or {} when there is none."""
    path = Path(pack_root) / "sounds" / "sounds.yaml"
    if not path.exists():
        return {}
    data = load_yaml(path) or {}
    for entry in data.values():
        if isinstance(entry.get("files"), str):
            entry["files"] = [entry["files"]]
    return data


def check_all_heroes(pack_root, ruleset_id="standard"):
    """Check every hero file in a packs folder, whether or not a build uses it."""
    root = Path(pack_root)
    cfg, _ = load_ruleset_cfg(root, ruleset_id)
    scripts = {}
    sdir = root / "heroes" / "scripts"
    if sdir.is_dir():
        for path in sorted(sdir.glob("*.py")):
            scripts[path.stem] = load_module(path, f"hero_script_{path.stem}")
    sounds = set(load_sound_list(root)) or None
    report = {}
    rules = {ruleset_id: cfg}
    for path in sorted((root / "heroes").glob("*.yaml")):
        data = load_yaml(path)
        # a hero is checked against the ruleset it says it was made for, when that ruleset is here
        tuned = ((data or {}).get("tuned_for") or {}).get("ruleset") if isinstance(data, dict) else None
        if tuned and tuned not in rules and (root / "rulesets" / str(tuned) / "ruleset.yaml").exists():
            rules[tuned] = load_ruleset_cfg(root, tuned)[0]
        errors = check_hero(path.name, data, rules.get(tuned, cfg), scripts, sounds)
        if not path.name.startswith("_") and isinstance(data, dict) and data.get("id") != path.stem:
            errors.append(f"{path.name}: id {data.get('id')!r} does not match the file name")
        report[path.name] = errors
    return report


# ---------------------------------------------------------- building a world

def kernel_name():
    """Which kernel plays matches: "rust" (the real one), or "python" (the
    prototype it was ported from, kept for reference) when the environment
    variable HEROSHOOTER_KERNEL says so."""
    import os
    name = os.environ.get("HEROSHOOTER_KERNEL", "rust").strip().lower()
    if name not in ("rust", "python"):
        raise PackError(f"HEROSHOOTER_KERNEL is {name!r}; it can be \"rust\" or \"python\"")
    return name


def create_world(pack, seed=0, player=None, scene=False):
    """Make a world from a pack. `player` is the hero id the human controls;
    every other hero is a bot. Returns (world, player hero entity or None).

    The match is played by the Rust kernel; the world returned is the
    compatibility layer over it (see compat.py), which looks like the
    prototype's world.

    scene: a match can only be played (inputs, who controls whom) unless it
    is a scene, which can also be changed by hand: heroes moved, health set,
    the round ended. Pass True, or a moment from `world.export_scene()` to
    carry on from there. A scene cannot be recorded as a replay.
    """
    if kernel_name() == "rust":
        from . import compat
        return compat.create(pack, seed=seed, player=player, scene=scene)
    return create_prototype_world(pack, seed=seed, player=player)


def create_prototype_world(pack, seed=0, player=None):
    """The same match in the Python prototype kernel. Nothing uses this by
    default; it is here to compare the Rust kernel against (tools/parity.py)."""
    from . import stdlib
    from .stdlib import abilities, bots, forms

    cfg = pack.ruleset_cfg
    world = World(tick_rate=int(cfg.get("tick_rate", 60)),
                  gravity=float((cfg.get("world") or {}).get("gravity", 18.0)), seed=seed)
    world.pack = pack
    world.ruleset = pack.ruleset

    for s in pack.map["solids"]:
        world.spawn(kind="solid", name=s["name"], pos=s["at"], yaw=math.radians(s["yaw"]),
                    body={"shape": "box", "size": s["size"]}, solid=True, color=s["color"])

    player_hero = None
    for team, ids in pack.teams.items():
        for hid in ids:
            hdef = pack.heroes[hid]
            b = hdef["body"]
            hero = world.spawn(
                kind="hero", def_key=hid, name=hdef["name"],
                tags=tuple([hdef["role"]] + list(hdef.get("tags") or [])), team=team,
                body={"shape": "capsule", "height": float(b["height"]), "radius": float(b["radius"])},
                hit_shapes={n: dict(sd) for n, sd in hdef["hit_shapes"].items()},
                mass=float(b.get("mass", 80.0)), eye_height=float(b["eye_height"]),
                movement=dict(hdef["movement"]), model=hdef.get("model"), motion="walker",
                controller="bot",
                input={"move_x": 0.0, "move_z": 0.0, "yaw": 0.0, "pitch": 0.0, "buttons": []},
            )
            if hid == player:
                hero.controller = "human"
                player_hero = hero
            pack.ruleset.init_hero(world, hero, hdef)
            abilities.init_hero(world, hero, hdef)
            forms.init_hero(world, hero, hdef)
            bots.init_hero(world, hero, hdef)
    if player and player_hero is None:
        raise PackError(f"hero {player!r} is not in this build")

    pack.ruleset.setup(world)
    for hero in world.heroes():
        pos, yaw = pack.ruleset.spawn_point(world, hero.team)
        hero.pos, hero.yaw = pos, yaw
        hero.input["yaw"] = yaw
    stdlib.install(world)
    return world, player_hero
