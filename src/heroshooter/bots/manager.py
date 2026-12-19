"""The bot manager: runs every bot in one match.

The kernel does not know these bots exist. To it, a hero played by a bot is a
hero played from outside: the manager reads the match, and each tick hands
back what each of its heroes presses, exactly as a player's view would.

    manager = BotManager(world)             # or BotManager(match, pack)
    while playing:
        manager.play()                      # set this tick's inputs
        world.step()

Bots do not re-read their state tree every tick. The manager wakes a bot only
when something happened that could change its mind:

  * an event that concerns it (a defeat, a respawn, it was hurt, an ultimate),
  * a threshold it subscribed to being crossed (someone's health passing its
    idea of "low", the clock passing its idea of "time is low"). Bots with
    the same threshold share one subscription,
  * a slow pulse, twice a second, for what drifts without any event: where
    everyone is standing.
"""
import random

from . import kit as kits
from . import playbook, sense
from .brain import Bot
from .hands import Hands, Intent

PULSE = 0.5             # seconds between pulses, for conditions about positions


class BotManager:
    def __init__(self, world, pack=None, seed=0, subroles=None, quirks=None):
        """`world`: a match (hskernel.Match, with `pack` the loaded Python pack),
        or the compatibility world, which carries both. `subroles` and `quirks`
        override the playbook per hero id: {"bolt": "sniper_dps"}, {"bolt": ["patient"]}."""
        self.kernel = getattr(world, "kernel", world)
        self.world = world if hasattr(world, "kernel") else None
        self.pack = pack if pack is not None else world.pack
        self.rng = random.Random(seed * 7919 + 13)
        self.subroles = dict(playbook.SUBROLE_OF, **(subroles or {}))
        self.quirks = quirks or {}
        self.memory = {"bots": {}, "focus": {}, "threat": {}}
        self.bots = self.memory["bots"]             # entity id -> Bot
        self.kits = {}                              # def_key -> Kit
        self.watch = {}                             # (kind, subject, level) -> {"bots": set, "side": bool}
        self.pending = []                           # events heard since the last tick
        self.released = set()                       # heroes someone else is playing for now
        self.view = None
        self.pulse = 0.0
        if self.world is not None:
            self.world.listeners.append(lambda w, ev: self.pending.append(ev))
        for e in self.kernel.entities():
            if e["kind"] == "hero":
                self._enlist(e)

    # -------------------------------------------------------------- set up
    def kit(self, def_key):
        if def_key not in self.kits:
            self.kits[def_key] = kits.read(self.pack.heroes[def_key], def_key)
        return self.kits[def_key]

    def _enlist(self, e):
        base = e["state"]["base_def"]
        own = _Kits(self)                           # a hero has one kit per form, read when first needed
        k = self.kit(base)
        sub = self.subroles.get(base, k.subrole)
        layers = playbook.layers_for(base, k.role, sub, self.quirks.get(base, ()))
        bot = Bot(e["id"], e["team"], own, layers, random.Random(self.rng.random()))
        bot.subrole = sub
        bot.hero = base
        bot.hands = Hands(bot, bot.rng)
        self.bots[e["id"]] = bot
        self.kernel.patch(e["id"], ["controller"], "human")     # the kernel's own bot stands down
        # this bot's thresholds, on every hero's health and on the clock
        for h in self.kernel.entities():
            if h["kind"] == "hero":
                for name in ("low", "high", "full"):
                    self._subscribe(("health", h["id"], round(bot.th[name], 3)), bot)
        self._subscribe(("clock", None, round(bot.th["time_low"], 2)), bot)

    def _subscribe(self, key, bot):
        self.watch.setdefault(key, {"bots": set(), "side": None})["bots"].add(bot.id)

    def repack(self, pack):
        """The same match, with its pack loaded again (tuning): read every kit afresh."""
        self.pack = pack
        self.kits.clear()
        for bot in self.bots.values():
            bot.dirty = True

    def release(self, hero_id):
        """Someone else (a player) plays this hero for now."""
        self.released.add(hero_id)

    def reclaim(self, hero_id):
        self.released.discard(hero_id)
        if hero_id in self.bots:
            self.bots[hero_id].dirty = True

    # -------------------------------------------------------------- hearing
    def hear(self, events):
        """Note what happened and wake the bots it concerns."""
        if events is None:
            events = [] if self.world is not None else self.kernel.raw_events()
        events = self.pending + list(events)
        self.pending = []
        now = self.kernel.tick * self.kernel.dt
        for ev in events:
            name = ev["name"]
            if name in ("defeated", "respawned", "round_started", "round_over", "objective"):
                for b in self.bots.values():
                    b.dirty = True
            elif name == "effect_applied" and ev.get("type") == "damage" and not ev.get("blocked"):
                target, by = self.bots.get(ev["target"]), self.bots.get(ev["instigator"])
                if target is not None and ev["instigator"] != ev["target"]:
                    target.memo["hurt_by"] = (now, ev["instigator"])
                    target.dirty = True
                if by is not None and target is not None and by.team != target.team:
                    tally = self.memory["focus"].setdefault(by.team, {})
                    old = tally.get(ev["target"])
                    amount = ev.get("amount", 0.0) + (old[1] if old and now - old[0] <= 2.0 else 0.0)
                    tally[ev["target"]] = (now, amount)
                    # and who is hurting each team: {team hurt: {enemy id: (when, damage in the last 4 s)}}
                    threat = self.memory["threat"].setdefault(target.team, {})
                    old = threat.get(by.id)
                    amount = ev.get("amount", 0.0) + (old[1] if old and now - old[0] <= 4.0 else 0.0)
                    threat[by.id] = (now, amount)
            elif name == "ability_used" and ev.get("slot") == "ultimate":
                user = self.bots.get(ev["hero"])
                for b in self.bots.values():
                    if user is not None and b.id != user.id:
                        b.memo["friend_ult" if b.team == user.team else "enemy_ult"] = (now, user.id)
                        b.dirty = True

    def _thresholds(self, view):
        """Wake the bots whose thresholds were crossed since the last tick."""
        left = view.time_left()
        for (kind, subject, level), sub in self.watch.items():
            if kind == "health":
                e = view.heroes.get(subject)
                side = e is not None and sense.health(e) < level
            else:
                side = left <= level
            if sub["side"] is not None and side != sub["side"]:
                for bid in sub["bots"]:
                    self.bots[bid].dirty = True
            sub["side"] = side

    # -------------------------------------------------------------- playing
    def play(self, events=None, apply=True):
        """Work out this tick's input for every hero the bots play.

        Returns {entity id: (move x, move z, yaw, pitch, buttons)}. With
        `apply` (the default) it also sets them on the match. A caller that
        records the match passes apply=False and applies them itself, so that
        what is recorded is exactly what is played.
        """
        self.hear(events)
        view = self.view = sense.View(self.kernel, self.pack, self.memory)
        self._thresholds(view)
        self.pulse -= view.dt
        pulse = self.pulse <= 0
        if pulse:
            self.pulse = PULSE
        playing = view.match["phase"] == "playing"
        out = {}
        for bot in self.bots.values():
            if bot.id in self.released or bot.id not in view.heroes:
                continue
            bot.look(view)
            hands = bot.hands
            if not playing:
                out[bot.id] = hands.rest()
                continue
            if bot.dirty or pulse or not bot.path:
                bot.think()
            if not bot.alive:
                out[bot.id] = hands.rest()
                continue
            hands.wait -= view.dt
            if hands.wait <= 0:
                interval = 0.12 + bot.rng.random() * 0.06
                hands.wait = interval
                intent = bot.states[bot.state].act(bot)
                if intent is None:              # what the state was about is gone: read the tree again
                    bot.think()
                    intent = bot.states[bot.state].act(bot)
                hands.intent = intent if intent is not None else Intent()
                hands.decide(interval)
            out[bot.id] = hands.steer()
        if apply:
            for hero_id, (mx, mz, yaw, pitch, buttons) in out.items():
                self.kernel.patch(hero_id, ["input"], {"move_x": mx, "move_z": mz, "yaw": yaw, "pitch": pitch,
                                                       "buttons": buttons})
            if self.world is not None:
                self.world._stale()
        return out

    # ------------------------------------------------------------ reporting
    def roster(self):
        """Who plays what: [(team, hero, role, sub-role)]."""
        return sorted((b.team, b.hero, self.kit(b.hero).role, b.subrole) for b in self.bots.values())

    def where(self):
        """What every bot is doing now: {hero: "fight > hold > chip"}."""
        return {f"{b.team} {b.hero}": " > ".join(b.path) for b in self.bots.values()}


class _Kits:
    """A hero's kits by form, read from the pack when first asked for."""

    def __init__(self, manager):
        self.manager = manager

    def __getitem__(self, def_key):
        return self.manager.kit(def_key)
