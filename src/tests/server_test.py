"""Checks the game server the way a view would use it: connect, read the
hello and a few seconds of states, send input, ask for a new round.

    python tests/server_test.py
"""
import json
import socket
import sys
import threading
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

import tempfile                                     # noqa: E402

from heroshooter.net.server import Server          # noqa: E402
from heroshooter.packs import load_build, load_map  # noqa: E402
from heroshooter.replay import Replay, run_headless  # noqa: E402


def read_hello(f):
    """Skip the server's greeting and return the `hello` that describes the round."""
    while True:
        msg = json.loads(f.readline())
        if msg["type"] == "hello":
            return msg


def main():
    # the grid map: both teams must get the same map
    m = load_map(ROOT / "config" / "packs" / "maps" / "undercroft.yaml")
    assert len(m["spawns"]["blue"]) == 6 and len(m["spawns"]["red"]) == 6
    boxes = sorted((round(s["at"][0], 2), round(s["at"][2], 2), s["size"]) for s in m["solids"])
    turned = sorted((round(-s["at"][0], 2), round(-s["at"][2], 2), s["size"]) for s in m["solids"])
    assert boxes == turned, "the map is not the same from both ends"
    assert all((ROOT / "config" / "packs" / s["model"]).exists() for s in m["scenery"] if "model" in s)
    print(f"map ok: {len(m['solids'])} solids, {len(m['scenery'])} pieces, the same from both ends")

    pack = load_build(ROOT / "config" / "builds" / "default.yaml")
    replays = Path(tempfile.mkdtemp())
    server = Server(pack, seed=1, player="bolt", port=0, exit_when_client_leaves=True, log=lambda *_: None,
                    record_to=replays)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    f = sock.makefile("rb")
    hello = read_hello(f)
    assert hello["type"] == "hello" and hello["you"] is not None
    assert len(hello["heroes"]) == 12 and hello["map"]["scenery"] and hello["sounds"]
    start = None
    for i in range(240):                                   # four seconds: the warmup, then walking forward
        state = json.loads(f.readline())
        assert state["type"] == "state"
        me = next(h for h in state["heroes"] if h["id"] == hello["you"])
        if start is None:
            start = me["pos"]
        sock.sendall((json.dumps({"type": "input", "mx": 0, "mz": 1, "yaw": me["yaw"] + 0.3 * (i // 40 % 3), "pitch": 0,
                                  "buttons": ["primary"] + (["jump"] if i % 50 == 0 else [])}) + "\n").encode())
    for i in range(160):                                   # a few more seconds, so the round is long enough to keep
        state = json.loads(f.readline())
    me = next(h for h in state["heroes"] if h["id"] == hello["you"])
    moved = abs(me["pos"][0] - start[0]) + abs(me["pos"][2] - start[2])
    assert moved > 1.0, f"input did not move the hero ({moved:.2f} m)"
    assert state["you"]["abilities"] and len(state["heroes"]) == 12
    print(f"play ok: 240 states, input moved the hero {moved:.1f} m")

    sock.sendall(b'{"type":"restart"}\n')
    while True:
        msg = json.loads(f.readline())
        if msg["type"] == "hello":
            break
    assert json.loads(f.readline())["match"]["phase"] == "warmup"
    print("restart ok: a new round began")
    f.close()
    sock.close()
    thread.join(timeout=3)
    assert not thread.is_alive(), "the server did not stop when the view left"
    print("server ok")

    # the round that was restarted must have been saved, and must replay to the same end
    files = sorted(replays.glob("*.rep"))
    assert files, "no replay was saved"
    replay = Replay(files[0])
    assert replay.matches(pack) and replay.inputs, "the replay has no input or the wrong fingerprint"
    world, drifted = run_headless(replay, pack)
    assert drifted is None and world.tick == replay.ticks, f"the replay went differently from tick {drifted}"
    print(f"replay ok: {replay.ticks} ticks, {sum(len(v) for v in replay.inputs.values())} input changes, {replay.size} bytes, identical when replayed")

    # played back through the server: no player, the same ticks, then it stops
    server = Server(pack, port=0, exit_when_client_leaves=True, log=lambda *_: None, replay=replay, start=2.0)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    f = sock.makefile("rb")
    hello = read_hello(f)
    assert hello["you"] is None and hello["replay"]["player"] is not None
    first = json.loads(f.readline())
    assert first["tick"] == 121, first["tick"]                # started two seconds in
    sock.sendall(b'{"type":"speed","value":8}\n{"type":"seek","by":2}\n')
    while True:
        state = json.loads(f.readline())
        if state["type"] == "state" and state["replay"]["ended"]:
            break
    assert state["tick"] == replay.ticks and not state["replay"]["drifted"]
    f.close()
    sock.close()
    thread.join(timeout=3)
    print("playback ok: started part-way, sped up, skipped ahead, ended on the recorded tick")
    return 0


if __name__ == "__main__":
    sys.exit(main())
