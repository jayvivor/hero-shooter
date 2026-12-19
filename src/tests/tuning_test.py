"""Tuning mode: a match that follows its pack's files and the view's sliders.

    python tests/tuning_test.py

Works on a copy of the sample packs in a temporary folder, so nothing in
config/ is touched.
"""
import json
import math
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from heroshooter.net.server import Server                           # noqa: E402
from heroshooter.packs import create_world, load_build              # noqa: E402
from heroshooter.tuning import Tuner, numbers, set_number           # noqa: E402

WALK = "packs/heroes/bolt.yaml|movement.walk_speed"
SCALE = "packs/rulesets/standard/ruleset.yaml|movement.speed_scale"
STEP = "packs/sounds/sounds.yaml|step.volume"


class Bench:
    """A copy of the sample packs, a tuner on it, and a server with a round under way."""

    def __init__(self, build="default.yaml", hero="bolt"):
        self.folder = Path(tempfile.mkdtemp(prefix="hs-tuning-test-"))
        shutil.copytree(ROOT / "config" / "sample", self.folder, dirs_exist_ok=True)
        self.tuner = Tuner(self.folder / "builds" / build, log=lambda *a: None)
        self.notes = []
        self.server = Server(self.tuner.load(), seed=4, player=hero, port=0, tuner=self.tuner, log=self.notes.append)
        self.server.start_round()
        self.hero = hero

    @property
    def session(self):
        return self.server.session

    def me(self):
        return self.session.heroes[self.hero]

    def slide(self, ident, value):
        key = self.tuner.set(ident, value)
        assert key is not None, f"no number at {ident}"
        self.server._tune_dirty.add(key)
        self.server.apply_tuning()

    def save(self, rel, change):
        """Edit a real file, as an editor would, and let the server notice."""
        path = self.folder / rel
        path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
        for _ in range(3):                      # a file is taken once it has stopped changing
            self.server._tune_dirty |= self.tuner.poll()
        self.server._tune_files = True
        self.server.apply_tuning()

    def speed(self):
        """How fast this view's hero goes when it walks forward, in metres a second."""
        session, me = self.session, self.me()
        world = session.world
        while world.state["match"]["phase"] != "playing":
            session.step()
        session.set_control(self.hero, "Tester")
        best = 0.0
        self.turns = getattr(self, "turns", 0) + 1      # there and back, so it never ends up against a wall
        yaw = 0.0 if self.turns % 2 else math.pi
        for _ in range(45):
            session.apply_input(self.hero, {"mx": 0.0, "mz": 1.0, "yaw": yaw, "pitch": 0.0, "buttons": []})
            session.step()
            best = math.hypot(me.vel[0], me.vel[2])     # the speed it settles at
        return best

    def close(self):
        self.server.listener.close()
        self.tuner.close()
        shutil.rmtree(self.folder, ignore_errors=True)


def test_one_number_in_a_file():
    text = ("# a hero\nmovement:\n  walk_speed: 5.5         # metres per second\n  jump: {height: 1.2, count: 2}\n"
            "at: [1, 2, 3]\nsteps:\n  - {damage: 40}   # ouch\n")
    found = {".".join(map(str, p)): v for p, v, *_ in numbers(text)}
    assert found == {"movement.walk_speed": 5.5, "movement.jump.height": 1.2, "movement.jump.count": 2.0,
                     "steps.0.damage": 40.0}, found
    out = set_number(text, ("movement", "walk_speed"), 7.25)
    assert out == text.replace("5.5 ", "7.25 "), out
    out = set_number(out, ("steps", 0, "damage"), 55)
    assert "- {damage: 55}   # ouch" in out and "# metres per second" in out and "at: [1, 2, 3]" in out
    assert set_number(text, ("movement", "jump", "count"), 3.0).count("count: 3}") == 1, "a whole number stays whole"
    assert set_number(text, ("nothing", "here"), 1) is None
    return "one number changed in place: comments, spacing and everything else left alone"


def test_a_slider_changes_the_running_match():
    b = Bench()
    try:
        before = b.speed()
        tick = b.session.world.tick
        b.slide(WALK, 11.0)
        assert b.session.world.tick == tick, "the match carried on: it was not started again"
        after = b.speed()
        assert abs(before - 5.5) < 0.3 and abs(after - 11.0) < 0.5, (before, after)
        b.slide(SCALE, 0.5)                             # everyone, in the ruleset
        halved = b.speed()
        assert abs(halved - 5.5) < 0.4, halved
        on_disk = (b.folder / "packs" / "heroes" / "bolt.yaml").read_text()
        assert "walk_speed: 11" not in on_disk, "a slider never writes to the pack's own files"
        b.server.tune_message(None, {"type": "tune_reset"})
        b.server.apply_tuning()
        assert abs(b.speed() - before) < 0.3 and not b.tuner.changes
        return f"walking {before:.1f} m/s, 11.0 after the slider, {halved:.1f} with everyone at half speed, then reset"
    finally:
        b.close()


def test_a_saved_file_changes_the_running_match():
    b = Bench()
    try:
        b.slide(WALK, 8.0)
        tick = b.session.world.tick
        health = b.me().state["res"]["health"]
        was = health["max"]
        b.me().state["res"]["health"]["value"] = was / 2
        b.save("packs/heroes/bolt.yaml", lambda t: set_number(t, ("resources", "health", "max"), was * 2))
        health = b.me().state["res"]["health"]
        assert health["max"] == was * 2 and abs(health["value"] - was) < 1e-6, dict(health)
        assert b.session.world.tick == tick
        assert abs(b.speed() - 8.0) < 0.4, "the slider's change is kept when the same file is saved"
        assert any("Applied: bolt.yaml" in n for n in b.notes), b.notes[-3:]
        # a file with a mistake is reported and the match carries on with what it had
        b.save("packs/heroes/bolt.yaml", lambda t: t.replace("movement:", "movement: [", 1))
        assert any("problem" in n and "bolt" in n for n in b.notes[-2:]), b.notes[-2:]
        b.session.step()
        return "twice the health pool, still half full; the slider kept; a broken save reported and ignored"
    finally:
        b.close()


def test_a_change_of_shape_starts_the_round_again():
    b = Bench()
    try:
        for _ in range(120):
            b.session.step()
        first = b.session

        def drop_an_ability(text):
            data = load_build(b.folder / "builds" / "default.yaml").heroes["bolt"]["abilities"]
            name = next(n for n, ab in data.items() if ab["slot"] not in ("primary", "ultimate", "reload"))
            return text.replace(f"\n  {name}:", f"\n  {name}_renamed:", 1)

        b.save("packs/heroes/bolt.yaml", drop_an_ability)
        assert b.session is not first and b.session.world.tick == 0, b.notes[-2:]
        assert any("Round restarted" in n and "abilities" in n for n in b.notes), b.notes[-3:]
        return "an ability renamed in a saved file: " + next(n for n in b.notes if "restarted" in n).split(": ", 1)[1]
    finally:
        b.close()


def test_export():
    b = Bench()
    try:
        assert b.tuner.export() == (None, [])
        b.slide(WALK, 7.0)
        b.slide(SCALE, 1.3)
        b.slide(STEP, 0.2)
        folder, lines = b.tuner.export()
        hero = (folder / "packs" / "heroes" / "bolt.yaml").read_text()
        original = (b.folder / "packs" / "heroes" / "bolt.yaml").read_text()
        assert "walk_speed: 7.0" in hero and hero.count("#") == original.count("#") and len(hero.splitlines()) == len(original.splitlines())
        assert "speed_scale: 1.3" in (folder / "packs" / "rulesets" / "standard" / "ruleset.yaml").read_text()
        assert sum(1 for f in folder.rglob("*.yaml")) == 3
        notes = (folder / "changes.txt").read_text()
        assert "movement.walk_speed: 5.5 -> 7" in notes and "step.volume" in notes, notes
        assert folder.parent == b.folder / "tuned"
        # the exported files are a pack: copied over the originals they load and play
        shutil.copytree(folder / "packs", b.folder / "packs", dirs_exist_ok=True)
        world, _ = create_world(load_build(b.folder / "builds" / "default.yaml"), seed=1)
        for _ in range(60):
            world.step()
        return f"3 changed files with their comments, and changes.txt: {notes.splitlines()[4].strip()}"
    finally:
        b.close()


def test_a_view_over_the_wire():
    """A real connection: the view is told the sliders, moves one, changes a sound and exports."""
    b = Bench()
    stop = threading.Event()
    try:
        b.server.session = None                         # let the first view start the round, as in play
        b.server.rounds = 0
        thread = threading.Thread(target=lambda: b.server.run(give_up=stop.is_set), daemon=True)
        thread.start()
        sock = socket.create_connection(("127.0.0.1", b.server.port), timeout=5)
        sock.settimeout(5)
        buf, seen = b"", {}

        def send(msg):
            sock.sendall((json.dumps(msg) + "\n").encode())

        def wait_for(kind, test=lambda m: True, seconds=8.0):
            nonlocal buf
            end = time.time() + seconds
            while time.time() < end:
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = json.loads(line)
                    seen[msg["type"]] = seen.get(msg["type"], 0) + 1
                    if msg["type"] == kind and test(msg):
                        return msg
                buf += sock.recv(1 << 20)
            raise AssertionError(f"no {kind!r} message; saw {seen}")

        hello = wait_for("hello")
        assert hello.get("tuning") is True and hello["sounds"]["step"]["volume"] > 0
        sliders = wait_for("tunables")
        names = [g["name"] for g in sliders["groups"]]
        assert names[0] == "My hero: Bolt" and names[1].startswith("Everyone") and "Sounds" in names, names[:4]
        row = next(r for r in sliders["groups"][0]["rows"] if r["id"] == WALK)
        assert row["value"] == 5.5 and row["min"] == 0 and row["max"] > 11
        send({"type": "tune", "id": WALK, "value": 9.5})
        wait_for("retuned")
        send({"type": "tune", "id": STEP, "value": 0.15})
        quiet = wait_for("sounds")
        assert quiet["sounds"]["step"]["volume"] == 0.15
        send({"type": "tune_pause", "value": True})
        wait_for("tune_note", lambda m: m.get("paused") is True)
        a = wait_for("state")["tick"]
        assert wait_for("state")["tick"] == a, "paused: the round stands still"
        send({"type": "tune_pause", "value": False})
        send({"type": "tune_export"})
        note = wait_for("tune_note", lambda m: "Exported" in m["text"])
        assert "2 file(s)" in note["text"] and note["changed"] == 2, note
        sock.close()
        return f"sliders in {len(names)} groups; a move answered with new numbers; a sound made quieter; paused; exported"
    finally:
        stop.set()
        b.close()


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            print(f"ok    {name[5:]:44} {fn()}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name[5:]:44} {exc}")
    print(f"\n{len(tests) - failed} of {len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
