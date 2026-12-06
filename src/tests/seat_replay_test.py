"""Version 3 replays: players named by seat, teams carried in the file.

Makes one the way a training run would (a match with its own teams, the same
hero on both sides, some seats driven from outside), then checks it reads
back, replays identically with no view, and plays through the game server.

    python tests/seat_replay_test.py
"""
import math
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter import replay as rp                                 # noqa: E402
from heroshooter.net.server import Session                           # noqa: E402
from heroshooter.packs import create_world                           # noqa: E402

TEAMS = {"blue": ["bolt", "cinder", "vesper", "bolt", "sir_block", "brute"],      # bolt twice on blue,
         "red": ["bolt", "shiv", "marrow", "tagalong", "tombstone", "ram"]}       # and once on red
DRIVEN = ["blue:0", "blue:3", "red:0"]
TICKS = 900


def record(build, folder):
    """Play a match with TEAMS, three seats driven by a script, and save it as version 3."""
    blank = rp.Replay.__new__(rp.Replay)            # only to borrow load_pack: a build with other teams
    blank.header = {"teams": TEAMS}
    pack = blank.load_pack(ROOT / "config" / "builds" / build)
    world, _ = create_world(pack, seed=7)
    seat = rp.seats(world)
    inputs, last, checks = {s: {} for s in DRIVEN}, {}, []
    for s in DRIVEN:
        rp.take_control(seat[s], "human")
    while world.tick < TICKS:
        for i, s in enumerate(DRIVEN):
            t = world.tick / 60.0
            packed = rp.pack_input(math.sin(t + i), 1.0, seat[s].yaw + 0.02 * (i + 1), 0.0,
                                   ["primary"] if world.tick % 40 < 20 else ["jump"] if world.tick % 97 == 0 else [])
            if packed != last.get(s):
                inputs[s][world.tick] = last[s] = packed
            rp.apply_packed(seat[s], packed)
        world.step()
        if world.tick % rp.CHECK_EVERY == 0:
            checks.append([world.tick, rp.checksum(world)])
    m = world.state["match"]
    return rp.save_seat_replay(
        Path(folder) / f"seats_{build}.rep", build=build, fingerprint=rp.fingerprint(pack), seed=7, teams=TEAMS,
        inputs=inputs, ticks=world.tick, tick_rate=60, checks=checks, final=rp.checksum(world),
        scores=m["scores"], winner=m.get("winner"), finished=m["phase"] == "over", map_id=pack.map.get("id"),
        follow="red:0", note="mirror test")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        for build in ("default.yaml", "ctf.yaml", "koth.yaml"):
            path = record(build, tmp)
            replay = rp.Replay(path)
            assert replay.by_seat and replay.players == sorted(DRIVEN)
            pack = replay.load_pack(ROOT / "config" / "builds" / build)
            assert pack.teams == TEAMS and replay.matches(pack)
            world, drifted = rp.run_headless(replay, pack)
            assert drifted is None, f"{build}: went differently from tick {drifted}"
            assert world.entities[replay.followed(world)] is rp.seats(world)["red:0"]
            # through the game server, as `godot --replay` plays it
            session = Session(pack, replay.header["seed"], replay=replay)
            viewer = session.add_viewer("view")
            hello = session.hello(viewer)
            assert hello["replay"]["player"] == rp.seats(session.world)["red:0"].id
            while session.world.tick < replay.ticks:
                session.step()
                session.states(include_board=session.world.tick % 30 == 0)
            assert not session.drifted
            print(f"{build:13} seat replay ok: {replay.ticks} ticks, {path.stat().st_size} bytes, "
                  f"the same hero on both teams, identical with no view and through the server")


if __name__ == "__main__":
    main()
