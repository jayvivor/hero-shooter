"""Saving and replaying matches.

A replay does not store what happened. It stores what is needed to make it
happen again: which build, which seed, who was playing which hero from which
tick, and what each player pressed on which tick. Bots, dice rolls and everything else follow from those. That is why the
files are small (a few bytes per tick the player's input changed) and why
they only work against the same hero files and kernel code they were made
with.

File layout (`.rep`):
    7 bytes   "HSREP1\\n"
    the rest  zlib-compressed:
                one line of JSON (the header), then a newline
                for each hero in the header's `players` list, in order:
                a uint32 count N of input records, then six columns of N
                values each, little-endian:
                    ticks since the previous record (uint32)
                    move_x (int8)   move_z (int8)   buttons (uint16 bit mask)
                    change in yaw (uint16)   change in pitch (uint16)
              A record exists only for a tick where the input changed. Angles
              are stored as the change from the previous record, and each
              column is stored together, because both compress far better.

The header's `control` list says when each hero was taken over by a player
or handed back to a bot (players can join and leave mid-match). Its `choices`
list, when there is one, says when a player changed which option one of their
hero's slots uses (a wizard preparing spells): [tick, player, slot, ability].

A player is named in one of two ways. By the hero they play, which cannot
describe a match with the same hero on both teams: the server records these.
Or by seat ("blue:0" is the first hero on blue, "red:2" the third on red),
with the teams in the header, so the match does not have to be the one the
build file lists: these come from elsewhere (training runs). Both are read and
played back the same way.

Versions, all of which this module reads:
    1   one player, by hero, in control from the first tick; no `control` list
    2   players by hero                 } the buttons are one byte per record and
    3   players by seat                 } always mean OLD_BUTTONS, in that order
    4   players by hero                 } the buttons are two bytes per record and
    5   players by seat                 } the header's `buttons` list names each bit
Versions 4 and 5 are what is written now. Because the file says which button
each bit is, adding a button later (or reordering them) needs no new version,
and a file keeps its meaning whatever BUTTON_BITS becomes.

The header carries a fingerprint of the files that decide how a match plays,
and a checksum of the world every few seconds, so playback can tell when a
replay no longer matches.

Input is rounded to what the file stores BEFORE the live game uses it, so the
live match and the replay see exactly the same numbers.
"""
import hashlib
import json
import math
import struct
import time
import zlib
from pathlib import Path

MAGIC = b"HSREP1\n"
VERSION = 4                         # written by the server: players named by hero id
SEAT_VERSION = 5                    # players named by seat; the teams are in the header
OLD_VERSIONS = (1, 2, 3)            # still read: one byte of buttons, no button list in the header
OLD_SEAT_VERSION = 3
# What the bits mean in every version 1 to 3 file. NEVER change this list.
OLD_BUTTONS = ("primary", "secondary", "ability_1", "ability_2", "ultimate", "reload", "jump")
# The buttons this program knows, in the order a packed input holds them. A new
# button goes on the end. There is room for 16.
BUTTON_BITS = ["primary", "secondary", "ability_1", "ability_2", "ultimate", "reload", "jump",
               "melee", "ability_3", "ability_4", "ability_5", "ability_6", "ability_7", "ability_8",
               "crouch", "interact"]
assert len(BUTTON_BITS) <= 16 and len(set(BUTTON_BITS)) == len(BUTTON_BITS)
CHECK_EVERY = 300                   # ticks between world checksums (5 seconds)
MIN_TICKS = 300                     # rounds shorter than this are not worth keeping
ANGLE = math.pi / 32767.0


class ReplayError(Exception):
    pass


# ------------------------------------------------------------------ input
def pack_input(mx, mz, yaw, pitch, buttons):
    """Round one tick of input to what a replay file can hold."""
    qx = int(round(max(-1.0, min(1.0, mx)) * 127))
    qz = int(round(max(-1.0, min(1.0, mz)) * 127))
    wrapped = (yaw + math.pi) % (2 * math.pi) - math.pi
    qy = max(-32767, min(32767, int(round(wrapped / ANGLE))))
    qp = max(-32767, min(32767, int(round(max(-1.5, min(1.5, pitch)) / ANGLE))))
    mask = 0
    for i, name in enumerate(BUTTON_BITS):
        if name in buttons:
            mask |= 1 << i
    return (qx, qz, qy, qp, mask)


def _kernel(hero):
    """The Rust match a hero belongs to, or None for a hero of the Python prototype."""
    return getattr(getattr(hero, "world", None), "kernel", None)


def apply_packed(hero, packed):
    """Give a hero the input a packed record stands for."""
    if _kernel(hero) is not None:
        _kernel(hero).apply_packed(hero.id, tuple(packed))
        hero.world._stale()
        return
    qx, qz, qy, qp, mask = packed
    inp = hero.input
    inp["move_x"] = qx / 127.0
    inp["move_z"] = qz / 127.0
    inp["yaw"] = qy * ANGLE
    inp["pitch"] = qp * ANGLE
    inp["buttons"] = [name for i, name in enumerate(BUTTON_BITS) if mask & (1 << i)]


def encode_inputs(inputs, wide=True):
    """{tick: packed input} as bytes: a count, then one column per field.
    `wide` is the layout written now (two bytes of buttons); False is the
    layout of versions 1 to 3 (one byte)."""
    rows = sorted(inputs.items())
    n = len(rows)
    ticks, xs, zs, masks, yaws, pitches = [], [], [], [], [], []
    last_tick = last_yaw = last_pitch = 0
    for tick, (qx, qz, qy, qp, mask) in rows:
        ticks.append(tick - last_tick)
        xs.append(qx)
        zs.append(qz)
        masks.append(mask)
        yaws.append((qy - last_yaw) & 0xFFFF)
        pitches.append((qp - last_pitch) & 0xFFFF)
        last_tick, last_yaw, last_pitch = tick, qy, qp
    return (struct.pack("<I", n) + struct.pack(f"<{n}I", *ticks) + struct.pack(f"<{n}b", *xs)
            + struct.pack(f"<{n}b", *zs) + struct.pack(f"<{n}{'H' if wide else 'B'}", *masks)
            + struct.pack(f"<{n}H", *yaws) + struct.pack(f"<{n}H", *pitches))


def decode_inputs(data, at=0, wide=True):
    """Read one block of input records. Returns ({tick: packed}, where the block ends).
    `wide`: two bytes of buttons per record (versions 4 and 5), else one."""
    (n,) = struct.unpack_from("<I", data, at)
    at += 4
    columns = []
    for code, width in (("I", 4), ("b", 1), ("b", 1), ("H", 2) if wide else ("B", 1), ("H", 2), ("H", 2)):
        columns.append(struct.unpack_from(f"<{n}{code}", data, at))
        at += n * width
    signed = lambda v: v - 0x10000 if v >= 0x8000 else v      # noqa: E731
    inputs = {}
    tick = yaw = pitch = 0
    for dt, qx, qz, mask, dy, dp in zip(*columns):
        tick += dt
        yaw = signed((yaw + dy) & 0xFFFF)
        pitch = signed((pitch + dp) & 0xFFFF)
        inputs[tick] = (qx, qz, yaw, pitch, mask)
    return inputs, at


def remap_buttons(inputs, names):
    """Change every record of {tick: packed} from a file's button order
    (`names`, bit 0 first) to this program's (BUTTON_BITS). Returns the names
    of buttons the file has pressed that this program does not know; those
    presses are dropped."""
    if list(names) == BUTTON_BITS[:len(names)]:
        return set()                        # the same bits already (true of every file so far)
    to = [BUTTON_BITS.index(n) if n in BUTTON_BITS else None for n in names]
    unknown = set()
    for tick, (qx, qz, qy, qp, mask) in inputs.items():
        out = 0
        for i, j in enumerate(to):
            if mask & (1 << i):
                if j is None:
                    unknown.add(names[i])
                else:
                    out |= 1 << j
        inputs[tick] = (qx, qz, qy, qp, out)
    return unknown


def take_control(hero, mode):
    """Hand a hero to a player ("human") or back to a bot. A player starts with
    nothing pressed, whatever the bot was doing a moment ago."""
    if _kernel(hero) is not None:
        _kernel(hero).take_control(hero.id, mode)
        hero.world._stale()
        return
    hero.controller = mode
    if mode == "human":
        hero.input["move_x"] = hero.input["move_z"] = 0.0
        hero.input["buttons"] = []


# ------------------------------------------------------------- fingerprint
def fingerprint(pack):
    """A short hash of everything that decides how a match plays: the build,
    the hero, ruleset and map files, and the kernel's code (the Rust kernel's
    source, as the built module reports it). Models and sounds are left out;
    they change how a match looks, not how it goes."""
    from .packs import kernel_name
    code = Path(__file__).resolve().parent
    files = [Path(pack.build_path)] if getattr(pack, "build_path", None) else []
    folders = [(pack.root / "heroes", ("*.yaml", "scripts/*.py")),
               (pack.root / "rulesets", ("**/*.yaml", "**/*.py")),
               (pack.root / "maps", ("**/*.yaml",))]
    digest = hashlib.sha256()
    if kernel_name() == "python":           # the prototype: its own code decides
        folders += [(code / "kernel", ("*.py",)), (code / "stdlib", ("*.py",))]
        files.extend([code / "contracts.py", code / "packs.py"])
    else:
        import hskernel
        digest.update(f"hskernel {hskernel.KERNEL}".encode())
    for folder, patterns in folders:
        for pattern in patterns:
            files.extend(folder.glob(pattern))
    for f in sorted(set(files), key=lambda p: p.as_posix()):
        if f.is_file():
            digest.update(f.name.encode())
            digest.update(f.read_bytes().replace(b"\r\n", b"\n"))      # the same on every system
    return digest.hexdigest()[:16]


def checksum(world):
    """A number that changes if anything important about the world differs."""
    if hasattr(world, "kernel"):
        return world.kernel.checksum()
    parts = [struct.pack("<I", world.tick)]
    for h in world.heroes():
        pool = h.state["res"].get("health") or {"value": 0.0}
        parts.append(struct.pack("<I5d", h.id, h.pos[0], h.pos[1], h.pos[2], h.yaw, pool["value"]))
    for team, score in sorted(world.state["match"]["scores"].items()):
        parts.append(f"{team}{score}".encode())
    return zlib.crc32(b"".join(parts))


# --------------------------------------------------------------- recording
class Recorder:
    """Collects one round as it is played."""

    def __init__(self, pack, seed, world):
        if getattr(world, "scene", False):
            raise ReplayError("a scene cannot be recorded: it can be changed by hand, "
                              "and a replay only knows what the players pressed")
        self.pack, self.seed = pack, seed
        self.world = world
        self.inputs = {}                # hero id -> {tick: packed input}, only ticks where it changed
        self.last = {}
        self.control = []               # [tick, hero id, "human" or "bot"]
        self.choices = []               # [tick, hero id, slot, ability]: a slot's option was changed
        # Heroes a person played at some point. None: every recorded hero was (the old meaning of
        # `players`). A set: the rest were played by the bot library, which is recorded the same way.
        self.people = None
        self.checks = []
        self.started = time.strftime("%Y-%m-%d %H:%M:%S")
        self.saved = None

    def note_control(self, hero_id, mode):
        """A player took over a hero, or handed it back to a bot, as of the tick about to be played."""
        self.control.append([self.world.tick, hero_id, mode])
        self.last.pop(hero_id, None)    # whatever they press first is recorded, even if it repeats

    def note_choice(self, hero_id, slot, ability):
        """A player changed which option a slot uses, as of the tick about to be played."""
        self.choices.append([self.world.tick, hero_id, slot, ability])

    def note_input(self, hero_id, packed):
        if packed != self.last.get(hero_id):
            self.inputs.setdefault(hero_id, {})[self.world.tick] = packed      # the tick about to be played
            self.last[hero_id] = packed

    def after_step(self):
        if self.world.tick % CHECK_EVERY == 0:
            self.checks.append([self.world.tick, checksum(self.world)])

    def save(self, folder):
        """Write the round to a new file in `folder`. Returns the path, or None
        if the round was too short to keep (or is already saved)."""
        world = self.world
        if self.saved is not None or world.tick < MIN_TICKS:
            return None
        match = world.state["match"]
        players = sorted({c[1] for c in self.control if c[2] == "human"} | set(self.inputs))
        header = {
            "format": "heroshooter-replay", "version": VERSION,
            "build": Path(self.pack.build_path).name, "seed": self.seed,
            "buttons": BUTTON_BITS, "players": players, "control": self.control, "choices": self.choices,
            "map": self.pack.map.get("id"), "fingerprint": fingerprint(self.pack),
            "ticks": world.tick, "tick_rate": int(round(1.0 / world.dt)), "recorded": self.started,
            "scores": match["scores"], "winner": match.get("winner"), "finished": match["phase"] == "over",
            "checks": self.checks, "final": checksum(world),
        }
        if self.people is not None:
            header["people"] = sorted(self.people)
            players = header["people"]          # the file is named for the people, not for the bots
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = self.started.replace(":", "").replace(" ", "_")
        who = "watch" if not players else players[0] if len(players) == 1 else f"{len(players)}players"
        path = folder / f"{stamp}_{who}_{header['map']}.rep"
        n = 1
        while path.exists():
            n += 1
            path = folder / f"{stamp}_{who}_{header['map']}_{n}.rep"
        write_file(path, header, self.inputs)
        self.saved = path
        return path


def write_file(path, header, inputs):
    """Write a replay file: the header, then the input records of each of its
    `players`, in that order. The bytes are written by the Rust kernel."""
    from .packs import kernel_name
    players = list(header["players"])
    if kernel_name() == "python":           # the prototype, with nothing else installed
        body = json.dumps(header, separators=(",", ":"), default=dict).encode() + b"\n"
        body += b"".join(encode_inputs(inputs.get(p) or {}) for p in players)
        Path(path).write_bytes(MAGIC + zlib.compress(body, 9))
        return
    from .compat import module
    module().replay_write(str(path), json.dumps(header, separators=(",", ":"), default=dict), players,
                          {p: {int(t): tuple(v) for t, v in (inputs.get(p) or {}).items()} for p in players})


def seats(world):
    """Every hero by seat: {"blue:0": entity, "blue:1": entity, ..., "red:0": entity, ...}."""
    out, count = {}, {}
    for h in world.heroes():
        n = count.get(h.team, 0)
        count[h.team] = n + 1
        out[f"{h.team}:{n}"] = h
    return out


def save_seat_replay(path, *, build, fingerprint, seed, teams, inputs, ticks, tick_rate, checks, final,
                     scores, winner, finished, map_id, follow=None, note=None, choices=None):
    """Write a seat replay: a match in which every listed seat was played
    from outside from the first tick.

    teams: {team: [hero ids]} as the match was created. inputs: {seat: {tick:
    packed input}}, each record being the input in force from that tick on.
    follow: the seat a view should open on. choices: [[tick, seat, slot,
    ability], ...] for every change of a slot's option. Returns the path.
    """
    players = sorted(inputs)
    header = {
        "format": "heroshooter-replay", "version": SEAT_VERSION,
        "build": Path(build).name, "seed": seed, "teams": teams,
        "buttons": BUTTON_BITS, "players": players, "control": [[0, seat, "human"] for seat in players],
        "choices": list(choices or []),
        "follow": follow, "note": note,
        "map": map_id, "fingerprint": fingerprint,
        "ticks": ticks, "tick_rate": tick_rate, "recorded": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scores": scores, "winner": winner, "finished": finished,
        "checks": checks, "final": final,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, header, inputs)
    return path


# ---------------------------------------------------------------- playback
def _read_in_python(path):
    """What hskernel.replay_read returns, worked out here: for the Python
    prototype when the Rust module is not installed."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ReplayError(f"cannot read {path}: {exc}")
    if not raw.startswith(MAGIC):
        raise ReplayError(f"{path} is not a replay file")
    try:
        body = zlib.decompress(raw[len(MAGIC):])
        line, records = body.split(b"\n", 1)
        h = json.loads(line)
        wide = h.get("version") not in OLD_VERSIONS
        names = h.get("buttons") if wide else list(OLD_BUTTONS)
        players = [h["player"]] if h.get("version") == 1 and h.get("player") else list(h.get("players") or [])
        inputs, unknown, at = {}, set(), 0
        for p in players:
            inputs[p], at = decode_inputs(records, at, wide)
            unknown |= remap_buttons(inputs[p], names if isinstance(names, list) else [])
    except (zlib.error, ValueError, struct.error) as exc:
        raise ReplayError(f"{path} is damaged: {exc}")
    return {"header": line.decode(), "inputs": inputs, "buttons": names, "unknown_buttons": sorted(unknown),
            "size": len(raw)}


class Replay:
    """A replay file, read back."""

    def __init__(self, path):
        from .packs import kernel_name
        self.path = Path(path)
        try:
            if kernel_name() == "python":
                read = _read_in_python(self.path)
            else:
                from .compat import module
                read = module().replay_read(str(self.path))     # the Rust kernel reads the bytes
        except ValueError as exc:
            raise ReplayError(str(exc))
        self.header = json.loads(read["header"])
        h = self.header
        version = h.get("version")
        if version not in OLD_VERSIONS + (VERSION, SEAT_VERSION):
            raise ReplayError(f"{path} is replay version {version}; this program reads up to {SEAT_VERSION}")
        if version == 1:                            # one player, in control from the first tick
            h["players"] = [h["player"]] if h.get("player") else []
            h["control"] = [[0, p, "human"] for p in h["players"]]
        self.by_seat = version in (OLD_SEAT_VERSION, SEAT_VERSION)
        wide = version not in OLD_VERSIONS          # two bytes of buttons, named in the header
        names = h.get("buttons") if wide else list(OLD_BUTTONS)
        if not isinstance(names, list) or len(names) > 16:
            raise ReplayError(f"{path} is damaged: it does not say what its buttons are")
        self.buttons = names                        # what each bit meant in the file
        self.unknown_buttons = set(read["unknown_buttons"])     # pressed in the file, unknown to this program
        self.players = list(h.get("players") or [])
        # hero id (or seat) -> {tick: packed input}, the buttons already in BUTTON_BITS order
        self.inputs = {p: read["inputs"].get(p, {}) for p in self.players}
        self.control = {}                           # tick -> [(hero id (or seat), "human" or "bot")]
        for tick, hero_id, mode in h.get("control") or []:
            self.control.setdefault(tick, []).append((hero_id, mode))
        self.choices = {}                           # tick -> [(hero id (or seat), slot, ability)]
        for tick, hero_id, slot, ability in h.get("choices") or []:
            self.choices.setdefault(tick, []).append((hero_id, slot, ability))
        self.checks = {tick: value for tick, value in self.header.get("checks", [])}
        self.ticks = int(self.header["ticks"])
        self.size = read["size"]

    @property
    def seconds(self):
        return self.ticks / float(self.header.get("tick_rate", 60))

    def describe(self):
        h = self.header
        scores = "  ".join(f"{team} {score}" for team, score in h.get("scores", {}).items())
        length = f"{int(self.seconds) // 60}:{int(self.seconds) % 60:02d}"
        end = f"{h['winner']} won" if h.get("winner") else ("draw" if h.get("finished") else "not finished")
        who = ", ".join(self.players) or "watching"
        if self.by_seat:
            who = h.get("note") or f"{len(self.players)} seats"
        return (f"{h.get('recorded', '?')}  {who:10} {h.get('map', '?'):11} {length:>5}  "
                f"{scores}  ({end})  {self.size / 1024:.1f} KB")

    def matches(self, pack):
        return self.header.get("fingerprint") == fingerprint(pack)

    def load_pack(self, build_path):
        """The pack this replay was played with: the build, with the replay's
        own teams in place of the build's if it carries any."""
        from .packs import load_build
        teams = self.header.get("teams")
        if not teams:
            return load_build(build_path)
        import tempfile
        import yaml
        build_path = Path(build_path).resolve()
        build = yaml.safe_load(build_path.read_text(encoding="utf-8")) or {}
        build["packs"] = str((build_path.parent / build.get("packs", "../packs")).resolve())
        build["teams"] = teams
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / build_path.name
            copy.write_text(yaml.safe_dump(build, sort_keys=False), encoding="utf-8")
            pack = load_build(copy)
        pack.build_path = build_path                # the fingerprint is of the real build file
        return pack

    def heroes(self, world):
        """The entity behind each name this replay uses for a player: by seat
        or by hero id, whichever the file uses."""
        return seats(world) if self.by_seat else {h.state.get("base_def", h.def_key): h for h in world.heroes()}

    def followed(self, world):
        """The hero a view should open on: the entity id, or None."""
        heroes = self.heroes(world)
        name = self.header.get("follow") or (self.players[0] if self.players else None)
        return heroes[name].id if name in heroes else None

    def feed(self, world, heroes):
        """Before a tick is played: hand heroes to players or bots as recorded,
        and give each played hero the input recorded for this tick.
        `heroes` is `self.heroes(world)`: each player's name to its entity."""
        tick = world.tick
        for hero_id, mode in self.control.get(tick, ()):
            if hero_id in heroes:
                take_control(heroes[hero_id], mode)
        for hero_id, slot, ability in self.choices.get(tick, ()):
            if hero_id in heroes:
                from .stdlib.abilities import choose
                choose(world, heroes[hero_id], slot, ability)
        for hero_id, stream in self.inputs.items():
            packed = stream.get(tick)
            if packed is not None and hero_id in heroes:
                apply_packed(heroes[hero_id], packed)

    def check(self, world):
        """After a tick: True/False if this tick has a checksum to compare, else None."""
        want = self.checks.get(world.tick)
        if world.tick == self.ticks:
            want = self.header.get("final", want)
        if want is None:
            return None
        return want == checksum(world)


def run_headless(replay, pack):
    """Play a replay through with no view. Returns (world, first tick that did
    not match or None)."""
    from .packs import create_world
    world, _ = create_world(pack, seed=replay.header["seed"])
    heroes = replay.heroes(world)
    drifted = None
    while world.tick < replay.ticks:
        replay.feed(world, heroes)
        world.step()
        if replay.check(world) is False and drifted is None:
            drifted = world.tick
    return world, drifted
