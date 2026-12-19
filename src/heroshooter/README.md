# Hero shooter framework: prototype

A playable prototype of the framework: heroes defined in YAML, three game modes,
maps, bots, a kernel and a Godot view.

It runs as two programs on your machine, the way the design says a game
always should:

- **The kernel** runs the game: rules, physics, bots. It is written in Rust
  (`kernel-rs`); the game server around it is Python and is a local server.
  The Python kernel this began with is still in `heroshooter/kernel` and
  `heroshooter/stdlib`, unused (see "Which kernel plays" below).
- **The view** (Godot) connects to it, draws what it reports, plays sound and
  sends back your keys and mouse. It holds no game rules.

## Run it

You need Python 3.10 or newer, Rust (free, from rustup.rs; it builds the
kernel) and Godot 4.7 or newer (free, from godotengine.org; it is one program,
with nothing to install). From the project folder:

    pip install pyyaml
    pip install ./src/kernel-rs/python      # builds the Rust kernel; run again after changing it

Then either of these:

**From a terminal.** In the `src` folder, tell it where Godot is, once, and it starts both halves:

    python -m heroshooter godot --godot "/path/to/Godot"
    python -m heroshooter godot --hero brute       # pick your hero (any id in the build)
    python -m heroshooter godot --watch            # watch twelve bots
    python -m heroshooter godot --build ../config/builds/ctf.yaml     # Capture the Flag
    python -m heroshooter godot --build ../config/builds/koth.yaml    # King of the Hill

Setting the `GODOT` environment variable to that path saves typing it. On
some systems the command is `python3`.

**From Godot.** Open the `src/godot` folder in the Godot editor (Import, then
pick `src/godot/project.godot`) and press Play (F5). You get a menu:

- **Game** picks what to play: Team Deathmatch, Capture the Flag or King of
  the Hill. The list is every file in the `config/builds` folder, so a build you add
  shows up here.
- **Play alone** starts the kernel on your machine (it runs `serve.py` with
  whatever `python3` or `python` it finds) and opens the lobby, where you
  pick a hero and press Ready.
- **Host a game others can join** does the same, and lets other machines in.
- **Join** connects to a game someone else is running, by address.

If the menu says it could not start the game, start the kernel by hand in a
terminal (`python serve.py --lobby`, in the project folder) and Join `127.0.0.1:47600`; the terminal
will show what went wrong.

## Playing with other people

One machine runs the kernel; everyone's view connects to it. Heroes nobody
picks are played by bots.

    python -m heroshooter godot --lobby --open            # host, and open your own view
    python -m heroshooter serve --lobby --open            # or host with no view (a dedicated server)
    python -m heroshooter godot --join 192.168.1.20:47600 # join someone else's game

- In the lobby, click a hero to take it, then Ready. The round starts when
  everyone who took a hero is ready. `--min-players 4` waits for four.
- You can join a round that is already going: pick any hero a bot is
  playing and you take it over. If you leave, a bot takes it back.
- After a round, Enter takes everyone back to the lobby.
- `--open` is what lets other machines connect. Without it the kernel only
  answers this computer. The port is 47600 unless you pass `--port`.

**Everyone must have the same packs.** Each view reads heroes, models and
sounds from its own copy of the `config/packs` folder. Nothing checks that yet; if
your copy differs from the host's, you will see the wrong things.

**There is no prediction yet.** Your hero moves when the kernel says so, so
you feel your ping as delay on your own movement. On one network that is
invisible. `--lag 100` on the host imitates a 100 ms connection for everyone,
to feel what that is like.

### A test bed in Docker

`compose.yaml` runs the kernel and three scripted players, each in its own
container with its own network address:

    docker compose up --build

Then Join `127.0.0.1:47600` from the Godot view. Ada, Ben and Cy are already
in the lobby; pick a hero and press Ready. `LAG_MS=120 docker compose up`
adds delay, and `MIN_PLAYERS=3` lets the robots start without you. Rounds
are saved to `data/replays`.

The scripted players are not the kernel's bots. Each is a separate program
on a separate connection, sending input the way a person's view does, which
is the point of the test. They are also much worse at the game: they walk
straight at the nearest enemy and get stuck on walls.

### Other commands

Like the ones above, these are run from the `src` folder.

    python -m heroshooter sim -v               # no window: run a round, print the result
    python -m heroshooter check                # check every hero file
    python -m heroshooter serve                # the kernel on its own, waiting for a view
    python -m heroshooter client --join HOST:PORT   # a scripted player with no screen (for testing)
    python -m heroshooter sounds               # list the sound names (add a name to hear it, or --all)
    python -m heroshooter play                 # the old pygame debug view (see below)

### The pygame debug view

The first view still works and needs no Godot: `pip install pygame-ce numpy`,
then `python -m heroshooter play` (or `watch`). It runs the kernel in the same
process and draws heroes at reduced detail and maps as plain boxes. It is
useful for checking hit shapes (H) and for running without a graphics card.
`python -m heroshooter bake` and `bake-sounds` prepare models and sounds
after you change them; both need pygame and numpy.

## Game modes

A game mode is a ruleset pack. A build picks one, with a map that has the
areas that mode needs.

| Build | Mode | Ruleset | Map |
| --- | --- | --- | --- |
| `config/builds/default.yaml` | Team Deathmatch | `standard` | The Undercroft |
| `config/builds/ctf.yaml` | Capture the Flag | `capture` | The Long Hall |
| `config/builds/koth.yaml` | King of the Hill | `hill` | The Undercroft |

**Capture the Flag.** One flag starts in the middle. Touch it to carry it. It
drops where you are defeated, and anyone can pick it up; left alone for 20
seconds it goes back to the middle. Your goal is deep on the other team's
side, halfway between the middle and their spawn. Stand in it with the flag,
with no enemy inside, for 1 second to score. The flag is then gone for 10
seconds and comes back in the middle. First to 3, or most captures after 5
minutes; level is a draw.

**King of the Hill.** The hill starts neutral. A team claims it by being on
it with no enemy on it for 1 second. The owner keeps it, and its meter keeps
filling, until the other team claims it the same way; who stands where in
between does not matter. A meter takes 100 seconds of ownership to fill. With
a full meter the owner wins as soon as no enemy has touched the hill for 1
second. Three time limits stop a fight lasting for ever: after 4:00 every
defeat adds a second to everyone's respawn time, after 6:00 nobody respawns,
and at 8:00 the match is a draw.

Every number above is a line in the mode's `ruleset.yaml`
(`config/packs/rulesets/capture`, `config/packs/rulesets/hill`). Both files start with
`extends: standard`, which means "everything not written here is the standard
ruleset's", so heroes play the same in every mode.

How a mode is put together, if you want to write another:

- **The map names areas.** A legend entry in a grid map can carry
  `zone: {name: hill, radius: 7}`, or `zone: {name: goal, team: blue,
  radius: 5}`. A zone is a circle on the ground. A box map lists them under
  `zones:`. A ruleset says which zones it needs, and a build that pairs it
  with a map that lacks them is refused when it loads.
- **The ruleset holds the rules.** It subclasses the base ruleset and fills in
  a few hooks: `tick_mode` (run every tick), `respawn_delay`, `objective`
  (what views should draw) and `bot_goal` (where the mode wants each bot).
  All of its state is in `world.state["match"]`, so snapshots and replays
  work with nothing extra.
- **The flag is not a physics object.** It is a few lines of match state:
  where it is, who has it, and its timers.
- **Views draw what they are told.** The server sends an `objective` block
  each tick (zones, the flag, meters) and the Godot view draws rings, a flag
  with a tall beam, and a line under the score. It knows no rules.

Bots play the objective in a simple way. In Capture the Flag they go for the
flag, the carrier runs for the goal, team-mates stay near the carrier, and
the other team splits between hunting the carrier and standing in the goal to
block it. In King of the Hill each bot walks to its own spot on the hill.

## The hero sets

| Build | Heroes | How they look |
| --- | --- | --- |
| `config/builds/default.yaml` (and `ctf`, `koth`) | Bolt, Cinder, Shiv, Gravehook, Marrow, Vesper, Barkeep, Tagalong, Tombstone, Sir Block, Brute, Ram | KayKit character models, animated |
| `config/builds/original.yaml` | Shooterman, Arso, The Glove, Mr. Wright, Necrotica, L'Hopital, Garden Guardian, Vell Crow, Cold Shoulder, Body Block, Beefy Boi, Bouncer | drawn from their hit shapes |
| `config/builds/dnd.yaml` | Barbarian, Fighter, Paladin, Ranger, Warlock, Monk, Rogue, Wizard, Bard, Cleric, Druid, Sorcerer | KayKit models, recoloured (see "The dnd build") |

    python -m heroshooter play --build ../config/builds/original.yaml

Each new hero keeps the kit of the original hero in the same role, renamed to
suit the model. Both sets of hero files live side by side in `config/packs/heroes`.

| Role | New hero | Model | Kit from |
| --- | --- | --- | --- |
| Poke DPS | Bolt | Rogue, crossbow | Shooterman |
| Control DPS | Cinder | Mage, staff | Arso |
| Melee DPS | Shiv | Hooded Rogue, knives | The Glove |
| Displacement DPS | Gravehook | Skeleton Rogue, crossbow | Mr. Wright |
| Sustain healer | Marrow | Skeleton Mage, staff | Necrotica |
| Burst healer | Vesper | Mage, spellbook, recoloured | L'Hopital |
| Party healer | Barkeep | Barbarian, mug, recoloured | Garden Guardian |
| Pocket healer | Tagalong | Skeleton Minion | Vell Crow |
| Bunker tank | Tombstone | Skeleton Warrior, blade and shield | Cold Shoulder |
| Shield tank | Sir Block | Knight, sword and shield | Body Block |
| Brawl tank | Brute | Barbarian, great axe | Beefy Boi |
| Displacement tank | Ram | Knight, greatsword, recoloured | Bouncer |

The free KayKit packs hold nine different characters, not twelve. Vesper,
Barkeep and Ram reuse a body with different gear and colours.

The new heroes stand at the models' own size: about 2.2 m for a standard hero,
2.5 to 2.6 m for the tanks and 1.8 m for Tagalong. Their hit shapes, eye
heights and melee reach are sized to match. The first twelve are unchanged at
about 1.8 m.

## The dnd build

    python -m heroshooter godot --build ../config/builds/dnd.yaml
    python -m heroshooter sim --build ../config/builds/dnd.yaml --seed 1 -v

Twelve heroes after the D&D classes, tuned for their own ruleset
(`config/packs/rulesets/dnd`, which extends the standard one: more health,
more healing, a melee and an ultimate on every hero, third person by default).
Their files sit in the same `heroes` folder as the others; a hero file says
which ruleset it is tuned for, and a build only ever fields heroes it names.

What these heroes needed, and every hero file can now use (each is explained
in `config/packs/heroes/_template.yaml`):

| In a hero file | What it does | Used by |
| --- | --- | --- |
| `forms:` and `form:` on an ability | A hero has several shapes, each with its own abilities, body, speed, health or held statuses. Being in a form can run out, be left, or be broken by damage | Barbarian's rage, Fighter's three weapons, Druid's wild shapes and elementals, Sorcerer's metamagic, Warlock's invocations |
| `option: true` and `loadout:` | Several abilities share one slot and the player prepares one of them (the Prepare menu, P) | Wizard's spells, Druid's shape and element |
| `kit:` effect | Change form, step through forms, set or start a cooldown, or take over another hero (`possess`) | Fighter's swap, Action Surge, Polymorph |
| `custom:` effect | A named rule in the ruleset: `revive`, `shared_heal` | Cleric |
| `when:` on a step, an effect or the loadout | Only if a condition holds: health, statuses, form, in the air, looking down, the target moving or looking at you, a mark | Rogue's Sneak Attack, Monk, Ranger's mark, Sorcerer's recovery |
| `if:` step, `cone:` step | Branch inside an ability; hit everything in a cone, weaker with distance | Paladin, Wizard's Burning Hands, Bard |
| `trigger: release` with `charge:` | Hold to draw, let go to shoot: damage and speed grow with the draw | Ranger's longbow |
| `to: attacker` or `to: mark`, `at: attacker` | Effects aimed at whoever just hit you, or at your marked target | Hellish Rebuke, Hunter's Mark |
| `move: {kind: teleport, point: aim}` | Blink to where you look | Misty Step |
| entities: `motion: seeker`, `veil`, `looks_like: owner`, `parry_window`, `on_enter` lists, `grid:` | Summons that hunt, clouds nobody sees into, illusions of their maker, fields of several things | Spiritual Weapon, Hunger of Hadar, Mirror Image, Spike Growth |
| movement: `wall_climb`, `air_jumps`, flying (status `flying`) | Run up walls, jump in the air, fly (forward is where you look; Space up, Ctrl down). Climbing stops 8 m and flight 10 m above where the hero last stood, unless the file says (`climb_height`, `fly_height`) | Monk, Druid's hawk, Wizard's Fly, Sorcerer's wings |

New statuses, defined by the dnd ruleset and understood by the standard rules:
vulnerable, silenced, pacified, channeling, parrying, marked, charmed, flying,
blinded, deafened, inspired, mocked.

The made-up parts (the ultimates the list did not give, and the whole Sorcerer)
and every number are first drafts. `python -m heroshooter sim --build
../config/builds/dnd.yaml` plays bot matches to see how they do.

## Controls

| Key | Action |
| --- | --- |
| W A S D | move |
| mouse | aim |
| left / right mouse | primary / secondary (hold the primary to keep firing) |
| Shift, E, Q | ability 1, ability 2, ultimate |
| F | melee |
| C | ability 3 (and X, Z, G, T, B for abilities 4 to 8, Y to interact: no hero uses these yet) |
| P | the Prepare menu, on a hero with options: UP / DOWN choose a slot, LEFT / RIGHT change what it uses (Godot view) |
| Ctrl | down, while flying |
| R | reload |
| Space | jump (up, while flying) |
| V | switch camera: first person, third person, top-down |
| H | show hit shapes instead of models (pygame view only) |
| N | sound on or off |
| Tab | scores |
| M | release or re-capture the mouse |
| Enter | play again, once the round is over |
| Esc | quit |

`--no-sound` starts silent and `--volume 0.5` turns it down. In top-down view the cursor aims. When watching, V switches between the
overview and following a hero, and the left and right arrows change hero.

## Tuning mode

    python -m heroshooter godot --tune               (or tick "Tuning mode" on the view's front menu)
    python -m heroshooter godot --tune --hero ram --build config/builds/dnd.yaml

A tuning match changes its numbers while it runs, so you can feel a change
without starting again. It is a scene: it is not recorded, and the bots keep
playing around you. There are two ways to change it.

**Save a file.** Edit any hero, ruleset, build, map or sound file in your
editor and save. Within half a second the match carries on with the new
numbers. A file with a mistake in it is reported in the view and ignored
until it is fixed.

**Move a slider.** F1 opens a panel with a slider for every number in those
files: your hero first, then the ruleset ("Everyone"), the sounds, the other
heroes and the build. The search box looks in every file at once (type
`cooldown`). A value can also be typed, past the slider's ends if you like.
While the panel is open the mouse is free and your hero stands still;
**Pause** holds the whole round. Sliders never change your files. **Export**
writes each changed file, whole and with its comments, to
`config/tuned/<date and time>/`, laid out like the packs folder, with a
`changes.txt` listing every number's old and new value. Copy the files over
the originals to keep them, or hand the folder to someone else.

Two numbers worth knowing: `movement.speed_scale` in the ruleset multiplies
every hero's walking and flying speed, and `step.volume` in the sounds is
how loud footsteps are.

The match only starts over when it has to: when a saved file changes which
abilities, deployables or resources a hero has, the heroes in the build, or
the map. A pool that changes size keeps how full it was. A hero's size and
model change from the next round (the panel has a Restart button).
`python -m heroshooter serve --tune` runs a tuning server for a view started
some other way; with `--lobby`, several people can tune the same match.

## What you edit

    config/builds/default.yaml               the build: ruleset, map, teams, your hero, tweaks
    config/packs/heroes/<hero>.yaml          one file per hero
    config/packs/heroes/_template.yaml       every key explained
    config/packs/heroes/scripts/<name>.py    Python hooks for what YAML cannot express
    config/packs/heroes/models/              glTF models, and baked/ (prepared copies for this view)
    config/packs/sounds/sounds.yaml          the sound list: every sound name and the file behind it
    config/packs/rulesets/standard/          ruleset.yaml (numbers) and standard.py (behaviour)
    config/packs/maps/undercroft.yaml        a map drawn as a grid of squares, built from a kit
    config/packs/maps/kits/dungeon/kit.yaml  the kit: each piece's model and collision boxes
    config/packs/maps/arena.yaml             a plain map: a list of boxes and spawn points

Change a file and run again. If something does not fit, loading stops with a
list of problems, each naming the file and the key.

To rebalance a hero without touching its file, use `tweaks` in the build:

    tweaks:
      shooterman:
        resources: {health: {max: 220}}
        abilities.long_shot.do.0.ray.on_hit.0.damage.amount: 50

## Maps

There are two ways to write a map. Both give the kernel the same thing: a
list of solid boxes and some spawn points.

- **A box map** (`arena.yaml`) lists the boxes directly. Views draw the boxes.
- **A grid map** (`undercroft.yaml`) is drawn with characters, one per 4 m
  square, and names a **kit**. The loader floors every square, walls every
  edge between floor and rock, and places the kit pieces each character
  stands for. The kit says which model each piece shows and which boxes it
  collides with.

To change the map, edit the `layout` in `undercroft.yaml`. To use the other
map, set `map: arena` in the build.

`longhall.yaml` is a larger grid map (116 by 52 m) made for Capture the Flag.
Along its middle row sit, 28 m apart: blue's spawn, red's goal, the flag,
blue's goal, red's spawn. It draws about twice as much as the Undercroft, so
expect a lower frame rate on a slow machine.

Limits to know about:

- The ground is flat. Height changes are steps: the dais in the middle is
  reached by half-size stairs, because full-size steps are too tall to walk up.
- Bots stay on the ground floor. They do not use the stairs.
- Doorway pieces are left out. The kit's doorways are 2 m wide, which bots
  cannot find a path through, so openings are full 4 m gaps.
- There is no ceiling, so the top-down and overview cameras can see in.

The map pieces are from KayKit Dungeon Remastered by Kay Lousberg
(www.kaylousberg.com), CC0. The licence file is in the kit folder.

## Models

A hero's `model` block names a glTF file, the optional parts to show, props to
hold, a recolour, and which animation clip fills each slot. Each ability can
name a clip too. The kernel never reads any of this: hits are decided by the
hit shapes, which are sized to match the models.

The Godot view loads the glTF files as they are, at full detail, with
textures and smooth blending between animation clips.

The pygame debug view draws on the CPU, so it cannot draw a 6,000-triangle
character directly. `python -m heroshooter bake` prepares each model once: flat colours
sampled from the texture, three levels of detail (about 1,400, 600 and 240
triangles) and the animation clips the hero uses. The baked files are in
`config/packs/heroes/models/baked` and are only a cache for this view. Re-baking
needs `pip install fast-simplification`.

The models are from the KayKit Adventurers and Skeletons packs by Kay Lousberg
(www.kaylousberg.com), released under CC0. The licence files are next to them.

## Deployables and effects

A deployable (a wall, a keg, a thrown flask) and an ability's effects are
drawn from two optional lines in the hero file:

- `model:` on a deployable names glTF pieces to show, with a size and a
  place. A piece can come from a prop file or be one named part of a hero's
  own model (Sir Block's barrier is his shield, enlarged and made ghostly).
- `look:` on an ability or a deployable names a particle look: `fire`,
  `frost`, `heal`, `dark`, `dust` or `gold`. It colours the ability's shots
  and bursts, fills its zones and trails behind its projectiles.

With neither, the Godot view falls back to a plain see-through shape, which
is exactly the shape the kernel collides with. The kernel reads neither line.
The looks are made by Godot's particle system; there are no effect art files.

Extra props are from the KayKit Dungeon and Halloween packs (CC0).

## Which kernel plays

Every match is played by the Rust kernel, through its Python module
`hskernel`. The server, the pygame view, the replay tools and the tests were
written against the Python prototype's `world` object, so `heroshooter/compat.py`
gives them one that looks the same and passes everything to Rust.

Two things follow:

- **A match can be played, not edited.** Anyone may set what a hero presses
  (`hero.input`), who controls it (`hero.controller`) and which option a slot
  uses. Anything else (moving a hero, setting health, ending the round) is
  refused, unless the match is a **scene**: `create_world(pack, scene=True)`,
  `Session(..., scene=True)` or `Server(..., scene=True)`. A scene cannot be
  recorded. The tests that set up scenes by hand use one.
- **Any moment can become a scene.** `world.export_scene()` works on any match
  at any tick, a replay being played back included, and
  `create_world(pack, scene=that)` carries on from it. That is how a replay is
  replayed with something changed. (A scene lives in memory; it is not saved
  to a file yet.)

The old Python kernel (`heroshooter/kernel`, `heroshooter/stdlib`) is dead
code: it is still in the repo, but new rules go into the Rust kernel only and
nothing tests it. `HEROSHOOTER_KERNEL=python` still runs it for the older
builds. The server reads a few plain helpers from `stdlib` (which shape a
swing has, which abilities a form uses); those are kept working.

## Bots

Heroes nobody plays are played by the bot library, `heroshooter/bots`. It is
separate from the kernel: it reads the match and sends inputs exactly as a
player's view does, and the kernel cannot tell the difference. That is why a
replay now holds every hero's input (and is larger: about 80 KB a minute for
twelve heroes), with a `people` line in its header saying which were people.

Each bot is a state machine. It is always in one bottom-level state (Chip,
Anchor, Scurry ...) and stays there until a condition pushes it out. States
form a tree; at each level the first listed state whose condition holds
wins and the last is the default. A hero's tree is built in layers, each
refining the one before: generic, role, sub-role, hero, quirk. Bots do not
re-read their tree every tick: they are woken by events that concern them,
by thresholds they subscribed to (health passing "low", the clock passing
"time is low"), and by a pulse twice a second for where everyone stands.

    bots/playbook.py   the states, and what each role and sub-role does with them. Edit this
    bots/brain.py      one bot: everything a condition can ask, and the machine
    bots/hands.py      carrying a state out for any kit: aim, walk, press
    bots/kit.py        reading a hero file: what each ability is for, and a guess at its sub-role
    bots/sense.py      what bots see: teams, the map, the named places (front line, flank ...)
    bots/manager.py    runs every bot in a match

    python -m heroshooter sim --states          a bot round, and how long each sub-role spent in each state
    python -m heroshooter sim --bots kernel     the same round with the kernel's simple built-in bots
    python -m heroshooter godot --bots kernel   likewise for a game you play

Bots also take chances. Each adds up the signs that a play is on (an enemy
out of position, their healers busy with each other, a barrier down: the
`CUES` table in `playbook.py`), and when they reach its nerve it commits
before the team is ahead, in the Gamble state, and nearby teammates push to
back it. `sim --states` prints how many chances were taken and on which cues.

To change how bots play, edit `playbook.py`: every state is a few lines
saying when a bot is in it and what it wants there. `SUBROLE_OF` in the same
file overrides the guessed sub-role for a hero. The design, with a flowchart
per level, role and sub-role, is in the architecture document.

The kernel's own bot is still there (`--bots kernel`). Scenes and builds
with the same hero on both teams use it. The pygame debug view uses it too.

## Rules a ruleset can switch on

These need no code: a ruleset file turns them on and hero files use them.
The `showcase` ruleset and build (four small heroes) have one worked example
of each, with comments; `tests/rules_test.py` has a scene for each.

    python -m heroshooter godot --build ../config/builds/showcase.yaml

- **Layered health.** `damage.absorb` lists pools that take damage before
  health, in order, each with an optional `reduce` (a share off every hit) or
  `block` (points off every hit): armour, shields, bonus health.
- **Fading and shared pools.** A ruleset resource with `decay` drains by
  itself; one with a `max` is given to every hero, so anyone can be handed
  bonus health.
- **Status options.** `stops: [move, act]` and `breaks_on_damage: true` make
  sleep and freeze without touching the kernel.
- **Stealth.** A deployable with `veil`, attached to its owner, is a cloak.
  `reveal_within`, `ends_on` and `visible_to` say when it fails, when it ends
  and who is told it exists.
- **Team-ups.** The conditions `ally_on_team` and `ally_near` let an ability
  or passive depend on who else is on the team.
- **Riding.** `kit: {ride: ...}` puts a hero on an ally's shoulders;
  `riding` and `carrying` are conditions.

## Replays

Every round you play in the Godot view is saved to the `data/replays` folder when
it ends (or when you leave). The files are small: a few kilobytes a minute.

    python -m heroshooter replay                          # list them
    python -m heroshooter godot --replay NAME.rep         # watch one
    python -m heroshooter godot --replay NAME.rep --start 90   # from 1:30
    python -m heroshooter replay NAME.rep                 # re-run it with no view and check it is identical

While watching: SPACE pauses, `[` and `]` change the speed, `,` and `.` skip
back and forward ten seconds, V changes the camera and LEFT / RIGHT switch
hero. A replay opens on the hero who was played. `--no-record` turns saving off.

A replay does not store what happened. It stores the build, the seed, who
played which hero from when, and what each player pressed on which tick, and
the kernel plays the match again.
Bots and dice rolls repeat by themselves. Two things follow:

- **A replay only works against the game files it was made with.** Change a
  hero, the ruleset, the map or the kernel and old replays are refused
  (`--force` plays them anyway, and the view warns when they stop matching).
  Changes to models, sounds and looks do not matter.
- **Hero scripts must not bring their own randomness.** Dice come from the
  kernel (`world.rng`), time from the game clock, and anything remembered
  goes in `state`. Nothing enforces this until the script sandbox exists.

**Seat replays.** The server writes files that name a player by the hero
they play. That cannot describe a match with the same hero twice. A seat
replay names a player by seat (`blue:0` is the first hero on blue, `red:2`
the third on red) and carries its own `teams`, so the match need not be the
one the build file lists. These files come from outside the server (training
runs, through `replay.save_seat_replay`) and are listed, checked and watched
with the same commands. A file can name the seat a view should open on
(`follow`) and a short `note` shown in the list.

**Versions.** There are sixteen buttons now (the seven there were, then
melee, ability 3 to 8, crouch and interact). Files written now are version 4
(players by hero) and version 5 (by seat): they store two bytes of buttons
per record, list the button names in the header, and record every change of
a slot's option (`choices`). The reader matches buttons by name, so a file
stays readable if buttons are added or reordered again; a button it does not
know is left out and mentioned. Versions 1 to 3 (one byte, the first seven
buttons) are read exactly as before: `tests/replay_versions_test.py` reads a
real file of each.

One four-player round recorded in a Python 3.12 container replayed
identically on Python 3.13 on the same computer. Different hardware is still
unchecked; each file carries checksums so playback can tell if it drifts.

Your aim and movement are rounded very slightly (to 1/180 of a degree)
before the game uses them, so that the live match and the replay see exactly
the same numbers.

## Sound

Sound follows the same rule as models: the kernel never hears about it. The
view listens to the events the kernel emits and picks a sound name for each.
`config/packs/sounds/sounds.yaml` maps every name to a file, a volume and a pitch.

- An ability or a deployable can name its sound: `sound: crossbow`. Without
  one, the view guesses from what the ability does (a ray is a shot, a swing
  is a whoosh, a held stream is a beam).
- Hits, defeats, footsteps, jumps, deployables, ultimates and the round start
  and end are wired to fixed names in the list (`hit_marker`, `death`, `step`
  and so on). Change the file behind a name to change the sound.
- Your own hero's sounds play at full volume. Everyone else's fade with
  distance and lean left or right of the camera.

The sound files were chosen by name and by measured length, loudness and
pitch, not by ear. Run `python -m heroshooter sounds --all` to hear each one
with its name, and swap any that are wrong for the job.

The files are CC0, from the Superpowers asset packs (Sparklin Labs) and the
Kenney starter kits. See `config/packs/sounds/CREDITS.md`.

## How the two programs talk

The kernel listens on a port. A view that connects gets a `welcome`, then
(in a lobby) the state of the `lobby` each time it changes. When a round
starts it gets one `hello` (the map, the heroes' model blocks, the sound
list), then one `state` per tick, 60 a second: where everyone is, what they
are doing, the events of that tick. Most of a `state` is the same for every
view and is built once; each view also gets its own hero's numbers, its own
hit markers and its own sounds. A view sends back only requests (take this
hero, I am ready, prepare this spell: `choose`) and its player's input.

What a view is told is also what its player is allowed to know. A blinded
hero's view is sent nobody but itself, an enemy inside another team's veil is
left out, and a deafened hero's view gets no sounds. A hero in a form carries
`form` (whose form, and which), and `hello` says how each form looks. A
player moving another hero (a polymorph) is told which one to follow (`view`)
and shown that body's abilities; the one being moved is told so (`driven`).

This is deliberately the simplest thing that works: readable JSON over a
local socket, with everything sent every tick and no prediction. It is the
right shape (the view cannot cheat or drift, because it decides nothing) but
not the final protocol.

Two jobs a finished view would do itself are done by the kernel side for now,
because the Python code already existed: working out which sound each event
makes, and describing deployables as simple shapes to draw.

## How the code is laid out

    kernel-rs/              the kernel, in Rust; kernel-rs/python is its Python module, hskernel
    heroshooter/compat.py   the Rust kernel behind the prototype's world object
    heroshooter/kernel/     the Python prototype kernel (unused, kept for reference)
    heroshooter/contracts.py   the pinned effect envelope and its six-step path
    heroshooter/stdlib/     the prototype's abilities, walker, ruleset, bots (unused, kept;
                            the server still reads a few plain helpers from it)
    heroshooter/net/        the local game server a view connects to
    heroshooter/view/       the pygame debug view, and sound and model preparation
    godot/                  the Godot view: project.godot, main.tscn, scripts/, shaders/
    heroshooter/replay.py   the replay file: recording, reading, checking
    serve.py                starts the kernel; the Godot view runs this
    Dockerfile, compose.yaml   the kernel and three scripted players in containers
    replays/                rounds you have played, saved as you go
    heroshooter/packs.py    loading builds, heroes, rulesets and maps
    heroshooter/check.py    the hero file checker
    tests/                  smoke tests

The kernel knows nothing about health, damage or winning. Heroes request
effects; the ruleset decides what they mean. All gameplay state lives on
entities or in `world.state`, so `world.snapshot()` and `world.restore()` work
mid-round (there is a test for it).

## Tests

    python tests/smoke_test.py        one small scripted scene per mechanic
    python tests/server_test.py       the game server, used the way a view uses it
    python tests/multiplayer_test.py  a lobby, three players, joining and leaving mid-round
    python tests/reference_test.py    the kernel still plays sixteen recorded matches bit for bit
    python tests/modes_test.py        the rules of Capture the Flag and King of the Hill
    python tests/rules_test.py        layered health, sleep and freeze, stealth, team-ups, riding
    python tests/bots_test.py         the bot state machine, hero files read, bot matches in every mode
    python tests/tuning_test.py       tuning mode: sliders, saved files, restarts, export, and a view over the wire
    python tests/kernel_api_test.py   a match can be played but not changed; scenes; a scene from a replay
    python tests/seat_replay_test.py  seat replays: seats, own teams, the same hero on both sides
    python tests/replay_versions_test.py  files written by versions 1, 2 and 3 still read as they were written
    python tests/dnd_test.py          one scene per mechanic of the dnd heroes, a recorded match, and every view message
    python tests/view_smoke.py        draws every pygame screen without a window

The Godot view has no automated test. It was run here against the kernel
under software rendering, and its screens were checked by eye (the tuning
panel too: opened, one slider moved by a test switch, the change shown; no
person has dragged a slider). (The dnd
additions were run without a screen only: no script errors through forms,
blindness, a polymorph from both sides, veils, illusions and the Prepare
menu, but nobody has looked at them.)

## What is not here yet

- Objectives in the pygame debug view. It plays both new modes but does not
  draw the zones or the flag.
- Pickups such as health packs.
- In the Godot view: a minimap, the hit-shape toggle, health bars on
  deployables and a first-person weapon.
- Models for small projectiles such as crossbow bolts and darts. They are
  drawn as tracer lines.
- Internet-quality multiplayer: prediction, rewind, lag compensation and a
  leaner wire format. Several players on one server works; the parts the
  rest needs (snapshot, restore, state in kernel storage) exist and are tested.
- Any check that players have the same packs, and any way to get them.
- The script sandbox. Pack scripts are ordinary Python for now.
- Music, voice lines and per-hero sound sets. Heroes share one sound list.

## Decisions made while building, to confirm or change

These were open or came up during the build. Each is a small, local change.

- **Movement rules** are Python in the standard library (`stdlib/walker.py`)
  on one kernel primitive, not fixed in the kernel.
- **Default game**: team deathmatch, first to 30 eliminations or the higher
  score after five minutes. Set in `ruleset.yaml`.
- **Input slots** are a fixed list: primary, secondary, ability_1, ability_2,
  ultimate, reload, jump.
- **Piercing shots** pass through heroes but stop at objects such as barriers
  and walls.
- **A projectile with no attack shape** still goes off when it runs into an
  enemy.
- **Critical hits** double damage on any hit shape tagged `critical`.
- **Enemy heroes block each other**; teammates pass through. Set under
  `collision` in `ruleset.yaml`.
- **Ultimate charge** comes from damage dealt, healing done and a slow trickle.
- **`kit` and `custom` effects** are accepted by the format, but the standard
  ruleset gives them no meaning, so they are reported as blocked.
- **Holding a button** with `trigger: hold` fires again each time the cooldown
  ends. Every primary uses it. `trigger: press` needs a fresh press each time.
- **Sound names** are a shared list, like animation slots. A hero names a
  sound, never a file.
- **The Godot view uses the Compatibility renderer** (OpenGL). It runs on the
  widest range of hardware and is the one that could be tested. Switching to
  Forward+ is one project setting.
- **Maps can be drawn as a grid** and built from a kit of pieces. The format
  is provisional.
- **The view and the kernel talk in JSON over a local socket.** Provisional.
- **Hero-only pools** must say `custom: true`; any other unknown resource name
  is reported as a typo.
- **Game modes.** A dropped flag can be picked up by either team and goes
  back to the middle after 20 seconds. Carrying it restricts nothing. In King
  of the Hill the hill on the Undercroft is a 7 m circle around the dais, and
  standing on the dais counts. Heroes already waiting to respawn when the
  "no respawns" limit arrives still come back once. If one team is wiped out
  after that limit the other still has to fill its meter, so such a match can
  end in a draw at the last limit.

## Parts of the agreed design not implemented yet

- Entity properties `layer`, `blocked_by`, `friction` and `pushable`, and the
  three network properties. Filtering is done with `solid_to`, `hittable_by`
  and `affects` instead.
- Named hit-shape poses (stand, crouch) and the bake tool. Hit shapes can be
  enabled, disabled and moved through `entity.hit_shapes`, but no hero does so
  yet.
- The `cameras` list on a hero is read but not enforced.
- Bots stay on the ground floor and are deliberately simple.
