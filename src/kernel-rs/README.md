# The kernel, in Rust

A port of the Python prototype's kernel, standard library and pack loader. It
reads the same `builds` and `packs` files and, from the same seed, plays the
same round as the Python kernel, tick for tick and bit for bit.

It sits beside the Python code and changes none of it. The Python kernel, the
server, the Godot view, the tests and old replays all work as before.

## Build and run

You need Rust (rustup.rs). From the project folder:

    cargo build --release --manifest-path src/kernel-rs/Cargo.toml

    src/kernel-rs/target/release/heroshooter-kernel sim -v            # a round of bots, same report as `python -m heroshooter sim -v`
    src/kernel-rs/target/release/heroshooter-kernel sim --seed 7 --build config/builds/original.yaml
    src/kernel-rs/target/release/heroshooter-kernel bench --rounds 8  # how fast it runs
    src/kernel-rs/target/release/heroshooter-kernel replay NAME.rep   # re-run a recorded match and check it is identical

`--build` defaults to `config/builds/default.yaml`.

## From Python

`python/` is a Python module, `hskernel`, that runs matches in this kernel:
load a build, pick teams, step a match, set each hero's input and read the
state back as a NumPy array. See `python/README.md`.

    pip install ./kernel-rs/python

## Checking it against Python

    python src/kernel-rs/tools/parity.py --all

This steps both kernels side by side and compares, after every tick, every
hero's position, velocity, aim, input, pools, statuses, cooldowns and bot
timer, every deployable, the scores and the clock, as exact bit patterns. It
stops at the first difference and prints it. `--all` covers every game mode
(with the flag's and the hill's state compared too), every map, a mirror
match, a build with tweaks, matches with players joining and leaving
(recorded in Python, replayed in both), and short-rule versions of capture
the flag and king of the hill that reach overtime, sudden death, the hard
limit and a flag going home. It also covers the dnd build: rounds of bots,
and rounds in the open arena with all twelve heroes played by made-up players
who press all sixteen buttons, keep preparing other spells and have their
ultimates nearly free, so that forms, a polymorph, veils, illusions, summons,
parries and a revive all come up. Each of those runs lists what did.

    python src/kernel-rs/tools/parity.py --build config/builds/dnd.yaml --map arena \
        --cheap-ultimates --players --play wizard,druid,warlock,barbarian

does the same for one build and the heroes you name.

    cargo test --release --manifest-path src/kernel-rs/Cargo.toml

runs the tests that need no Python, including snapshot and restore mid-round.

## What is here

    src/world.rs      entities, events, geometric questions, the tick loop, snapshot and restore
    src/shapes.rs     spheres, capsules, boxes and the tests between them
    src/physics.rs    movement against solids
    src/pyrand.rs     Python's random number generator, reproduced exactly
    src/vecm.rs       vectors, and Python's exact min, max, % and hypot
    src/contracts.rs  the effect envelope and its six-step path
    src/ruleset.rs    resources, statuses, damage, defeat, respawn, scoring
    src/effects.rs    effect lists into effect requests
    src/conditions.rs the `when:` questions an ability, an effect or a loadout can ask
    src/forms.rs      a hero's forms, and one hero moving another
    src/abilities.rs  triggers, costs, cooldowns, charge, options, steps, swings, passives
    src/things.rs     projectiles, zones, barriers, walls
    src/walker.rs     walking, jumping, pushes and pulls
    src/nav.rs        the walkability grid and path finding
    src/bots.rs       the bots
    src/defs.rs       pack content, typed
    src/loader.rs     builds, heroes, tweaks, box maps and grid maps
    src/replay.rs     reading and playing back the prototype's replay files
    src/stats.rs      per-hero totals
    src/trace.rs      the state of a world as text, for comparisons
    src/main.rs       the command line
    tools/parity.py   the comparison against Python
    tests/kernel.rs   tests
    python/           the Python module (hskernel), its tests and an example

## What is not here yet

- **The server.** The lobby, the network protocol, replay recording and the
  choice of sound for each event are still Python (`heroshooter/net`,
  `heroshooter/view/audio.py`). The Godot view therefore still talks to the
  Python kernel.
- **The hero file checker.** This loader stops at the first thing it cannot
  load. The full list of readable problems still comes from
  `python -m heroshooter check`.

## Where it differs from the Python kernel

- **Pack scripts.** Hero hooks (`config/packs/heroes/scripts/*.py`) and the ruleset
  classes (`standard.py`, `capture.py`, `hill.py` under `config/packs/rulesets`) are
  Python and cannot run here. The two hooks the packs use (`brute.lifesteal`,
  `beefy_boi.lifesteal`) and all three ruleset classes (team deathmatch,
  capture the flag, king of the hill) are built in, in `src/ruleset.rs`. A
  build that names any other script or ruleset class is refused with a message
  saying which. A change to one of those Python files has to be made here too;
  `tools/parity.py --all` will show whether the two still agree. This is the script sandbox question the main README leaves
  open; it now has to be answered for two languages.
- **YAML.** Python reads a bare `yes`, `no`, `on` or `off` as true or false;
  this loader reads them as text. No file in `packs` or `builds` uses them.
- **Which heroes `all_heroes` loads.** Hero files for different rulesets share
  one folder. Loading "every hero" (the Python module's `load(...,
  all_heroes=True)`, which training drafts from) means every hero tuned for
  the build's ruleset, or for the nearest ruleset it extends that any hero
  names. A build's own teams may still name any hero.
- **What only views use.** The Python kernel also emits a `cone` event and a
  deployable's `noise`, for drawing and sound. Nothing in the game reads
  them, and they are not here.
- **Removed targets.** When one effect in a list removes the thing the list
  was aimed at, Python carries on with the remaining effects against the
  removed object, and this kernel skips them. No compared round was affected:
  the comparison would have stopped at the first tick where it mattered.

## What "identical" was checked on

Linux on x86-64, Python 3.13, Rust 1.97. Sine, cosine and arctangent come from
the system's C library in both kernels, so on one machine they agree. Between
different operating systems the Python kernel can already differ from itself
in the last bit, and the same is true here. Run `parity.py` on the machine
you care about.
