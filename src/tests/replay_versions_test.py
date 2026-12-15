"""Replays written by earlier versions of the game are still read correctly.

    python tests/replay_versions_test.py        (from the src folder)

The three files in tests/old_replays were written by the game as it was
before a replay carried its own list of buttons:

    replay_v1.rep   version 1: one player, heroes by id
    replay_v2.rep   version 2: two players joining and leaving
    replay_v3.rep   version 3: a seat replay (the kind training writes)

For each, the players, every input record and every change of control must
come out exactly as that version's own reader gave them (the fingerprints
below are of what it gave). A file written now (version 4 or 5) must also read
back as written, with buttons the old versions never had.

Whether an old replay still PLAYS the same depends on whether the heroes and
rules have changed since, which is what a replay's fingerprint is for; this
test is about reading.
"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from heroshooter import replay as rp  # noqa: E402

OLD = {
    "replay_v1.rep": (1, ["bolt"], 900, 900, "4c851875897ceae3"),
    "replay_v2.rep": (2, ["bolt", "cinder"], 900, 1400, "f97dd928959e4163"),
    "replay_v3.rep": (3, ["blue:0", "blue:3", "red:0"], 900, 2700, "ddf9ba9a4920d0f5"),
}


def as_read(r):
    """What a reader got from a file, in a form that can be compared and fingerprinted."""
    body = {"players": r.players, "by_seat": r.by_seat,
            "inputs": {k: sorted([tick, list(v)] for tick, v in s.items()) for k, s in r.inputs.items()},
            "control": sorted([tick, list(map(list, c))] for tick, c in r.control.items()), "ticks": r.ticks}
    return json.loads(json.dumps(body))


def fingerprint(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def test_old_files():
    for name, (version, players, ticks, records, expected) in OLD.items():
        r = rp.Replay(HERE / "old_replays" / name)
        assert r.header["version"] == version, (name, r.header["version"])
        assert r.players == players and r.ticks == ticks, (name, r.players, r.ticks)
        assert sum(len(v) for v in r.inputs.values()) == records, name
        assert list(r.buttons) == list(rp.OLD_BUTTONS) and not r.unknown_buttons, (name, r.buttons)
        assert fingerprint(as_read(r)) == expected, f"{name}: read differently from the version that wrote it"
        print(f"ok    {name}: version {version}, {len(players)} players, {records} input records, read as it was written")


def test_new_files():
    every = set(rp.BUTTON_BITS)
    with tempfile.TemporaryDirectory() as tmp:
        inputs = {"blue:0": {0: rp.pack_input(1.0, -1.0, 0.5, -0.25, every),
                             7: rp.pack_input(0.0, 0.5, -3.0, 1.0, {"melee", "ability_8", "interact"})},
                  "red:1": {3: rp.pack_input(0.25, 0.0, 2.0, 0.0, {"primary", "crouch"})}}
        choices = [[5, "blue:0", "ability_1", "fireball"]]
        path = rp.save_seat_replay(Path(tmp) / "new.rep", build="default.yaml", fingerprint="x", seed=1,
                                   teams={"blue": ["a", "b"], "red": ["c", "d"]}, inputs=inputs, ticks=10, tick_rate=60,
                                   checks=[], final=0, scores={"blue": 0, "red": 0}, winner=None, finished=False,
                                   map_id="arena", choices=choices)
        r = rp.Replay(path)
        assert r.header["version"] == rp.SEAT_VERSION and list(r.buttons) == list(rp.BUTTON_BITS)
        assert r.inputs == inputs, "a file written now did not read back as written"
        assert r.choices == {5: [("blue:0", "ability_1", "fireball")]}, r.choices
        # a file from a later version with a button this one does not have: read, and the button noted
        raw = path.read_bytes()
        import zlib
        body = zlib.decompress(raw[len(rp.MAGIC):])
        head, rest = body.split(b"\n", 1)
        header = json.loads(head)
        header["buttons"] = ["jump", "primary", "wave"] + [b for b in rp.BUTTON_BITS if b not in ("jump", "primary")][:13]
        later = Path(tmp) / "later.rep"
        later.write_bytes(rp.MAGIC + zlib.compress(json.dumps(header, separators=(",", ":")).encode() + b"\n" + rest, 9))
        r = rp.Replay(later)
        assert "wave" in r.unknown_buttons, r.unknown_buttons
        first = r.inputs["blue:0"][0][4]
        names = {n for i, n in enumerate(rp.BUTTON_BITS) if first & (1 << i)}
        assert "jump" in names and "primary" in names and len(names) == 15, names     # all 16 bits were set: 15 are known here
    print(f"ok    files written now: version {rp.SEAT_VERSION}, {len(rp.BUTTON_BITS)} buttons, option choices, "
          "and a later file's unknown button is noted and left out")


if __name__ == "__main__":
    test_old_files()
    test_new_files()
    print("replay versions ok")
