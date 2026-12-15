"""Game mode rules: Capture the Flag and King of the Hill.

Heroes are put where the test wants them and the mode's own rules are run
directly, so the bots and the fighting do not get in the way.

    python tests/modes_test.py
"""
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter.packs import create_world, load_build  # noqa: E402


def make(build):
    pack = load_build(ROOT / "config" / "builds" / build)
    world, _ = create_world(pack, seed=1, scene=True)
    world.state["match"]["phase"] = "playing"
    heroes = {h.def_key: h for h in world.heroes()}
    for h in heroes.values():                      # everyone out of the way
        h.pos = (0.0, 0.0, 40.0 if h.team == "blue" else -40.0)
    return world, world.ruleset, heroes


def run(world, seconds):
    for _ in range(int(round(seconds / world.dt))):
        world.ruleset.tick_mode(world, world.dt)


def put(hero, zone, dx=0.0):
    hero.pos = (zone["at"][0] + dx, 0.0, zone["at"][1])


def capture_the_flag():
    world, rs, h = make("ctf.yaml")
    m = world.state["match"]
    flag = m["flag"]
    bolt, ram = h["bolt"], h["ram"]                # blue, red
    goal = rs.zone(world, "goal", "blue")
    assert goal["at"][0] > 0, "blue's goal is on red's (east) side"
    put(bolt, rs.zone(world, "flag"))
    run(world, 0.1)
    assert flag["state"] == "carried" and flag["carrier"] == bolt.id
    put(bolt, goal)
    put(ram, goal, 2.0)                            # a defender stands in the goal
    run(world, 3.0)
    assert m["scores"]["blue"] == 0, "no capture while an enemy is in the goal"
    ram.pos = (0.0, 0.0, -40.0)
    run(world, 0.5)
    assert m["scores"]["blue"] == 0, "the hold has to last the whole capture time"
    run(world, 0.6)
    assert m["scores"]["blue"] == 1 and flag["state"] == "away"
    run(world, 9.0)
    assert flag["state"] == "away"
    run(world, 1.5)
    assert flag["state"] == "home"
    # dropped where the carrier falls, then anyone can take it
    put(ram, rs.zone(world, "flag"))
    run(world, 0.1)
    ram.pos = (10.0, 0.0, 5.0)
    run(world, 0.1)
    rs.declare_defeat(world, ram, bolt.id, None)
    assert flag["state"] == "dropped" and flag["pos"] == (10.0, 0.0, 5.0)
    bolt.pos = (10.5, 0.0, 5.0)
    run(world, 0.1)
    assert flag["carrier"] == bolt.id
    put(bolt, goal)
    run(world, 1.1)
    m["scores"]["blue"] = 2
    flag.update(state="carried", carrier=bolt.id, hold=0.0)
    run(world, 1.1)
    assert m["phase"] == "over" and m["winner"] == "blue"
    print("capture the flag ok: pick up, blocked goal, capture, downtime, drop, win at 3")


def king_of_the_hill():
    world, rs, h = make("koth.yaml")
    m = world.state["match"]
    hill = m["hill"]
    zone = rs.zone(world, "hill")
    bolt, ram = h["bolt"], h["ram"]
    put(bolt, zone, 3.0)
    put(ram, zone, -3.0)
    run(world, 3.0)
    assert hill["owner"] is None, "nobody claims a hill both teams are on"
    ram.pos = (0.0, 0.0, -40.0)
    run(world, 1.1)
    assert hill["owner"] == "blue"
    put(ram, zone, -3.0)
    bolt.pos = (0.0, 0.0, 40.0)
    run(world, 0.5)
    assert hill["owner"] == "blue" and hill["meter"]["blue"] > 0.4, "the owner keeps filling until it is taken"
    run(world, 0.6)
    assert hill["owner"] == "red"
    ram.pos = (0.0, 0.0, -40.0)
    run(world, 5.0)
    assert 4.5 < hill["meter"]["red"] < 6.5, "the owner fills its meter with nobody on the hill"
    # a full meter still needs the hill clear of enemies for the transfer time
    hill["meter"]["red"] = 99.9
    put(bolt, zone, 3.0)
    put(ram, zone, -3.0)
    run(world, 3.0)
    assert hill["meter"]["red"] == 100.0 and m["phase"] == "playing"
    bolt.pos = (0.0, 0.0, 40.0)
    ram.pos = (0.0, 0.0, -40.0)                    # the owner need not be on it either
    run(world, 1.1)
    assert m["phase"] == "over" and m["winner"] == "red"

    # the three time limits
    world, rs, h = make("koth.yaml")
    m = world.state["match"]
    base = float(rs.match_cfg["respawn_time"])
    assert rs.respawn_delay(world, h["bolt"]) == base
    m["time"] = float(rs.match_cfg["soft_limit"])
    run(world, 0.1)
    assert rs.respawn_delay(world, h["bolt"]) == base + 1 and rs.respawn_delay(world, h["ram"]) == base + 2
    m["time"] = float(rs.match_cfg["firm_limit"])
    run(world, 0.1)
    assert rs.respawn_delay(world, h["bolt"]) is None
    m["time"] = float(rs.match_cfg["hard_limit"])
    m["hill"]["meter"]["blue"] = 80.0
    rs.check_round_end(world)
    assert m["phase"] == "over" and m["winner"] is None
    print("king of the hill ok: claim, transfer, fill, secure, and the soft, firm and hard limits")


if __name__ == "__main__":
    capture_the_flag()
    king_of_the_hill()
