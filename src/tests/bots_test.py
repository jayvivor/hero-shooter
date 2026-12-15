"""The bot library: heroes played by state machines, from outside the kernel.

    python tests/bots_test.py

Checks the machine itself (ordered siblings, a default, held until pushed
out, woken by thresholds and not by the clock), the reading of hero files,
and then plays bot matches in each game mode and with all ten sub-roles to
see that they run and that each sub-role does what its chart says.
"""
import collections
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

import hskernel as hs                                               # noqa: E402

from heroshooter import replay as rp                                # noqa: E402
from heroshooter.bots import BotManager, kit, playbook              # noqa: E402
from heroshooter.bots.brain import Bot, Layer, State                # noqa: E402
from heroshooter.packs import create_world, load_build              # noqa: E402

BUILDS = ROOT / "config" / "builds"


def play(build, seed, seconds, subroles=None):
    """A bot match in the kernel with every hero played by the bot library.
    Returns (match, manager, {sub-role: Counter of ticks spent in each state})."""
    pack = load_build(BUILDS / build)
    match = hs.Match(hs.load(str(BUILDS / build)), seed=seed, events=True)
    manager = BotManager(match, pack, seed=seed, subroles=subroles)
    spent = collections.defaultdict(collections.Counter)
    for _ in range(int(seconds * 60)):
        playing = match.phase == "playing"
        inputs = manager.play()
        match.advance()
        if playing:
            assert set(inputs) == set(manager.bots), "every hero gets an input every tick"
            for b in manager.bots.values():
                assert b.state in b.states and b.states[b.state].act is not None, (b.hero, b.path)
                spent[b.subrole][b.state] += 1
        if match.over:
            break
    return match, manager, spent


def totals(match):
    stats = match.stats()
    return (sum(r["deaths"] for r in stats), sum(r["damage"] for r in stats), sum(r["healing"] for r in stats))


# ------------------------------------------------------------------ tests

def test_the_machine():
    """Siblings are checked in order, the last is the default, and a state with `stay` holds on."""
    class Me:
        hot = False
        cool = False
        hero = {"state": {"alive": True}}

    flags = Me()
    states = {
        "root": State("root", children=["alarm", "work", "rest"]),
        "alarm": State("alarm", act=lambda b: None, enter=lambda b: flags.hot),
        # entered when cool is set, and then kept until hot: held until pushed out
        "work": State("work", act=lambda b: None, enter=lambda b: flags.cool, stay=lambda b: True),
        "rest": State("rest", act=lambda b: None),
    }

    class View:
        now = 0.0
        heroes = {1: flags.hero}

    bot = Bot(1, "blue", {}, [Layer("test", states=states)], None)
    bot.look(View())
    bot.think()
    assert bot.path == ["rest"], "nothing holds: the default"
    flags.cool = True
    bot.think()
    assert bot.path == ["work"]
    flags.cool = False
    bot.think()
    assert bot.path == ["work"], "its own stay keeps it, though its entry condition is gone"
    flags.hot = True
    bot.think()
    assert bot.path == ["alarm"], "a sibling above it pushes it out"
    flags.hot = False
    bot.think()
    assert bot.path == ["rest"]
    return "ordered siblings, a default, and a state held until something above pushes it out"


def test_layers_cascade():
    """Generic, then role, then sub-role: later layers replace what earlier ones said."""
    def tree(role, sub):
        bot = Bot(1, "blue", {}, playbook.layers_for("nobody", role, sub), None)
        return bot
    generic = tree("none", "none")
    tank = tree("tank", "none")
    shield = tree("tank", "shield_tank")
    dive = tree("tank", "dive_tank")
    assert generic.states["hold"].children[-1] == "chip" and tank.states["hold"].children[-1] == "anchor"
    assert "peel" in tank.states["hold"].children and "peel" not in generic.states["hold"].children
    assert shield.places["hold"] == ("front_line", "us") and generic.places["hold"] == ("midline", "us")
    assert shield.states["shelter"] is not tank.states["shelter"], "the sub-role refined a state"
    assert dive.states["fight"].children == ["stall", "hold"], "a dive tank runs on cooldowns, not on push and pull"
    for sub in playbook.SUBROLES:
        role = "tank" if sub.endswith("tank") else "healer" if sub.endswith("healer") else "dps"
        bot = tree(role, sub)
        for name, s in bot.states.items():
            for child in s.children or ():
                assert child in bot.states, f"{sub}: {name} lists {child}, which is not a state"
    return f"a tank holds by anchoring, a shield tank stands at our front, all {len(playbook.SUBROLES)} sub-roles are whole"


def test_hero_files_are_read():
    seen = {}
    for build in ("default.yaml", "original.yaml", "dnd.yaml", "showcase.yaml"):
        pack = load_build(BUILDS / build)
        for key, hdef in pack.heroes.items():
            seen[key] = kit.read(hdef, key)
    assert len(seen) >= 40
    assert seen["sir_block"].subrole == "shield_tank" and "barrier" in seen["sir_block"].flags
    assert seen["vesper"].subrole == "main_healer" and seen["barkeep"].subrole == "hybrid_healer"
    assert seen["shiv"].subrole == "flank_dps" and seen["bolt"].subrole == "midrange_dps"
    assert all(k.subrole in playbook.SUBROLES for k in seen.values())
    subs = collections.Counter(k.subrole for key, k in seen.items() if "@" not in key)
    return "sub-roles guessed for every hero and form: " + ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in subs.most_common())


def test_woken_by_a_threshold_not_by_the_clock():
    """Drop a hero's health below its idea of low: it pulls at once. Mend it: it comes back."""
    pack = load_build(BUILDS / "default.yaml")
    world, _ = create_world(pack, seed=3, scene=True)
    manager = BotManager(world, seed=3)
    for _ in range(240):                            # through the warm-up and into the round
        manager.play()
        world.step()
    bolt = next(b for b in manager.bots.values() if b.hero == "bolt")
    hero = world.entities[bolt.id]
    hero.pos = (-32.0, 0.0, 3.0)                    # at home (a spawn point), nobody near
    manager.play()
    world.step()
    manager.pulse = 1e9                             # no pulses from here on: only events and thresholds
    for b in manager.bots.values():
        b.dirty = False
    before, thinks = bolt.path[:], bolt.thinks
    for _ in range(30):
        manager.play()
        world.step()
    assert bolt.thinks == thinks, "nothing happened to it, so it did not look at its tree"
    hero.state["res"]["health"]["value"] = 20.0
    manager.play()
    assert "pull" in bolt.path and bolt.thinks == thinks + 1, (before, bolt.path, bolt.thinks - thinks)
    world.step()
    hero.state["res"]["health"]["value"] = hero.state["res"]["health"]["max"]
    manager.play()
    assert "pull" not in bolt.path, bolt.path
    return f"{' > '.join(before)}, then low: {'pull'}, then mended: back out; no thinking in between"


def test_bot_matches_in_every_mode():
    out = []
    for build, seed in (("original.yaml", 2), ("koth.yaml", 3), ("ctf.yaml", 4), ("dnd.yaml", 5), ("showcase.yaml", 6)):
        match, manager, spent = play(build, seed, 75)
        deaths, damage, healing = totals(match)
        assert damage > 2000 and deaths >= 2, f"{build}: the bots did not fight ({deaths} deaths, {damage:.0f} damage)"
        states = collections.Counter()
        for row in spent.values():
            states.update(row)
        assert len(states) >= 8, f"{build}: only {sorted(states)}"
        thinks = sum(b.thinks for b in manager.bots.values()) / (len(manager.bots) * match.tick / 60.0)
        assert thinks < 20, f"{build}: bots read their trees {thinks:.0f} times a second each"
        out.append(f"{build.split('.')[0]} {deaths} deaths, {len(states)} states")
    match, manager, spent = play("koth.yaml", 3, 75)
    assert sum(match.match_state()["hill"]["meter"].values()) > 20, "nobody held the hill"
    return "; ".join(out) + "; a hill was held"


def test_all_ten_subroles():
    subs = {"bolt": "sniper_dps", "cinder": "flight_dps", "brute": "dive_tank", "sir_block": "shield_tank",
            "vesper": "main_healer", "barkeep": "hybrid_healer", "gravehook": "midrange_dps", "shiv": "flank_dps",
            "ram": "brawl_tank", "tombstone": "denial_tank", "marrow": "main_healer", "tagalong": "hybrid_healer"}
    match, manager, spent = play("default.yaml", 5, 120, subroles=subs)
    assert set(spent) == set(playbook.SUBROLES), sorted(set(playbook.SUBROLES) - set(spent))
    mark = {"shield_tank": "anchor", "brawl_tank": "brawl", "dive_tank": "harass", "denial_tank": "bunker",
            "flank_dps": "lurk", "midrange_dps": "chip", "sniper_dps": "snipe", "flight_dps": "zone",
            "main_healer": "healbot", "hybrid_healer": "chip"}
    for sub, state in mark.items():
        share = spent[sub][state] / sum(spent[sub].values())
        assert share > 0.03, f"{sub} spent {share:.0%} of its time in {state}: {spent[sub].most_common(5)}"
    used = set().union(*(set(row) for row in spent.values()))
    return f"each did its signature thing; {len(used)} of the vocabulary's states came up in two minutes"


def test_a_session_records_and_replays_the_bots():
    from heroshooter.net.server import Session
    pack = load_build(BUILDS / "default.yaml")
    session = Session(pack, seed=8)
    assert session.bots is not None, "a session uses the bot library by default"
    session.set_control("bolt", "Ada")              # a person takes one hero
    assert session.heroes["bolt"].id in session.bots.released
    for _ in range(900):
        session.step()
    session.set_control("bolt", None)               # and hands it back
    for _ in range(600):
        session.step()
    with tempfile.TemporaryDirectory() as tmp:
        replay = rp.Replay(session.recorder.save(tmp))
        assert replay.header["people"] == ["bolt"] and len(replay.players) == 12
        again, drifted = rp.run_headless(replay, pack)
        assert drifted is None, f"went differently from tick {drifted}"
    return f"25 seconds with a person on one hero for part of it: {replay.size} bytes, identical when replayed"


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            print(f"ok    {name[5:]:42} {fn()}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name[5:]:42} {exc}")
    print(f"\n{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
