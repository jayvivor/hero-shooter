"""RETIRED. This compared the Rust kernel with the Python prototype it was
ported from, tick for tick. The Python kernel is no longer kept in step (new
rules go into the Rust kernel only), so this tool will report differences on
any build that uses them and is not run by CI. What replaced it is
src/tests/reference_test.py, which checks the Rust kernel against its own
recorded matches. Kept for the record.

Check that the Rust kernel plays exactly the round the Python kernel plays.

Both kernels are started from the same build and seed and stepped side by
side. After every tick, every number that matters (each hero's position,
velocity, aim, input, pools, statuses, cooldowns and bot timer; each
deployable's position and lifetime; the scores and the clock) is compared as
an exact bit pattern. The first difference stops the run and is printed.

    python src/kernel-rs/tools/parity.py                       # default build, seeds 1-3
    python src/kernel-rs/tools/parity.py --seeds 1 2 3 4 5
    python src/kernel-rs/tools/parity.py --build config/builds/original.yaml
    python src/kernel-rs/tools/parity.py --map arena           # the same heroes on another map
    python src/kernel-rs/tools/parity.py --players             # with people playing (see below)
    python src/kernel-rs/tools/parity.py --all                 # every mode, both maps, tweaks, players

`--players` covers the parts bots never touch: taking a hero over from a bot,
handing it back, and input arriving from outside. It records a match in
Python with three made-up players who join and leave part-way through, saves
it as an ordinary replay file, and has both kernels play that file back.

Bots also never prepare a different spell, and seldom land everything a hero
can do. For that:

    python src/kernel-rs/tools/parity.py --build config/builds/dnd.yaml --map arena \
        --cheap-ultimates --players --play wizard,druid,warlock,...

`--play` has the named heroes played from the first tick by made-up players
who turn toward the nearest enemy, press all sixteen buttons and keep changing
which option each slot uses; `--cheap-ultimates` makes every ultimate nearly
free. The run lists the forms, statuses and deployables that came up. `--all`
does this for the dnd build with every hero played.

Run it from the project folder (the one holding `heroshooter` and `packs`).
Build the Rust kernel first:  cargo build --release --manifest-path src/kernel-rs/Cargo.toml
"""
import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1]
ROOT = HERE.parents[2]
sys.path.insert(0, str(SRC))

from heroshooter.kernel.vec import yaw_pitch_to  # noqa: E402
from heroshooter.packs import create_prototype_world as create_world, load_build  # noqa: E402
from heroshooter.replay import Recorder, Replay, apply_packed, pack_input, take_control  # noqa: E402

KERNEL = HERE.parent / "target" / "release" / "heroshooter-kernel"
from heroshooter.replay import BUTTON_BITS as BUTTONS          # noqa: E402  (all sixteen, in bit order)


def bits(x):
    return struct.pack(">d", float(x)).hex()


def v3(v):
    return " ".join(bits(c) for c in v)


def trace_tick(world):
    """The same lines the Rust kernel's `trace` command prints for one tick."""
    m = world.state["match"]
    scores = ",".join(f"{t}={s}" for t, s in sorted(m["scores"].items()))
    yield f"T {world.tick} next={world.next_id} {m['phase']} {scores} time={bits(m['time'])}"
    flag, hill = m.get("flag"), m.get("hill")
    if flag is not None:                # capture the flag
        carrier = flag["carrier"] if flag["carrier"] is not None else "-"
        yield f"O flag {flag['state']} p={v3(flag['pos'])} carrier={carrier} timer={bits(flag['timer'])} hold={bits(flag['hold'])}"
    if hill is not None:                # king of the hill
        meters = ",".join(f"{t}={bits(v)}" for t, v in sorted(hill["meter"].items()))
        yield (f"O hill owner={hill['owner'] or '-'} claimer={hill['claimer'] or '-'} claim={bits(hill['claim'])} "
               f"meter={meters} secure={bits(hill['secure'])} stage={hill['stage']} penalty={bits(hill['penalty'])}")
    if m.get("packs"):                  # health packs
        yield "O packs " + ",".join(bits(t) for t in m["packs"])
    for e in world.entities.values():
        if e.kind == "hero":
            st = e.state
            hdef_abilities = world.pack.heroes[e.def_key]["abilities"]
            pools = ",".join(f"{n}={bits(p['value'])}" for n, p in st["res"].items())
            statuses = ",".join(f"{n}:{bits(s['time'])}:{bits(s['strength'])}" for n, s in st["statuses"].items())
            seq = st["seq"]
            seq = f"{seq['ability']}:{seq['i']}:{bits(seq['wait'])}" if seq else "-"
            cds = ",".join(bits(st["ab"][n]["cd"]) for n in hdef_abilities)
            mask = sum(1 << i for i, b in enumerate(BUTTONS) if b in e.input["buttons"])
            aim = st["bot"]["aim"]
            form = st.get("form")
            form = f"{form['name']}:{bits(form['time']) if form['time'] is not None else '-'}" if form else "-"
            yield (f"H {e.id} def={e.def_key} team={e.team} form={form} drv={st.get('driven_by') or '-'} "
                   f"p={v3(e.pos)} v={v3(e.vel)} yaw={bits(e.yaw)} pitch={bits(e.pitch)} "
                   f"g={int(bool(e.grounded))} alive={int(bool(st.get('alive', True)))} "
                   f"in={bits(e.input['yaw'])} {bits(e.input['pitch'])} {bits(e.input['move_x'])} {bits(e.input['move_z'])} "
                   f"b={mask} pools={pools} st={statuses} seq={seq} cd={cds} "
                   f"think={bits(st['bot']['think'])} aim={aim if aim is not None else '-'}")
        elif e.kind == "thing":
            pools = ",".join(f"{n}={bits(p['value'])}" for n, p in (e.state.get("res") or {}).items())
            life = bits(e.lifetime) if e.lifetime is not None else "-"
            yield (f"E {e.id} {e.name} owner={e.owner or 0} p={v3(e.pos)} v={v3(e.vel)} yaw={bits(e.yaw)} "
                   f"life={life} pools={pools}")


def python_trace(build, seed, seconds=None):
    pack = load_build(build)
    world, _ = create_world(pack, seed=seed)
    match = world.state["match"]
    limit = seconds or float(pack.ruleset_cfg.get("match", {}).get("round_time", 300)) + 10
    yield from trace_tick(world)
    while match["phase"] != "over" and world.time < limit:
        world.step()
        yield from trace_tick(world)


def record_players(build, seed, folder, max_ticks=3600, play=None):
    """Play a match in Python with made-up players and save it as a replay.
    Normally three: the first plays from the start and leaves; the others join
    part-way through. With `play` (hero ids), those heroes are played from the
    start instead. A player whose hero has options for a slot (a wizard's
    spells) keeps trying to change them, as a player with the menu open would."""
    import random
    from heroshooter.stdlib.abilities import choose
    pack = load_build(build)
    world, _ = create_world(pack, seed=seed)
    heroes = {h.state["base_def"]: h for h in world.heroes()}
    recorder = Recorder(pack, seed, world)
    dice = random.Random(seed * 7919 + 1)          # the players' dice, not the game's
    ids = list(heroes)
    plan = {0: [(ids[0], "human")], 400: [(ids[7 % len(ids)], "human")],
            900: [(ids[0], "bot")], 1000: [(ids[3 % len(ids)], "human")]}
    if play:
        plan = {0: [(hid, "human") for hid in play]}
    options = {}                                   # hero id -> [(slot, ability), ...] it could prepare
    for hid in ids:
        for name, ab in pack.heroes[hid]["abilities"].items():
            if ab.get("option"):
                options.setdefault(hid, []).append((ab["slot"], name))
    playing = {}                                   # hero id -> what that player is doing
    match = world.state["match"]
    seen = {}                                      # what happened, by kind: shown so a reader can see what was covered
    watch = ("form_changed", "form_broken", "parried", "mark_lost", "loadout_changed", "respawned", "defeated")

    def count(w, ev):
        if ev["name"] in ("form_changed", "form_broken"):
            key = f"{ev['name']}:{ev['form']}"
            seen[key] = seen.get(key, 0) + 1
        elif ev["name"] in watch:
            seen[ev["name"]] = seen.get(ev["name"], 0) + 1
        elif ev["name"] == "effect_applied" and ev["type"] in ("kit", "custom") and not ev["blocked"]:
            seen[ev["type"]] = seen.get(ev["type"], 0) + 1
        elif ev["name"] == "effect_applied" and ev["type"] == "status" and not ev["blocked"] and ev["amount"] >= 0:
            seen["status:" + str(ev["status"])] = seen.get("status:" + str(ev["status"]), 0) + 1
        elif ev["name"] == "entity_spawned":
            key = "made:" + str(w.entities[ev["id"]].name if ev["id"] in w.entities else "?")
            seen[key] = seen.get(key, 0) + 1
    world.listeners.append(count)
    while match["phase"] != "over" and world.tick < max_ticks:
        for hero_id, mode in plan.get(world.tick, ()):
            take_control(heroes[hero_id], mode)
            recorder.note_control(hero_id, mode)
            if mode == "human":
                playing[hero_id] = {"mx": 0.0, "mz": 1.0, "yaw": heroes[hero_id].yaw, "pitch": 0.0, "buttons": []}
            else:
                playing.pop(hero_id, None)
        for hero_id, p in playing.items():
            if hero_id in options and dice.random() < 0.05:
                slot, name = dice.choice(options[hero_id])
                if choose(world, heroes[hero_id], slot, name):
                    recorder.note_choice(hero_id, slot, name)
            if dice.random() < 0.08:
                p["mx"], p["mz"] = dice.choice([-1.0, 0.0, 1.0, 0.37]), dice.choice([-1.0, 0.0, 1.0, 1.0, 0.61])
            p["yaw"] += dice.uniform(-0.09, 0.09)
            p["pitch"] = max(-1.2, min(1.2, p["pitch"] + dice.uniform(-0.03, 0.03)))
            if play and dice.random() < 0.5:        # with `play`: often turn to the nearest enemy and walk at it,
                me = heroes[hero_id]                # so that the teams meet and aimed abilities land on someone
                others = [h for h in world.heroes() if h.team != me.team and h.state.get("alive", True)]
                if others:
                    near = min(others, key=lambda h: (h.pos[0] - me.pos[0]) ** 2 + (h.pos[2] - me.pos[2]) ** 2)
                    p["yaw"], p["pitch"] = yaw_pitch_to(me.eye(), (near.pos[0], near.pos[1] + 1.0, near.pos[2]))
                    p["mx"], p["mz"] = 0.0, 1.0
            if dice.random() < 0.15:
                p["buttons"] = [b for b in BUTTONS if dice.random() < 0.3]
            packed = pack_input(p["mx"], p["mz"], p["yaw"], p["pitch"], p["buttons"])
            apply_packed(heroes[hero_id], packed)
            recorder.note_input(hero_id, packed)
        world.step()
        recorder.after_step()
    world.listeners.remove(count)
    record_players.seen = seen
    return recorder.save(folder)


def python_replay_trace(build, replay):
    pack = load_build(build)
    world, _ = create_world(pack, seed=replay.header["seed"])
    heroes = replay.heroes(world)
    yield from trace_tick(world)
    while world.tick < replay.ticks:
        replay.feed(world, heroes)
        world.step()
        if replay.check(world) is False:
            print(f"  note: Python itself drifted from its own recording at tick {world.tick}")
        yield from trace_tick(world)


def show_difference(py_line, rs_line):
    a, b = py_line.split(" "), rs_line.split(" ")
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            print(f"    field {i}:  python {x}")
            print(f"    {' ' * len(str(i))}         rust   {y}")
    if len(a) != len(b):
        print(f"    python has {len(a)} fields, rust has {len(b)}")


def compare(build, seed, seconds=None, replay_file=None):
    """Returns (ticks compared, lines compared), or raises SystemExit on a difference."""
    cmd = [str(KERNEL), "trace", "--build", str(build), "--seed", str(seed)]
    if seconds:
        cmd += ["--seconds", str(seconds)]
    if replay_file:
        cmd += ["--replay", str(replay_file)]
        source = python_replay_trace(build, Replay(replay_file))
    else:
        source = python_trace(build, seed, seconds)
    rust = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    tick, lines = 0, 0
    try:
        for py_line in source:
            rs_line = rust.stdout.readline().rstrip("\n")
            if py_line.startswith("T "):
                tick = int(py_line.split(" ")[1])
            if py_line != rs_line:
                print(f"  DIFFERENT at tick {tick}:")
                print(f"    python: {py_line[:200]}")
                print(f"    rust:   {rs_line[:200]}")
                if py_line[:1] == rs_line[:1]:
                    show_difference(py_line, rs_line)
                raise SystemExit(1)
            lines += 1
        extra = rust.stdout.readline()
        if extra:
            print(f"  DIFFERENT: the Rust kernel kept going after Python stopped at tick {tick}: {extra[:120]}")
            raise SystemExit(1)
    finally:
        rust.kill()
        rust.wait()
    return tick, lines


def compare_players(build, seed, tmp, play=None):
    """Record a match with made-up players in Python, then have both kernels replay it."""
    path = record_players(build, seed, Path(tmp) / f"replays_{Path(build).stem}_{seed}", play=play)
    replay = Replay(path)
    ticks, lines = compare(build, seed, replay_file=path)
    done = subprocess.run([str(KERNEL), "replay", str(path), "--build", str(build)], capture_output=True, text=True)
    if done.returncode != 0:
        print(f"  DIFFERENT: the Rust kernel's replay check failed:\n{done.stdout}{done.stderr}")
        raise SystemExit(1)
    changes = sum(len(v) for v in replay.inputs.values())
    seen = getattr(record_players, "seen", {})
    groups = {}                     # what came up, so a reader can see what the match covered
    for key, n in sorted(seen.items()):
        kind, _, name = key.partition(":")
        if name:
            groups.setdefault({"form_changed": "forms", "form_broken": "forms broken", "status": "statuses",
                               "made": "things made"}[kind], []).append(name)
        else:
            groups.setdefault("events", []).append(f"{n} {kind}")
    covered = "".join(f"\n      {kind}: {', '.join(names)}" for kind, names in groups.items()) if play else ""
    return ticks, lines, (f"{len(replay.players)} players, {changes} input changes, {len(replay.checks) + 1} checksums"
                          + covered)


def compare_map(build):
    """The loaders: every solid, spawn point and the bounds, as exact bit patterns."""
    m = load_build(build).map
    lines = [f"S {s['name']} at={v3(s['at'])} size={v3(s['size'])} yaw={bits(s['yaw'])}" for s in m["solids"]]
    for team, spots in m["spawns"].items():
        lines += [f"P {team} at={v3(sp['at'])} yaw={bits(sp.get('yaw', 0.0))}" for sp in spots]
    lines += [f"Z {z['name']} team={z['team'] or '-'} at={bits(z['at'][0])} {bits(z['at'][1])} radius={bits(z['radius'])}"
              for z in m.get("zones") or ()]
    (x0, z0), (x1, z1) = m["bounds"]["min"], m["bounds"]["max"]
    lines.append(f"B {bits(x0)} {bits(z0)} {bits(x1)} {bits(z1)}")
    done = subprocess.run([str(KERNEL), "map", "--build", str(build)], capture_output=True, text=True)
    rust = done.stdout.splitlines()
    for i, (a, b) in enumerate(zip(lines, rust)):
        if a != b:
            print(f"  DIFFERENT map, line {i + 1}:\n    python: {a}\n    rust:   {b}")
            raise SystemExit(1)
    if len(lines) != len(rust):
        print(f"  DIFFERENT map: python has {len(lines)} lines, rust has {len(rust)}  {done.stderr}")
        raise SystemExit(1)
    return len(m["solids"]), sum(len(v) for v in m["spawns"].values())


def variant(build, tmp, **changes):
    """A copy of a build file with some keys changed (e.g. another map)."""
    import yaml
    data = yaml.safe_load(Path(build).read_text(encoding="utf-8"))
    data["packs"] = str((Path(build).resolve().parent / data.get("packs", "../packs")).resolve())
    data.update(changes)
    path = Path(tmp) / ("_".join(str(v) if not isinstance(v, dict) else "changed" for v in changes.values()) + "_" + Path(build).name)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def cheap_ultimates(build, tmp, cost=150):
    """A copy of a build in which every ultimate costs next to nothing, so that
    a short round reaches every hero's ultimate (and every option for it)."""
    import yaml
    data = yaml.safe_load(Path(build).read_text(encoding="utf-8"))
    packs = (Path(build).resolve().parent / data.get("packs", "../packs")).resolve()
    tweaks = {}
    for hid in {h for ids in data["teams"].values() for h in ids}:
        hero = yaml.safe_load((packs / "heroes" / f"{hid}.yaml").read_text(encoding="utf-8"))
        tweaks[hid] = {"resources.ult_charge.max": cost}
        for name, ab in hero["abilities"].items():
            if "ult_charge" in (ab.get("cost") or {}):
                tweaks[hid][f"abilities.{name}.cost.ult_charge"] = cost
    return variant(build, tmp, tweaks=tweaks)


def short_rules(build, tmp, name, base, match):
    """A build whose ruleset is `base` with some match numbers changed, so that
    rules which normally take minutes to come into play (overtime, sudden
    death, the hard limit, a dropped flag going home) happen in a short round.
    Returns None where the pack folders cannot be linked into a temporary one."""
    import shutil
    import yaml
    data = yaml.safe_load(Path(build).read_text(encoding="utf-8"))
    real = (Path(build).resolve().parent / data.get("packs", "../packs")).resolve()
    root = Path(tmp) / f"packs_{name}"
    (root / "rulesets").mkdir(parents=True)
    try:
        for folder in real.iterdir():
            if folder.name != "rulesets":
                (root / folder.name).symlink_to(folder, target_is_directory=folder.is_dir())
    except OSError:
        return None
    for folder in (real / "rulesets").iterdir():
        shutil.copytree(folder, root / "rulesets" / folder.name)
    shutil.copytree(real / "rulesets" / base, root / "rulesets" / name)
    (root / "rulesets" / name / "ruleset.yaml").write_text(
        yaml.safe_dump({"id": name, "extends": base, "match": match}, sort_keys=False), encoding="utf-8")
    data.update(packs=str(root), ruleset=name)
    path = Path(tmp) / f"{name}_{Path(build).name}"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--build", default=str(ROOT / "config" / "builds" / "default.yaml"))
    p.add_argument("--seeds", type=int, nargs="*", default=[1, 2, 3])
    p.add_argument("--seconds", type=float, help="stop each round after this many seconds of game time")
    p.add_argument("--map", help="play on this map instead of the build's own")
    p.add_argument("--players", action="store_true", help="record a match with made-up players and replay it in both")
    p.add_argument("--play", help="with --players: these heroes (comma-separated ids) are played from the start")
    p.add_argument("--cheap-ultimates", action="store_true",
                   help="make every ultimate nearly free, so a short round uses them all")
    p.add_argument("--all", action="store_true", help="both builds, both maps, a build with tweaks, and players")
    args = p.parse_args()
    if not KERNEL.exists():
        print(f"The Rust kernel is not built yet ({KERNEL}).\n"
              f"  cargo build --release --manifest-path {HERE.parent / 'Cargo.toml'}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        if args.all:
            default, original = ROOT / "config" / "builds" / "default.yaml", ROOT / "config" / "builds" / "original.yaml"
            runs = [("team deathmatch (default build)", default), ("team deathmatch (original build)", original),
                    ("capture the flag", ROOT / "config" / "builds" / "ctf.yaml"), ("king of the hill", ROOT / "config" / "builds" / "koth.yaml"),
                    ("default build on the arena map", variant(default, tmp, map="arena")),
                    ("original build on the undercroft map", variant(original, tmp, map="undercroft")),
                    ("mirror match (the same six heroes on both teams)", variant(default, tmp, map="arena", teams={
                        "blue": ["bolt", "cinder", "vesper", "barkeep", "sir_block", "brute"],
                        "red": ["bolt", "cinder", "vesper", "barkeep", "sir_block", "brute"]})),
                    ("default build with tweaks", variant(default, tmp, tweaks={
                        "bolt": {"resources": {"health": {"max": 320}},
                                 "abilities.crossbow_bolt.cooldown": 0.3},
                        "ram": {"movement": {"walk_speed": 7.0}}}))]
            hill = short_rules(ROOT / "config" / "builds" / "koth.yaml", tmp, "hill_short", "hill",
                               {"fill_time": 2000.0, "soft_limit": 25, "firm_limit": 50, "hard_limit": 90, "round_time": 90})
            flag = short_rules(ROOT / "config" / "builds" / "ctf.yaml", tmp, "capture_short", "capture",
                               {"score_to_win": 50, "round_time": 150, "flag_return_time": 2.0, "flag_downtime": 3.0})
            if hill is not None and flag is not None:
                runs += [("king of the hill into overtime, sudden death and the hard limit", hill),
                         ("capture the flag with a flag that goes home quickly", flag)]
            # the dnd build: forms, options, seekers, flight and the rest. Bots alone do not reach
            # all of it, so it is also played by twelve made-up players with every ultimate cheap.
            dnd = ROOT / "config" / "builds" / "dnd.yaml"
            runs.append(("the dnd build", dnd))
        else:
            build = Path(args.build)
            build = cheap_ultimates(build, tmp) if args.cheap_ultimates else build
            runs = [(build.name, variant(build, tmp, map=args.map) if args.map else build)]
        total = 0
        for label, build in runs:
            solids, spawns = compare_map(build)
            print(f"  identical: {label}: the map as loaded ({solids} solids, {spawns} spawn points)")
        for label, build in ([] if args.players and not args.all else runs):
            for seed in args.seeds:
                ticks, lines = compare(build, seed, args.seconds)
                total += ticks
                print(f"  identical: {label}, seed {seed}: {ticks} ticks, {lines} lines of state")
        if args.players or args.all:
            play = args.play.split(",") if args.play else None
            for label, build in runs[:4]:
                for seed in args.seeds:
                    ticks, lines, what = compare_players(build, seed, tmp, play)
                    total += ticks
                    print(f"  identical: {label} with players, seed {seed}: {ticks} ticks, {lines} lines of state ({what})")
        if args.all:
            import yaml
            cheap = variant(cheap_ultimates(dnd, tmp), tmp, map="arena")      # open ground, so the teams meet
            everyone = [h for ids in yaml.safe_load(dnd.read_text(encoding="utf-8"))["teams"].values() for h in ids]
            for seed in args.seeds:
                ticks, lines, what = compare_players(cheap, seed, tmp, everyone)
                total += ticks
                print(f"  identical: the dnd build, every hero played, ultimates cheap, seed {seed}: "
                      f"{ticks} ticks, {lines} lines of state ({what})")
    print(f"The Rust kernel matched the Python kernel on every tick ({total} ticks in all).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
