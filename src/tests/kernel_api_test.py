"""The Kernel API's rules about who may change a match.

    python tests/kernel_api_test.py

A match can be played (inputs, who controls whom, which option a slot uses)
by anyone. Changing it by hand needs a scene, a scene cannot be recorded, and
any moment of any match, a replay being played back included, can be exported
as a scene to carry on from.
"""
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter import replay as rp                              # noqa: E402
from heroshooter.compat import SceneError                         # noqa: E402
from heroshooter.packs import create_world, load_build            # noqa: E402

BUILD = ROOT / "config" / "builds" / "original.yaml"


def refused(fn):
    try:
        fn()
    except SceneError:
        return True
    return False


def test_a_match_can_be_played_but_not_changed():
    pack = load_build(BUILD)
    w, _ = create_world(pack, seed=1)
    h, other = w.heroes()[0], w.heroes()[1]
    assert not w.scene
    h.controller = "human"                       # playing: always allowed
    h.input["move_z"] = 1.0
    h.input["buttons"] = ["jump"]
    h.input = {"move_x": 0.0, "move_z": 1.0, "yaw": 0.5, "pitch": 0.0, "buttons": []}
    w.step()
    assert h.controller == "human" and h.input["yaw"] == 0.5
    assert refused(lambda: setattr(h, "pos", (0.0, 0.0, 0.0)))
    assert refused(lambda: w.ruleset.pool(h, "health").__setitem__("value", 1.0))
    assert refused(lambda: h.state.__setitem__("statuses", {}))
    assert refused(lambda: w.state["match"].__setitem__("phase", "playing"))
    assert refused(lambda: w.ruleset.declare_defeat(w, h, other.id, None))
    assert refused(lambda: w.ruleset.end_round(w, "blue"))
    assert refused(lambda: w.apply_effects(other, h, [{"damage": {"amount": 10}}]))
    return "inputs and control are accepted, every change by hand is refused"


def test_a_scene_can_be_changed_but_not_recorded():
    pack = load_build(BUILD)
    w, _ = create_world(pack, seed=1, scene=True)
    assert w.scene
    w.state["match"]["phase"] = "playing"
    a = next(h for h in w.heroes() if h.team == "blue")
    b = next(h for h in w.heroes() if h.team == "red")
    for h in w.heroes():
        h.controller = "none"
    a.pos, b.pos = (-17.0, 0.0, 3.0), (-17.0, 0.0, 13.0)
    before = w.ruleset.resource(b, "health")
    w.apply_effects(a, b, [{"damage": {"amount": 30}}])
    w.step()
    assert w.ruleset.resource(b, "health") == before - 30, w.ruleset.resource(b, "health")
    w.ruleset.pool(b, "health")["value"] = 5.0
    w.apply_effects(a, b, [{"damage": {"amount": 30}}])
    w.step()
    assert not b.state["alive"] and w.state["match"]["scores"]["blue"] == 1
    try:
        rp.Recorder(pack, 1, w)
    except rp.ReplayError:
        pass
    else:
        raise AssertionError("a scene must not be recordable")
    return "moved heroes, applied effects, scored a defeat; the recorder refused it"


def test_any_tick_of_a_replay_can_become_a_scene():
    pack = load_build(BUILD)
    w, _ = create_world(pack, seed=5)
    rec = rp.Recorder(pack, 5, w)
    hero = w.heroes()[0]
    rp.take_control(hero, "human")
    rec.note_control(hero.state["base_def"], "human")
    while w.tick < 900:
        packed = rp.pack_input(0.0, 1.0, 0.01 * w.tick, 0.0, ["primary"] if w.tick % 40 < 20 else [])
        rp.apply_packed(hero, packed)
        rec.note_input(hero.state["base_def"], packed)
        w.step()
        rec.after_step()
    with tempfile.TemporaryDirectory() as tmp:
        replay = rp.Replay(rec.save(tmp))
        played, _ = create_world(pack, seed=replay.header["seed"])           # play it back half way
        names = replay.heroes(played)
        while played.tick < 450:
            replay.feed(played, names)
            played.step()
        moment = played.export_scene()

        def carry_on(change):
            s, _ = create_world(pack, seed=replay.header["seed"], scene=moment)
            assert s.scene and s.tick == 450
            heroes = replay.heroes(s)
            if change:
                victim = next(h for h in s.heroes() if h.team != hero.team)
                s.ruleset.pool(victim, "health")["value"] = 1.0             # a different scenario from here on
            while s.tick < 900:
                replay.feed(s, heroes)
                s.step()
            return rp.checksum(s)

        assert carry_on(False) == replay.header["final"], "an unchanged scene must go the way the replay did"
        assert carry_on(True) != replay.header["final"], "a changed scene should go another way"
        assert not played.scene and refused(lambda: setattr(played.heroes()[0], "pos", (0.0, 0.0, 0.0)))
    return "exported at tick 450: untouched it ends as recorded, changed it ends differently"


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, fn in tests:
        print(f"ok    {name[5:]:46} {fn()}")
    print(f"\n{len(tests)} of {len(tests)} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
