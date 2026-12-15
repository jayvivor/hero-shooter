"""The mechanics the dnd build added, one small scripted scene each.

    python tests/dnd_test.py

Each test builds a fresh world from the dnd build, switches the bots off, puts
two or three heroes in open ground and presses buttons.
"""
import math
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter import replay as rp                           # noqa: E402
from heroshooter.kernel import vec                             # noqa: E402
from heroshooter.packs import create_world, load_build         # noqa: E402
from heroshooter.stdlib import abilities, forms                # noqa: E402

BUILD = ROOT / "config" / "builds" / "dnd.yaml"
A = (-22.0, 0.0, 16.0)       # open ground in the Undercroft's north-west
B = (-12.0, 0.0, 16.0)       # ten metres east of it
BEHIND = (6.0, 0.0, 16.0)    # the far side of the wall that stands at x = 0


def scene(seed=1):
    pack = load_build(BUILD)
    world, _ = create_world(pack, seed=seed, scene=True)
    world.state["match"]["phase"] = "playing"
    world.log = []
    world.listeners.append(lambda w, ev: w.log.append(ev))
    for i, h in enumerate(world.heroes()):
        h.controller = "none"
        h.pos = (-33.0 + i * 1.2, 0.0, -20.0)       # park everyone out of the way
        h.state["statuses"] = {}
    return world


def hero(world, def_id, against=None, beside=None):
    """A hero by id. `against` puts it on the other team from that hero, `beside` on the same one."""
    h = next(h for h in world.heroes() if h.state["base_def"] == def_id)
    if against is not None:
        h.team = "red" if against.team == "blue" else "blue"
    if beside is not None:
        h.team = beside.team
    return h


def put(h, pos, look_at=None):
    h.pos = pos
    h.vel = (0.0, 0.0, 0.0)
    h.grounded = True
    if look_at is not None:
        aim(h, look_at)


def duel(a, pos_a, b, pos_b):
    """Put two heroes down facing each other."""
    put(a, pos_a)
    put(b, pos_b)
    aim(a, b)
    aim(b, a)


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


def hp(world, h, pool="health"):
    return world.ruleset.resource(h, pool)


def has(world, h, status):
    return world.ruleset.has_status(h, status)


def events(world, name):
    return [e for e in world.log if e["name"] == name]


def give_ult(world, h):
    world.ruleset.pool(h, "ult_charge")["value"] = world.ruleset.pool(h, "ult_charge")["max"]


# ------------------------------------------------------------------ tests

def test_form_with_a_time_limit():
    w = scene()
    barb, foe = hero(w, "barbarian"), hero(w, "fighter")
    duel(barb, A, foe, (A[0] + 1.6, 0.0, A[2]))
    press(w, barb, "primary")
    run(w, 0.3)
    plain = 600 - hp(w, foe)
    press(w, barb, "ability_1")
    assert barb.def_key == "barbarian@rage" and has(w, barb, "damage_boost") and has(w, barb, "damage_resist")
    run(w, 0.8)
    before = hp(w, foe)
    press(w, barb, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - plain * 1.25) < 1e-6, "rage adds 25% damage"
    run(w, 12.0)
    assert barb.def_key == "barbarian" and not has(w, barb, "damage_boost")
    return "a form lasts its time, holds its statuses, and ends"


def test_vulnerable_while_swinging():
    w = scene()
    barb = hero(w, "barbarian")
    foe = hero(w, "warlock", against=barb)
    duel(barb, A, foe, B)
    press(w, barb, "ability_2")
    run(w, 0.65)
    assert has(w, barb, "vulnerable")
    before = hp(w, barb)
    press(w, foe, "primary")
    assert abs((before - hp(w, barb)) - 70 * 1.5) < 1e-6, "takes half as much again while it swings"
    return "vulnerable raises the damage a hero takes"


def test_weapons_are_forms():
    w = scene()
    f, foe = hero(w, "fighter"), hero(w, "barbarian")
    assert f.def_key == "fighter@greatsword", "the fighter starts with the greatsword"
    duel(f, A, foe, B)
    press(w, f, "ability_1")
    assert f.def_key == "fighter@sword_shield"
    f.input["buttons"] = ["secondary"]
    run(w, 0.3)
    assert has(w, f, "damage_resist")
    f.input["buttons"] = []
    run(w, 1.0)
    assert not has(w, f, "damage_resist")
    press(w, f, "ability_1")
    assert f.def_key == "fighter@bow"
    hits = []
    for ticks in (2, 70):                           # a snap shot, then a full draw
        run(w, 1.0)
        before = hp(w, foe)
        press(w, f, "primary", hold_ticks=ticks)
        run(w, 0.6)
        hits.append(before - hp(w, foe))
    assert 0 < hits[0] < hits[1] and abs(hits[1] - 85) < 1e-6, hits
    assert abs(hits[0] - 85 * (0.3 + 0.7 * (2 / 60) / 0.8)) < 1e-6, hits      # a full draw takes 0.8 s
    run(w, 1.0)
    press(w, f, "ability_1")
    assert f.def_key == "fighter@greatsword"
    return f"weapons swap as forms; a drawn bow hits for {hits[1]:.0f}, a snap shot for {hits[0]:.0f}"


def test_perfect_parry():
    w = scene()
    pal = hero(w, "paladin")
    foe = hero(w, "warlock", against=pal)
    duel(pal, A, foe, B)
    full = hp(w, pal, "barrier")
    pal.input["buttons"] = ["secondary"]
    w.step()
    press(w, foe, "primary")                        # lands inside the parry window
    assert hp(w, pal, "barrier") == full and hp(w, pal) == 600
    assert events(w, "parried") and events(w, "parried")[0]["hero"] == pal.id
    run(w, 1.0)
    press(w, foe, "primary")                        # the shield has been up too long now
    assert hp(w, pal, "barrier") == full - 70 and hp(w, pal) == 600
    return "a shield raised just in time takes nothing; later it takes the hit"


def test_mark_and_vow():
    w = scene()
    pal, foe, other = hero(w, "paladin"), hero(w, "fighter"), hero(w, "warlock")
    duel(pal, A, foe, (A[0] + 1.6, 0.0, A[2]))
    press(w, pal, "ability_2")
    assert has(w, foe, "marked")
    before = hp(w, foe)
    press(w, pal, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 50 * 1.25) < 1e-6, "the paladin hits its marked enemy harder"
    put(other, (A[0] + 1.6, 0.0, A[2] + 3), foe)
    before = hp(w, foe)
    press(w, other, "primary")                      # an ally of the paladin gets nothing from the mark
    assert abs((before - hp(w, foe)) - 70) < 1e-6
    return "a mark boosts only the hero who placed it"


def test_hunters_mark_rules():
    w = scene()
    rng, marked, other = hero(w, "ranger"), hero(w, "barbarian"), hero(w, "paladin")
    duel(rng, A, marked, B)
    press(w, rng, "ability_1")
    assert has(w, marked, "marked") and rng.state["ab"]["hunters_mark"]["cd"] > 20
    put(other, (A[0] + 1.6, 0.0, A[2]), rng)
    aim(rng, other)
    press(w, rng, "melee")
    run(w, 0.3)
    assert has(w, marked, "marked"), "the marked hero is in sight: hurting another keeps the mark"
    marked.pos = BEHIND                             # out of sight behind the wall
    run(w, 0.8)
    press(w, rng, "melee")
    run(w, 0.3)
    assert not has(w, marked, "marked"), "hurting another with the marked hero out of sight loses the mark"
    # defeated while marked: the ability comes straight back
    other.pos = (A[0], 0.0, A[2] - 6)
    put(marked, B, rng)
    aim(rng, marked)
    rng.state["ab"]["hunters_mark"]["cd"] = 0.0
    press(w, rng, "ability_1")
    assert rng.state["ab"]["hunters_mark"]["cd"] > 20
    w.ruleset.declare_defeat(w, marked, other.id, None)
    w.step()
    assert rng.state["ab"]["hunters_mark"]["cd"] == 0.0
    return "the mark slips when its target is out of sight, and returns when its target falls"


def test_spikes_cut_only_the_moving():
    w = scene()
    rng, foe = hero(w, "ranger"), hero(w, "warlock")
    duel(rng, A, foe, B)
    rng.input["pitch"] = rng.pitch = -0.35
    press(w, rng, "ability_2")
    spikes = next(e for e in w.things() if e.name == "spikes")
    foe.pos = spikes.pos
    run(w, 2.0)
    assert hp(w, foe) == 250 and has(w, foe, "slowed"), "standing still in the spikes: slowed, not cut"
    foe.controller = "human"
    foe.input["move_z"] = 1.0
    foe.input["yaw"] = math.pi / 2
    run(w, 1.2)
    assert hp(w, foe) < 250, "moving through them bleeds"
    return "a zone's damage can depend on the target moving"


def test_invocations_and_shared_cooldown():
    w = scene()
    lock = hero(w, "warlock")
    foe = hero(w, "barbarian", against=lock)
    duel(lock, A, foe, B)
    press(w, lock, "secondary")
    assert lock.def_key == "warlock@repelling"
    run(w, 0.4)
    press(w, lock, "secondary")
    press(w, lock, "secondary")                     # too soon: the step between invocations is 0.3 s
    assert lock.def_key == "warlock@hastened"
    run(w, 0.4)
    press(w, lock, "secondary")
    assert lock.def_key == "warlock@agonizing"
    before = hp(w, foe)
    press(w, lock, "primary")
    assert abs((before - hp(w, foe)) - 115) < 1e-6
    assert lock.def_key == "warlock" and 7.5 < lock.state["ab"]["invoke"]["cd"] <= 8.0
    run(w, 1.0)
    before = hp(w, foe)
    press(w, lock, "primary")
    assert abs((before - hp(w, foe)) - 70) < 1e-6, "the next blast is a plain one"
    press(w, lock, "secondary")
    assert lock.def_key == "warlock", "Invoke is on cooldown since the changed blast"
    return "an invocation changes one blast, then Invoke waits 8 s"


def test_parry_and_reaction():
    w = scene()
    lock, foe = hero(w, "warlock"), hero(w, "sorcerer")
    duel(lock, A, foe, B)
    press(w, lock, "ability_1")
    press(w, foe, "primary")
    run(w, 0.1)
    assert hp(w, lock) == 250, "the blast was turned aside"
    assert abs(hp(w, foe) - (250 - 45)) < 1.0 and has(w, foe, "burning"), "and fire went off round the attacker"
    run(w, 1.0)
    press(w, foe, "primary")
    assert hp(w, lock) < 250, "later, with no parry, it lands"
    return "a parry cancels the blow and can answer the attacker"


def test_flight():
    w = scene()
    lock, foe = hero(w, "warlock"), hero(w, "sorcerer")
    duel(lock, A, foe, B)
    lock.controller = "human"
    press(w, lock, "ability_2")
    assert has(w, lock, "flying") and has(w, lock, "invulnerable") and has(w, lock, "pacified")
    lock.input["buttons"] = ["jump", "primary"]
    run(w, 1.0)
    assert lock.pos[1] > 2.5, f"jump rises while flying ({lock.pos[1]:.1f} m)"
    assert hp(w, foe) == 250, "a pacified hero cannot attack"
    lock.input["buttons"] = ["crouch"]
    run(w, 0.5)
    top = lock.pos[1]
    lock.input["buttons"] = []
    lock.input["pitch"] = 0.9
    lock.input["move_z"] = 1.0                      # forward while looking up: climbs
    run(w, 0.5)
    assert lock.pos[1] > top - 2.0
    run(w, 3.0)
    assert not has(w, lock, "flying") and lock.grounded, "when it ends the hero comes down"
    return "flight: jump rises, crouch sinks, forward goes where you look"


def test_monk():
    w = scene()
    monk, foe = hero(w, "monk"), hero(w, "barbarian")
    duel(monk, A, foe, (A[0] + 1.5, 0.0, A[2]))
    monk.controller = "human"
    before = hp(w, foe)
    press(w, monk, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 35) < 1e-6, "a plain jab"
    monk.input["pitch"] = -0.9                      # looking down: a low kick that slows
    w.step()
    before = hp(w, foe)
    press(w, monk, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 40) < 1e-6 and has(w, foe, "slowed")
    aim(monk, foe)
    run(w, 0.4)
    before = hp(w, foe)
    for i in range(4):                              # spinning: a roundhouse
        monk.input["yaw"] += 0.12
        w.step()
    yaw_then = monk.input["yaw"]
    monk.input["buttons"] = ["primary"]
    monk.input["yaw"] += 0.12
    w.step()
    monk.input["buttons"] = []
    aim(monk, foe)
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 50) < 1e-6, f"a roundhouse hits for 50 ({before - hp(w, foe)}, {yaw_then})"
    # Ki: three points, one per ability
    assert hp(w, monk, "ki") == 3
    foe.state["statuses"] = {}
    monk.state["statuses"]["slowed"] = {"time": 9.0, "strength": 0.5, "tick": 0.0, "source": foe.id, "ability": None}
    monk.state["statuses"]["hasted"] = {"time": 9.0, "strength": 0.5, "tick": 0.0, "source": monk.id, "ability": None}
    press(w, monk, "ability_1")
    assert not monk.state["statuses"], "Restoration clears everything, good and bad"
    press(w, monk, "secondary")
    run(w, 0.2)
    assert has(w, foe, "stunned")
    press(w, monk, "ability_3")
    assert has(w, monk, "hasted") and hp(w, monk, "ki") < 1
    run(w, 1.2)
    press(w, monk, "ability_2")
    assert not has(w, monk, "parrying"), "no Ki left: Deflect does not happen"
    return "the monk's blows change with how they are thrown, and its abilities share three Ki"


def test_wall_climb_and_double_jump():
    w = scene()
    monk = hero(w, "monk")
    monk.controller = "human"
    put(monk, (-3.0, 0.0, 16.0))
    monk.input["yaw"] = monk.yaw = math.pi / 2      # facing the wall at x = 0
    monk.input["move_z"] = 1.0
    run(w, 1.5)
    assert monk.pos[1] > 2.0, f"pushing into a wall climbs it ({monk.pos[1]:.1f} m)"
    monk.input["move_z"] = 0.0
    put(monk, A)
    give_ult(w, monk)
    press(w, monk, "ultimate")
    assert monk.def_key == "monk@focus"
    press(w, monk, "jump", hold_ticks=3)
    run(w, 0.2)
    first = monk.pos[1]
    press(w, monk, "jump", hold_ticks=3)
    run(w, 0.25)
    assert monk.pos[1] > first + 0.5, "a second jump in the air"
    w.ruleset.pool(monk, "ki")["value"] = 0.0
    run(w, 1.1)
    assert hp(w, monk, "ki") >= 1, "Ki comes back much faster in Perfect Focus"
    return "wall climbing, and a form that grants a double jump"


def test_sneak_attack_and_mirror_image():
    w = scene()
    rogue = hero(w, "rogue")
    foe = hero(w, "barbarian", against=rogue)
    put(foe, B)
    foe.yaw = foe.input["yaw"] = math.pi / 2        # facing east
    put(rogue, (B[0] - 1.5, 0.0, B[2]), foe)        # behind it
    press(w, rogue, "ability_1")
    before = hp(w, foe)
    press(w, rogue, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 76) < 1e-6, "from behind, with Sneak Attack: double"
    put(rogue, (B[0] + 1.5, 0.0, B[2]), foe)        # in front of it
    run(w, 0.2)
    before = hp(w, foe)
    press(w, rogue, "primary")
    run(w, 0.3)
    assert abs((before - hp(w, foe)) - 38) < 1e-6, "seen coming: the plain hit"
    # mirror image
    put(rogue, A)
    rogue.controller = "human"
    rogue.input["yaw"] = rogue.yaw = 0.0
    press(w, rogue, "ability_2")
    image = next(e for e in w.things() if e.name == "image")
    start = image.pos
    rogue.input["move_z"] = 1.0
    run(w, 1.0)
    assert rogue.pos[2] > A[2] + 3 and image.pos[2] < start[2] - 3, "the image runs the other way"
    rogue.input["move_z"] = 0.0
    lock = hero(w, "warlock", against=rogue)
    put(lock, (image.pos[0] - 6.0, 0.0, image.pos[2]))
    yaw, pitch = vec.yaw_pitch_to(lock.eye(), (image.pos[0], 1.0, image.pos[2]))
    lock.input["yaw"], lock.input["pitch"] = yaw, pitch
    press(w, lock, "primary")
    assert image.id not in w.entities, "one hit and it is gone"
    return "sneak attack reads where the target is looking; the mirror image mirrors"


def test_prepare():
    w = scene()
    wiz, foe = hero(w, "wizard"), hero(w, "warlock")
    duel(wiz, A, foe, B)
    assert wiz.state["loadout"]["primary"] == "fire_bolt"
    assert abilities.choose(w, wiz, "ability_2", "fly")
    assert not abilities.choose(w, wiz, "ability_2", "beast_bite") and not abilities.choose(w, wiz, "primary", "fly")
    press(w, wiz, "ability_2")
    assert has(w, wiz, "flying")
    assert not abilities.choose(w, wiz, "ability_2", "fireball"), "not with a spell on cooldown"
    wiz.state["ab"]["fly"]["cd"] = 0.0
    wiz.state["statuses"] = {}
    press(w, foe, "primary")
    assert hp(w, wiz) < 250 and not abilities.choose(w, wiz, "ability_2", "fireball"), "not while hurt"
    w.ruleset.declare_defeat(w, wiz, foe.id, None)
    assert abilities.choose(w, wiz, "ability_2", "fireball"), "but always while defeated"
    return "options for a slot are prepared only when the hero file's rule allows"


def test_teleport_silence_blind_charm():
    w = scene()
    wiz, foe, healer = hero(w, "wizard"), hero(w, "warlock"), hero(w, "bard")
    duel(wiz, A, foe, B)
    wiz.input["pitch"] = wiz.pitch = 0.0
    press(w, wiz, "ability_1")                      # misty step, 14 m: stopped short by the enemy? no, by nothing
    assert wiz.pos[0] > A[0] + 8, f"teleported toward where it looked ({wiz.pos[0] - A[0]:.1f} m)"
    put(wiz, A, foe)
    for slot, name in (("ability_1", "blindness"), ("ability_2", "counterspell"), ("secondary", "charm")):
        wiz.state["ab"] = {n: {"cd": 0.0, "timer": 0.0} for n in wiz.state["ab"]}
        wiz.state["statuses"] = {}
        assert abilities.choose(w, wiz, slot, name) or wiz.state["loadout"][slot] == name, name
    press(w, wiz, "ability_1")
    assert has(w, foe, "blinded") and not w.ruleset.perceives(w, foe, wiz)
    press(w, wiz, "ability_2")
    assert has(w, foe, "silenced")
    press(w, foe, "ability_2")
    assert not has(w, foe, "flying"), "a silenced hero cannot use an ability"
    before = hp(w, wiz)
    aim(foe, wiz)
    press(w, foe, "primary")
    assert hp(w, wiz) < before, "but it can still attack"
    run(w, 1.0)
    press(w, wiz, "secondary")
    assert has(w, foe, "charmed")
    before = hp(w, wiz)
    press(w, foe, "primary")
    assert hp(w, wiz) == before, "a charmed hero cannot hurt the one who charmed it"
    # and its healing reaches the wizard: charm a healer
    put(healer, (A[0] - 4.0, 0.0, A[2] + 3.0), wiz)
    aim(wiz, healer)
    wiz.state["ab"]["charm"]["cd"] = 0.0
    press(w, wiz, "secondary")
    assert has(w, healer, "charmed")
    w.ruleset.pool(wiz, "health")["value"] = 100.0
    press(w, healer, "secondary")
    assert hp(w, wiz) == 190.0, "an enemy healer's Healing Word lands on the wizard"
    return "teleport to the aim point; blind, silence and charm do what they say"


def test_polymorph():
    w = scene()
    wiz, foe = hero(w, "wizard"), hero(w, "barbarian")
    duel(wiz, A, foe, B)
    wiz.controller = "human"
    assert abilities.choose(w, wiz, "ultimate", "polymorph")
    give_ult(w, wiz)
    press(w, wiz, "ultimate")
    assert foe.def_key == "wizard@beast" and foe.team == "red" and foe.state["driven_by"] == wiz.id
    assert has(w, wiz, "channeling") and hp(w, foe) == 250, "the beast has its own health"
    wiz.input["yaw"] = -math.pi / 2                 # the wizard's controls move the beast (west, here)
    wiz.input["move_z"] = 1.0
    at, wiz_at = foe.pos, wiz.pos
    run(w, 1.0)
    assert foe.pos[0] < at[0] - 3 and wiz.pos == wiz_at, "the beast walks; the wizard stands"
    assert "beast_bite" in foe.state["ab"] and "greataxe" not in foe.state["ab"]
    run(w, 5.5)
    assert foe.def_key == "barbarian" and foe.team == "blue" and "driven_by" not in foe.state
    assert hp(w, foe) == 650 and "greataxe" in foe.state["ab"] and not has(w, wiz, "channeling")
    # breaking the beast's health ends it early
    put(foe, B, wiz)
    aim(wiz, foe)
    wiz.input["move_z"] = 0.0
    give_ult(w, wiz)
    press(w, wiz, "ultimate")
    assert foe.def_key == "wizard@beast"
    w.ruleset.pool(foe, "health")["value"] = 1.0
    ally = hero(w, "paladin")                       # the victim's own team-mate hits it
    put(ally, (foe.pos[0] + 1.5, 0.0, foe.pos[2]), foe)
    press(w, ally, "primary")
    run(w, 0.3)
    assert foe.def_key == "barbarian" and foe.state.get("alive", True) and hp(w, foe) == 650
    return "polymorph: another hero's form, team and controls, until it ends or is broken"


def test_veil_hides():
    w = scene()
    wiz, foe = hero(w, "wizard"), hero(w, "warlock")
    duel(wiz, A, foe, B)
    assert abilities.choose(w, wiz, "ultimate", "wall_of_fire")
    give_ult(w, wiz)
    wiz.input["pitch"] = wiz.pitch = -0.2
    press(w, wiz, "ultimate")
    wall = next(e for e in w.things() if e.name == "fire_wall")
    ally = hero(w, "fighter")
    put(ally, wall.pos)
    run(w, 0.1)
    assert ally.id in w.ruleset.hidden_from(w, "blue") and ally.id not in w.ruleset.hidden_from(w, "red")
    put(foe, wall.pos)
    run(w, 0.1)
    assert hp(w, foe) < 250 and has(w, foe, "burning"), "an enemy that walks in is burned"
    return "a veil hides who is inside it from the other team"


def test_cone_and_accuracy():
    w = scene()
    bard, ally, foe = hero(w, "bard"), hero(w, "barbarian"), hero(w, "fighter")
    put(bard, A)
    bard.input["yaw"] = bard.yaw = math.pi / 2
    put(ally, (A[0] + 4, 0.0, A[2] + 0.8))
    put(foe, (A[0] + 12, 0.0, A[2] - 1.0))
    w.ruleset.pool(ally, "health")["value"] = 300.0
    press(w, bard, "primary")
    assert abs(hp(w, ally) - 322) < 1e-6, "full healing up close"
    lost = 600 - hp(w, foe)
    assert 4.0 < lost < 10.0, f"less damage far away ({lost})"
    # inspiration: a shot that just misses, lands
    shooter = hero(w, "warlock")
    put(shooter, A)
    put(foe, B)
    yaw, pitch = vec.yaw_pitch_to(shooter.eye(), (B[0], 1.0, B[2] + 0.72))     # just wide of the body
    shooter.input["yaw"], shooter.input["pitch"] = yaw, pitch
    before = hp(w, foe)
    press(w, shooter, "primary")
    assert hp(w, foe) == before, "wide"
    shooter.state["statuses"]["inspired"] = {"time": 5.0, "strength": 0.4, "tick": 0.0, "source": bard.id, "ability": None}
    run(w, 1.0)
    press(w, shooter, "primary")
    assert hp(w, foe) < before, "inspired: the same aim connects"
    return "a cone heals friends and hurts enemies with falloff; inspiration widens a shot"


def test_cleric():
    w = scene()
    cl, tank, d1, d2 = hero(w, "cleric"), hero(w, "fighter"), hero(w, "wizard"), hero(w, "monk")
    put(cl, A)
    for i, (h, value) in enumerate(((tank, 580.0), (d1, 50.0), (d2, 10.0))):
        put(h, (A[0] + 2 + i, 0.0, A[2] + 2))
        w.ruleset.pool(h, "health")["value"] = value
    w.ruleset.pool(d1, "health")["max"] = w.ruleset.pool(d2, "health")["max"] = 250.0
    w.ruleset.pool(cl, "health")["value"] = 150.0
    press(w, cl, "ability_3")
    got = [hp(w, tank), hp(w, cl), hp(w, d1), hp(w, d2)]
    # 600 to share: 150 each. The tank needs 20, so 130 goes round again to the two still hurt;
    # the wizard needs only 50 more of its 65, so the last 15 goes to the monk.
    assert got == [600.0, 300.0, 250.0, 240.0], got
    # revive
    w.ruleset.declare_defeat(w, d1, None, None)
    where = d1.pos
    give_ult(w, cl)
    press(w, cl, "ultimate")
    assert d1.state["alive"] and d1.pos == where and hp(w, d1) >= 150.0
    # the two spirits
    foe = hero(w, "warlock")
    put(foe, B)
    press(w, cl, "ability_1")
    run(w, 3.0)
    assert hp(w, foe) < 250 and has(w, foe, "slowed"), "the guardian went and hit the enemy"
    return f"channel divinity shares {got}; fallen allies stand up; the guardian hunts"


def test_spiritual_weapon_breaks_things_first():
    w = scene()
    cl, pal = hero(w, "cleric"), hero(w, "paladin")
    put(cl, A)
    put(pal, B)
    pal.yaw = pal.input["yaw"] = -math.pi / 2
    pal.controller = "human"
    pal.input["buttons"] = ["secondary"]
    full = hp(w, pal, "barrier")
    run(w, 0.5)
    press(w, cl, "ability_2")
    pal.input["buttons"] = ["secondary"]
    run(w, 3.0)
    assert hp(w, pal, "barrier") < full and hp(w, pal) == 600, "it went for the shield before the paladin"
    return "the spiritual weapon breaks what the enemy has put down first"


def test_druid():
    w = scene()
    dr, ally, foe = hero(w, "druid"), hero(w, "barbarian"), hero(w, "fighter")
    put(dr, A)
    dr.input["yaw"] = dr.yaw = math.pi / 2
    put(ally, (A[0] + 6, 0.0, A[2]))
    press(w, dr, "melee")
    run(w, 0.6)
    assert ally.pos[0] < A[0] + 3.5, "Thorn Whip pulls a friend in"
    put(foe, (A[0] + 6, 0.0, A[2]))
    ally.pos = (A[0], 0.0, A[2] - 8)
    run(w, 1.0)
    dr.state["ab"]["thorn_whip"]["cd"] = 0.0        # (it has an 8 s cooldown)
    press(w, dr, "melee")
    run(w, 0.6)
    assert foe.pos[0] < A[0] + 3.5 and hp(w, foe) == 560, "and an enemy, with damage"
    # entangle: nine squares
    foe.pos = (A[0], 0.0, A[2] - 12)
    dr.input["pitch"] = dr.pitch = -0.3
    press(w, dr, "ability_1")
    vines = [e for e in w.things() if e.name == "vine"]
    assert len(vines) == 9
    put(foe, vines[4].pos)
    run(w, 0.1)
    assert has(w, foe, "rooted") and len([e for e in w.things() if e.name == "vine"]) == 9
    w.ruleset.pool(ally, "health")["value"] = 100.0
    put(ally, vines[0].pos)
    run(w, 0.1)
    assert hp(w, ally) == 135.0 and len([e for e in w.things() if e.name == "vine"]) == 8, "a friend is healed and tramples it"
    # wild shape
    dr.controller = "human"
    assert abilities.choose(w, dr, "secondary", "shape_hawk")
    press(w, dr, "secondary")
    assert dr.def_key == "druid@hawk"
    w.step()
    assert has(w, dr, "flying") and dr.body["height"] == 1.2
    assert not abilities.choose(w, dr, "secondary", "shape_bear"), "not while in a shape"
    run(w, 1.1)
    press(w, dr, "secondary")
    assert dr.def_key == "druid" and dr.body["height"] == 2.2, "Revert"
    run(w, 0.3)
    # the elemental has health of its own
    assert abilities.choose(w, dr, "ultimate", "conjure_earth")
    give_ult(w, dr)
    press(w, dr, "ultimate")
    assert dr.def_key == "druid@earth_elemental" and hp(w, dr) == 800
    w.ruleset.pool(dr, "health")["value"] = 1.0
    foe.state["statuses"] = {}
    put(foe, (dr.pos[0] + 1.6, 0.0, dr.pos[2]), dr)
    press(w, foe, "primary")
    run(w, 0.3)
    assert dr.def_key == "druid" and dr.state["alive"] and hp(w, dr) == 275, "broken: the druid steps out unhurt"
    return "pulls, a grid of vines, animal shapes, and an elemental with its own health"


def test_sorcerer():
    w = scene()
    s, foe = hero(w, "sorcerer"), hero(w, "barbarian")
    duel(s, A, foe, B)
    press(w, s, "ability_1")
    assert s.def_key == "sorcerer@empowered" and 3 <= hp(w, s, "sorcery") < 3.1
    before = hp(w, foe)
    press(w, s, "primary")
    assert abs((before - hp(w, foe)) - 105) < 1e-6 and s.def_key == "sorcerer"
    assert hp(w, s, "recovery") == 1
    w.ruleset.pool(s, "health")["value"] = 100.0
    run(w, 0.6)
    assert hp(w, s) == 210.0 and hp(w, s, "recovery") < 1, "Unearthly Recovery"
    w.ruleset.pool(s, "health")["value"] = 100.0
    run(w, 1.0)
    assert hp(w, s) == 100.0, "once only, until it has recharged"
    return "metamagic changes one spell; a passive can wait on a condition"


def test_bots_and_replay():
    """A match with a player on the wizard, using the new buttons and preparing spells, replays identically."""
    pack = load_build(BUILD)
    world, _ = create_world(pack, seed=3)
    rec = rp.Recorder(pack, 3, world)
    heroes = {h.state["base_def"]: h for h in world.heroes()}
    for hid in ("wizard", "monk"):
        rp.take_control(heroes[hid], "human")
        rec.note_control(hid, "human")
    while world.tick < 1500:
        t = world.tick
        if t == 200 and abilities.choose(world, heroes["wizard"], "ability_2", "fly"):
            rec.note_choice("wizard", "ability_2", "fly")
        for i, hid in enumerate(("wizard", "monk")):
            h = heroes[hid]
            btn = [["primary"], ["melee"], ["ability_3", "jump"], ["ability_2"], ["secondary", "crouch"]][(t // 45 + i) % 5]
            packed = rp.pack_input(math.sin(t / 50.0 + i), 1.0, h.yaw + 0.02 * (i + 1), 0.1 * math.sin(t / 30.0), btn)
            rp.apply_packed(h, packed)
            rec.note_input(hid, packed)
        world.step()
        rec.after_step()
    with tempfile.TemporaryDirectory() as tmp:
        path = rec.save(tmp)
        size = path.stat().st_size
        replay = rp.Replay(path)
        assert replay.header["version"] == 4 and len(replay.header["buttons"]) == 16 and replay.header["choices"]
        again, drifted = rp.run_headless(replay, pack)
        assert drifted is None, f"went differently from tick {drifted}"
    return f"a recorded dnd match with two players replays identically ({world.tick} ticks, {size} bytes)"


def test_views():
    """Every hero is played by made-up players who press everything and keep preparing other spells, with
    ultimates always ready, and the server describes every tick to a view on each hero. Nothing a dnd hero
    can do may be something the server cannot describe, and the special cases must each turn up."""
    import json
    import random
    from heroshooter.net.server import Session
    pack = load_build(BUILD)
    session = Session(pack, seed=11, record=False, scene=True)
    world, dice = session.world, random.Random(5)
    for hid in session.heroes:
        session.set_control(hid, "player " + hid)
        session.add_viewer(hid, hid)
    session.add_viewer("watcher")
    json.dumps(session.hello(session.viewers["wizard"]))
    options = {hid: [(ab["slot"], name) for name, ab in pack.heroes[hid]["abilities"].items() if ab.get("option")]
               for hid in session.heroes}
    seen = set()
    held = {hid: [] for hid in session.heroes}
    wizard = session.heroes["wizard"]
    spells = [name for slot, name in options["wizard"] if slot == "ultimate"]
    while world.tick < 4200:
        if world.tick % 240 == 0:
            # bring the teams together on open ground (made-up players do not find their way through a map),
            # and let the wizard prepare its next ultimate: its file allows that at full health with nothing cooling down
            for i, h in enumerate(sorted(world.heroes(), key=lambda h: h.id)):
                if h.state.get("alive", True):
                    spot = A if h.team == "blue" else B
                    put(h, (spot[0], 0.0, spot[2] - 5.0 + 1.6 * (i % 6)))
            if wizard.state.get("alive", True) and wizard.def_key == "wizard":
                pool = world.ruleset.pool(wizard, "health")
                pool["value"] = pool["max"]
                for ab in wizard.state["ab"].values():
                    ab["cd"] = 0.0
                session.apply_choice("wizard", {"slot": "ultimate", "ability": spells[(world.tick // 240) % len(spells)]})
        for hid, h in session.heroes.items():
            if world.tick % 120 == 0:
                give_ult(world, h)
            if options[hid] and dice.random() < 0.03:
                slot, name = dice.choice(options[hid])
                session.apply_choice(hid, {"slot": slot, "ability": name})
            if dice.random() < 0.1:
                held[hid] = [b for b in rp.BUTTON_BITS if dice.random() < 0.2]
            if hid == "wizard" and world.tick % 240 in (1, 2):      # the wizard casts the ultimate it just prepared
                held[hid] = [] if world.tick % 240 == 1 else ["ultimate"]
                give_ult(world, h)
            others = [o for o in world.heroes() if o.team != h.team and o.state.get("alive", True)] or [h]
            near = min(others, key=lambda o: (o.pos[0] - h.pos[0]) ** 2 + (o.pos[2] - h.pos[2]) ** 2)
            yaw, pitch = vec.yaw_pitch_to(h.eye(), (near.pos[0], near.pos[1] + 1.0, near.pos[2]))
            session.apply_input(hid, {"mx": dice.uniform(-1, 1), "mz": 1.0, "yaw": yaw, "pitch": pitch, "buttons": held[hid]})
        session.step()
        for key, text in session.states(include_board=world.tick % 30 == 0).items():
            msg = json.loads(text)
            you = msg.get("you") or {}
            for flag in ("blind", "driven", "view", "form", "loadout"):
                if you.get(flag):
                    seen.add("you " + flag)
            if key != "watcher" and len(msg["heroes"]) < 12 and not you.get("blind"):
                seen.add("an enemy hidden by a veil")
            for h in msg["heroes"]:
                if h.get("form"):
                    seen.add("a hero in a form" if h["form"][0] == h["def"] else "a hero in another hero's form")
            for t in msg["things"]:
                for flag in ("veil", "clone"):
                    if t.get(flag):
                        seen.add("a " + flag)
                if "height" in (t.get("sensor") or {}):
                    seen.add("a column")
            for ev in msg["events"]:
                if ev["e"] in ("parried", "form"):
                    seen.add("event " + ev["e"])
    wanted = {"you blind", "you driven", "you view", "you form", "you loadout", "an enemy hidden by a veil", "a hero in a form",
              "a hero in another hero's form", "a veil", "a clone", "a column", "event form"}
    assert wanted <= seen, f"never came up: {sorted(wanted - seen)}"
    return f"the server described {world.tick} ticks to 13 views; seen: {len(seen)} special cases"


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    only = sys.argv[1:]
    failed = 0
    for t in tests:
        if only and not any(o in t.__name__ for o in only):
            continue
        try:
            print(f"ok    {t.__name__[5:]:34} {t()}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {t.__name__[5:]:34} {exc}")
    print(f"\n{len(tests) - failed} of {len(tests)} passed" if not only else "")
    sys.exit(1 if failed else 0)
