"""The kernel's world: the entity store, the event queue and the tick loop.

Everything in the physical world is an Entity. All gameplay state lives here
(on entities, or in World.state), never in private variables of a script, so
the whole world can be copied and restored. That is what makes rewind
possible later.

The kernel has no idea what "health" or "damage" mean. It stores entities,
answers geometric questions, and runs the systems the standard library
registers, in order, once per tick.
"""
import copy
import math
import random
from collections import deque

from . import shapes
from .physics import Solid

UP = (0.0, 1.0, 0.0)


class Entity:
    """One thing in the world. Fields follow the agreed property list."""

    __slots__ = (
        # identity
        "id", "kind", "def_key", "name", "tags", "owner", "team",
        # placement
        "pos", "yaw", "pitch", "attached_to", "offset",
        # shapes and solidness
        "body", "hit_shapes", "solid", "solid_to", "sensor", "hittable_by",
        # motion
        "motion", "vel", "gravity_scale", "drag", "bounce", "on_contact", "mass",
        # lifetime
        "lifetime", "active",
        # presentation
        "model", "visible", "animation", "animation_time", "color",
        # script
        "state",
        # hero only
        "controller", "input", "eye_height", "grounded", "movement",
    )

    DEFAULTS = dict(
        kind="thing", def_key=None, name="", tags=(), owner=None, team=None,
        pos=(0.0, 0.0, 0.0), yaw=0.0, pitch=0.0, attached_to=None, offset=None,
        body=None, hit_shapes=None, solid=False, solid_to=None, sensor=None, hittable_by=None,
        motion="static", vel=(0.0, 0.0, 0.0), gravity_scale=1.0, drag=0.0, bounce=0.0,
        on_contact=None, mass=80.0,
        lifetime=None, active=True,
        model=None, visible=True, animation=None, animation_time=0.0, color=None,
        state=None,
        controller=None, input=None, eye_height=1.6, grounded=False, movement=None,
    )

    def __init__(self, eid, **props):
        self.id = eid
        for key, value in self.DEFAULTS.items():
            setattr(self, key, props.pop(key, value))
        if props:
            raise TypeError(f"unknown entity properties: {sorted(props)}")
        if self.state is None:
            self.state = {}
        if self.hit_shapes is None:
            self.hit_shapes = {}

    def eye(self):
        return (self.pos[0], self.pos[1] + self.eye_height, self.pos[2])


class World:
    def __init__(self, tick_rate=60, gravity=18.0, seed=0):
        self.dt = 1.0 / tick_rate
        self.gravity = gravity
        self.tick = 0
        self.time = 0.0
        self.rng = random.Random(seed)
        self.entities = {}
        self.next_id = 1
        self.state = {}              # world-level gameplay state (the match lives here)
        self.events = deque()        # waiting to be dispatched
        self.frame_events = []       # copies for the view, if it asks for them
        self.keep_frame_events = False
        self.listeners = []          # fn(world, event), called for every event
        self.systems = []            # fn(world), run in order each tick
        self.cache = {}              # derived data; safe to throw away
        self.pack = None             # static content (hero definitions, map, ...)
        self.ruleset = None
        self.solids = []
        self._heroes = None
        self._hittables = None

    # ------------------------------------------------------------ entities
    def spawn(self, **props):
        e = Entity(self.next_id, **props)
        self.next_id += 1
        self.entities[e.id] = e
        self._invalidate(e)
        return e

    def remove(self, eid):
        e = self.entities.pop(eid, None)
        if e is not None:
            e.active = False
            self._invalidate(e)
            self.emit("entity_removed", id=eid, def_key=e.def_key, pos=e.pos)
        return e

    def _invalidate(self, e):
        if e.solid:
            self.rebuild_solids()
        if e.kind == "hero":
            self._heroes = None
        self._hittables = None

    def rebuild_solids(self):
        self.solids = [Solid(e) for e in self.entities.values() if e.solid and e.body]

    def heroes(self):
        if self._heroes is None:
            self._heroes = [e for e in self.entities.values() if e.kind == "hero"]
        return self._heroes

    def things(self):
        return [e for e in self.entities.values() if e.kind == "thing"]

    def hittables(self):
        if self._hittables is None:
            self._hittables = [e for e in self.entities.values() if e.hit_shapes]
        return self._hittables

    @staticmethod
    def side(team_a, team_b):
        """How team_a sees team_b: 'allies', 'enemies' or 'neutral'."""
        if team_a is None or team_b is None:
            return "neutral"
        return "allies" if team_a == team_b else "enemies"

    # -------------------------------------------------- geometric questions
    def raycast_solids(self, o, d, max_t):
        """First thing a ray hits among the ground and shot-blocking solids.

        Returns (distance, normal), or (None, None) if nothing within max_t.
        """
        best = max_t
        normal = None
        ox, oy, oz = o
        dx, dy, dz = d
        if dy < -1e-9 and oy >= 0.0:
            t = -oy / dy
            if t < best:
                best, normal = t, UP
        for s in self.solids:
            if s.solid_to is not None:
                continue
            mx, my, mz = s.cx - ox, s.cy - oy, s.cz - oz
            proj = mx * dx + my * dy + mz * dz
            if proj < -s.bound or proj > best + s.bound:
                continue
            if mx * mx + my * my + mz * mz - proj * proj > s.bound * s.bound:
                continue
            hit = shapes.ray_box(o, d, s.shape)
            if hit and hit[0] < best:
                best, normal = hit
        if normal is None:
            return None, None
        return best, normal

    def los(self, a, b):
        """True if nothing solid lies between two points."""
        dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        n = math.sqrt(dx * dx + dy * dy + dz * dz)
        if n < 1e-6:
            return True
        t, _ = self.raycast_solids(a, (dx / n, dy / n, dz / n), n - 0.05)
        return t is None

    def ground_below(self, p):
        """Height of the highest surface at or below point p."""
        best = 0.0
        for s in self.solids:
            if s.solid_to is not None or s.y1 > p[1] + 0.1 or s.y1 <= best:
                continue
            ddx, ddz = p[0] - s.cx, p[2] - s.cz
            lx = ddx * s.c - ddz * s.s
            lz = ddx * s.s + ddz * s.c
            if abs(lx) <= s.hx and abs(lz) <= s.hz:
                best = s.y1
        return best

    def hit_shapes_of(self, e):
        """World-space hit shapes of an entity: [(name, tags, shape), ...]."""
        out = []
        for name, sd in e.hit_shapes.items():
            if sd.get("enabled", True):
                out.append((name, sd.get("tags", ()), shapes.make(sd, e.pos, e.yaw, at=sd.get("at"))))
        return out

    def query_hits(self, o, d, max_t, radius, accept):
        """Hit shapes a (possibly thick) ray touches, nearest first.

        Returns [(distance, entity, shape name, shape tags), ...], one per entity.
        """
        found = []
        for e in self.hittables():
            if not accept(e):
                continue
            best = None
            for name, tags, shape in self.hit_shapes_of(e):
                t = shapes.ray(o, d, shape, radius)
                if t is not None and t <= max_t and (best is None or t < best[0]):
                    best = (t, e, name, tags)
            if best:
                found.append(best)
        found.sort(key=lambda h: h[0])
        return found

    def query_overlaps(self, shape, accept):
        """Entities with a hit shape touching the given shape."""
        found = []
        for e in self.hittables():
            if not accept(e):
                continue
            for _, _, hs in self.hit_shapes_of(e):
                if shapes.overlap(shape, hs):
                    found.append(e)
                    break
        return found

    # ------------------------------------------------------------- events
    def emit(self, name, **data):
        data["name"] = name
        data["tick"] = self.tick
        self.events.append(data)
        if self.keep_frame_events:
            self.frame_events.append(data)

    def dispatch(self):
        handled = 0
        while self.events:
            event = self.events.popleft()
            for fn in self.listeners:
                fn(self, event)
            handled += 1
            if handled > 20000:      # a runaway chain of events; stop it
                self.events.clear()
                break

    def drain_frame_events(self):
        out, self.frame_events = self.frame_events, []
        return out

    # ---------------------------------------------------------- tick loop
    def step(self):
        for system in self.systems:
            system(self)
            self.dispatch()
        self.tick += 1
        self.time = self.tick * self.dt

    # ------------------------------------------------- snapshot / restore
    def snapshot(self):
        """Copy of everything that makes up the current moment."""
        return copy.deepcopy((self.entities, self.state, self.next_id, self.tick,
                              self.rng.getstate()))

    def restore(self, snap):
        entities, state, next_id, tick, rng_state = copy.deepcopy(snap)
        self.entities, self.state, self.next_id, self.tick = entities, state, next_id, tick
        self.time = tick * self.dt
        self.rng.setstate(rng_state)
        self.events.clear()
        self._heroes = None
        self._hittables = None
        self.rebuild_solids()
