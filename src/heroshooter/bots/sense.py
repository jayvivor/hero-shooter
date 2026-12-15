"""What the bots can see: one tick of the match, facts about each team, and
where the named places are.

A `View` is made once per tick from what the kernel reports and shared by
every bot. Nothing here decides anything.
"""
import math

MANY = 0.5              # "many" of a team: this share of it or more, and at least two


def dist(a, b):
    return math.hypot(a[0] - b[0], a[2] - b[2])


def health(e):
    pool = e["state"].get("res", {}).get("health")
    return pool["value"] / pool["max"] if pool and pool["max"] > 0 else 1.0


def alive(e):
    return bool(e["state"].get("alive", True))


def chest(e):
    return (e["pos"][0], e["pos"][1] + e["body"]["height"] * 0.6, e["pos"][2])


def eye(e):
    return (e["pos"][0], e["pos"][1] + e["eye_height"], e["pos"][2])


class Team:
    """Facts about one team this tick."""

    def __init__(self, view, name):
        self.name = name
        self.all = [h for h in view.heroes.values() if h["team"] == name]
        self.alive = [h for h in self.all if alive(h)]
        self.dead = len(self.all) - len(self.alive)
        self.many_dead = self.dead >= max(2, math.ceil(len(self.all) * MANY))
        # each living hero counts between a half (nearly dead) and one (full health)
        self.strength = sum(0.5 + 0.5 * health(h) for h in self.alive)
        self.healers = [h for h in self.alive if view.role(h) == "healer"]
        self.has_healers = any(view.role(h) == "healer" for h in self.all)
        self.tanks = [h for h in self.alive if view.role(h) == "tank"]
        self.had_tank = any(view.role(h) == "tank" for h in self.all)
        if self.alive:
            n = len(self.alive)
            self.centre = (sum(h["pos"][0] for h in self.alive) / n, 0.0, sum(h["pos"][2] for h in self.alive) / n)
        else:
            self.centre = view.spawn(name)


class View:
    """One tick of the match, as every bot sees it."""

    def __init__(self, kernel, pack, memory):
        self.k = kernel
        self.pack = pack
        self.memory = memory            # what lasts between ticks (the manager's)
        self.tick = kernel.tick
        self.dt = kernel.dt
        self.now = self.tick * self.dt
        entities = kernel.entities()
        self.heroes = {e["id"]: e for e in entities if e["kind"] == "hero"}
        self.things = [e for e in entities if e["kind"] == "thing"]
        self.match = kernel.match_state()
        self._teams = {}
        self._hidden = {}

    # ------------------------------------------------------------ who is who
    def role(self, e):
        return self.pack.heroes[e["state"]["base_def"]].get("role", "dps")

    def team(self, name):
        if name not in self._teams:
            self._teams[name] = Team(self, name)
        return self._teams[name]

    def other(self, name):
        """The team a hero of `name` is fighting (the first other team)."""
        return next(t for t in self.pack.teams if t != name)

    def hidden_from(self, team):
        if team not in self._hidden:
            self._hidden[team] = set(self.k.hidden_from(team))
        return self._hidden[team]

    def sees(self, a, b):
        """Can hero a see hero b (nothing solid between eye and chest)?"""
        return a["id"] == b["id"] or self.k.los(eye(a), chest(b))

    # --------------------------------------------------------------- the map
    def spawn(self, team):
        key = ("spawn", team)
        if key not in self.memory:
            spots = (self.pack.map.get("spawns") or {}).get(team) or [{"at": [0.0, 0.0, 0.0]}]
            pts = [(s.get("at") or s.get("pos")) if isinstance(s, dict) else s for s in spots]
            self.memory[key] = (sum(p[0] for p in pts) / len(pts), 0.0, sum(p[2] for p in pts) / len(pts))
        return self.memory[key]

    def packs(self):
        """Health packs: [(x, z, seconds until it is back)]."""
        zones = [z for z in (self.pack.map.get("zones") or []) if z.get("name") == "health"]
        waits = self.match.get("packs") or []
        return [(z["at"][0], z["at"][1], waits[i] if i < len(waits) else 0.0) for i, z in enumerate(zones)]

    def time_left(self):
        total = float((self.pack.ruleset_cfg.get("match") or {}).get("round_time", 0.0) or 0.0)
        return max(0.0, total - self.match["time"]) if total > 0 else 1e9

    def walkable(self, x, z):
        """The nearest point to (x, z) a hero can stand on."""
        key = ("walk", round(x), round(z))
        if key not in self.memory:
            spot = None
            if self.k.walkable(x, z):
                spot = (x, z)
            else:
                for r in (1.5, 3.0, 4.5, 6.0, 8.0, 11.0, 15.0):
                    for i in range(12):
                        a = i * math.pi / 6.0
                        p = (x + math.cos(a) * r, z + math.sin(a) * r)
                        if self.k.walkable(*p):
                            spot = p
                            break
                    if spot:
                        break
            self.memory[key] = spot or (x, z)
        return self.memory[key]

    # ------------------------------------------------------------ the places
    def place(self, where, on, me, side=1.0):
        """Where a named place is right now, as (x, z).

        `on` is the team the place is measured on ("front line on the enemy"
        is the edge of the enemy nearest us). `side` (+1 or -1) picks which
        side a flank or an off-angle is on. The line between the two teams'
        centres gives forward and sideways.
        """
        mine, theirs = self.team(me["team"]), self.team(self.other(me["team"]))
        us, them = (mine, theirs) if on == me["team"] else (theirs, mine)
        ax, az = them.centre[0] - us.centre[0], them.centre[2] - us.centre[2]
        gap = math.hypot(ax, az)
        if gap < 0.5:
            ax, az, gap = 1.0, 0.0, 1.0
        fx, fz = ax / gap, az / gap                 # forward: from `us` toward `them`
        px, pz = -fz * side, fx * side              # sideways
        cx, cz = us.centre[0], us.centre[2]
        along = [(h["pos"][0] - cx) * fx + (h["pos"][2] - cz) * fz for h in us.alive] or [0.0]
        if where == "front_line":
            d = max(along)
            x, z = cx + fx * d, cz + fz * d
        elif where == "midline":
            x, z = cx, cz
        elif where == "backline":
            d = min(min(along) - 2.0, -5.0)
            x, z = cx + fx * d, cz + fz * d
        elif where == "flank":
            x, z = cx + px * 13.0 - fx * 2.0, cz + pz * 13.0 - fz * 2.0
        elif where == "off_angle":
            # swing round the other team by about fifty degrees, keeping our distance from it
            reach = min(max(gap, 10.0), 28.0) if us is mine else 12.0
            a = math.radians(50.0) * side
            bx, bz = -fx, -fz                       # from `them` back toward `us`
            rx, rz = bx * math.cos(a) - bz * math.sin(a), bx * math.sin(a) + bz * math.cos(a)
            x, z = them.centre[0] + rx * reach, them.centre[2] + rz * reach
        elif where == "health_pack":
            packs = self.packs()
            if packs:
                ready = [p for p in packs if p[2] <= 0.0] or packs
                best = min(ready, key=lambda p: math.hypot(p[0] - me["pos"][0], p[1] - me["pos"][2]))
                x, z = best[0], best[1]
            else:
                d = min(min(along) - 2.0, -5.0)
                x, z = cx + fx * d, cz + fz * d
        elif where == "spawn":
            x, z = self.spawn(us.name)[0], self.spawn(us.name)[2]
        else:
            raise ValueError(f"unknown place {where!r}")
        return self.walkable(x, z)
