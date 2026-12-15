"""Tests for hskernel, the Python module over the Rust kernel.

Run from the project folder, after installing the module (see ../README.md):

    python kernel-rs/python/tests/test_bindings.py

Whether the kernel still plays exactly as it did is a separate test:
src/tests/reference_test.py.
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

import numpy as np  # noqa: E402

import hskernel as hs  # noqa: E402

BUILD = ROOT / "config" / "builds" / "default.yaml"


def test_bots():
    pack = hs.load(BUILD)
    match = hs.Match(pack, seed=11)
    over = False
    while not over:
        over = match.step()
        assert over == match.over == (match.phase == "over")
    whole = hs.play(pack, seed=11)
    assert (whole["winner"], whole["scores"], whole["ticks"]) == (match.winner, match.scores, match.tick)
    assert match.winner in list(pack.teams) + [None] and sum(match.scores.values()) > 10
    print(f"bots ok: a whole match stepped through the module ({match.tick} ticks, {match.scores}), the same as play() gives")


def test_players(ticks=3600):
    """Every hero driven from outside by made-up players who walk at the nearest enemy and mash
    buttons. Input given one hero at a time and input given all at once must be the same match."""
    def play(all_at_once):
        match = hs.Match(hs.load(BUILD), seed=5, players="all")
        dice = random.Random(99)
        held = [{"mx": 0.0, "mz": 0.0, "yaw": h["yaw"], "pitch": 0.0, "buttons": []}
                for h in match.entities() if h["kind"] == "hero"]
        digest = []
        for tick in range(ticks):
            heroes = [h for h in match.entities() if h["kind"] == "hero"]
            for h, p in zip(heroes, held):
                if dice.random() < 0.1:
                    p["mx"], p["mz"] = dice.uniform(-1, 1), dice.uniform(0.2, 1)
                foes = [o for o in heroes if o["team"] != h["team"] and o["state"]["alive"]]
                if foes and dice.random() < 0.8:
                    foe = min(foes, key=lambda o: (o["pos"][0] - h["pos"][0]) ** 2 + (o["pos"][2] - h["pos"][2]) ** 2)
                    dx, dy, dz = (foe["pos"][0] - h["pos"][0], foe["pos"][1] - h["pos"][1] - 0.4, foe["pos"][2] - h["pos"][2])
                    p["yaw"] = math.atan2(dx, dz) + dice.uniform(-0.03, 0.03)
                    p["pitch"] = math.atan2(dy, math.hypot(dx, dz)) + dice.uniform(-0.02, 0.02)
                else:
                    p["yaw"] += dice.uniform(-0.1, 0.1)
                if dice.random() < 0.2:
                    p["buttons"] = [b for b in hs.BUTTONS if dice.random() < (0.7 if b == "primary" else 0.25)]
            if all_at_once:
                match.set_inputs(np.array([[p["mx"], p["mz"], p["yaw"], p["pitch"], hs.button_mask(p["buttons"])] for p in held]))
            else:
                for i, p in enumerate(held):
                    match.set_input(i, p["mx"], p["mz"], p["yaw"], p["pitch"], p["buttons"])
            match.step()
            if tick % 300 == 299:
                digest.append(match.trace())
        return digest, sum(r["deaths"] for r in match.stats())

    one, defeats = play(False)
    both, _ = play(True)
    assert one == both, "set_input and set_inputs should drive the same match"
    assert defeats > 5, "the made-up players should have fought"
    print(f"players ok: 12 heroes driven from Python for {ticks} ticks ({defeats} defeats), the same one at a time or all at once")


def test_drafted_teams():
    """Teams chosen at run time, from every hero file, with one hero on both sides."""
    teams = {"blue": ["bolt", "tagalong", "ram", "shooterman"], "red": ["bolt", "marrow", "sir_block", "lhopital"]}
    everything = hs.load(BUILD, all_heroes=True)
    assert len(everything.heroes) == 24 and everything.teams == hs.load(BUILD).teams
    drafted = everything.with_teams(teams)
    assert drafted.teams == teams
    match = hs.Match(drafted, seed=3)
    assert [h["hero"] for h in match.heroes] == teams["blue"] + teams["red"]
    match.step(3000)
    direct = hs.Match(hs.load(BUILD, teams=teams), seed=3)
    direct.step(3000)
    assert direct.trace() == match.trace(), "load(teams=...) and with_teams(...) should give the same match"
    assert sum(r["deaths"] for r in match.stats()) > 0
    print(f"draft ok: a 4v4 picked from {len(everything.heroes)} heroes, Bolt on both teams, the same match however the teams are given")


def test_modes():
    """Capture the flag and king of the hill: the objective a view is given is the match's own state."""
    for file, key in (("ctf.yaml", "flag"), ("koth.yaml", "hill")):
        pack = hs.load(ROOT / "config" / "builds" / file)
        match = hs.Match(pack, seed=4)
        assert pack.mode and pack.zones
        seen = set()
        for _ in range(4000):
            match.step()
            theirs, ours = match.match_state()[key], match.objective()[key]
            if key == "flag":
                number = None if theirs["carrier"] is None else [h["entity"] for h in match.heroes].index(theirs["carrier"])
                assert (ours["state"], ours["pos"], ours["carrier"], ours["timer"], ours["hold"]) == (
                    theirs["state"], tuple(theirs["pos"]), number, theirs["timer"], theirs["hold"])
                seen.add(ours["state"])
            else:
                assert (ours["owner"], ours["claimer"], ours["claim"], ours["meter"], ours["secure"], ours["stage"], ours["penalty"]) == (
                    theirs["owner"], theirs["claimer"], theirs["claim"], theirs["meter"], theirs["secure"], theirs["stage"], theirs["penalty"])
                seen.add(ours["owner"])
        assert len(seen) > 1, f"{file}: the objective never changed"
        print(f"mode ok: {pack.mode} for 4000 ticks, the objective matches the match state throughout (saw {sorted(map(str, seen))})")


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


def test_whole_match_as_data_and_scenes():
    """The Kernel API: entities and the match as plain data, playing by entity id, and scene tools only on a scene."""
    pack = hs.load(BUILD)
    match = hs.Match(pack, seed=2)
    heroes = [e for e in match.entities() if e["kind"] == "hero"]
    a = heroes[0]
    b = next(e for e in heroes if e["team"] != a["team"])
    assert len(heroes) == len(match.heroes) and len(match.entities(solids=True)) > 100
    assert a["state"]["alive"] and a["state"]["res"]["health"]["value"] > 0 and match.entity(10 ** 6) is None
    assert match.match_state()["phase"] == "warmup" and set(match.match_state()["scores"]) == set(pack.teams)
    match.patch(a["id"], ["controller"], "human")           # playing is always allowed
    match.patch(a["id"], ["input", "buttons"], ["primary", "jump"])
    match.patch(a["id"], ["input"], {"yaw": 1.25, "move_z": 1.0})
    assert match.entity(a["id"])["input"] == {"move_x": 0.0, "move_z": 1.0, "yaw": 1.25, "pitch": 0.0,
                                              "buttons": ["primary", "jump"]}
    for change in (lambda: match.patch(a["id"], ["pos"], (0.0, 0.0, 0.0)),
                   lambda: match.patch_match(["phase"], "playing"),
                   lambda: match.apply_effects(a["id"], b["id"], "[{damage: {amount: 10}}]"),
                   lambda: match.defeat(b["id"], a["id"]), lambda: match.end_round(None)):
        try:
            change()
        except RuntimeError as exc:
            assert "scene" in str(exc)
        else:
            raise AssertionError("a match that is not a scene was changed by hand")
    match.step(300)
    match.raw_events()

    scene = hs.Match(pack, seed=2, events=True, scene=match.export_scene())      # the same moment, now changeable
    assert scene.is_scene and not match.is_scene and scene.tick == match.tick
    scene.patch_match(["phase"], "playing")
    scene.patch(b["id"], ["state", "res", "health", "value"], 20.0)
    scene.patch(b["id"], ["state", "statuses"], {})
    scene.apply_effects(a["id"], b["id"], "[{damage: {amount: 50}}]")
    scene.advance()
    after = scene.entity(b["id"])
    assert not after["state"]["alive"], after["state"]["res"]["health"]
    assert scene.match_state()["scores"][a["team"]] == 1
    names = [e["name"] for e in scene.raw_events()]
    assert "effect_applied" in names and "defeated" in names, names
    assert match.entity(b["id"])["state"]["alive"], "the match it was exported from is untouched"
    print("  the whole match as data; five changes refused on a match, made on a scene exported from it")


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
    test_bots()
    test_players()
    test_drafted_teams()
    test_modes()
    test_observe()
    test_snapshot_restore_clone()
    test_threads()
    test_forms_and_options()
    test_whole_match_as_data_and_scenes()
    test_mistakes_are_explained()
    print("all hskernel tests passed")
