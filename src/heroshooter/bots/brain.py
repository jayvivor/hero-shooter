"""One bot: what it knows, and the state machine that says what it is doing.

A bot is always in exactly one bottom-level state (a "leaf": Chip, Anchor,
Scurry ...). States form a tree. At each level the children are an ordered
list: the first whose condition holds is the one the bot is in, and the last
is the default. A state the bot is already in can ask to be kept until its
own `stay` condition fails, so a bot is held in a state until something
pushes it out.

The tree is not looked at every tick. A bot re-reads it only when it has been
woken: by an event that concerns it, by a threshold it subscribed to being
crossed, or by the slow pulse that covers things that drift (positions).

Everything a condition can ask is a property of `Bot` below. They are worked
out when asked and remembered for the rest of the tick.
"""
import math
from dataclasses import dataclass, field

from . import sense

THRESHOLDS = {          # each bot may set its own (a layer's `thresholds`)
    "low": 0.35,        # health under this is low
    "high": 0.70,       # health over this is high
    "full": 0.95,
    "time_low": 15.0,   # seconds left on the clock that matters
    "in_position": 4.0, # metres from the spot that still counts as being there
    "ahead": 1.0,       # our strength minus theirs, in heroes
    "nerve": 1.0,       # how strong the signs must be before it takes a chance (playbook.CUES). Lower is bolder
}


@dataclass
class State:
    """One word of the vocabulary: when a bot is in it, and what it does there."""
    name: str
    act: object = None          # fn(bot) -> Intent (see hands.py): a bottom-level state has one
    enter: object = None        # fn(bot) -> bool. None: always (a default)
    stay: object = None         # fn(bot) -> bool, asked instead of `enter` while the bot is in it
    children: list = None       # a branch: names of its child states, in priority order, default last
    about: str = ""

    def but(self, **changes):
        """The same state with some parts replaced (how a layer refines one)."""
        return State(**{**self.__dict__, **changes})


@dataclass
class Layer:
    """One level of the cascade: generic, role, sub-role, hero or quirk.
    Each may replace a branch's list of children, replace or add states,
    change thresholds, and say where to stand."""
    name: str
    branches: dict = field(default_factory=dict)        # branch name -> [child names]
    states: dict = field(default_factory=dict)          # state name -> State
    thresholds: dict = field(default_factory=dict)
    places: dict = field(default_factory=dict)          # push | hold | retreat | wait -> (where, on)


class Bot:
    """One hero played by the bot library."""

    def __init__(self, hero_id, team, kits, layers, rng):
        self.id = hero_id
        self.team = team
        self.kits = kits                    # def_key -> Kit (a hero has one per form)
        self.rng = rng
        self.layers = layers
        self.states = {}
        self.th = dict(THRESHOLDS)
        self.places = {}
        for layer in layers:                # later layers win: generic, role, sub-role, hero, quirk
            self.states.update(layer.states)
            self.th.update(layer.thresholds)
            self.places.update(layer.places)
        for layer in layers:
            for branch, children in layer.branches.items():
                self.states[branch] = self.states[branch].but(children=list(children))
        self.path = []                      # the states it is in, top down: ["fight", "hold", "chip"]
        self.since = 0.0                    # when it entered its bottom-level state
        self.dirty = True                   # woken: read the tree again
        self.memo = {}                      # what it remembers between ticks
        self.side = 1.0 if hero_id % 2 else -1.0        # which flank or off-angle it favours
        self.hands = None                   # hands.Hands, set by the manager
        self.history = []                   # (time, path) each time it changed state
        self.thinks = 0                     # how many times it has read its tree
        self.plays = []                     # (time, enemy id, cues) each time it took a chance
        self.v = None
        self._c = {}

    # ------------------------------------------------------------ each tick
    def look(self, view):
        self.v = view
        self._c = {}

    def _memo(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    def think(self):
        """Read the tree again. Returns True if the bottom-level state changed."""
        self.thinks += 1
        path, node, depth = [], self.states["root"], 0
        while node.children:
            prev = self.path[depth] if depth < len(self.path) else None
            node = self._pick(node, prev)
            path.append(node.name)
            depth += 1
        self.dirty = False
        if path == self.path:
            return False
        self.path = path
        self.since = self.v.now
        self.history.append((self.v.now, tuple(path)))
        return True

    def _pick(self, branch, prev):
        for name in branch.children:
            s = self.states[name]
            if name == prev and s.stay is not None:
                if s.stay(self):
                    return s
                continue
            if s.enter is None or s.enter(self):
                return s
        return self.states[branch.children[-1]]

    @property
    def state(self):
        return self.path[-1] if self.path else None

    @property
    def time_in_state(self):
        return self.v.now - self.since

    def was(self, name):
        """Is the bot in this state (at any level) right now?"""
        return name in self.path

    # ------------------------------------------------------------ about me
    @property
    def me(self):
        return self.v.heroes[self.id]

    @property
    def kit(self):
        return self.kits[self.me["def_key"]]

    @property
    def role(self):
        return self.kit.role

    @property
    def alive(self):
        return sense.alive(self.me)

    @property
    def hp(self):
        return sense.health(self.me)

    @property
    def low(self):
        return self.hp < self.th["low"]

    @property
    def high(self):
        return self.hp >= self.th["high"]

    @property
    def hurt(self):
        """Not low, but worth mending: under the middle of low and high."""
        return self.hp < (self.th["low"] + self.th["high"]) / 2.0

    def pool(self, name):
        p = self.me["state"].get("res", {}).get(name)
        return (p["value"], p["max"]) if p else None

    @property
    def ready(self):
        """The abilities this hero has right now that are off cooldown and affordable."""
        def find():
            me = self.me
            out = []
            for p in self.kit.profiles:
                ab = me["state"]["ab"].get(p.name)
                if ab is None or ab["cd"] > 0.05:
                    continue
                if p.option and me["state"]["loadout"].get(p.slot) != p.name:
                    continue                # not the option its slot holds right now
                if any((self.pool(r) or (0, 0))[0] < need for r, need in p.cost.items()):
                    continue
                out.append(p)
            return out
        return self._memo("ready", find)

    @property
    def cooldowns_ready(self):
        """Every ability except the ultimate and the reload is ready."""
        def find():
            me = self.me
            for p in self.kit.profiles:
                if p.slot in ("ultimate", "reload", "primary"):
                    continue
                ab = me["state"]["ab"].get(p.name)
                if ab is not None and ab["cd"] > 0.05:
                    return False
            return True
        return self._memo("cds", find)

    @property
    def cooldowns_spent(self):
        """Most of what it would attack with is on cooldown."""
        def find():
            me = self.me
            mine = [p for p in self.kit.profiles if p.slot not in ("ultimate", "reload", "primary")]
            if not mine:
                return False
            down = sum(1 for p in mine if (me["state"]["ab"].get(p.name) or {"cd": 0})["cd"] > 0.05)
            return down * 2 >= len(mine)
        return self._memo("spent", find)

    def has_ready(self, test):
        return any(test(p) for p in self.ready)

    @property
    def recovered(self):
        """High again, or as good as it will get: nothing here can heal it."""
        return self.high or (not self.can_be_healed and self.time_in_state > 6.0)

    @property
    def can_be_healed(self):
        return bool(self.mine.healers) or bool(self.v.packs()) or "heal" in self.kit.flags

    # ------------------------------------------------------- about the teams
    @property
    def mine(self):
        return self.v.team(self.team)

    @property
    def theirs(self):
        return self.v.team(self.v.other(self.team))

    @property
    def friends(self):
        """Living teammates, not counting me."""
        return self._memo("friends", lambda: [h for h in self.mine.alive if h["id"] != self.id])

    @property
    def enemies(self):
        """Living enemies I could know about: not hidden by a veil, and none if I am blinded."""
        def find():
            if "blinded" in self.me["state"]["statuses"]:
                return []
            hidden = self.v.hidden_from(self.team)
            return [h for h in self.theirs.alive if h["id"] not in hidden]
        return self._memo("enemies", find)

    def sees(self, other):
        return self._memo(("sees", other["id"]), lambda: self.v.sees(self.me, other))

    @property
    def seen(self):
        """Enemies in sight."""
        return self._memo("seen", lambda: [h for h in self.enemies if self.sees(h)])

    def dist(self, other):
        return sense.dist(self.me["pos"], other["pos"])

    @property
    def advantage(self):
        return self.mine.strength - self.theirs.strength

    @property
    def ahead(self):
        return self.advantage >= self.th["ahead"]

    @property
    def behind(self):
        return self.advantage <= -self.th["ahead"]

    @property
    def alone(self):
        return not self.friends

    @property
    def on_my_own(self):
        """The rest of the team is dead, or every healer it had is."""
        return self.alone or (self.mine.has_healers and not self.mine.healers and self.role != "healer")

    @property
    def other_healer(self):
        return next((h for h in self.mine.healers if h["id"] != self.id), None)

    def low_ones(self, heroes):
        return [h for h in heroes if sense.health(h) < self.th["low"]]

    @property
    def low_enemy(self):
        """A low enemy I can see: a healer first, then the nearest."""
        def find():
            low = self.low_ones(self.seen)
            if not low:
                return None
            healers = [h for h in low if self.v.role(h) == "healer"]
            return min(healers or low, key=self.dist)
        return self._memo("low_enemy", find)

    @property
    def needy(self):
        """The friend who most needs healing: under high, in reach and in sight."""
        def find():
            worst, who = self.th["high"] + 0.15, None
            for h in self.friends:
                f = sense.health(h)
                if f < worst and self.dist(h) < 30.0 and self.sees(h):
                    worst, who = f, h
            return who
        return self._memo("needy", find)

    # ------------------------------------------------- what has been happening
    def recent(self, kind, within):
        """The latest thing of this kind noted for me, if it is recent enough."""
        note = self.memo.get(kind)
        return note if note and self.v.now - note[0] <= within else None

    @property
    def attacker(self):
        """The enemy who hurt me in the last second and a half, if it still lives."""
        note = self.recent("hurt_by", 1.5)
        e = self.v.heroes.get(note[1]) if note else None
        return e if e is not None and sense.alive(e) and e["team"] != self.team else None

    @property
    def chased(self):
        """An enemy that can see me is close, or has just hurt me."""
        def find():
            if self.attacker is not None:
                return True
            return any(self.dist(h) < 18.0 for h in self.seen)
        return self._memo("chased", find)

    @property
    def dived_friend(self):
        """A friend behind me (a healer, or anyone low) with an enemy on top of it:
        (the friend, the enemy). Tanks at the front do not count: that is their job."""
        def find():
            best = None
            c = self.theirs.centre
            mine = sense.dist(self.me["pos"], c)
            for f in self.friends:
                healer = self.v.role(f) == "healer"
                if self.v.role(f) == "tank" or not (healer or sense.health(f) < self.th["low"]):
                    continue
                if sense.dist(f["pos"], c) < mine - 2.0:
                    continue                # it is ahead of me, not behind
                near = [e for e in self.enemies if sense.dist(f["pos"], e["pos"]) < 5.0]
                if near and (best is None or healer):
                    best = (f, min(near, key=lambda e: sense.dist(f["pos"], e["pos"])))
            return best
        return self._memo("dived", find)

    @property
    def committing_enemy(self):
        """An enemy who has dived onto one of us, or has just used an ultimate nearby."""
        def find():
            note = self.recent("enemy_ult", 2.0)
            e = self.v.heroes.get(note[1]) if note else None
            if e is not None and sense.alive(e) and self.dist(e) < 18.0:
                return e
            dived = self.dived_friend
            if dived is not None:
                return dived[1]
            near = [e for e in self.seen if self.dist(e) < 5.0]
            return min(near, key=self.dist) if near and self.role != "tank" else None
        return self._memo("committing", find)

    @property
    def committed_friend(self):
        """A friend who has gone in: it used an ultimate just now, or it is diving."""
        def find():
            note = self.recent("friend_ult", 3.0)
            f = self.v.heroes.get(note[1]) if note else None
            if f is not None and sense.alive(f) and f["id"] != self.id:
                return f
            for f in self.friends:
                other = self.v.memory["bots"].get(f["id"])
                if other is not None and other.state in ("harass", "pounce", "tom", "gamble") and self.dist(f) < 30.0:
                    return f
            return None
        return self._memo("committed", find)

    @property
    def mobile(self):
        """Can it get to an awkward place quickly: a leap, a dash or flight?"""
        return bool(self.kit.flags & {"engage", "escape", "fly"})

    def apart(self, e, by=9.0):
        """Is this enemy standing apart from its team: none of its own within `by` metres?"""
        return all(sense.dist(e["pos"], o["pos"]) > by for o in self.theirs.alive if o["id"] != e["id"])

    @property
    def off_angle_enemy(self):
        """An enemy on an off-angle who is causing problems: apart from its own
        team, not on top of one of us (that is a dive, and Peel's business),
        and it has hurt us in the last four seconds. The one hurting us most."""
        def find():
            if len(self.theirs.alive) < 2:
                return None
            tally = self.v.memory["threat"].get(self.team, {})
            best, most = None, 40.0
            for e in self.enemies:
                note = tally.get(e["id"])
                if not note or self.v.now - note[0] > 4.0 or note[1] <= most or not self.apart(e):
                    continue
                if any(sense.dist(e["pos"], f["pos"]) < 8.0 for f in self.mine.alive if f["id"] != self.id):
                    continue
                best, most = e, note[1]
            return best
        return self._memo("off_angle_enemy", find)

    # ----------------------------------------------------- objective and clock
    @property
    def goal(self):
        """Where the game mode would have me stand: (x, z, near enough), or None."""
        return self._memo("goal", lambda: self.v.k.mode_goal(self.id))

    @property
    def has_objective(self):
        return self.goal is not None

    @property
    def we_hold_objective(self):
        m = self.v.match
        if "hill" in m:
            return m["hill"]["owner"] == self.team
        if "flag" in m:
            carrier = self.v.heroes.get(m["flag"]["carrier"]) if m["flag"]["carrier"] is not None else None
            return carrier is not None and carrier["team"] == self.team
        return False

    @property
    def time_low(self):
        return self.v.time_left() <= self.th["time_low"]

    @property
    def on_objective(self):
        g = self.goal
        return g is not None and math.hypot(self.me["pos"][0] - g[0], self.me["pos"][2] - g[1]) <= max(g[2], 2.0)

    # ---------------------------------------------------------------- places
    def spot(self, situation):
        """Where my sub-role stands for push, hold, retreat or wait: (x, z)."""
        where, on = self.places[situation]
        on_team = self.team if on == "us" else self.v.other(self.team)
        return self._memo(("spot", situation), lambda: self.v.place(where, on_team, self.me, self.side))

    def place(self, where, on):
        on_team = self.team if on == "us" else self.v.other(self.team)
        return self._memo(("place", where, on), lambda: self.v.place(where, on_team, self.me, self.side))

    def away_from(self, xz, reach=None):
        me = self.me["pos"]
        d = math.hypot(me[0] - xz[0], me[2] - xz[1])
        return d > (self.th["in_position"] if reach is None else reach)

    def in_position(self, situation):
        return not self.away_from(self.spot(situation))

    # ------------------------------------------------------- picking targets
    def focus(self):
        """The enemy the team is shooting: whoever we have hurt most in the last
        two seconds, else the one nearest our centre."""
        def find():
            tally = self.v.memory["focus"].get(self.team, {})
            best, most = None, 0.0
            for e in self.seen:
                note = tally.get(e["id"])
                if note and self.v.now - note[0] <= 2.0 and note[1] > most:
                    best, most = e, note[1]
            if best is None and self.seen:
                c = self.mine.centre
                best = min(self.seen, key=lambda e: sense.dist(e["pos"], c))
            return best
        return self._memo("focus", find)

    def backliner(self, need_sight=False):
        """Their rearmost hero, a healer for choice."""
        def find():
            pool = self.seen if need_sight else self.enemies
            if not pool:
                return None
            healers = [e for e in pool if self.v.role(e) == "healer"]
            c = self.mine.centre
            return max(healers or pool, key=lambda e: sense.dist(e["pos"], c))
        return self._memo(("backliner", need_sight), find)

    def fragile(self):
        """The enemy in sight with the least health to its name."""
        def find():
            if not self.seen:
                return None
            def size(e):
                pool = e["state"].get("res", {}).get("health") or {"max": 1e9}
                return (0 if self.v.role(e) == "healer" else 1, pool["max"])
            return min(self.seen, key=size)
        return self._memo("fragile", find)

    def weakest_on_objective(self):
        g = self.goal
        if g is None:
            return self.focus()
        near = [e for e in self.enemies if math.hypot(e["pos"][0] - g[0], e["pos"][2] - g[1]) <= max(g[2], 7.0)]
        return min(near, key=sense.health) if near else self.focus()

    # --------------------------------------------------------- finding cover
    def _hidden_spot(self, radii, towards=None):
        """A nearby place no enemy in sight can see. Looked for once a second."""
        note = self.memo.get(("hidden", radii))
        if note and self.v.now - note[0] < 1.0:
            return note[1]
        me = self.me["pos"]
        watchers = [sense.eye(e) for e in self.seen] or [sense.eye(e) for e in self.enemies][:3]
        best, cost = (me[0], me[2]), 1e9
        for r in radii:
            for i in range(10):
                a = i * math.pi / 5.0 + self.id
                x, z = me[0] + math.cos(a) * r, me[2] + math.sin(a) * r
                if not self.v.k.walkable(x, z):
                    continue
                if any(self.v.k.los(w, (x, 1.2, z)) for w in watchers):
                    continue
                c = r if towards is None else math.hypot(x - towards[0], z - towards[2]) * 0.3 + r
                if c < cost:
                    best, cost = (x, z), c
            if cost < 1e9 and towards is None:
                break
        self.memo[("hidden", radii)] = (self.v.now, best)
        return best

    def cover(self):
        """The nearest cover: somewhere close that breaks every enemy's line of sight."""
        return self._hidden_spot((2.5, 5.0, 8.0))

    def hiding_place(self):
        """Somewhere further off, toward home, where whoever is chasing cannot see me."""
        return self._hidden_spot((7.0, 12.0, 18.0), towards=self.v.spawn(self.team))

