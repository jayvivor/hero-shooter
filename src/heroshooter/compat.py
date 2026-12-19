"""The compatibility layer: the Rust kernel, looking like the prototype's world.

Matches are played by the Rust kernel (the `hskernel` module). The programs
around it (the server, the pygame view, the replay tools, the tests) were
written against the Python prototype's `World` and `Entity`. This module gives
them objects with the same names and shapes, so they keep working unchanged:

    world.tick, world.dt, world.heroes(), world.things(), world.entities
    hero.pos, hero.team, hero.input["yaw"], hero.state["res"]["health"]["value"]
    world.state["match"]["scores"], world.ruleset.resource(hero, "health")
    world.step(), world.snapshot(), world.restore(snap), world.listeners

Nothing is kept here. Every read is answered from the Rust match and every
write goes to it:

  * What a hero is asked to do (`hero.input`) and who controls it
    (`hero.controller`) can always be set. That is all a player, a bot written
    outside the kernel, or a replay ever does.
  * Anything else (moving a hero, setting its health, ending the round) is
    changing the match by hand. Only a SCENE allows it: a match made with
    `create_world(pack, scene=True)`, or continued from another match's
    `world.export_scene()`. A scene cannot be recorded as a replay.

New code should use `hskernel` directly; this layer exists so old code runs.
"""
import json

from .kernel.physics import Solid
from .kernel.world import World as _PrototypeWorld


class SceneError(RuntimeError):
    """Something tried to change a match that is not a scene."""


def _plain(value):
    """A value as plain data (no live views), ready to hand to the kernel."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in dict.items(value._now() if isinstance(value, Live) else value)}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v) for v in value]
    return value


class Live(dict):
    """A dictionary inside the match (an entity's state, its input, the match
    state), read fresh every time and written straight through.

    It is a real dict (so json and isinstance treat it as one) holding what
    was there when it was fetched; every read through its methods goes back to
    the match, so one kept across ticks still tells the truth."""

    __slots__ = ("_world", "_eid", "_path")

    def __init__(self, world, eid, path):
        self._world, self._eid, self._path = world, eid, path
        try:
            dict.update(self, self._now())
        except KeyError:
            pass

    def _now(self):
        data = self._world._match_data() if self._eid is None else self._world._data(self._eid)
        for key in self._path:
            data = data[key]
        return data

    def _wrap(self, key, value):
        return Live(self._world, self._eid, self._path + (key,)) if isinstance(value, dict) else value

    def __getitem__(self, key):
        return self._wrap(key, self._now()[key])

    def get(self, key, default=None):
        now = self._now()
        return self._wrap(key, now[key]) if key in now else default

    def __setitem__(self, key, value):
        self._world._patch(self._eid, self._path + (key,), value)

    def __delitem__(self, key):
        if key not in self._now():
            raise KeyError(key)
        self._world._patch(self._eid, self._path + (key,), None)

    def pop(self, key, *default):
        now = self._now()
        if key not in now:
            if default:
                return default[0]
            raise KeyError(key)
        value = now[key]
        del self[key]
        return value

    def setdefault(self, key, default=None):
        if key not in self._now():
            self[key] = default
        return self[key]

    def update(self, *args, **more):
        for key, value in dict(*args, **more).items():
            self[key] = value

    def clear(self):
        for key in list(self._now()):
            del self[key]

    def __iter__(self):
        return iter(list(self._now()))

    def __len__(self):
        return len(self._now())

    def __contains__(self, key):
        return key in self._now()

    def keys(self):
        return list(self._now())

    def values(self):
        return [self._wrap(k, v) for k, v in self._now().items()]

    def items(self):
        return [(k, self._wrap(k, v)) for k, v in self._now().items()]

    def __eq__(self, other):
        return self._now() == other

    def __ne__(self, other):
        return self._now() != other

    __hash__ = None

    def __bool__(self):
        return bool(self._now())

    def __repr__(self):
        return repr(self._now())

    def plain(self):
        """A plain copy that no longer follows the match."""
        return json.loads(json.dumps(self._now()))

    copy = plain


class Entity:
    """One entity of the match, with the prototype's field names."""

    __slots__ = ("world", "id")

    def __init__(self, world, eid):
        object.__setattr__(self, "world", world)
        object.__setattr__(self, "id", eid)

    def __getattr__(self, name):
        world = self.world
        if name in ("state", "input"):
            if name == "input" and world._data(self.id).get("input") is None:
                return None
            return Live(world, self.id, (name,))
        data = world._data(self.id)
        if name in data:
            return data[name]
        if name in _FROM_FILES:
            return world._from_files(data, name)
        raise AttributeError(f"an entity has no {name!r}")

    def __setattr__(self, name, value):
        self.world._patch(self.id, (name,), value)

    def eye(self):
        pos = self.pos
        return (pos[0], pos[1] + self.eye_height, pos[2])

    def __repr__(self):
        d = self.world._data(self.id)
        return f"<{d['kind']} {d['id']} {d['name']!r}>"


_FROM_FILES = ("tags", "model", "color", "visible", "movement")


class _Entities:
    """`world.entities`: every entity by id, as the prototype's dict was read."""

    def __init__(self, world):
        self._world = world

    def _ids(self):
        w = self._world
        return list(w._solid_data) + list(w._all())

    def get(self, eid, default=None):
        w = self._world
        if eid in w._all() or eid in w._solid_data:
            return w._entity(eid)
        return default

    def __getitem__(self, eid):
        e = self.get(eid)
        if e is None:
            raise KeyError(eid)
        return e

    def __contains__(self, eid):
        return self.get(eid) is not None

    def __iter__(self):
        return iter(self._ids())

    def __len__(self):
        return len(self._ids())

    def keys(self):
        return self._ids()

    def values(self):
        return [self._world._entity(i) for i in self._ids()]

    def items(self):
        return [(i, self._world._entity(i)) for i in self._ids()]


class _State:
    """`world.state`: the world-level gameplay state. The match lives under "match"."""

    def __init__(self, world):
        self._world = world

    def __getitem__(self, key):
        if key != "match":
            raise KeyError(key)
        return Live(self._world, None, ())

    def get(self, key, default=None):
        return self[key] if key == "match" else default

    def __contains__(self, key):
        return key == "match"

    def __iter__(self):
        return iter(("match",))

    def keys(self):
        return ["match"]


class Rules:
    """`world.ruleset`: the pack's ruleset for everything it can tell you
    (resource, has_status, objective, ...), with the calls that change the
    match sent to the kernel instead."""

    _CHANGES = ("setup", "init_hero", "init_resources", "note_parry", "apply", "apply_damage", "apply_resource",
                "apply_status", "apply_move", "apply_deploy", "apply_perception", "apply_kit", "apply_custom",
                "tick", "tick_outside", "tick_zones", "tick_resources", "tick_statuses", "tick_respawns",
                "status_tick", "on_event", "on_defeat", "announce", "destroy_thing", "spawn_point", "respawn",
                "source_modify", "review", "target_modify")

    def __init__(self, world, rules):
        self._world, self._rules = world, rules

    def __getattr__(self, name):
        if name in self._CHANGES:
            raise SceneError(f"ruleset.{name} runs inside the Rust kernel now and cannot be called from outside. "
                             "To change a match by hand use a scene: world.apply_effects, world.deploy, "
                             "ruleset.declare_defeat, ruleset.end_round.")
        return getattr(self._rules, name)

    def hidden_from(self, world, team):
        return set(self._world.kernel.hidden_from(team))

    def declare_defeat(self, world, hero, instigator, ability):
        by = getattr(instigator, "id", instigator) or 0
        self._world._do("defeat", hero.id, by, ability)

    def end_round(self, world, winner):
        self._world._do("end_round", winner)

    def tick_mode(self, world, dt):
        self._world._do("tick_mode", float(dt))

    def check_round_end(self, world):
        self._world._do("check_round_end")


class World:
    """A match in the Rust kernel, with the prototype World's names."""

    side = staticmethod(_PrototypeWorld.side)
    # geometric questions, answered from the same boxes by the prototype's own code
    raycast_solids = _PrototypeWorld.raycast_solids
    los = _PrototypeWorld.los
    ground_below = _PrototypeWorld.ground_below
    hit_shapes_of = _PrototypeWorld.hit_shapes_of

    def __init__(self, pack, kernel):
        self.pack = pack
        self.kernel = kernel                 # the hskernel.Match
        self.dt = kernel.dt
        self.gravity = float((pack.ruleset_cfg.get("world") or {}).get("gravity", 18.0))
        self.ruleset = Rules(self, pack.ruleset)
        self.state = _State(self)
        self.entities = _Entities(self)
        self.listeners = []                  # fn(world, event), called with each tick's events after it
        self.keep_frame_events = False
        self.frame_events = []
        self.cache = {}
        self._objects = {}                   # entity id -> Entity (one object per entity, for good)
        self._last = {}                      # entity id -> its data when last seen (it may be gone now)
        self._ents = None                    # this moment's heroes and things, by id
        self._match = None
        self._solids = None
        self._solid_data = {d["id"]: d for d in kernel.entities(solids=True)}
        self._map_solids = [Solid(self._entity(i)) for i in self._solid_data]
        kernel.raw_events()                  # nothing that happened while it was set up is news

    # ------------------------------------------------------------ reading
    @property
    def tick(self):
        return self.kernel.tick

    @property
    def time(self):
        return self.kernel.tick * self.dt

    @property
    def scene(self):
        return self.kernel.is_scene

    def _stale(self):
        self._ents = self._match = self._solids = None

    def _all(self):
        if self._ents is None:
            self._ents = {d["id"]: d for d in self.kernel.entities()}
            self._last.update(self._ents)
        return self._ents

    def _data(self, eid):
        d = self._all().get(eid)
        if d is None:
            d = self._solid_data.get(eid)
        if d is None:                        # removed from the match: what it was, no longer active
            d = self._last.get(eid)
            if d is None:
                raise KeyError(f"there is no entity {eid}")
            d["active"] = False
        return d

    def _match_data(self):
        if self._match is None:
            self._match = self.kernel.match_state()
        return self._match

    def _entity(self, eid):
        e = self._objects.get(eid)
        if e is None:
            e = self._objects[eid] = Entity(self, eid)
        return e

    def _from_files(self, data, name):
        """Fields the kernel does not carry because they never change a match:
        how an entity looks, and what its hero file says about it."""
        key, kind = data["def_key"], data["kind"]
        if kind == "hero":
            hdef = self.pack.heroes[key]
            return {"tags": tuple([hdef["role"]] + list(hdef.get("tags") or [])), "model": hdef.get("model"),
                    "color": None, "visible": True, "movement": hdef["movement"]}[name]
        if kind == "thing":
            edef = self.pack.heroes[key[0]]["entities"][key[1]]
            return {"tags": (), "model": edef.get("model"), "color": edef.get("color"), "visible": True,
                    "movement": None}[name]
        if name == "color":
            index = list(self._solid_data).index(data["id"])
            return self.pack.map["solids"][index]["color"]
        return {"tags": (), "model": None, "visible": True, "movement": None}[name]

    def heroes(self):
        return [self._entity(i) for i, d in self._all().items() if d["kind"] == "hero"]

    def things(self):
        return [self._entity(i) for i, d in self._all().items() if d["kind"] == "thing"]

    def hittables(self):
        return [self._entity(i) for i, d in self._all().items() if d["hit_shapes"]]

    @property
    def solids(self):
        if self._solids is None:
            self._solids = self._map_solids + [Solid(self._entity(i)) for i, d in self._all().items()
                                               if d["solid"] and d["body"]]
        return self._solids

    def query_hits(self, o, d, max_t, radius, accept):
        return _PrototypeWorld.query_hits(self, o, d, max_t, radius, accept)

    def query_overlaps(self, shape, accept):
        return _PrototypeWorld.query_overlaps(self, shape, accept)

    # ------------------------------------------------------------ playing
    def step(self):
        self.kernel.advance()
        self._stale()
        events = self.kernel.raw_events()
        if self.keep_frame_events:
            self.frame_events.extend(events)
        if self.listeners:
            for event in events:
                for fn in list(self.listeners):
                    fn(self, event)

    def drain_frame_events(self):
        out, self.frame_events = self.frame_events, []
        return out

    def snapshot(self):
        return self.kernel.snapshot()

    def restore(self, snap):
        self.kernel.restore(snap)
        self._stale()

    def retune(self, pack):
        """Carry on this scene with the same build loaded again (the tuning
        tool: see tuning.py). Only numbers may differ; raises ValueError saying
        why when the match has to be started again instead."""
        teams = {team: list(ids) for team, ids in pack.teams.items()}
        loaded = module().load(str(pack.build_path), teams=teams)
        self._do("retune", loaded)
        pack._kernel_pack = (teams, loaded)
        self.pack = pack
        self.gravity = float((pack.ruleset_cfg.get("world") or {}).get("gravity", 18.0))
        self.ruleset = Rules(self, pack.ruleset)
        self.cache = {}
        self._stale()

    def export_scene(self):
        """This moment, to start a scene from: create_world(pack, scene=world.export_scene())."""
        return self.kernel.export_scene()

    def choose(self, hero, slot, ability):
        """Change which option one of a hero's slots uses (see stdlib.abilities.choose)."""
        done = self.kernel.choose_for(hero.id, slot, ability)
        self._stale()
        return done

    # ------------------------------------------------------- scene tools
    def _do(self, call, *args):
        try:
            out = getattr(self.kernel, call)(*args)
        except RuntimeError as exc:
            raise SceneError(str(exc)) from None
        self._stale()
        return out

    def _patch(self, eid, path, value):
        path = [str(p) for p in path]
        value = _plain(value)
        if eid is None:
            return self._do("patch_match", path, value)
        self._do("patch", eid, path, value)

    def apply_effects(self, source, target, effects, ability=None):
        """Apply effects by hand, written as a hero file writes them:
        world.apply_effects(hero, target, [{"damage": {"amount": 50}}])."""
        self._do("apply_effects", source.id, target.id, json.dumps(_plain(effects)), ability)

    def deploy(self, owner, spec, ability=None):
        """Deploy one of a hero's deployables by hand: world.deploy(hero, {"entity": "turret"}).
        Returns the new entity, or None."""
        eid = self._do("deploy", owner.id, json.dumps(_plain(spec)), ability)
        return None if eid is None else self._entity(eid)

    def settle(self):
        """Send waiting events to whatever listens for them, as the end of a tick does."""
        self._do("settle")

    def emit(self, name, **data):
        raise SceneError("events are emitted inside the Rust kernel now; nothing outside it can add one")


def module():
    """The Rust kernel's Python module, or a plain explanation of how to get it."""
    try:
        import hskernel
    except ImportError as exc:
        from .packs import PackError
        raise PackError(
            "The Rust kernel is not installed for this Python (" + str(exc) + ").\n"
            "Matches are played by it now. To build and install it (this needs Rust, from https://rustup.rs):\n"
            "    pip install ./src/kernel-rs/python\n"
            "To use the old Python kernel meanwhile, set the environment variable HEROSHOOTER_KERNEL=python.") from None
    return hskernel


def create(pack, seed=0, player=None, scene=False):
    """A match of this pack in the Rust kernel. See packs.create_world."""
    hskernel = module()
    loaded = getattr(pack, "_kernel_pack", None)
    teams = {team: list(ids) for team, ids in pack.teams.items()}
    if loaded is None or loaded[0] != teams:
        loaded = pack._kernel_pack = (teams, hskernel.load(str(pack.build_path), teams=teams))
    kernel = hskernel.Match(loaded[1], seed=seed, events=True, scene=scene if scene else None)
    world = World(pack, kernel)
    hero = None
    if player:
        hero = next((h for h in world.heroes() if h.state["base_def"] == player), None)
        if hero is None:
            from .packs import PackError
            raise PackError(f"hero {player!r} is not in this build")
        hero.controller = "human"
    return world, hero
