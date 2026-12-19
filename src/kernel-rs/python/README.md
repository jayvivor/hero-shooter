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

## The Kernel API: a whole match as data, and scenes

The game server and the tools read a match through these (by entity id, not
by hero index), usually through `heroshooter/compat.py`, which wraps them in
the old Python kernel's `world` object.

| Reading | |
| --- | --- |
| `entity(id)`, `entities(solids=False)` | an entity, whole: every field, its gameplay state under `"state"` |
| `match_state()` | phase, clock, scores, respawns, the game mode's own state |
| `raw_events()` | what happened since the last call: name, tick, fields (the match must be made with `events=True`) |
| `hidden_from(team)` | heroes a team cannot see (veils) |
| `los(a, b)`, `raycast(origin, direction)` | is there a clear line between two points; distance to the first wall |
| `path(start, goal)`, `clear_line(a, b)`, `walkable(x, z)` | the walking route between two ground points, and whether a hero can walk or stand there |
| `mode_goal(id)` | where the game mode would send a hero (a flag, a spot on the hill) |
| `checksum()` | the number a replay stores to check a match is going the same way |

| Playing (always allowed) | |
| --- | --- |
| `advance()` | one tick, whether or not the round is over |
| `patch(id, ["input", "yaw"], 0.5)`, `patch(id, ["controller"], "human")` | what a hero is asked to do, and who asks |
| `take_control(id, who)`, `apply_packed(id, record)`, `choose_for(id, slot, ability)` | as a replay does them |

| Scene tools (only on a scene) | |
| --- | --- |
| `patch(id, path, value)` | set anything else: `["pos"]`, `["state", "res", "health", "value"]`, `["state", "statuses", "burning"]`, ... |
| `patch_match(path, value)` | `["phase"]`, `["scores", team]`, `["hill", "meter", team]`, ... |
| `apply_effects(source, target, effects)` | effects written as a hero file writes them, as YAML or JSON text |
| `deploy(owner, spec)` | one of a hero's deployables; `spec` is a `deploy` step's body as text |
| `defeat(target, by)`, `end_round(winner)`, `tick_mode(dt)`, `check_round_end()`, `settle()` | |
| `retune(pack)` | carry on with the same build loaded again: its numbers change, the match does not start over. `ValueError` says why when it must (different heroes, abilities, deployables, resources or map). Tuning mode uses this |

A scene is a match made with `Match(pack, scene=True)`. On any other match
the scene tools raise `RuntimeError`: a match that can be recorded can only be
played. `match.export_scene()` works on any match at any tick, and
`Match(pack, scene=that)` carries on from it as a scene.

`replay_read(path)` and `replay_write(path, header, players, inputs)` read and
write replay files (every version is read). `hs.KERNEL` is a hash of the
kernel's source, which is part of a replay's fingerprint.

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
