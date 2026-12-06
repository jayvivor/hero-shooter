"""The smallest complete loop: every hero is driven from Python.

Each "agent" here is just a random matrix that turns what a hero can see into
what it presses. It is the shape a training loop has, with nothing learned:

    look (observe)  ->  decide (your code)  ->  press (set_inputs)  ->  step

Run from the project folder:

    python src/kernel-rs/python/examples/random_agents.py
"""
import time
from pathlib import Path

import numpy as np

import hskernel as hs

ROOT = Path(__file__).resolve().parents[4]
DECIDE_EVERY = 6          # ticks between decisions: 10 decisions a second at 60 ticks a second

# Every hero file is loaded once; any of them can then be put on a team.
pack = hs.load(ROOT / "config" / "builds" / "default.yaml", all_heroes=True)
roles = pack.roles
print("roles:", {role: len(ids) for role, ids in roles.items()})

# A draft would go here. This one takes the first two heroes of each role for both teams.
picks = [hero for ids in roles.values() for hero in ids[:2]]
pack = pack.with_teams({"blue": picks, "red": picks})

match = hs.Match(pack, seed=7, players="all")
columns = pack.hero_columns
n = len(match.heroes)
dice = np.random.default_rng(0)
brains = dice.normal(size=(n, len(columns), 4 + len(hs.BUTTONS)))      # one random "network" per hero
bits = 1 << np.arange(len(hs.BUTTONS))

started = time.perf_counter()
while not match.over and match.time < 60.0:
    obs = match.observe()                                # one row per hero, one column per name in `columns`
    out = np.tanh(np.einsum("hc,hco->ho", obs / 50.0, brains))
    inputs = np.empty((n, 5))
    inputs[:, 0:2] = out[:, 0:2]                         # move right/left, forward/back
    inputs[:, 2] = obs[:, columns.index("yaw")] + out[:, 2] * 0.5      # turn a little from where it faces
    inputs[:, 3] = out[:, 3]                             # look up or down
    inputs[:, 4] = (out[:, 4:] > 0) @ bits               # which buttons are down
    match.set_inputs(inputs)
    match.step(DECIDE_EVERY)
elapsed = time.perf_counter() - started

print(f"{match.tick} ticks ({match.time:.0f}s of play) in {elapsed:.2f}s: {match.tick / elapsed / 60:.0f}x real time")
print("scores:", match.scores, "winner:", match.winner)
for row in match.stats():
    print(f"  {row['name']:16} {row['team']:5} elims {row['elims']}  deaths {row['deaths']}  damage {row['damage']:.0f}")
