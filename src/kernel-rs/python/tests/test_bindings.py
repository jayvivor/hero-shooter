"""Tests for hskernel, the Python module over the Rust kernel.

Run from the project folder, after installing the module (see ../README.md):

    python kernel-rs/python/tests/test_bindings.py

The first three tests step the Rust kernel (through hskernel) and the Python
kernel side by side and compare every tick as exact bit patterns: with bots,
with every hero driven from Python, and with drafted teams.
"""
import math
import random
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[2]
ROOT = HERE.parents[3]
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(HERE.parents[1] / "tools"))

import numpy as np  # noqa: E402

import hskernel as hs  # noqa: E402
from heroshooter.packs import create_world, load_build  # noqa: E402
from heroshooter.replay import take_control  # noqa: E402
from parity import trace_tick, variant  # noqa: E402

BUILD = ROOT / "config" / "builds" / "default.yaml"


def py_state(world):
    return "\n".join(trace_tick(world)) + "\n"


def same(match, world, what):
    a, b = py_state(world), match.trace()
    if a != b:
        for x, y in zip(a.splitlines(), b.splitlines()):
            if x != y:
                raise AssertionError(f"{what}: different at tick {world.tick}\n  python: {x[:160]}\n  rust:   {y[:160]}")
        raise AssertionError(f"{what}: different at tick {world.tick} (a different number of lines)")


def test_bots_match_python():
    world, _ = create_world(load_build(BUILD), seed=11)
    match = hs.Match(hs.load(BUILD), seed=11)
    same(match, world, "bots")
    while world.state["match"]["phase"] != "over":
        world.step()
        assert match.step() == (world.state["match"]["phase"] == "over")
        same(match, world, "bots")
    assert match.over and match.winner == world.state["match"]["winner"]
    assert match.scores == world.state["match"]["scores"]
    print(f"bots ok: {match.tick} ticks through the module, identical to the Python kernel every tick")


def test_players_match_python(ticks=3600):
    """Every hero driven from outside: the same made-up input goes to both kernels.
    The made-up players walk at the nearest enemy and mash buttons, so they fight."""
    world, _ = create_world(load_build(BUILD), seed=5)
    heroes = list(world.heroes())
    for h in heroes:
        take_control(h, "human")
    match = hs.Match(hs.load(BUILD), seed=5, players="all")
    dice = random.Random(99)
    held = [{"mx": 0.0, "mz": 0.0, "yaw": h.yaw, "pitch": 0.0, "buttons": []} for h in heroes]
    for tick in range(ticks):
        for h, p in zip(heroes, held):
            if dice.random() < 0.1:
                p["mx"], p["mz"] = dice.uniform(-1, 1), dice.uniform(0.2, 1)
            foes = [o for o in heroes if o.team != h.team and o.state["alive"]]
            if foes and dice.random() < 0.8:
                foe = min(foes, key=lambda o: (o.pos[0] - h.pos[0]) ** 2 + (o.pos[2] - h.pos[2]) ** 2)
                dx, dy, dz = foe.pos[0] - h.pos[0], foe.pos[1] - h.pos[1] - 0.4, foe.pos[2] - h.pos[2]
                p["yaw"] = math.atan2(dx, dz) + dice.uniform(-0.03, 0.03)
                p["pitch"] = math.atan2(dy, math.hypot(dx, dz)) + dice.uniform(-0.02, 0.02)
            else:
                p["yaw"] += dice.uniform(-0.1, 0.1)
            if dice.random() < 0.2:
                p["buttons"] = [b for b in hs.BUTTONS if dice.random() < (0.7 if b == "primary" else 0.25)]
        for h, p in zip(heroes, held):
            h.input.update(move_x=p["mx"], move_z=p["mz"], yaw=p["yaw"], pitch=p["pitch"], buttons=list(p["buttons"]))
        if tick % 2:                                 # one hero at a time...
            for i, p in enumerate(held):
                match.set_input(i, p["mx"], p["mz"], p["yaw"], p["pitch"], p["buttons"])
        else:                                        # ...or all at once
            match.set_inputs(np.array([[p["mx"], p["mz"], p["yaw"], p["pitch"], hs.button_mask(p["buttons"])] for p in held]))
        world.step()
        match.step()
        same(match, world, "players")
    defeats = sum(r["deaths"] for r in match.stats())
    assert defeats > 5, "the made-up players should have fought"
    print(f"players ok: 12 heroes driven from Python for {ticks} ticks ({defeats} defeats), identical to the Python kernel every tick")


def test_drafted_teams_match_python():
    """Teams chosen at run time, from every hero file, with one hero on both sides."""
    teams = {"blue": ["bolt", "tagalong", "ram", "shooterman"], "red": ["bolt", "marrow", "sir_block", "lhopital"]}
    everything = hs.load(BUILD, all_heroes=True)
    assert len(everything.heroes) == 24 and everything.teams == hs.load(BUILD).teams
    drafted = everything.with_teams(teams)
    assert drafted.teams == teams
    match = hs.Match(drafted, seed=3)
    assert [h["hero"] for h in match.heroes] == teams["blue"] + teams["red"]
    with tempfile.TemporaryDirectory() as tmp:
        world, _ = create_world(load_build(variant(BUILD, tmp, teams=teams)), seed=3)
        for _ in range(3000):
            world.step()
            match.step()
            same(match, world, "drafted teams")
    direct = hs.Match(hs.load(BUILD, teams=teams), seed=3)
    direct.step(3000)
    assert direct.trace() == match.trace(), "load(teams=...) and with_teams(...) should give the same match"
    print(f"draft ok: a 4v4 picked from {len(everything.heroes)} heroes, Bolt on both teams, identical to the Python kernel for 3000 ticks")


def test_modes_match_python():
    """Capture the flag and king of the hill: the same round, and the same objective, tick for tick."""
    for file, key in (("ctf.yaml", "flag"), ("koth.yaml", "hill")):
        build = ROOT / "config" / "builds" / file
        world, _ = create_world(load_build(build), seed=4)
        pack = hs.load(build)
        match = hs.Match(pack, seed=4)
        assert pack.mode == world.pack.ruleset_cfg["match"]["mode"] and len(pack.zones) == len(world.pack.map["zones"])
        seen = set()
        for _ in range(4000):
            world.step()
            match.step()
            same(match, world, file)
            theirs, ours = world.state["match"][key], match.objective()[key]
            if key == "flag":
                number = None if theirs["carrier"] is None else [h["entity"] for h in match.heroes].index(theirs["carrier"])
                assert (ours["state"], ours["pos"], ours["carrier"], ours["timer"], ours["hold"]) == (
                    theirs["state"], tuple(theirs["pos"]), number, theirs["timer"], theirs["hold"])
                seen.add(ours["state"])
            else:
                assert (ours["owner"], ours["claimer"], ours["claim"], ours["meter"], ours["secure"], ours["stage"], ours["penalty"]) == (
                    theirs["owner"], theirs["claimer"], theirs["claim"], theirs["meter"], theirs["secure"], theirs["stage"], theirs["penalty"])
                seen.add(ours["owner"])
        print(f"mode ok: {pack.mode} for 4000 ticks, identical to the Python kernel, objective included (saw {sorted(map(str, seen))})")


def test_observe():
    pack = hs.load(BUILD)
    match = hs.Match(pack, seed=2, events=True)
    match.step(1500)
    obs, cols = match.observe(), pack.hero_columns
    assert obs.shape == (12, len(cols)) and obs.dtype == np.float64
    assert np.frombuffer(match.state_bytes()).reshape(obs.shape).tolist() == obs.tolist()
    for i, info in enumerate(match.heroes):
        row, hero = dict(zip(cols, obs[i])), match.hero(i)
        assert (row["x"], row["y"], row["z"]) == hero["pos"] and row["yaw"] == hero["yaw"]
        assert (row["health"], row["health_max"]) == hero["resources"]["health"]
        assert bool(row["alive"]) == hero["alive"] and pack.heroes[int(row["hero"])]["id"] == info["hero"]
        assert row["team"] == info["team_index"] and row["player"] == 0
        for name, s in hero["statuses"].items():
            assert row[f"status_{name}"] == s["time"]
    vis = match.visibility()
    assert vis.shape == (12, 12) and all(vis[i, i] == 1 for i in range(12)) and vis[0, 7] == match.sees(0, 7)
    assert len(match.lidar(0, rays=8)) == 8 and all(0 <= d <= 30 for d in match.lidar(0, rays=8))
    events = match.events()
    defeats = [e for e in events if e["event"] == "defeated"]
    assert len(defeats) == sum(r["deaths"] for r in match.stats()) > 0
    assert all(e["target"] in range(12) for e in defeats) and match.events() == []
    print(f"observe ok: {obs.shape[0]} heroes x {obs.shape[1]} columns agree with the per-hero view; {len(events)} events, {len(defeats)} defeats")


def test_snapshot_restore_clone():
    match = hs.Match(hs.load(BUILD), seed=4)
    match.step(1800)
    snap, twin = match.snapshot(), match.clone()
    first = [(match.step(), match.trace())[1] for _ in range(600)]
    stats = match.stats()
    match.restore(snap)
    assert match.tick == snap.tick == 1800
    assert [(match.step(), match.trace())[1] for _ in range(600)] == first and match.stats() == stats
    assert [(twin.step(), twin.trace())[1] for _ in range(600)] == first
    print("snapshot ok: restored mid-fight and played the same 600 ticks again; a clone did too")


def test_threads():
    pack = hs.load(BUILD)
    seeds = list(range(1, 9))
    t0 = time.perf_counter()
    one = [hs.play(pack, seed=s) for s in seeds]
    t1 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        many = list(pool.map(lambda s: hs.play(pack, seed=s), seeds))
    t2 = time.perf_counter()
    assert one == many
    ticks = sum(r["ticks"] for r in one)
    print(f"threads ok: 8 matches ({ticks} ticks) one after another in {t1 - t0:.2f}s, on 4 threads in {t2 - t1:.2f}s, same results")


def test_forms_and_options():
    """The dnd build: forms are not heroes of their own, options can be prepared, and all sixteen buttons are there."""
    pack = hs.load(ROOT / "config" / "builds" / "dnd.yaml")
    ids = [h["id"] for h in pack.heroes]
    assert len(ids) == 12 and not any("@" in i for i in ids), ids
    druid = next(h for h in pack.heroes if h["id"] == "druid")
    assert "bear" in druid["forms"], druid["forms"]
    assert len(hs.BUTTONS) == 16 and hs.BUTTONS[:7] == ["primary", "secondary", "ability_1", "ability_2", "ultimate", "reload", "jump"]
    assert hs.button_mask(["primary", "jump"]) == 65 and hs.button_mask(["interact"]) == 1 << 15
    match = hs.Match(pack, seed=1, players="all")
    wizard = next(h["number"] for h in match.heroes if h["hero"] == "wizard")
    fighter = next(h["number"] for h in match.heroes if h["hero"] == "fighter")
    assert match.hero(fighter)["form"] == "greatsword", "the fighter starts with a weapon in hand"
    using = match.hero(wizard)["abilities"]
    wizard_def = next(h for h in pack.heroes if h["id"] == "wizard")
    other = next(a for a in wizard_def["abilities"] if a["option"] and a["slot"] == "primary" and a["key"] not in using)
    assert match.choose(wizard, "primary", other["key"]) and other["key"] in match.hero(wizard)["abilities"]
    assert not match.choose(wizard, "primary", "no_such_spell")
    column = pack.hero_columns.index("hero")
    before = match.observe()[:, column].copy()
    for i in range(len(match.heroes)):
        match.set_input(i, move_z=1.0, buttons=["melee", "ability_3", "secondary"])
    match.step(900)
    assert (match.observe()[:, column] == before).all(), "a hero in a form is still that hero"
    # training drafts from the heroes of the build's own ruleset: the dnd heroes do not join the standard roster
    standard = [h["id"] for h in hs.load(BUILD, all_heroes=True).heroes]
    assert "wizard" not in standard and "bolt" in standard and len(standard) == 24, standard
    print("forms ok: 12 dnd heroes with their forms, an option prepared, 16 buttons, and the standard roster is still 24 heroes")


def test_mistakes_are_explained():
    pack = hs.load(BUILD)
    match = hs.Match(pack, seed=1, players=[2])

    def refused(call, *words):
        try:
            call()
        except (ValueError, IndexError, RuntimeError) as exc:
            assert all(w in str(exc) for w in words), f"unhelpful message: {exc}"
            return
        raise AssertionError("that should have been refused")

    refused(lambda: match.set_input(0, move_z=1.0), "bot", "set_controller")
    refused(lambda: match.set_input(40), "hero 40")
    refused(lambda: match.set_input(2, move_x=float("nan")), "move_x")
    refused(lambda: match.set_input(2, buttons=["fire"]), "fire", "primary")
    refused(lambda: match.set_inputs(np.zeros((3, 5))), "12 rows")
    refused(lambda: match.events(), "events=True")
    refused(lambda: pack.with_teams({"blue": ["bolt"], "red": ["nobody"]}), "nobody")
    refused(lambda: pack.with_teams({"blue": ["bolt"], "green": ["shiv"]}), "green")
    refused(lambda: hs.load(ROOT / "config" / "builds" / "missing.yaml"), "missing.yaml")
    refused(lambda: hs.Match(pack, players="everyone"), "all")
    match.set_input(2, move_z=1.0, buttons=["primary"])
    match.set_controller(2, "bot")
    refused(lambda: match.set_input(2), "bot")
    print("mistakes ok: wrong hero numbers, bot-played heroes, bad numbers, unknown buttons, heroes and teams are refused with a reason")


if __name__ == "__main__":
    test_bots_match_python()
    test_players_match_python()
    test_drafted_teams_match_python()
    test_modes_match_python()
    test_observe()
    test_snapshot_restore_clone()
    test_threads()
    test_forms_and_options()
    test_mistakes_are_explained()
    print("all hskernel tests passed")
