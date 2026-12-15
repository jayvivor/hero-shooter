"""The base ruleset: what resources, statuses and effects mean by default.

A ruleset is the authority on meaning. Heroes only request effects; this class
decides what each one does. A ruleset pack subclasses it (see
packs/rulesets/standard) to add its own scoring and win condition, and can
override anything else here.

All match state lives in world.state["match"], and all per-entity state in
entity.state, so the kernel can snapshot and restore it.
"""
import math

from ..contracts import Effect, submit
from . import forms

STATUS_TAG = "status"
# What a silenced hero can still do: its plain attacks.
PLAIN_SLOTS = ("primary", "melee", "reload")


class Ruleset:
    def __init__(self, cfg):
        self.cfg = cfg
        self.match_cfg = cfg.get("match") or {}
        self.status_cfg = cfg.get("statuses") or {}
        self.resource_cfg = cfg.get("resources") or {}
        self.damage_cfg = cfg.get("damage") or {}

    # ------------------------------------------------------------- setup
    def setup(self, world):
        teams = sorted({h.team for h in world.heroes()})
        world.state["match"] = {
            "phase": "warmup",
            "countdown": float(self.match_cfg.get("warmup", 3.0)),
            "time": 0.0,
            "scores": {t: 0 for t in teams},
            "winner": None,
            "respawns": {},
            "reveals": {},
            "spawn_index": {t: 0 for t in teams},
            # one per zone named "health", in map order: seconds until that health pack is back (0: it is there)
            "packs": [0.0 for z in world.pack.map.get("zones") or () if z["name"] == "health"],
        }

    def init_hero(self, world, hero, hdef):
        hero.state["alive"] = True
        hero.state["statuses"] = {}
        self.init_resources(hero, hdef["resources"])

    def init_resources(self, entity, resdefs):
        """Create an entity's pools from its definition. A pool this ruleset
        has never heard of is a plain number between zero and its max."""
        pools = {}
        for name, d in resdefs.items():
            rule = self.resource_cfg.get(name) or {}
            top = float(d["max"])
            start = d.get("start", rule.get("start", "max"))
            value = top if start == "max" else float(start)
            pools[name] = {
                "value": value, "max": top, "start": value,
                "regen": float(d.get("regen", 0.0)),
                "regen_delay": float(d.get("regen_delay", 0.0)),
                "since": 999.0,      # seconds since the pool last went down
            }
        entity.state["res"] = pools

    # ----------------------------------------------------------- queries
    def pool(self, e, name):
        return e.state.get("res", {}).get(name)

    def resource(self, e, name):
        p = self.pool(e, name)
        return p["value"] if p else 0.0

    def fraction(self, e, name):
        p = self.pool(e, name)
        return p["value"] / p["max"] if p and p["max"] > 0 else 0.0

    def is_alive(self, e):
        return e.active and e.state.get("alive", True)

    def has_status(self, e, name):
        return name in e.state.get("statuses", ())

    def strength(self, e, name):
        st = e.state.get("statuses", {}).get(name)
        return st["strength"] if st else 0.0

    def can_act(self, e):
        return not (self.has_status(e, "stunned") or self.has_status(e, "channeling"))

    def can_move(self, e):
        return not (self.has_status(e, "stunned") or self.has_status(e, "rooted") or self.has_status(e, "channeling"))

    def can_use(self, e, slot):
        """May this hero use the ability in this slot? `silenced` leaves only
        plain attacks; `pacified` leaves nothing (but the hero can still move)."""
        if self.has_status(e, "pacified"):
            return False
        return slot in PLAIN_SLOTS or not self.has_status(e, "silenced")

    def aim_change(self, e):
        """How a hero's statuses change its aim: (metres added to the width of
        its shots, degrees of scatter added to them). `inspired` steadies,
        `mocked` rattles; their strengths cancel."""
        net = self.strength(e, "inspired") - self.strength(e, "mocked")
        if net == 0.0:
            return 0.0, 0.0
        return (0.5 * net, 0.0) if net > 0 else (0.0, 5.0 * -net)

    def swing_shape(self, e, shape):
        """A melee shape, made larger by `inspired` and smaller by `mocked`."""
        net = self.strength(e, "inspired") - self.strength(e, "mocked")
        if net == 0.0:
            return shape
        k = max(0.25, 1.0 + net)
        out = dict(shape)
        if "size" in out:
            out["size"] = tuple(v * k for v in out["size"])
        if "radius" in out:
            out["radius"] = out["radius"] * k
        if "height" in out:
            out["height"] = out["height"] * k
        return out

    def note_parry(self, world, hero, attacker):
        """A hero turned something aside. Reported once per attacker per tick,
        however many effects that one blow carried."""
        seen = hero.state.get("parry_seen")
        if seen is None or seen[0] != world.tick:
            seen = hero.state["parry_seen"] = [world.tick]
        if attacker in seen[1:]:
            return
        seen.append(attacker)
        world.emit("parried", hero=hero.id, attacker=attacker)

    def hidden_from(self, world, team):
        """The heroes a team cannot see: those standing inside another team's
        veil (an entity with `veil: true`). A view is not told about them and
        a bot does not aim at them. A team that has a reveal sees everyone."""
        if team in world.state["match"]["reveals"]:
            return set()
        hidden = set()
        for e in world.things():
            if e.team is None or e.team == team or not e.state.get("veil"):
                continue
            for hid in e.state["inside"]:
                h = world.entities.get(hid)
                if h is not None and h.kind == "hero" and h.team != team:
                    hidden.add(hid)
        return hidden

    def perceives(self, world, viewer, target):
        """Can this hero make out that one at all? (Walls are a separate question.)"""
        if self.has_status(viewer, "blinded"):
            return False
        return target.id not in self.hidden_from(world, viewer.team)

    def move_speed_scale(self, e):
        k = 1.0
        if self.has_status(e, "slowed"):
            k *= max(0.1, 1.0 - self.strength(e, "slowed"))
        if self.has_status(e, "hasted"):
            k *= 1.0 + self.strength(e, "hasted")
        return k

    def phase(self, world):
        return world.state["match"]["phase"]

    def can_see(self, world, viewer_team, target):
        """True if a reveal effect lets this team see the target through walls."""
        return target.team != viewer_team and viewer_team in world.state["match"]["reveals"]

    # ----------------------------------------- the effect path, steps 2 to 5
    def source_modify(self, world, eff):
        """Step 2: the source's statuses can change the effect."""
        if eff.type == "damage" and STATUS_TAG not in eff.tags:
            src = world.entities.get(eff.instigator)
            if src is not None and self.has_status(src, "damage_boost"):
                eff.data["amount"] *= 1.0 + self.strength(src, "damage_boost")

    def review(self, world, eff):
        """Step 3: the ruleset can change or cancel the effect."""
        target = world.entities.get(eff.target)
        if target is None or not self.is_alive(target):
            eff.cancel("no target")
            return
        if eff.type == "damage":
            if self.phase(world) != "playing":
                eff.cancel("round not in play")
                return
            inst = world.entities.get(eff.instigator)
            if (inst is not None and target.team is not None and target.team == inst.team
                    and not self.damage_cfg.get("friendly_fire", False)):
                eff.cancel("friendly fire is off")
                return
            if inst is not None and inst.kind == "hero" and inst.id != target.id:
                charm = inst.state["statuses"].get("charmed")
                if charm is not None and charm["source"] == target.id:
                    eff.cancel("charmed")
                    return
            if eff.hit is not None and "critical" in eff.hit.tags and STATUS_TAG not in eff.tags:
                eff.data["amount"] *= float(self.damage_cfg.get("critical_multiplier", 2.0))
                eff.data["crit"] = True

    def target_modify(self, world, eff):
        """Step 4: the target's statuses can change the effect."""
        target = world.entities[eff.target]
        if (target.kind == "hero" and eff.instigator != eff.target and eff.type in ("damage", "status", "move")
                and STATUS_TAG not in eff.tags and self.has_status(target, "parrying")):
            inst = world.entities.get(eff.instigator)
            if inst is not None and inst.team != target.team:
                eff.cancel("parried")
                self.note_parry(world, target, eff.instigator)
                return
        if eff.type == "damage":
            if self.has_status(target, "invulnerable"):
                eff.cancel("invulnerable")
                return
            if self.has_status(target, "damage_resist"):
                eff.data["amount"] *= max(0.0, 1.0 - self.strength(target, "damage_resist"))
            if self.has_status(target, "vulnerable"):
                eff.data["amount"] *= 1.0 + self.strength(target, "vulnerable")
            if target.kind == "hero" and STATUS_TAG not in eff.tags:
                mark = target.state["statuses"].get("marked")
                if mark is not None and mark["source"] == eff.instigator:
                    eff.data["amount"] *= 1.0 + mark["strength"]
        elif eff.type == "move":
            if eff.instigator != eff.target and self.has_status(target, "unstoppable"):
                eff.cancel("unstoppable")

    def apply(self, world, eff):
        """Step 5: the ruleset applies the effect."""
        handler = getattr(self, "apply_" + eff.type, None)
        if handler is None:
            return {"blocked": True, "reason": "not supported by this ruleset"}
        return handler(world, eff, world.entities[eff.target])

    def apply_damage(self, world, eff, target):
        amount = max(0.0, eff.data["amount"])
        absorb = target.state.get("absorbs_into")
        if absorb:
            owner = world.entities.get(target.owner)
            pool = self.pool(owner, absorb) if owner is not None else None
            if pool is None:
                return {"blocked": True, "reason": "nothing to absorb into"}
            window = float(target.state.get("parry_window", 0.0))
            if window > 0 and target.state["age"] < window:     # raised just in time: a perfect parry
                self.note_parry(world, owner, eff.instigator)
                return {"blocked": True, "reason": "parried"}
            dealt = min(amount, pool["value"])
            pool["value"] -= dealt
            pool["since"] = 0.0
            if pool["value"] <= 0:
                self.destroy_thing(world, target, eff.instigator)
            return {"amount": dealt}
        pool = self.pool(target, "health")
        if pool is None:
            return {"blocked": True, "reason": "target has no health"}
        dealt = min(amount, pool["value"])
        pool["value"] -= dealt
        pool["since"] = 0.0
        result = {"amount": dealt, "crit": bool(eff.data.get("crit"))}
        if pool["value"] <= 0:
            if target.kind == "hero" and forms.breaks(world, target):
                return result           # that was a form's health: the form is gone, the hero is not
            result["defeated"] = True
            if target.kind == "hero":
                self.declare_defeat(world, target, eff.instigator, eff.ability)
            else:
                self.destroy_thing(world, target, eff.instigator)
        return result

    def apply_resource(self, world, eff, target):
        name = eff.data["resource"]
        pool = self.pool(target, name)
        if pool is None:
            return {"blocked": True, "reason": f"target has no {name}"}
        before = pool["value"]
        pool["value"] = min(pool["max"], max(0.0, before + eff.data["delta"]))
        change = pool["value"] - before
        if change < 0:
            pool["since"] = 0.0
        if name == "health" and pool["value"] <= 0 and target.kind == "hero":
            self.declare_defeat(world, target, eff.instigator, eff.ability)
        return {"amount": change}

    def apply_status(self, world, eff, target):
        statuses = target.state.get("statuses")
        name = eff.data["status"]
        if statuses is None:
            return {"blocked": True, "reason": "target cannot hold statuses"}
        if name == "all" and eff.data.get("remove"):
            count = len(statuses)       # `status: all, remove: true`: everything goes, the good with the bad
            statuses.clear()
            return {"amount": float(count)}
        if name not in self.status_cfg:
            return {"blocked": True, "reason": f"unknown status {name}"}
        if eff.data.get("remove"):
            return {"amount": 1.0 if statuses.pop(name, None) else 0.0}
        cfg = self.status_cfg.get(name) or {}
        strength = float(eff.data.get("strength", cfg.get("default_strength", 1.0)))
        duration = float(eff.data["duration"])
        cur = statuses.get(name)
        if cur:
            cur["time"] = max(cur["time"], duration)
            cur["strength"] = max(cur["strength"], strength)
            cur["source"] = eff.instigator
        else:
            statuses[name] = {"time": duration, "strength": strength, "tick": 0.0,
                              "source": eff.instigator, "ability": eff.ability}
        return {"amount": duration}

    def apply_move(self, world, eff, target):
        from .walker import apply_move      # mechanical: the kernel side carries it out
        return apply_move(world, eff, target)

    def apply_deploy(self, world, eff, target):
        from .things import deploy
        ctx = {"hero": eff.instigator, "source": eff.source, "ability": eff.ability,
               "pos": target.pos, "event": None}
        made = deploy(world, ctx, eff.data, target)
        return {"amount": 1.0 if made is not None else 0.0}

    def apply_perception(self, world, eff, target):
        inst = world.entities.get(eff.instigator)
        if inst is None or "reveal" not in eff.data:
            return {"blocked": True, "reason": "only reveal is supported"}
        reveals = world.state["match"]["reveals"]
        duration = float(eff.data.get("duration", 5.0))
        reveals[inst.team] = max(reveals.get(inst.team, 0.0), duration)
        return {"amount": duration}

    def apply_kit(self, world, eff, target):
        """Changes to what a hero is and can do: its form, its cooldowns, who drives it.

            kit: {form: bear}                  into a form of the target's own (`base` for none)
            kit: {cycle: [sword, bow]}         the next form in the list after the current one
            kit: {cooldown: {ability: x, set: 0}}     or `start: true` for its full cooldown
            kit: {possess: beast, duration: 6} the instigator drives the target, in that form
        """
        if target.kind != "hero":
            return {"blocked": True, "reason": "only heroes have kits"}
        d = eff.data
        if "form" in d:
            return {"amount": 1.0 if forms.enter(world, target, d["form"], duration=d.get("duration")) else 0.0}
        if "cycle" in d:
            names = list(d["cycle"])
            now = forms.form_name(world, target)
            nxt = names[(names.index(now) + 1) % len(names)] if now in names else names[0]
            return {"amount": 1.0 if forms.enter(world, target, nxt) else 0.0}
        if "cooldown" in d:
            c = d["cooldown"]
            a = target.state["ab"].get(c.get("ability"))
            ab = world.pack.heroes[target.def_key]["abilities"].get(c.get("ability"))
            if a is None or ab is None:
                return {"blocked": True, "reason": "no such ability"}
            a["cd"] = float(ab.get("cooldown", 0.0)) if c.get("start") else float(c.get("set", 0.0))
            return {"amount": a["cd"]}
        if "possess" in d:
            driver = world.entities.get(eff.instigator)
            if driver is None or driver.kind != "hero" or not forms.possess(world, driver, target, d["possess"], d.get("duration")):
                return {"blocked": True, "reason": "cannot be possessed"}
            held = target.state["form"]["time"]
            driver.state["statuses"]["channeling"] = {
                "time": float(held) if held is not None else 3600.0, "strength": 1.0, "tick": 0.0,
                "source": driver.id, "ability": eff.ability}
            return {"amount": 1.0}
        return {"blocked": True, "reason": "unknown kit change"}

    def apply_custom(self, world, eff, target):
        """`custom: {name: x, ...}`: effects with rules of their own. The two
        here are available to every ruleset; a ruleset pack adds a method
        named custom_<name> for each of its own."""
        handler = getattr(self, "custom_" + str(eff.data.get("name")), None)
        if handler is None:
            return {"blocked": True, "reason": "not supported by this ruleset"}
        return handler(world, eff, target)

    def custom_revive(self, world, eff, target):
        """Defeated allies of the target within `radius` of it stand up where
        they fell, with `health` (a fraction) of their health."""
        radius = float(eff.data.get("radius", 10.0))
        part = float(eff.data.get("health", 0.5))
        count = 0
        for h in world.heroes():
            if h.state.get("alive", True) or h.team != target.team:
                continue
            if math.hypot(h.pos[0] - target.pos[0], h.pos[2] - target.pos[2]) > radius:
                continue
            world.state["match"]["respawns"].pop(h.id, None)
            pool = self.pool(h, "health")
            pool["value"] = pool["max"] * part
            h.state["alive"] = True
            world.emit("respawned", hero=h.id, yaw=h.yaw)
            count += 1
        return {"amount": float(count)}

    def custom_shared_heal(self, world, eff, target):
        """Take the largest maximum health among the target and its living
        allies within `radius`, and share that much healing between them.
        Whatever one of them cannot use goes round again to the rest."""
        radius = float(eff.data.get("radius", 8.0))
        group = [h for h in world.heroes()
                 if h.state.get("alive", True) and h.team == target.team and self.pool(h, "health") is not None
                 and math.hypot(h.pos[0] - target.pos[0], h.pos[2] - target.pos[2]) <= radius]
        if not group:
            return {"amount": 0.0}
        left = max(self.pool(h, "health")["max"] for h in group)
        need = [self.pool(h, "health")["max"] - self.pool(h, "health")["value"] for h in group]
        got = [0.0] * len(group)
        wanting = [i for i in range(len(group)) if need[i] > 1e-9]
        while wanting and left > 1e-9:
            share = left / len(wanting)
            still = []
            for i in wanting:
                give = min(share, need[i])
                got[i] += give
                need[i] -= give
                left -= give
                if need[i] > 1e-9:
                    still.append(i)
            if len(still) == len(wanting):
                break                   # everyone took a full share: nothing is left over
            wanting = still
        total = 0.0
        for i, h in enumerate(group):
            if got[i] > 0:
                submit(world, Effect(type="resource", source=eff.source, instigator=eff.instigator, target=h.id,
                                     ability=eff.ability, tags=set(), data={"resource": "health", "delta": got[i]}))
                total += got[i]
        return {"amount": total}

    # ------------------------------------------------------------ per tick
    def tick(self, world):
        dt = world.dt
        m = world.state["match"]
        if m["phase"] == "warmup":
            m["countdown"] -= dt
            if m["countdown"] <= 0:
                m["phase"] = "playing"
                world.emit("round_started")
            return
        if m["phase"] != "playing":
            return
        m["time"] += dt
        for team in list(m["reveals"]):
            m["reveals"][team] -= dt
            if m["reveals"][team] <= 0:
                del m["reveals"][team]
        self.tick_resources(world, dt)
        forms.tick(world, dt)
        self.tick_statuses(world, dt)
        self.tick_respawns(world, dt)
        self.tick_outside(world)
        self.tick_zones(world, dt)
        self.tick_mode(world, dt)
        self.check_round_end(world)

    def tick_outside(self, world):
        """A map with `outside: defeat` defeats any hero that has left it. It
        counts as the hero's own doing, so in a deathmatch the other side scores."""
        map_data = world.pack.map
        if map_data.get("outside") != "defeat":
            return
        from heroshooter.packs import inside_map
        for hero in list(world.heroes()):
            if hero.state.get("alive", True) and not inside_map(map_data, hero.pos[0], hero.pos[2]):
                self.declare_defeat(world, hero, hero.id, None)
                if world.state["match"]["phase"] != "playing":
                    return

    def tick_zones(self, world, dt):
        """Two kinds of area any map can have, in any game mode.

        A zone named `safe` makes the heroes standing in it immune to damage
        (only its own team's, if the zone names a team), and for `safe_linger`
        seconds after they step out.

        A zone named `health` is a health pack: the first hurt hero to touch it
        gets `health_pack_amount` health, and it is gone for `health_pack_time`
        seconds. A hero at full health leaves it where it is."""
        m = world.state["match"]
        linger = float(self.match_cfg.get("safe_linger", 0.5))
        amount = float(self.match_cfg.get("health_pack_amount", 75.0))
        wait = float(self.match_cfg.get("health_pack_time", 20.0))
        k = 0
        for zone in world.pack.map.get("zones") or ():
            x, z = zone["at"]
            if zone["name"] == "safe":
                for hero in world.heroes():
                    if (hero.state.get("alive", True) and zone.get("team") in (None, hero.team)
                            and math.hypot(hero.pos[0] - x, hero.pos[2] - z) <= zone["radius"]):
                        cur = hero.state["statuses"].get("invulnerable")
                        if cur:
                            cur["time"] = max(cur["time"], linger)
                        else:
                            hero.state["statuses"]["invulnerable"] = {
                                "time": linger, "strength": 1.0, "tick": 0.0, "source": hero.id, "ability": None}
            elif zone["name"] == "health":
                if m["packs"][k] > 0:
                    m["packs"][k] = max(0.0, m["packs"][k] - dt)
                else:
                    for hero in world.heroes():
                        pool = self.pool(hero, "health")
                        if (hero.state.get("alive", True) and pool is not None and pool["value"] < pool["max"]
                                and math.hypot(hero.pos[0] - x, hero.pos[2] - z) <= zone["radius"]):
                            submit(world, Effect(type="resource", source=hero.id, instigator=hero.id, target=hero.id,
                                                 ability=None, tags=set(), data={"resource": "health", "delta": amount}))
                            m["packs"][k] = wait
                            break
                k += 1

    def tick_mode(self, world, dt):
        """Once a tick while a round is being played: the game mode's own rules
        (flags, hills). Nothing by default."""

    def tick_resources(self, world, dt):
        ult = self.resource_cfg.get("ult_charge") or {}
        passive = float(ult.get("passive_gain", 0.0)) * dt
        for e in world.entities.values():
            pools = e.state.get("res")
            if not pools:
                continue
            for pool in pools.values():
                if pool["regen"] > 0:
                    pool["since"] += dt
                    if pool["since"] >= pool["regen_delay"] and pool["value"] < pool["max"]:
                        pool["value"] = min(pool["max"], pool["value"] + pool["regen"] * dt)
            if passive and e.kind == "hero" and e.state.get("alive") and "ult_charge" in pools:
                p = pools["ult_charge"]
                p["value"] = min(p["max"], p["value"] + passive)

    def tick_statuses(self, world, dt):
        for hero in world.heroes():
            statuses = hero.state["statuses"]
            if not statuses:
                continue
            for name in list(statuses):
                st = statuses.get(name)
                if st is None:               # cleared by a defeat earlier in this loop
                    continue
                st["time"] -= dt
                interval = (self.status_cfg.get(name) or {}).get("tick")
                if interval:
                    st["tick"] += dt
                    if st["tick"] >= interval:
                        st["tick"] -= interval
                        self.status_tick(world, hero, name, st, interval)
                if st["time"] <= 0:
                    hero.state["statuses"].pop(name, None)

    def status_tick(self, world, hero, name, st, interval):
        """Statuses that do something on a timer."""
        if name == "burning":
            submit(world, Effect(
                type="damage", source=st["source"], instigator=st["source"], target=hero.id,
                ability=st.get("ability"), tags={STATUS_TAG, "fire"},
                data={"amount": st["strength"] * interval}))
        elif name == "regenerating":
            submit(world, Effect(
                type="resource", source=st["source"], instigator=st["source"], target=hero.id,
                ability=st.get("ability"), tags={STATUS_TAG},
                data={"resource": "health", "delta": st["strength"] * interval}))

    def tick_respawns(self, world, dt):
        respawns = world.state["match"]["respawns"]
        for hid in list(respawns):
            respawns[hid] -= dt
            if respawns[hid] <= 0:
                del respawns[hid]
                self.respawn(world, world.entities[hid])

    def check_round_end(self, world):
        m = world.state["match"]
        limit = self.match_cfg.get("round_time")
        if limit and m["time"] >= limit:
            best = max(m["scores"].values())
            leaders = [t for t, s in m["scores"].items() if s == best]
            self.end_round(world, leaders[0] if len(leaders) == 1 else None)

    def end_round(self, world, winner):
        m = world.state["match"]
        if m["phase"] == "over":
            return
        m["phase"] = "over"
        m["winner"] = winner
        world.emit("round_over", winner=winner, scores=dict(m["scores"]))

    # ------------------------------------------------------------- events
    def on_event(self, world, event):
        """The ruleset watches what happens. Here: ultimate charge from
        damage dealt and healing done."""
        if event["name"] != "effect_applied" or event["blocked"] or event["amount"] <= 0:
            return
        ult = self.resource_cfg.get("ult_charge") or {}
        inst = world.entities.get(event["instigator"])
        target = world.entities.get(event["target"])
        if inst is None or target is None or inst.id == target.id or target.kind != "hero":
            return
        pool = self.pool(inst, "ult_charge")
        if pool is None:
            return
        gain = 0.0
        if event["type"] == "damage" and inst.team != target.team:
            gain = event["amount"] * float(ult.get("gain_per_damage", 0.0))
        elif event["type"] == "resource" and event["resource"] == "health" and inst.team == target.team:
            gain = event["amount"] * float(ult.get("gain_per_healing", 0.0))
        if gain:
            pool["value"] = min(pool["max"], pool["value"] + gain)

    # ------------------------------------------------- defeat and respawn
    def declare_defeat(self, world, hero, instigator, ability):
        """Only the ruleset decides a hero is defeated."""
        if not hero.state.get("alive", True):
            return
        st = hero.state
        st["alive"] = False
        mark = st["statuses"].get("marked")
        if mark is not None:            # whoever marked this hero hears that the mark is gone
            world.emit("mark_lost", hero=mark["source"], target=hero.id, reason="defeated")
        forms.on_defeat(world, hero)
        st["statuses"] = {}
        st["seq"] = None
        st["swing"] = None
        st["forced"] = None
        hero.vel = (0.0, 0.0, 0.0)
        wait = self.respawn_delay(world, hero)
        if wait is not None:
            world.state["match"]["respawns"][hero.id] = float(wait)
        world.emit("defeated", target=hero.id, instigator=instigator, ability=ability)
        self.on_defeat(world, hero, world.entities.get(instigator))

    def on_defeat(self, world, hero, instigator):
        """Scoring hook for ruleset packs."""

    def respawn_delay(self, world, hero):
        """Seconds until a defeated hero comes back, or None for not at all."""
        return self.match_cfg.get("respawn_time", 5.0)

    # ------------------------------------------------- game mode: objectives
    # A map can name areas ("zones": a circle on the ground, sometimes owned by
    # a team). A ruleset that plays around them (capture the flag, king of the
    # hill) overrides the hooks below. All of its state goes in
    # world.state["match"], like everything else.
    needs_zones = ()          # e.g. ("hill",) or ("flag", "goal:team")

    def check_map(self, map_data, teams):
        """Problems with playing this ruleset on this map, as a list of text."""
        zones = map_data.get("zones") or []
        problems = []
        for need in self.needs_zones:
            name, per_team = (need.split(":")[0], need.endswith(":team"))
            for team in (teams if per_team else [None]):
                if not any(z["name"] == name and (team is None or z.get("team") == team) for z in zones):
                    who = f" for team {team!r}" if team else ""
                    problems.append(f"map {map_data.get('id', '?')!r} has no zone named {name!r}{who}, "
                                    f"which the {self.cfg.get('id', '?')!r} ruleset needs")
        return problems

    def zone(self, world, name, team=None):
        for z in world.pack.map.get("zones") or ():
            if z["name"] == name and (team is None or z.get("team") == team):
                return z
        return None

    def teams_in(self, world, zone):
        """{team: [living heroes standing in the zone]}. Height does not matter."""
        found = {}
        x, z = zone["at"]
        for h in world.heroes():
            if h.state.get("alive", True) and math.hypot(h.pos[0] - x, h.pos[2] - z) <= zone["radius"]:
                found.setdefault(h.team, []).append(h)
        return found

    def announce(self, world, text, team=None, sound=None, big=False):
        """Tell every view something about the objective (feed line, sound)."""
        world.emit("objective", text=text, team=team, sound=sound, big=big)

    def objective(self, world):
        """What a view needs to draw the objective this tick, or None."""
        return None

    def bot_goal(self, world, hero):
        """Where the game mode wants this bot: (x, z, how close is close enough), or None
        to leave it to fight as it likes."""
        return None

    def destroy_thing(self, world, thing, by):
        from .things import end_entity
        world.emit("entity_destroyed", id=thing.id, by=by, def_key=thing.def_key, pos=thing.pos)
        end_entity(world, thing, run_on_end=False)

    def spawn_point(self, world, team):
        """Next spawn position and facing for a team: ((x, y, z), yaw)."""
        spawns = world.pack.map["spawns"][team]
        index = world.state["match"]["spawn_index"]
        spot = spawns[index[team] % len(spawns)]
        index[team] += 1
        return tuple(spot["at"]), math.radians(spot.get("yaw", 0.0))

    def respawn(self, world, hero):
        pos, yaw = self.spawn_point(world, hero.team)
        hero.pos = pos
        hero.yaw = yaw
        hero.pitch = 0.0
        hero.vel = (0.0, 0.0, 0.0)
        hero.input["yaw"] = yaw
        hero.input["pitch"] = 0.0
        for name, pool in hero.state["res"].items():
            keep = (self.resource_cfg.get(name) or {}).get("keep_on_respawn", False)
            if not keep:
                pool["value"] = pool["start"]
        hero.state["alive"] = True
        protect = float(self.match_cfg.get("spawn_protection", 0.0))
        if protect > 0:
            hero.state["statuses"]["invulnerable"] = {
                "time": protect, "strength": 1.0, "tick": 0.0, "source": hero.id, "ability": None}
        world.emit("respawned", hero=hero.id, yaw=yaw)
