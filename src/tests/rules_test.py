"""The rules a ruleset can switch on, one small scene each.

    python tests/rules_test.py

Layered health (armour, a recharging shield, bonus health that fades), statuses
that stop their holder and that break on damage (sleep, freeze), stealth,
team-up conditions and riding. The scenes use the showcase build: four small
heroes written to show how each rule is put in a hero or ruleset file.
"""
import json
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter import replay as rp                               # noqa: E402
from heroshooter.kernel import vec                                 # noqa: E402
from heroshooter.packs import create_world, load_build             # noqa: E402

BUILD = ROOT / "config" / "builds" / "showcase.yaml"
A = (-17.0, 0.0, 3.0)        # open ground on the arena map
B = (-17.0, 0.0, 13.0)       # ten metres further along +z
FAR = (17.0, 0.0, -13.0)     # a long way from both


def scene(seed=1):
    world, _ = create_world(load_build(BUILD), seed=seed, scene=True)
    world.state["match"]["phase"] = "playing"
    world.log = []
    world.listeners.append(lambda w, ev: w.log.append(ev))
    for i, h in enumerate(world.heroes()):
        h.controller = "none"
        h.pos = (-29.0 + i * 0.1, 0.0, -20.0 + i * 1.2)        # park everyone out of the way
        h.state["statuses"] = {}
    return world


def hero(world, def_id, team="blue"):
    """A hero by id, put on the team the scene wants it on."""
    h = next(h for h in world.heroes() if h.state["base_def"] == def_id)
    if h.team != team:
        h.team = team
    return h


def put(h, pos, look_at=None):
    h.pos = pos
    h.vel = (0.0, 0.0, 0.0)
    h.grounded = True
    if look_at is not None:
        aim(h, look_at)


def aim(h, target):
    y = target.pos[1] + target.body["height"] * 0.5
    yaw, pitch = vec.yaw_pitch_to(h.eye(), (target.pos[0], y, target.pos[2]))
    h.input["yaw"], h.input["pitch"] = yaw, pitch
    h.yaw, h.pitch = yaw, pitch


def press(world, h, slot, hold_ticks=1):
    h.input["buttons"] = [slot]
    for _ in range(hold_ticks):
        world.step()
    h.input["buttons"] = []
    world.step()


def run(world, seconds):
    for _ in range(int(round(seconds / world.dt))):
        world.step()


def pool(world, h, name="health"):
    return world.ruleset.resource(h, name)


def has(world, h, status):
    return world.ruleset.has_status(h, status)


def events(world, name, **match):
    return [e for e in world.log if e["name"] == name and all(e.get(k) == v for k, v in match.items())]


def near(a, b, slack=1e-6):
    return abs(a - b) <= slack


# ------------------------------------------------------------------ tests

def test_armour_takes_points_off_every_hit():
    w = scene()
    shooter, tank = hero(w, "hush", "red"), hero(w, "timber")
    put(tank, B)
    put(shooter, A, look_at=tank)
    press(w, shooter, "primary")                     # 40, less the 5 that armour blocks
    assert near(pool(w, tank, "armor"), 150 - 35) and pool(w, tank) == 400, (pool(w, tank, "armor"), pool(w, tank))
    tank.state["res"]["armor"]["value"] = 7.0        # nearly gone: it pays for 7 of the 35, the rest reaches health
    run(w, 0.6)
    press(w, shooter, "primary")
    assert pool(w, tank, "armor") == 0 and near(pool(w, tank), 400 - 40 * (1 - 7 / 35)), (pool(w, tank, "armor"), pool(w, tank))
    run(w, 0.6)
    press(w, shooter, "primary")                     # no armour left: the whole hit
    assert near(pool(w, tank), 400 - 32 - 40)
    return "5 off each hit while it lasts, a part-spent hit carries over in proportion, then full damage"


def test_shield_recharges_after_a_pause():
    w = scene()
    shooter, healer = hero(w, "hush", "red"), hero(w, "aegis")
    put(healer, B)
    put(shooter, A, look_at=healer)
    for _ in range(3):
        press(w, shooter, "primary")                 # 40 each: the shield holds 100
        run(w, 0.55)
    assert pool(w, healer, "shield") == 0 and near(pool(w, healer), 150 - 20), (pool(w, healer, "shield"), pool(w, healer))
    run(w, 2.0)
    assert pool(w, healer, "shield") == 0, "it waits three seconds from the last hit"
    run(w, 2.0)
    assert 15 < pool(w, healer, "shield") < 60, pool(w, healer, "shield")
    run(w, 5.0)
    assert pool(w, healer, "shield") == 100 and near(pool(w, healer), 130), "the shield refills; health does not"
    return "takes the damage first, refills by itself, and health under it stays hurt"


def test_bonus_health_is_spent_first_and_fades():
    w = scene()
    healer, tank, shooter = hero(w, "aegis"), hero(w, "timber"), hero(w, "hush", "red")
    put(tank, B)
    put(healer, (A[0] + 3.0, 0.0, A[2]), look_at=tank)
    put(shooter, A, look_at=tank)
    assert pool(w, tank, "overhealth") == 0, "every hero has the pool, empty"
    press(w, healer, "ability_2")                    # Ward: +100
    assert pool(w, tank, "overhealth") == 100
    press(w, shooter, "primary")
    assert near(pool(w, tank, "overhealth"), 60) and pool(w, tank, "armor") == 150 and pool(w, tank) == 400
    run(w, 2.0)
    assert near(pool(w, tank, "overhealth"), 60), "it holds for three seconds after it last changed"
    run(w, 3.0)
    assert 20 < pool(w, tank, "overhealth") < 45, pool(w, tank, "overhealth")
    run(w, 4.0)
    assert pool(w, tank, "overhealth") == 0
    tank.state["res"]["health"]["value"] = 100.0
    aim(healer, tank)
    press(w, healer, "primary", hold_ticks=30)       # healing mends health only
    assert pool(w, tank) > 100 and pool(w, tank, "overhealth") == 0 and pool(w, tank, "armor") == 150
    return "in front of armour and health, no reduction, gone nine seconds later; healing does not bring it back"


def test_sleep_stops_a_hero_until_it_is_hurt():
    w = scene()
    hush, victim, friend = hero(w, "hush"), hero(w, "nib", "red"), hero(w, "aegis")
    put(victim, B)
    put(hush, A, look_at=victim)
    press(w, hush, "ability_1")
    assert has(w, victim, "asleep")
    where = victim.pos
    victim.input["move_z"] = 1.0
    victim.input["buttons"] = ["primary"]
    run(w, 1.0)
    assert vec.dist(victim.pos, where) < 0.05 and not events(w, "ability_used", hero=victim.id), "asleep: no moving, no acting"
    put(friend, (A[0] + 2.0, 0.0, A[2]), look_at=victim)
    press(w, friend, "primary")                      # 15 damage wakes it
    assert not has(w, victim, "asleep")
    run(w, 0.5)
    assert vec.dist(victim.pos, where) > 1.0 and events(w, "ability_used", hero=victim.id), "awake again"
    return "no moving or acting for up to four seconds; the first damage ends it"


def test_freeze_does_not_break_on_damage():
    w = scene()
    healer, victim = hero(w, "aegis"), hero(w, "nib", "red")
    put(victim, B)
    put(healer, A, look_at=victim)
    press(w, healer, "ability_1")
    assert has(w, victim, "frozen")
    press(w, healer, "primary", hold_ticks=20)
    assert pool(w, victim) < 175 and has(w, victim, "frozen"), "hurt, and still frozen"
    run(w, 1.5)
    assert not has(w, victim, "frozen")
    return "the same stop, but damage leaves it in place and it runs its 1.5 seconds"


def test_stealth_hides_until_close_or_broken():
    w = scene()
    hush, foe = hero(w, "hush"), hero(w, "nib", "red")
    put(hush, A)
    put(foe, B, look_at=hush)
    press(w, hush, "ability_2")
    run(w, 0.1)
    cloak = next(e for e in w.things() if e.name == "cloak")
    assert cloak.attached_to == hush.id and cloak.visible_to == ["allies"]
    assert hush.id in w.ruleset.hidden_from(w, "red") and hush.id not in w.ruleset.hidden_from(w, "blue")
    put(hush, (A[0] + 4.0, 0.0, A[2]))               # the cloak goes with Hush
    run(w, 0.2)
    assert hush.id in w.ruleset.hidden_from(w, "red")
    put(foe, (hush.pos[0], 0.0, hush.pos[2] + 3.0))  # within four metres: seen through
    run(w, 0.1)
    assert hush.id not in w.ruleset.hidden_from(w, "red")
    put(foe, B)
    run(w, 0.1)
    assert hush.id in w.ruleset.hidden_from(w, "red")
    press(w, hush, "primary")                        # acting ends it
    assert not any(e.name == "cloak" for e in w.things()) and hush.id not in w.ruleset.hidden_from(w, "red")
    run(w, 10.0)
    press(w, hush, "ability_2")
    run(w, 0.1)
    assert any(e.name == "cloak" for e in w.things())
    aim(foe, hush)
    press(w, foe, "primary")                         # so does being hurt
    assert pool(w, hush) < 200 and not any(e.name == "cloak" for e in w.things())
    return "hidden from the other team while cloaked, seen within 4 m, and uncloaked by acting or by damage"


def test_a_cloak_is_not_shown_to_the_other_team():
    from heroshooter.net.server import Session
    session = Session(load_build(BUILD), seed=2, record=False, scene=True)
    w = session.world
    w.state["match"]["phase"] = "playing"
    for h in w.heroes():
        h.controller = "none"
        h.pos = (-29.0, 0.0, -20.0 + h.id % 20)
    hush, ally, foe = hero(w, "hush"), hero(w, "aegis"), hero(w, "nib", "red")
    put(hush, A)
    put(ally, (A[0] + 3.0, 0.0, A[2]))
    put(foe, B)
    for name, h in (("hush", hush), ("ally", ally), ("foe", foe)):
        session.add_viewer(name).hero = h            # a view on that hero
    hush.input["buttons"] = ["ability_2"]
    session.step()
    hush.input["buttons"] = []
    for _ in range(6):
        session.step()
    told = {k: json.loads(v) for k, v in session.states(include_board=False).items()}
    cloak = next(e for e in w.things() if e.name == "cloak").id
    seen = {k: ({h["id"] for h in m["heroes"]}, {t["id"] for t in m["things"]}) for k, m in told.items()}
    assert hush.id in seen["ally"][0] and cloak in seen["ally"][1], "its own team sees Hush and the cloak"
    assert hush.id not in seen["foe"][0] and cloak not in seen["foe"][1], "the other team is told about neither"
    return "its own team's views get Hush and the cloak; the other team's get neither"


def test_team_up_conditions():
    w = scene()
    nib, timber, foe = hero(w, "nib"), hero(w, "timber"), hero(w, "aegis", "red")
    put(foe, B)
    put(nib, A, look_at=foe)
    put(timber, FAR)
    press(w, nib, "ability_2")                       # Acorn Bomb: needs Timber on the team, anywhere
    assert events(w, "ray", hero=nib.id) and pool(w, foe, "shield") == 30
    timber.state["res"]["health"]["value"] = 200.0
    run(w, 2.1)
    assert pool(w, timber) == 200, "Deep Roots needs Nib within eight metres"
    put(timber, (A[0] + 5.0, 0.0, A[2]))
    run(w, 2.1)
    assert pool(w, timber) == 220, pool(w, timber)

    w = scene()
    nib, foe = hero(w, "nib"), hero(w, "aegis", "red")
    hero(w, "timber").team = "red"                   # now nobody on blue is Timber
    put(foe, B)
    put(nib, A, look_at=foe)
    press(w, nib, "ability_2")
    assert not events(w, "ray", hero=nib.id) and pool(w, foe, "shield") == 100
    return "an ability that needs a named ally on the team, and a passive that needs that ally close by"


def test_riding():
    w = scene()
    nib, timber, foe = hero(w, "nib"), hero(w, "timber"), hero(w, "aegis", "red")
    put(timber, A)
    put(nib, (A[0], 0.0, A[2] - 3.0), look_at=timber)
    put(foe, B)
    aim(timber, foe)
    press(w, nib, "ability_1")                       # Hop On
    assert nib.state.get("riding") == timber.id and events(w, "mounted", hero=nib.id, carrier=timber.id)
    assert has(w, nib, "damage_resist"), "the ride holds a status on the rider"
    timber.input["move_z"] = 1.0
    nib.input["move_x"] = 1.0                        # a rider's own walking does nothing
    run(w, 1.0)
    timber.input["move_z"] = 0.0
    nib.input["move_x"] = 0.0
    assert timber.pos[2] > A[2] + 3.0, "the carrier walks as usual"
    assert vec.dist(nib.pos, (timber.pos[0], timber.pos[1] + 2.3, timber.pos[2])) < 1e-6, (nib.pos, timber.pos)
    aim(nib, foe)                                    # a rider aims and shoots for itself
    press(w, nib, "primary")
    assert near(pool(w, foe, "shield"), 100 - 30), "from a carrier's shoulders Pea Shooter does 30, not 20"
    aim(foe, nib)                                    # and is hit on its own shapes
    w.apply_effects(foe, nib, [{"damage": {"amount": 50}}])
    w.step()
    assert near(pool(w, nib), 175 - 50 * 0.7), pool(w, nib)
    press(w, nib, "jump")                            # jump to get off
    assert nib.state.get("riding") is None and events(w, "dismounted", hero=nib.id)
    run(w, 1.5)
    assert nib.pos[1] < 0.01 and not has(w, nib, "damage_resist"), "back on the ground, on its own"

    run(w, 5.0)
    aim(nib, timber)
    put(nib, (timber.pos[0], 0.0, timber.pos[2] - 3.0), look_at=timber)
    press(w, nib, "ability_1")
    assert nib.state.get("riding") == timber.id
    press(w, timber, "ability_2")                    # Shake Off: only a carrier can
    assert nib.state.get("riding") is None
    run(w, 6.0)
    put(nib, (timber.pos[0], 0.0, timber.pos[2] - 3.0), look_at=timber)
    press(w, nib, "ability_1")
    assert nib.state.get("riding") == timber.id
    w.ruleset.declare_defeat(w, timber, foe.id, None)
    run(w, 0.2)
    assert nib.state.get("riding") is None and nib.state["alive"], "a rider outlives its carrier"
    return "carried, still aiming and shooting, hit on its own body; off by jumping, by the carrier, or when it falls"


def test_bots_play_it_and_it_replays():
    pack = load_build(BUILD)
    world, _ = create_world(pack, seed=4)
    rec = rp.Recorder(pack, 4, world)
    while world.tick < 3600:
        world.step()
        rec.after_step()
    with tempfile.TemporaryDirectory() as tmp:
        replay = rp.Replay(rec.save(tmp))
        again, drifted = rp.run_headless(replay, pack)
        assert drifted is None, f"went differently from tick {drifted}"
    scores = dict(world.state["match"]["scores"])
    return f"a minute of bots, two against two, identical when replayed (scores {scores})"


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
