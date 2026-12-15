"""Does the kernel still play the reference matches exactly as it did?

    python tests/reference_test.py            compare with the stored digests
    python tests/reference_test.py --record   store new ones (after a change that is MEANT to alter play)

Each reference is a bot match of one build and seed. Every tick's full state
(every number, bit for bit) goes into a running hash, and the hash is noted
every ten seconds of play, so a difference is narrowed to the stretch it
first appeared in. The digests are in tests/reference/digests.json.

A change to the kernel that adds something new must leave all of these
alone. A change to a rule the reference matches use will alter them: look at
which builds changed and from when, decide that is what you meant, and
record again.
"""
import hashlib
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
STORE = Path(__file__).resolve().parent / "reference" / "digests.json"

import hskernel as hs  # noqa: E402

BUILDS = ["default.yaml", "original.yaml", "ctf.yaml", "koth.yaml", "dnd.yaml", "dm/pit.yaml", "dm/steps.yaml",
          "dm/catacomb.yaml"]
SEEDS = (1, 2)
TICKS = 3600            # one minute of play
EVERY = 600


def play(build, seed):
    """The running hash of a match's state, noted every EVERY ticks."""
    match = hs.Match(hs.load(str(ROOT / "config" / "builds" / build)), seed=seed)
    digest, notes = hashlib.sha256(), []
    for tick in range(1, TICKS + 1):
        match.advance()
        digest.update(match.trace().encode())
        if tick % EVERY == 0:
            notes.append(digest.hexdigest()[:16])
    return notes


def main():
    record = "--record" in sys.argv[1:]
    stored = {} if record or not STORE.exists() else json.loads(STORE.read_text())
    if not record and not stored:
        print(f"no digests stored in {STORE}; run with --record first")
        return 1
    fresh, failed = {}, 0
    for build in BUILDS:
        for seed in SEEDS:
            key = f"{build} seed {seed}"
            fresh[key] = notes = play(build, seed)
            if record:
                print(f"recorded  {key}")
                continue
            want = stored.get(key)
            if want is None:
                print(f"NEW       {key}: no digest stored (run with --record)")
                failed += 1
            elif want == notes:
                print(f"same      {key}")
            else:
                first = next(i for i, (a, b) in enumerate(zip(want, notes)) if a != b)
                print(f"DIFFERENT {key}: first differs between {first * EVERY / 60:.0f} s and {(first + 1) * EVERY / 60:.0f} s of play")
                failed += 1
    if record:
        STORE.parent.mkdir(parents=True, exist_ok=True)
        STORE.write_text(json.dumps(fresh, indent=1) + "\n")
        print(f"\n{len(fresh)} reference matches recorded in {STORE.relative_to(ROOT)}")
        return 0
    print(f"\n{len(fresh) - failed} of {len(fresh)} reference matches play as recorded")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
