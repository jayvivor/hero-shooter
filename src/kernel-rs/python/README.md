# hskernel: the Rust kernel from Python

A Python module whose matches run in the Rust kernel. Your code decides what
each hero presses; the match itself runs at Rust speed.

## Install

You need Rust (rustup.rs) and Python 3.10 or newer. From the project folder:

    pip install ./kernel-rs/python

Run that again after changing anything under `kernel-rs`. NumPy is needed for
`observe`, `set_inputs` and `visibility`, and for nothing else.

## Use

```python
import hskernel as hs

pack = hs.load("config/builds/default.yaml")
print(hs.play(pack, seed=1))               # a whole match of bots: winner, scores, ticks, stats
```

Driving heroes yourself:

```python
match = hs.Match(pack, seed=1, players="all")     # or players=[0, 3]; everyone else is a bot
while not match.over:
    obs = match.observe()                         # numpy, one row per hero; columns are pack.hero_columns
    for i in range(len(match.heroes)):
        match.set_input(i, move_z=1.0, yaw=0.5, buttons=["primary"])
    match.step(6)                                 # play 6 ticks
print(match.winner, match.scores)
```

Teams chosen at run time (a draft):

```python
everything = hs.load("config/builds/default.yaml", all_heroes=True)   # reads every hero file once
print(everything.roles)                                         # {"dps": [...], "healer": [...], "tank": [...]}
pack = everything.with_teams({"blue": ["bolt", "vesper", "ram"], "red": ["bolt", "marrow", "brute"]})
match = hs.Match(pack, seed=2)
```

The same hero can be on both teams. Team names must be ones the map has
spawn points for (`pack.map_teams`).

`examples/random_agents.py` is a complete loop of that shape.

## What there is

`hs.load(build, teams=None, all_heroes=False)` returns a `Pack`.

| On a `Pack` | |
| --- | --- |
| `heroes` | every hero loaded: id, name, role, abilities |
| `roles` | role -> hero ids |
| `teams` | team -> hero ids |
| `with_teams(teams)` | the same content with other teams |
| `hero_columns` | the names of the columns `observe()` returns |
| `tick_rate`, `round_time`, `score_to_win`, `map`, `map_teams`, `ruleset` | the numbers a match runs by |
| `mode`, `mode_settings` | the game mode ("team_deathmatch", "capture_the_flag", "king_of_the_hill") and its own numbers |
| `zones` | the map's named areas: a hill, a flag spot, goals |

`hs.Match(pack, seed=1, players=None, events=False)` starts a match. Heroes
are numbered from 0 in the order `match.heroes` lists them.

| On a `Match` | |
| --- | --- |
| `step(ticks=1)` | play; returns True once the match is over |
| `run(seconds=None)` | play to the end; returns the result |
| `set_input(hero, move_x, move_z, yaw, pitch, buttons)` | what one hero is asked to do until told otherwise |
| `set_inputs(rows)` | the same for every hero at once: rows of (move_x, move_z, yaw, pitch, button mask) |
| `set_controller(hero, "player" or "bot")` | hand a hero to your code, or back to a bot |
| `choose(hero, slot, ability)` | where a hero has several options for one slot (a wizard's spells), prepare this one; returns whether it changed |
| `observe()` | every hero as numbers (numpy) |
| `hero(hero)` | everything about one hero, by name |
| `things()` | projectiles, zones, barriers and walls in the world |
| `sees(a, b)`, `visibility()` | whether walls block the line between two heroes |
| `raycast(origin, direction)`, `lidar(hero, rays)` | distance to walls |
| `objective()` | where the mode's objective stands: the flag (state, position, carrier, timers) or the hill (owner, claimer, meters, stage) |
| `events()` | what happened since the last call (needs `events=True`) |
| `stats()` | eliminations, deaths, damage, healing, ability uses |
| `snapshot()`, `restore(snapshot)`, `clone()` | go back to a moment, or branch from it |
| `tick`, `time`, `phase`, `over`, `winner`, `scores` | where the match stands |

`hs.BUTTONS` lists the button names; `hs.button_mask(names)` turns names into
the number `set_inputs` takes. There are sixteen: the first seven are the
ones there always were (primary, secondary, ability_1, ability_2, ultimate,
reload, jump), in the same places, so a mask made before still means the same.
The training code presses only those seven (`BUTTONS` in `training/evolve.py`),
which keeps its networks the shape they were trained with.

A hero in a form (a druid as a bear) is still that hero: `pack.heroes` lists
heroes, each with the names of its `forms`, and the `hero` column of
`observe()` does not change. `match.hero(i)` gives the `form` it is in and the
`abilities` it has right now.

## Running matches side by side

`step`, `run` and `hs.play` let other Python threads run while they work, so
a thread pool plays several matches at once on several cores:

```python
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor() as pool:
    results = list(pool.map(lambda seed: hs.play(pack, seed=seed), range(100)))
```

A `Pack` can be shared between threads. A `Match` belongs to one thread at a time.

## Tests

    python src/kernel-rs/python/tests/test_bindings.py

Three of them step this module and the Python kernel side by side and compare
every tick as exact bit patterns: a round of bots, a match where all twelve
heroes are driven from Python, and a drafted 4v4 with one hero on both teams.

## Things to know

- Input is used as given. Unlike the server, nothing rounds it or limits
  pitch; only numbers that are not finite are refused.
- `observe()` holds the ruleset's resources and statuses. A hero's own extra
  pools are in `hero(i)["resources"]`.
- `sees` and `lidar` test walls only. They do not model what a hero is
  facing, and the kernel has no field of view; an agent given the whole
  `observe()` array knows where everyone is.
