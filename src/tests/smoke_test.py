"""Smoke tests: one small scripted scene per mechanic.

    python tests/smoke_test.py

Each test builds a fresh world from the default build, switches the bots off,
puts two or three heroes in open ground and presses a button.
"""
import copy
import math
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter.check import check_hero                       # noqa: E402
from heroshooter.kernel import vec                             # noqa: E402
from heroshooter.packs import apply_tweaks, create_world, load_build, load_yaml   # noqa: E402

BUILD = ROOT / "config" / "builds" / "original.yaml"
A = (-17.0, 0.0, 3.0)        # open ground on the blue side
B = (-17.0, 0.0, 13.0)       # ten metres further along +z


def scene(seed=1, bots=False):
    pack = load_build(BUILD)
    world, _ = create_world(pack, seed=seed, scene=True)
    world.state["match"]["phase"] = "playing"
    world.log = []
    world.listeners.append(lambda w, ev: w.log.append(ev))
    if not bots:
        for i, h in enumerate(world.heroes()):
            h.controller = "none"
            h.pos = (-29.0 + i * 0.1, 0.0, -20.0 + i * 1.2)   # park everyone out of the way
            h.state["statuses"] = {}
    return world


def hero(world, def_id):
    return next(h for h in world.heroes() if h.def_key == def_id)


def put(h, pos, look_at=None, at_height=None):
    h.pos = pos
    h.vel = (0.0, 0.0, 0.0)
    h.grounded = True
    if look_at is not None:
        aim(h, look_at, at_height)


def aim(h, target, at_height=None):
    y = target.pos[1] + (target.body["height"] * 0.5 if at_height is None else at_height)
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


def hp(world, h, pool="health"):
    return world.ruleset.resource(h, pool)


def events(world, name, **match):
    return [e for e in world.log if e["name"] == name and all(e.get(k) == v for k, v in match.items())]


# ---------------------------------------------------------------- the tests

def test_ray_body_and_crit():
    w = scene()
    s, t = hero(w, "shooterman"), hero(w, "arso")
    put(t, B)
    put(s, A, look_at=t)                       # chest height: a body hit
    press(w, s, "primary")
    assert hp(w, t) == 225 - 45, hp(w, t)
    run(w, 0.7)
    aim(s, t, at_height=1.65)                  # head height: the head shape is tagged critical
    press(w, s, "primary")
    assert hp(w, t) == 225 - 45 - 90, hp(w, t)
    assert hp(w, s, "ammo") == 6
    assert hp(w, s, "ult_charge") >= 135       # charge from damage dealt


def test_friendly_fire_is_cancelled():
    w = scene()
    s, ally = hero(w, "shooterman"), hero(w, "the_glove")
    put(ally, B)
    put(s, A, look_at=ally)
    press(w, s, "primary")
    assert hp(w, ally) == 250                  # the ray only affects enemies


def test_falloff():
    w = scene()
    m, t = hero(w, "mr_wright"), hero(w, "shooterman")
    put(t, (2.0, 0.0, 17.5))
    put(m, (-28.0, 0.0, 17.5), look_at=t)      # thirty metres: halfway down the falloff
    press(w, m, "primary")
    distance = 30.0 - 0.38                     # the shot stops at the surface of the body shape
    expected = 35 * (1.0 - 0.5 * (distance - 20.0) / 20.0)
    assert abs((200 - hp(w, t)) - expected) < 0.05, hp(w, t)


def test_lobbed_projectile_explodes_and_pushes():
    w = scene()
    s, t = hero(w, "shooterman"), hero(w, "arso")
    put(t, B)
    put(s, A, look_at=t, at_height=0.0)
    s.input["pitch"] = 0.03                    # nearly level: from eye height it lands about ten metres out
    press(w, s, "ability_1")
    run(w, 1.5)
    assert events(w, "burst", hero=s.id), "the shell never went off"
    assert hp(w, t) == 225 - 60, hp(w, t)
    assert t.pos[2] > B[2] + 0.3, "the blast should have pushed the target away"


def test_status_burning_and_cleanse():
    w = scene()
    a, t, healer = hero(w, "arso"), hero(w, "shooterman"), hero(w, "lhopital")
    put(t, (A[0], 0.0, A[2] + 5.0))
    put(healer, (A[0] + 2.0, 0.0, A[2] + 5.0))
    put(a, A, look_at=t)
    press(w, a, "primary", hold_ticks=2)
    assert w.ruleset.has_status(t, "burning")
    after_hit = hp(w, t)
    run(w, 1.0)
    assert hp(w, t) < after_hit, "burning should keep hurting"
    press(w, healer, "ability_2")              # Crash Cart removes burning and heals
    assert not w.ruleset.has_status(t, "burning")
    assert hp(w, t) > after_hit - 20


def test_heal_ray_and_zone():
    w = scene()
    l, n, t = hero(w, "lhopital"), hero(w, "necrotica"), hero(w, "the_glove")
    put(t, B)
    w.ruleset.pool(t, "health")["value"] = 50.0
    put(l, A, look_at=t)
    press(w, l, "ability_1")                   # Stat Dose
    assert hp(w, t) == 200, hp(w, t)
    w.ruleset.pool(t, "health")["value"] = 50.0
    put(n, (A[0] + 1.0, 0.0, A[2]), look_at=t, at_height=0.0)
    press(w, n, "ability_1")                   # Grave Bloom at the target's feet
    run(w, 3.2)
    assert hp(w, t) == 50 + 60, hp(w, t)       # three ticks of +20


def test_custom_pool():
    w = scene()
    n, t, ally = hero(w, "necrotica"), hero(w, "arso"), hero(w, "the_glove")
    put(t, B)
    put(n, A, look_at=t)
    assert hp(w, n, "essence") == 0
    press(w, n, "primary", hold_ticks=30)      # Siphon fills the hero-only pool
    filled = hp(w, n, "essence")
    assert filled >= 8, filled
    put(ally, (A[0] - 2.0, 0.0, A[2] + 6.0))
    w.ruleset.pool(ally, "health")["value"] = 100.0
    aim(n, ally)
    press(w, n, "secondary", hold_ticks=13)    # Mend spends it
    assert hp(w, n, "essence") < filled
    assert hp(w, ally) > 100


def test_barrier_absorbs_into_owner_pool():
    w = scene()
    b, s = hero(w, "body_block"), hero(w, "arso")
    put(b, B)
    put(s, A, look_at=b)
    aim(b, s)
    b.input["buttons"] = ["secondary"]         # hold the barrier up
    run(w, 0.2)
    s.input["buttons"] = ["primary"]
    s.pos = (A[0], 0.0, A[2] + 4.0)            # close enough for the flamethrower
    aim(s, b)
    run(w, 0.5)
    assert hp(w, b) == 500, "the barrier should have taken the hits, even from a piercing flame"
    assert hp(w, b, "barrier") < 900
    b.input["buttons"] = []
    run(w, 0.3)
    assert hp(w, b) < 500, "with the barrier down the flames reach him"


def test_ice_wall_is_solid_and_destructible():
    w = scene()
    c, s, friend = hero(w, "cold_shoulder"), hero(w, "mr_wright"), hero(w, "shooterman")
    put(s, B)
    put(c, A, look_at=s, at_height=0.0)
    aim(s, c)
    c.input["pitch"] = -0.3                    # aim at the ground about five metres ahead
    press(w, c, "ability_2")
    wall = next(e for e in w.things() if e.name == "ice_wall")
    press(w, s, "primary")
    assert hp(w, c) == 550, "the wall should block the shot"
    assert w.ruleset.resource(wall, "health") == 600 - 35, "an enemy shot damages the wall"
    put(friend, (A[0] + 1.0, 0.0, A[2]), look_at=s)
    press(w, friend, "primary")
    assert hp(w, s) == 225, "the wall blocks its own team's shots too"
    assert w.ruleset.resource(wall, "health") == 600 - 35, "but they do not damage it"
    s.input["move_z"] = 1.0
    run(w, 3.0)
    assert s.pos[2] > wall.pos[2] + 0.5, "an enemy should not walk through the wall"
    s.input["move_z"] = 0.0


def test_pull_and_push():
    w = scene()
    m, t = hero(w, "mr_wright"), hero(w, "shooterman")
    put(t, B)
    put(m, A, look_at=t)
    press(w, m, "ability_1")                   # Come Here: a hook that pulls
    run(w, 1.2)
    assert vec.dist(m.pos, t.pos) < 3.5, vec.dist(m.pos, t.pos)
    aim(m, t)
    before = vec.dist(m.pos, t.pos)
    press(w, m, "ability_2")                   # Off You Go: a shove
    run(w, 1.0)
    assert vec.dist(m.pos, t.pos) > before + 3.0


def test_mass_and_unstoppable():
    w = scene()
    m, heavy = hero(w, "mr_wright"), hero(w, "cold_shoulder")
    put(heavy, (A[0], 0.0, A[2] + 2.0))
    put(m, A, look_at=heavy)
    press(w, m, "ability_2")
    run(w, 1.0)
    light_case = 16.0 * LAUNCH_DISTANCE_FACTOR
    moved = heavy.pos[2] - (A[2] + 2.0)
    assert 0.3 < moved < light_case, moved      # a heavy hero is pushed less
    run(w, 7.0)                                # wait out the shove's cooldown
    put(heavy, (A[0], 0.0, A[2] + 2.0))
    aim(m, heavy)
    press(w, heavy, "ability_1")               # Dig In: unstoppable
    press(w, m, "ability_2")
    run(w, 0.5)
    assert abs(heavy.pos[2] - (A[2] + 2.0)) < 0.05, "an unstoppable hero ignores the shove"


LAUNCH_DISTANCE_FACTOR = 0.6   # rough: metres travelled per m/s of push for an 80 kg hero


def test_script_hook_lifesteal():
    w = scene()
    b, t = hero(w, "beefy_boi"), hero(w, "shooterman")
    put(t, (A[0], 0.0, A[2] + 3.0))
    put(b, A, look_at=t)
    w.ruleset.pool(b, "health")["value"] = 300.0
    press(w, b, "primary")
    dealt = 200 - hp(w, t)
    assert dealt > 0
    assert abs(hp(w, b) - (300 + 0.2 * dealt)) < 1e-6, hp(w, b)


def test_defeat_score_and_respawn():
    w = scene()
    s, t = hero(w, "shooterman"), hero(w, "vell_crow")
    put(t, B)
    put(s, A, look_at=t, at_height=1.55)
    w.ruleset.pool(t, "health")["value"] = 30.0
    press(w, s, "primary")
    assert not t.state["alive"]
    assert w.state["match"]["scores"] == {"blue": 1, "red": 0}
    assert events(w, "defeated", target=t.id, instigator=s.id)
    run(w, 5.2)
    assert t.state["alive"] and hp(w, t) == 175
    assert w.ruleset.has_status(t, "invulnerable"), "spawn protection"


def test_team_filtered_solid():
    w = scene()
    b, friend, foe = hero(w, "bouncer"), hero(w, "arso"), hero(w, "shooterman")
    put(b, A)
    b.input["yaw"], b.input["pitch"] = 0.0, -0.35          # look at the ground a few metres ahead (+z)
    press(w, b, "ability_2")                              # Velvet Rope
    rope = next(e for e in w.things() if e.name == "velvet_rope")
    put(friend, (A[0] - 2.0, 0.0, A[2]))
    put(foe, (A[0] + 2.0, 0.0, A[2]))
    walk(w, friend, 0.0, 2.0)
    assert friend.pos[2] > rope.pos[2] + 1.0, "allies walk through the rope"
    put(foe, (A[0] + 2.0, 0.0, A[2]))
    walk(w, foe, 0.0, 2.0)
    assert foe.pos[2] < rope.pos[2], "enemies are stopped by it"


def test_attached_entity_and_pull_to_ally():
    w = scene()
    v, ally = hero(w, "vell_crow"), hero(w, "arso")
    put(ally, B)
    w.ruleset.pool(ally, "health")["value"] = 100.0
    put(v, A, look_at=ally)
    press(w, v, "ability_1")                              # Stick: a heal that rides on the ally
    stitch = next(e for e in w.things() if e.name == "stitch")
    assert stitch.attached_to == ally.id
    ally.pos = (B[0] + 3.0, 0.0, B[2])
    run(w, 1.05)
    assert stitch.pos == ally.pos and hp(w, ally) == 100 + 40, (stitch.pos, hp(w, ally))
    aim(v, ally)
    press(w, v, "ability_2")                              # Rip Cord: flies to the ally
    run(w, 1.0)
    assert vec.dist(v.pos, ally.pos) < 3.0, vec.dist(v.pos, ally.pos)


def test_wait_for_landing():
    w = scene()
    b, t = hero(w, "beefy_boi"), hero(w, "shooterman")
    put(t, (A[0], 0.0, A[2] + 5.0))
    put(b, A, look_at=t)
    b.input["pitch"] = 0.0
    press(w, b, "ability_1")                              # Belly Flop: leap, then a burst on landing
    assert not events(w, "burst", hero=b.id), "the burst must wait for the landing"
    run(w, 1.5)
    assert events(w, "landed", hero=b.id) and events(w, "burst", hero=b.id)
    assert hp(w, t) == 200 - 60 and w.ruleset.has_status(t, "slowed")


def test_passive_timer_and_zone_entry():
    w = scene()
    g, ally, foe = hero(w, "garden_guardian"), hero(w, "arso"), hero(w, "shooterman")
    put(g, A)
    put(ally, (A[0] + 3.0, 0.0, A[2]))
    w.ruleset.pool(ally, "health")["value"] = 100.0
    run(w, 2.05)
    assert hp(w, ally) == 100 + 24, hp(w, ally)           # Canopy: +12 a second to allies nearby
    a = ally
    put(a, (A[0], 0.0, A[2] + 3.0))
    a.input["yaw"], a.input["pitch"] = 0.0, -0.3
    press(w, a, "ability_2")                              # Heat Wall, a few metres ahead of Arso
    wall = next(e for e in w.things() if e.name == "heat_wall")
    put(foe, (wall.pos[0], 0.0, wall.pos[2] + 3.0))
    walk(w, foe, math.pi, 0.6)                            # an enemy walks into it
    assert hp(w, foe) < 200 and w.ruleset.has_status(foe, "burning") and w.ruleset.has_status(foe, "slowed")


def test_ultimate_and_reveal():
    w = scene()
    s = hero(w, "shooterman")
    put(s, A)
    press(w, s, "ultimate")
    assert not events(w, "ability_used", hero=s.id), "no charge, no ultimate"
    w.ruleset.pool(s, "ult_charge")["value"] = 1600.0
    w.ruleset.pool(s, "ammo")["value"] = 1.0
    press(w, s, "ultimate")
    assert hp(w, s, "ult_charge") < 50 and hp(w, s, "ammo") == 8
    assert w.ruleset.has_status(s, "damage_boost")
    assert "blue" in w.state["match"]["reveals"]


def walk(world, h, yaw, seconds, jump_at=()):
    h.input["yaw"], h.input["pitch"], h.input["move_z"] = yaw, 0.0, 1.0
    for i in range(int(seconds / world.dt)):
        h.input["buttons"] = ["jump"] if any(abs(i * world.dt - t) < 0.05 for t in jump_at) else []
        world.step()
    h.input["move_z"] = 0.0
    h.input["buttons"] = []


def test_walking_up_steps():
    w = scene()
    h = hero(w, "shooterman")
    put(h, (7.5, 0.0, 0.0))
    walk(w, h, -math.pi / 2, 1.5)              # toward the centre platform, over its two steps
    assert abs(h.pos[1] - 0.9) < 1e-6 and h.pos[0] < 4.0, h.pos


def test_jumping_onto_crate_and_perch():
    w = scene()
    h = hero(w, "shooterman")
    put(h, (-1.8, 0.0, -19.5))
    walk(w, h, -math.pi / 2, 0.8, jump_at=(0.1,))
    assert abs(h.pos[1] - 0.75) < 1e-6, h.pos    # on the crate
    walk(w, h, -math.pi / 2, 0.9, jump_at=(0.05,))
    assert abs(h.pos[1] - 1.5) < 1e-6, h.pos     # on the perch


def test_walls_block_and_slide():
    w = scene()
    h = hero(w, "shooterman")
    put(h, (-22.0, 0.0, 12.0))
    walk(w, h, math.radians(160), 4.0)         # into the angled wall: slide along it, never through
    for s in w.solids:
        if s.y1 > 1.0:
            from heroshooter.kernel.physics import _gap2
            assert _gap2(s, h.pos[0], h.pos[2]) >= 0.4 ** 2 - 1e-3, "ended up inside a wall"
    assert vec.dist(h.pos, (-22.0, 0.0, 12.0)) > 6.0, "should have kept moving along the wall"
    g = hero(w, "the_glove")
    put(g, (-21.0, 0.0, 15.0))
    g.input["yaw"] = g.yaw = math.pi / 2
    put(hero(w, "arso"), (-20.0, 0.0, 15.0))
    g.pos = (-13.0, 0.0, 9.0)                  # right beside the lane wall, facing it
    press(w, g, "ability_1")                   # Lunge: a fast dash must not tunnel through
    run(w, 0.6)
    assert g.pos[0] < -11.5 - 0.39, g.pos


def test_hold_to_fire():
    w = scene()
    a, b = hero(w, "shooterman"), hero(w, "body_block")       # opposite teams
    put(a, A); put(b, B); aim(a, b)
    a.input["buttons"] = ["primary"]                          # held down, never released
    run(w, 1.5)
    shots = [ev for ev in w.log if ev["name"] == "ability_used" and ev["ability"] == "long_shot"]
    assert len(shots) == 3, len(shots)                        # one every 0.6 s: at 0, 0.6 and 1.2
    a.input["buttons"] = []
    run(w, 1.0)
    assert len([ev for ev in w.log if ev["name"] == "ability_used" and ev["ability"] == "long_shot"]) == 3


def test_snapshot_and_restore():
    """The state rule: copy the world, run on, restore, run again, same result."""
    w = scene(seed=7, bots=True)
    w.log = None
    w.listeners.pop()
    run(w, 12.0)
    snap = w.snapshot()

    def digest():
        return [(h.def_key, tuple(round(v, 6) for v in h.pos), round(hp(w, h), 6)) for h in w.heroes()] \
            + [sorted(w.state["match"]["scores"].items()), len(w.entities)]

    run(w, 6.0)
    first = digest()
    w.restore(snap)
    run(w, 6.0)
    assert digest() == first, "a restored world must replay identically"


def test_same_seed_same_round():
    results = []
    for _ in range(2):
        w = scene(seed=3, bots=True)
        run(w, 15.0)
        results.append([tuple(round(v, 6) for v in h.pos) for h in w.heroes()])
    assert results[0] == results[1]


def test_tweaks_and_checker():
    data = load_yaml(ROOT / "config" / "packs" / "heroes" / "shooterman.yaml")
    tweaked = copy.deepcopy(data)
    apply_tweaks(tweaked, {
        "resources": {"health": {"max": 220}},
        "abilities.long_shot.do.0.ray.on_hit.0.damage.amount": 50,
    }, "test")
    assert tweaked["resources"]["health"]["max"] == 220
    assert tweaked["abilities"]["long_shot"]["do"][0]["ray"]["on_hit"][0]["damage"]["amount"] == 50
    assert tweaked["resources"]["ammo"] == data["resources"]["ammo"]
    cfg = load_yaml(ROOT / "config" / "packs" / "rulesets" / "standard" / "ruleset.yaml")
    assert check_hero("shooterman.yaml", data, cfg) == []
    typo = copy.deepcopy(data)
    typo["resources"]["helth"] = typo["resources"].pop("health")
    problems = check_hero("shooterman.yaml", typo, cfg)
    assert any("helth" in p for p in problems), problems


def main():
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}: {exc}")
    print(f"\n{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
