"""Checks multiplayer the way real views use it: a lobby server, several
scripted players on separate connections, one joining late and one leaving.

    python tests/multiplayer_test.py
"""
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter.net.client import ScriptedPlayer   # noqa: E402
from heroshooter.net.server import Server            # noqa: E402
from heroshooter.packs import load_build              # noqa: E402
from heroshooter.replay import Replay, run_headless   # noqa: E402


def pump(player, until, timeout=20.0):
    """Read messages for one player until `until(player)` is true."""
    end = time.time() + timeout
    while not until(player):
        assert time.time() < end, f"{player.name}: timed out"
        assert player.read() is not None, f"{player.name}: the server closed the connection"


def main():
    pack = load_build(ROOT / "config" / "builds" / "default.yaml")
    replays = Path(tempfile.mkdtemp())
    log = []
    server = Server(pack, seed=3, port=0, lobby=True, min_players=2, record_to=replays,
                    exit_when_client_leaves=True, log=log.append)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # --- the lobby: nothing starts until two players have picked a hero and are ready
    ada = ScriptedPlayer("127.0.0.1", server.port, name="Ada", hero="cinder", log=log.append)
    pump(ada, lambda p: p.lobby is not None and p.lobby["you"]["ready"])
    time.sleep(0.3)
    assert server.session is None, "the round started with one player, but two are needed"
    ben = ScriptedPlayer("127.0.0.1", server.port, name="Ben", hero="cinder", log=log.append)   # wants a taken hero
    pump(ben, lambda p: p.hello is not None)
    pump(ada, lambda p: p.hello is not None)
    assert ben.claim and ben.claim != "cinder", "two players got the same hero"
    print(f"lobby ok: Ada is cinder, Ben was moved to {ben.claim}, the round began when both were ready")

    # --- the round: each view is told about its own hero only
    for p in (ada, ben):
        pump(p, lambda q: q.states >= 300)
    a, b = ada.state["you"], ben.state["you"]
    assert a["name"] == "Cinder" and b["id"] != a["id"]
    assert ada.hello["players"] == ben.hello["players"] and len(ada.hello["players"]) == 2
    humans = dict(server.session.humans)          # hero id -> the player on it (bots are everyone else)
    assert set(humans) == {"cinder", ben.claim}
    cinder = server.session.heroes["cinder"]
    assert any(abs(v) > 0 for v in (cinder.input["move_z"],)) or cinder.input["buttons"], "Ada's input is not arriving"
    print("round ok: two players and ten bots, each view gets its own hero's numbers")

    # --- a third player joins the round in progress and takes over a bot
    cy = ScriptedPlayer("127.0.0.1", server.port, name="Cy", hero="ram", log=log.append)
    pump(cy, lambda p: p.hello is not None and p.state is not None)
    for p in (ada, ben):
        pump(p, lambda q: any("Cy joined" in n for n in q.notes))
    assert "ram" in server.session.humans and cy.state["you"]["name"] == "Ram"
    assert cy.state["tick"] > 300, "the late joiner got a new round instead of the one in progress"
    print("join ok: Cy took over Ram part-way through, and the others were told")

    # --- one leaves: a bot takes the hero back
    ben_hero = ben.claim
    ben.close()
    for p in (ada, cy):
        pump(p, lambda q: any("Ben left" in n for n in q.notes))
    assert ben_hero not in server.session.humans, "a bot took Ben's hero over"
    for p in (ada, cy):
        target = p.states + 200
        pump(p, lambda q: q.states >= target)
    print(f"leave ok: a bot took {ben_hero} back and the round carried on")

    # --- everyone leaves: the round is saved, and replays exactly, joins and all
    ticks = server.session.world.tick
    ada.close()
    cy.close()
    thread.join(timeout=5)
    assert not thread.is_alive(), "the server did not stop when the last view left"
    files = sorted(replays.glob("*.rep"))
    assert files, "no replay was saved"
    replay = Replay(files[0])
    # every hero's input is recorded (the bots play from outside the kernel, as players do);
    # the header says which of them were people
    assert sorted(replay.header["people"]) == sorted(["cinder", ben_hero, "ram"]), replay.header.get("people")
    assert len(replay.players) == 12, replay.players
    world, drifted = run_headless(replay, pack)
    assert drifted is None, f"the replay went differently from tick {drifted}"
    print(f"replay ok: {replay.ticks} ticks (round had reached {ticks}), three players, {replay.size} bytes, identical when replayed")

    # --- after a round is decided, everyone goes back to the lobby and can go again; with a slow connection too
    server = Server(pack, seed=4, port=0, lobby=True, min_players=2, lag_ms=120, exit_when_client_leaves=True, log=log.append,
                    scene=True)       # a scene: the test ends its round by hand
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    ada = ScriptedPlayer("127.0.0.1", server.port, name="Ada", hero="cinder", log=log.append)
    ben = ScriptedPlayer("127.0.0.1", server.port, name="Ben", hero="ram", log=log.append)

    def keep_playing(player):            # each player on its own thread, as separate programs would be
        try:
            player.play()
        except (OSError, ValueError):
            pass                         # the test closed the connection

    for p in (ada, ben):
        threading.Thread(target=keep_playing, args=(p,), daemon=True).start()

    def wait(condition, what, timeout=30.0):
        end = time.time() + timeout
        while not condition():
            assert time.time() < end, f"timed out waiting for {what}"
            time.sleep(0.05)

    wait(lambda: ada.states >= 120 and ben.states >= 120, "the first round")
    behind = server.session.world.tick - ada.state["tick"]
    assert 2 <= behind <= 30, f"with 120 ms of lag a view should be a few ticks behind, not {behind}"
    match = server.session.world.state["match"]
    match["scores"]["blue"] = pack.ruleset_cfg["match"]["score_to_win"]        # end the round now
    wait(lambda: server.rounds == 2 and ada.rounds >= 2 and ben.rounds >= 2, "the second round")
    assert "cinder" in server.session.humans
    ada.close()
    ben.close()
    thread.join(timeout=5)
    print(f"again ok: with 120 ms of lag the views ran {behind} ticks behind; after the round everyone met in the lobby and a second round began")
    return 0


if __name__ == "__main__":
    sys.exit(main())
