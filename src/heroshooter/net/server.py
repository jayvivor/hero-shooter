"""The local game server: runs the kernel and tells a view what to show.

This is the "always client plus server" shape from the architecture, in its
simplest form. The server owns the world and steps it 60 times a second. A
view (the Godot project) connects over a local socket, gets one `hello` that
describes the build, then one `state` per tick. The view sends back nothing
but the player's input. The view never runs game rules.

PROVISIONAL: the wire format is newline-separated JSON over TCP, picked
because it is easy to read and debug. A real protocol would be binary, send
only what changed, and let the client predict. None of that is here.

The server also does two jobs a finished view would do for itself, because
the logic already existed in Python: it works out which sound each event
should make, and it describes deployables as simple shapes to draw.
"""
import json
import math
import socket
import time
from collections import deque

from ..kernel import vec
from ..packs import create_world, load_sound_list
from ..replay import BUTTON_BITS, Recorder, apply_packed, fingerprint, pack_input, take_control
from ..stats import Stats
from ..stdlib import abilities as ability_rules
from ..stdlib import bots
from ..view.audio import Audio

PROTOCOL = 2
DEFAULT_PORT = 47600
# The order abilities are shown in, and the key the Godot view binds each slot to.
SLOT_ORDER = ["primary", "secondary", "melee", "ability_1", "ability_2", "ability_3", "ability_4", "ability_5",
              "ability_6", "ability_7", "ability_8", "interact", "ultimate"]
# what a view's keys are called on the ability bar (V is taken: it changes the camera)
KEYS = {"primary": "LMB", "secondary": "RMB", "melee": "F", "ability_1": "SHIFT", "ability_2": "E", "ability_3": "C",
        "ability_4": "X", "ability_5": "Z", "ability_6": "G", "ability_7": "T", "ability_8": "B", "interact": "Y",
        "ultimate": "Q", "reload": "R"}
BUTTONS = set(BUTTON_BITS)


def r3(v):
    """Round a number or a list of numbers, to keep messages small."""
    if isinstance(v, (list, tuple)):
        return [round(float(x), 3) for x in v]
    return round(float(v), 3)


def _round(node):
    """A copy of nested lists and dicts with every float cut to 3 places."""
    if isinstance(node, float):
        return round(node, 3)
    if isinstance(node, dict):
        return {k: _round(v) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_round(v) for v in node]
    return node


def _floor_at(world, x, z):
    """How high the ground is at a spot: the top of the tallest low block it is
    on (a raised platform), or 0. Walls and the unseen barrier are not ground."""
    top = 0.0
    for s in world.solids:
        dx, dz = x - s.cx, z - s.cz
        if (s.y0 <= 0.05 and s.y1 <= 6.0 and abs(dx * s.c + dz * s.s) <= s.hx and abs(dz * s.c - dx * s.s) <= s.hz):
            top = max(top, s.y1)
    return top


def _areas(world):
    """What a view needs to draw the map's health packs and safe areas this tick."""
    waits = iter(world.state["match"].get("packs") or ())
    out = []
    for zone in world.pack.map.get("zones") or ():
        if zone["name"] == "health":
            out.append({"kind": "health", "at": _round(list(zone["at"])), "radius": zone["radius"],
                        "floor": round(_floor_at(world, *zone["at"]), 3), "ready_in": round(next(waits, 0.0), 3)})
        elif zone["name"] == "safe":
            out.append({"kind": "safe", "at": _round(list(zone["at"])), "radius": zone["radius"],
                        "floor": round(_floor_at(world, *zone["at"]), 3), "team": zone.get("team")})
    return out


class Viewer:
    """One connected view's eyes and ears: which hero it plays (or None when it
    only watches), and the sounds that hero should hear."""

    def __init__(self, pack, hero):
        self.hero = hero
        self.cues = []
        self.audio = Audio(pack, sink=self.cues.append)
        self.killer = None


class Session:
    """One round being played: a world, plus everything needed to describe it
    to each view that is connected."""

    def __init__(self, pack, seed, replay=None, record=True, scene=False, bots=None):
        """`scene`: make the round a scene, a match that can be changed by hand
        (True, or a moment from `world.export_scene()` to carry on from). A
        scene is never recorded.

        `bots`: who plays the heroes no player has. "playbook" is the bot
        library (heroshooter/bots): state machines that play from outside the
        kernel, as a player does, so the recording holds every hero's input.
        "kernel" is the simple bot built into the kernel. Default: playbook,
        except in a scene (where tests place heroes by hand) and for a build
        with the same hero on both teams (which a session cannot tell apart)."""
        self.pack = pack
        self.world, _ = create_world(pack, seed=seed, scene=scene)
        record = record and not scene
        self.heroes = {h.state["base_def"]: h for h in self.world.heroes()}      # hero id -> entity
        self.replay = replay
        self.replay_heroes = replay.heroes(self.world) if replay is not None else None      # a replay's own names for its players
        self.recorder = Recorder(pack, seed, self.world) if record and replay is None else None
        self.drifted = False
        self.world.keep_frame_events = True
        self.stats = Stats(self.world)
        self.viewers = {}               # whatever key the server uses for a view -> Viewer
        self.humans = {}                # hero id -> the name of the player controlling it
        self.tones = {}
        self._hello = None
        self.sound_root = None          # where the sound list is read from, when not the pack's own folder (tuning)
        self.bots = None
        distinct = len(self.heroes) == len(self.world.heroes())
        if bots is None:
            bots = "kernel" if scene or not distinct else "playbook"
        if bots == "playbook" and replay is None:
            if not distinct:
                raise ValueError("the playbook bots need every hero in the match to be a different hero")
            from ..bots import BotManager
            self.bots = BotManager(self.world, seed=seed)
            self.key_of = {h.id: key for key, h in self.heroes.items()}
            if self.recorder is not None:
                self.recorder.people = set()
            for key, hero in self.heroes.items():       # to the kernel, every hero is played from outside
                take_control(hero, "human")
                if self.recorder is not None:
                    self.recorder.note_control(key, "human")

    # ----------------------------------------------------------- players
    def set_control(self, hero_id, player_name):
        """Give a hero to a player (by name), or back to a bot (None)."""
        hero = self.heroes[hero_id]
        mode = "human" if player_name or self.bots is not None else "bot"
        take_control(hero, mode)
        if player_name:
            self.humans[hero_id] = player_name
        else:
            self.humans.pop(hero_id, None)
        if self.bots is not None:               # the bot library steps aside, or picks the hero back up
            (self.bots.release if player_name else self.bots.reclaim)(hero.id)
            if player_name and self.recorder is not None:
                self.recorder.people.add(hero_id)
        if self.recorder is not None:
            self.recorder.note_control(hero_id, mode)

    def add_viewer(self, key, hero_id=None):
        viewer = Viewer(self.pack, self.heroes[hero_id] if hero_id else None)
        self.viewers[key] = viewer
        return viewer

    def roster(self):
        """Who is playing whom: {hero entity id: player name}."""
        return {str(self.heroes[hid].id): name for hid, name in self.humans.items()}

    # ------------------------------------------------------------- hello
    def hello(self, viewer):
        """What one view needs to know before the first state: the shared
        description of the build, plus who this view is."""
        if self._hello is None:
            self._hello = self._shared_hello()
        out = dict(self._hello)
        out["you"] = viewer.hero.id if viewer.hero is not None else None
        out["players"] = self.roster()
        return out

    def _shared_hello(self):
        pack, world = self.pack, self.world
        m = pack.map
        (x0, z0), (x1, z1) = m["bounds"]["min"], m["bounds"]["max"]
        scenery = []
        for s in m.get("scenery") or ():
            entry = {"at": r3(s["at"]), "yaw": r3(s["yaw"])}
            if "box" in s:
                entry["box"] = r3(s["box"])
                entry["color"] = list(s["color"])
            else:
                entry["model"] = s["model"]
                entry["scale"] = s.get("scale", 1.0)
                if s.get("light"):
                    light = s["light"]
                    entry["light"] = {"at": r3(light["at"]), "color": list(light.get("color", (255, 200, 140))),
                                      "energy": light.get("energy", 2.0), "range": light.get("range", 10.0)}
            scenery.append(entry)
        heroes = {}
        for hid, hdef in pack.heroes.items():
            if hdef.get("form"):
                continue                # a form of a hero, not a hero: it is listed under `forms` below
            abilities = {}
            for name, ab in hdef["abilities"].items():
                abilities[name] = {"name": ab.get("name", name), "slot": ab["slot"], "animation": ab.get("animation")}
            heroes[hid] = {
                "name": hdef.get("name", hid), "role": hdef.get("role"),
                "height": hdef["body"]["height"], "radius": hdef["body"]["radius"],
                "eye_height": hdef["body"].get("eye_height", hdef["body"]["height"] * 0.9),
                "model": hdef.get("model"), "abilities": abilities,
                "hit_shapes": hdef.get("hit_shapes") or {},      # drawn in place of a model that is missing
                "clip_speed": self._clip_speeds(hdef),
                # how each form of the hero should look: bigger or smaller, tinted, and its own hit shapes
                "forms": {fname: {"name": f.get("name", fname), "scale": f.get("scale", 1.0), "color": f.get("color"),
                                  "hit_shapes": f.get("hit_shapes")}
                          for fname, f in (hdef.get("forms") or {}).items()},
            }
        cfg = world.ruleset.match_cfg
        return {
            "type": "hello", "protocol": PROTOCOL, "tick_rate": int(round(1.0 / world.dt)),
            "pack_root": pack.root.as_posix(), "build": pack.build.get("name", ""),
            "map": {"id": m.get("id"), "name": m.get("name", ""), "bounds": [x0, z0, x1, z1], "scenery": scenery,
                    # the boxes the kernel collides with: drawn when a map has no scenery, and
                    # used by the view to keep its camera out of walls
                    "solids": [{"at": r3(s["at"]), "size": r3(s["size"]), "yaw": r3(s["yaw"]),
                                "color": list(s["color"] or (128, 132, 142))} for s in m["solids"]]},
            "heroes": heroes, "sounds": self.sound_table(),
            "replay": None if self.replay is None else {
                "player": self.replay.followed(self.world),
                "seconds": round(self.replay.seconds, 1), "recorded": self.replay.header.get("recorded", "")},
            "camera": world.ruleset.cfg.get("camera", "first_person"),
            "score_to_win": cfg.get("score_to_win"), "round_time": cfg.get("round_time"),
            "mode": cfg.get("mode", "team_deathmatch"),
            "teams": list(world.state["match"]["scores"]),
        }

    def sound_table(self):
        """The sound list as a view needs it: files, and how loud and how often each may play."""
        pack = self.pack
        sounds = {}
        baked = pack.root / "sounds" / "baked"
        for name, entry in load_sound_list(self.sound_root or pack.root).items():
            files = []
            for f in entry.get("files") or ():
                wav = baked / (f.rsplit(".", 1)[0] + ".wav")
                files.append(f"sounds/baked/{wav.name}" if wav.exists() else f"sounds/files/{f}")
            sounds[name] = {"files": files, "volume": entry.get("volume", 0.7), "pitch": entry.get("pitch", 1.0),
                            "vary": entry.get("vary", 0.0), "gap": entry.get("gap", 0.04),
                            "sustain": bool(entry.get("sustain"))}
        return sounds

    def retune(self, pack):
        """Carry on this round with the same build loaded again (tuning). Returns
        None, or the reason the round has to be started again instead."""
        try:
            self.world.retune(pack)
        except ValueError as exc:
            return str(exc)
        self.pack = pack
        self._hello = None
        self.tones = {}
        for viewer in self.viewers.values():
            viewer.audio = Audio(pack, sink=viewer.cues.append)
        if self.bots is not None:
            self.bots.repack(pack)
        return None

    @staticmethod
    def _clip_speeds(hdef):
        """An attack clip plays faster when its ability can be used again before
        the clip would end. The view needs the gap; it knows the clip's length."""
        gaps = {}
        for ab in hdef["abilities"].values():
            clip = ab.get("animation")
            if clip and ab.get("trigger") in ("press", "hold"):
                gap = float(ab.get("cooldown", 0.0)) + float(ab.get("cast_time", 0.0))
                if gap >= 0.25:
                    gaps[clip] = min(gap, gaps.get(clip, gap))
        return gaps

    # ------------------------------------------------------------- state
    def step(self, quiet=False):
        """Play one tick. In a replay, the recorded input goes in first. `quiet`
        throws away what the tick would have shown (used when skipping ahead)."""
        world = self.world
        if self.replay is not None:
            self.replay.feed(world, self.replay_heroes)
        elif self.bots is not None:
            for entity, (mx, mz, yaw, pitch, buttons) in self.bots.play(apply=False).items():
                key = self.key_of[entity]
                # rounded to what a replay file stores, as a player's input is
                packed = pack_input(mx, mz, yaw, pitch, buttons)
                apply_packed(self.heroes[key], packed)
                if self.recorder is not None:
                    self.recorder.note_input(key, packed)
        world.step()
        if self.replay is not None:
            if self.replay.check(world) is False:
                self.drifted = True
        elif self.recorder is not None:
            self.recorder.after_step()
        if quiet:
            world.drain_frame_events()

    def states(self, include_board):
        """This tick, described for every view: {viewer key: JSON text}.
        Most of it is the same for everyone and is built once. Each view also
        gets what only it should know: its own hero's numbers, its hit
        markers, its sounds, and which enemies are revealed to its team."""
        world = self.world
        rs = world.ruleset
        match = world.state["match"]
        raw = world.drain_frame_events()
        events = []
        for ev in raw:
            name = ev["name"]
            if name == "ray":
                ab = self._ability(ev)
                out = {"e": "ray", "a": r3(ev["start"]), "b": r3(ev["end"]), "team": ev["team"],
                       "good": bool(ev["helpful"]), "wide": ev["radius"] > 0.2, "hero": ev["hero"]}
                if ab.get("look"):
                    out["fx"] = ab["look"]
                    # a held stream (a flame jet) is drawn as a jet, not as a line per tick
                    out["stream"] = ab.get("trigger") == "hold" and float(ab.get("cooldown", 0.0)) <= 0.2
                events.append(out)
            elif name == "burst":
                out = {"e": "burst", "at": r3(ev["at"]), "radius": r3(ev["radius"]), "good": bool(ev["helpful"]),
                       "team": ev["team"]}
                if self._ability(ev).get("look"):
                    out["fx"] = self._ability(ev)["look"]
                events.append(out)
            elif name == "defeated":
                victim = world.entities.get(ev["target"])
                killer = world.entities.get(ev["instigator"])
                if victim is not None:
                    who = killer.name if killer is not None else "the world"
                    events.append({"e": "defeated", "id": victim.id, "victim": victim.name, "killer": who,
                                   "team": killer.team if killer is not None else None})
                    for viewer in self.viewers.values():
                        if viewer.hero is not None and viewer.hero.id == victim.id:
                            viewer.killer = who
            elif name == "respawned":
                events.append({"e": "respawned", "id": ev["hero"], "yaw": r3(ev["yaw"])})
            elif name == "objective":
                events.append({"e": "objective", "text": ev["text"], "team": ev["team"], "big": bool(ev["big"])})
            elif name == "cone":        # drawn as a wide shot, which is what the views know
                out = {"e": "ray", "a": r3(ev["start"]), "b": r3(ev["end"]), "team": ev["team"],
                       "good": bool(ev["helpful"]), "wide": True, "hero": ev["hero"]}
                if self._ability(ev).get("look"):
                    out["fx"] = self._ability(ev)["look"]
                events.append(out)
            elif name == "parried":
                events.append({"e": "parried", "id": ev["hero"]})
            elif name == "form_changed":
                events.append({"e": "form", "id": ev["hero"], "form": ev["form"]})

        held = {e.owner: e.state.get("ability") for e in world.things() if e.state.get("held_slot")}
        heroes = []
        for h in world.heroes():
            alive = h.state.get("alive", True)
            entry = {
                "id": h.id, "def": h.state["base_def"], "name": h.name, "team": h.team,
                "pos": r3(h.pos), "yaw": r3(h.yaw), "pitch": r3(h.pitch), "alive": alive,
                "hp": r3(rs.fraction(h, "health")), "grounded": bool(h.grounded),
                "speed": r3(math.hypot(h.vel[0], h.vel[2])),
                "anim": h.animation, "anim_t": r3(h.animation_time), "held": held.get(h.id),
                "status": sorted(h.state["statuses"]),
            }
            form = h.state.get("form")
            if form is not None:        # which form, and whose it is (another hero's, when polymorphed)
                entry["form"] = [form["root"], form["name"]]
            if h.state.get("riding") is not None:       # carried by this hero (its entity id)
                entry["riding"] = h.state["riding"]
            sw = h.state.get("swing")
            if sw and alive:
                body = ability_rules.swing_body(world.pack.heroes[h.def_key], sw)
                shape = body["shape"]
                entry["swing"] = {"at": r3(vec.local_to_world(h.pos, h.yaw, body.get("at", (0.0, 1.0, 1.0)))),
                                  "size": r3(shape["size"]) if shape["shape"] == "box" else None,
                                  "radius": shape.get("radius")}
            heroes.append(entry)

        shared = {
            "type": "state", "tick": world.tick, "time": r3(world.time),
            "match": {"phase": match["phase"], "time": r3(match["time"]), "countdown": r3(match.get("countdown", 0.0)),
                      "scores": match["scores"], "winner": match.get("winner")},
            "heroes": heroes, "things": [self._thing(e) for e in world.things()],
        }
        # deployables only some sides are told about (`visible_to`), e.g. a cloak the enemy must not see
        guarded = [e for e in world.things() if getattr(e, "visible_to", None)]

        def unseen(team):
            """Ids of the deployables a view on this team is not told about."""
            out = set()
            for e in guarded:
                side = "allies" if e.team == team else "enemies"
                if "all" not in e.visible_to and side not in e.visible_to:
                    out.add(e.id)
            return out

        objective = rs.objective(world)
        if objective is not None:
            shared["objective"] = _round(objective)
        areas = _areas(world)
        if areas:
            shared["areas"] = areas
        if self.replay is not None:
            shared["replay"] = {"ended": world.tick >= self.replay.ticks, "drifted": self.drifted}
        if include_board:
            rows = sorted(self.stats.per.values(), key=lambda r: (r["team"], -r["elims"], -r["damage"]))
            shared["board"] = [[r["name"], r["team"], r["elims"], r["deaths"], int(r["damage"]), int(r["healing"])]
                               for r in rows]
        head = json.dumps(shared, separators=(",", ":"))[:-1]
        heads = {}

        def head_for(me):
            """The shared part as this view may see it. A blinded hero is told
            about nobody but itself; a hero is not told about enemies hidden
            inside another team's veil. Everyone else gets the same text."""
            if me is None:
                return head
            blind = rs.has_status(me, "blinded")
            which = ("blind", me.id) if blind else me.team
            if which not in heads:
                hidden = rs.hidden_from(world, me.team)
                secret = unseen(me.team) if guarded else None
                if blind:
                    part = dict(shared, heroes=[h for h in heroes if h["id"] == me.id], things=[])
                elif hidden or secret:
                    part = dict(shared, heroes=[h for h in heroes if h["id"] not in hidden])
                    if secret:
                        part["things"] = [t for t in shared["things"] if t["id"] not in secret]
                else:
                    part = None
                heads[which] = head if part is None else json.dumps(part, separators=(",", ":"))[:-1]
            return heads[which]

        out = {}
        for key, viewer in self.viewers.items():
            me = viewer.hero
            mine = list(events)
            for ev in raw:
                viewer.audio.on_event(world, ev, me)
                if (me is not None and ev["name"] == "effect_applied" and ev["instigator"] == me.id
                        and ev["type"] == "damage" and ev["amount"] > 0 and ev["target"] != me.id):
                    mine.append({"e": "hit", "crit": bool(ev["crit"])})
            viewer.audio.set_listener((0.0, 0.0, 0.0), 0.0, me.id if me is not None else None)
            viewer.audio.frame(world, me, world.dt)
            own = {"events": mine, "cues": self._take_cues(viewer)}
            if me is not None:
                own["you"] = self._you(me, match, viewer.killer)
                if me.team in match["reveals"]:
                    own["revealed"] = [h.id for h in world.heroes()
                                       if h.team != me.team and h.state.get("alive", True)]
                if rs.has_status(me, "deafened"):
                    own["cues"] = []    # hears nothing
            out[key] = head_for(me) + "," + json.dumps(own, separators=(",", ":"))[1:]
        return out

    def _ability(self, ev):
        """The ability definition behind an event, or {}."""
        hero = self.world.entities.get(ev.get("hero"))
        if hero is None or hero.kind != "hero":
            return {}
        return self.world.pack.heroes[hero.def_key]["abilities"].get(ev.get("ability")) or {}

    @staticmethod
    def _take_cues(viewer):
        cues = []
        for c in viewer.cues:
            cues.append({"n": c["n"], "p": r3(c["p"]) if c["p"] is not None else None, "s": c["s"],
                         "o": bool(c["o"]), "k": c["k"], "e": bool(c["e"])})
        viewer.cues.clear()
        return cues

    def _tone(self, e):
        if e.def_key not in self.tones:
            hdef = self.world.pack.heroes[e.def_key[0]]
            self.tones[e.def_key] = bots._entity_tone(hdef, hdef["entities"][e.def_key[1]])
        return self.tones[e.def_key]

    def _thing(self, e):
        """A deployable, described as simple shapes for the view to draw."""
        helps, harms = self._tone(e)
        d = {"id": e.id, "team": e.team, "pos": r3(e.pos), "yaw": r3(e.yaw),
             "tone": "good" if helps else "bad" if harms else "team"}
        hdef = self.world.pack.heroes[e.def_key[0]]
        edef = hdef["entities"][e.def_key[1]]
        model = edef.get("model")
        if model:
            d["models"] = model if isinstance(model, list) else [model]
        look = edef.get("look") or (hdef["abilities"].get(e.state.get("ability")) or {}).get("look")
        if look:
            d["fx"] = look
        if e.motion == "ballistic":
            d["flies"] = True
        if e.color:
            d["color"] = list(e.color)
        if e.solid and e.body and e.body["shape"] == "box":
            d["box"] = r3(e.body["size"])
        elif e.motion == "ballistic" or (e.body and e.body["shape"] == "sphere"):
            d["ball"] = max((e.body or {}).get("radius", 0.1), 0.12)
        if e.sensor:
            sd = e.sensor
            if sd["shape"] == "box":
                d["sensor"] = {"size": r3(sd["size"])}
            else:                       # a sphere, or an upright capsule (a column): `height` says which
                d["sensor"] = {"radius": sd["radius"]}
                if sd["shape"] == "capsule":
                    d["sensor"]["height"] = sd.get("height", 2 * sd["radius"])
        if e.hit_shapes and not e.solid:
            hit = []
            for sd in e.hit_shapes.values():
                at = vec.local_to_world(e.pos, e.yaw, sd.get("at", (0.0, 0.0, 0.0)))
                hit.append({"at": r3(at), "size": r3(sd["size"])} if sd["shape"] == "box"
                           else {"at": r3(at), "radius": sd.get("radius", 0.3)})
            d["hit"] = hit
        if e.attached_to is not None:
            d["on"] = e.attached_to
        if edef.get("veil"):
            d["veil"] = True            # a view draws it solid for the other team and see-through for its own
        if edef.get("looks_like") == "owner":
            d["clone"] = e.owner        # drawn as the hero that made it
        pool = e.state.get("res", {}).get("health")
        if pool and pool["value"] < pool["max"]:
            d["hp"] = r3(pool["value"] / pool["max"])
        return d

    def _you(self, me, match, killer):
        rs = self.world.ruleset
        world = self.world
        # while this hero drives another (a polymorph), the view follows that one and shows its abilities
        body = world.entities.get(me.state.get("driving")) or me
        hdef = world.pack.heroes[body.def_key]
        pools = []
        for name, pool in body.state["res"].items():
            pools.append([name, r3(pool["value"]), r3(pool["max"])])
        slots = {ab["slot"]: (name, ab) for name, ab in hdef["abilities"].items()
                 if ability_rules.in_use(body, hdef, name, ab)}
        abilities = []
        for slot in SLOT_ORDER:
            if slot not in slots:
                continue
            name, ab = slots[slot]
            cd = body.state["ab"][name]["cd"]
            cost = ab.get("cost") or {}
            affordable = all(rs.resource(body, r) >= a for r, a in cost.items())
            entry = {"key": KEYS[slot], "name": ab.get("name", name), "cd": r3(cd),
                     "of": float(ab.get("cooldown", 0.0)), "ready": cd <= 0 and affordable and rs.can_use(body, slot)}
            if slot == "ultimate" and "ult_charge" in cost:
                entry["ult"] = r3(rs.resource(body, "ult_charge") / cost["ult_charge"])
            if ab.get("charge"):
                entry["drawn"] = r3(body.state["ab"][name].get("charge", 0.0) / float(ab["charge"]["max"]))
            abilities.append(entry)
        alive = me.state.get("alive", True)
        you = {
            "id": me.id, "name": me.name, "team": me.team, "alive": alive, "pools": pools, "abilities": abilities,
            "status": [[n, r3(st["time"])] for n, st in me.state["statuses"].items()],
            "respawn": r3(match["respawns"].get(me.id, -1.0)) if not alive else 0.0,   # -1: not coming back
            "killer": killer,
        }
        if body is not me:
            you["view"] = body.id
        if me.state.get("driven_by") is not None:
            you["driven"] = True        # somebody else is moving this hero
        if rs.has_status(me, "blinded"):
            you["blind"] = True
        form = body.state.get("form")
        if form is not None:
            you["form"] = [form["name"], r3(form["time"]) if form["time"] is not None else None]
        # slots with options to pick between (a wizard's spells), and whether they can be changed right now
        own = world.pack.heroes[me.def_key]
        options = {}
        for name, ab in own["abilities"].items():
            if ab.get("option") and name not in own["_inactive"]:
                options.setdefault(ab["slot"], []).append([name, ab.get("name", name)])
        if options:
            rule = own.get("loadout") or {}
            open_now = (me.state["seq"] is None and ability_rules.holds(world, me, None, rule.get("when"))) if alive \
                else bool(rule.get("while_defeated", True))
            you["loadout"] = {"open": open_now,
                              "slots": [{"slot": slot, "key": KEYS.get(slot, ""), "picked": me.state["loadout"].get(slot),
                                         "options": options[slot]} for slot in SLOT_ORDER if slot in options]}
        return you

    # ------------------------------------------------------------- input
    def apply_choice(self, hero_id, msg):
        """A player picks which option one of their hero's slots uses."""
        hero = self.heroes.get(hero_id)
        if hero is None or self.replay is not None or hero_id not in self.humans:
            return
        slot, name = str(msg.get("slot", "")), str(msg.get("ability", ""))
        if ability_rules.choose(self.world, hero, slot, name) and self.recorder is not None:
            self.recorder.note_choice(hero_id, slot, name)

    def apply_input(self, hero_id, msg):
        hero = self.heroes.get(hero_id)
        if hero is None or self.replay is not None or hero_id not in self.humans:
            return
        try:
            # rounded to what a replay file stores, so a replay sees exactly the same input
            packed = pack_input(float(msg.get("mx", 0.0)), float(msg.get("mz", 0.0)),
                                float(msg.get("yaw", hero.input.get("yaw", 0.0))), float(msg.get("pitch", 0.0)),
                                [b for b in msg.get("buttons") or () if b in BUTTONS])
        except (TypeError, ValueError):
            return
        apply_packed(hero, packed)
        if self.recorder is not None:
            self.recorder.note_input(hero_id, packed)


class Client:
    """One connected view."""

    def __init__(self, cid, sock):
        self.id = cid
        self.sock = sock
        self.name = f"Player {cid}"
        self.inbuf = b""
        self.out = bytearray()
        self.inbox = deque()            # (when it may be read, message): the artificial lag, inbound
        self.outbox = deque()           # (when it may be sent, bytes): the artificial lag, outbound
        self.claim = None               # the hero id this player has picked, or None
        self.ready = False
        self.in_match = False           # has been sent `hello` for the current round
        self.gone = False


class Server:
    """Accepts views, runs the lobby and the match, and tells each view what
    it should see.

    It runs in one of three ways:
      solo    the first view to connect plays `player` (or watches) and the
              round starts at once. This is `python -m heroshooter godot`.
      lobby   views pick heroes and ready up; the round starts when everyone
              who picked a hero is ready. Heroes nobody picked are bots.
              Players can join a round in progress by picking a bot's hero,
              and a bot takes over when a player leaves.
      replay  plays a saved match back to whoever connects.
    """

    def __init__(self, pack, seed=1, player=None, host="127.0.0.1", port=DEFAULT_PORT,
                 exit_when_client_leaves=False, log=print, replay=None, record_to=None, start=0.0,
                 lobby=False, min_players=1, lag_ms=0.0, scene=False, bots=None, tuner=None):
        """`record_to` is a folder: every round played is saved there as a replay.
        `replay` plays one back instead, from `start` seconds in. `lag_ms` holds
        every message back to imitate a slow connection (that much round trip).
        `scene`: every round is a scene, which can be changed by hand and so is
        not recorded. `tuner` (tuning.Tuner): tuning mode. The round is a scene
        whose numbers follow the pack's files as they are saved and the
        sliders in the view's tuning panel; `pack` is the tuner's loading."""
        if tuner is not None:
            scene, record_to, replay = True, None, None
            bots = bots or "playbook"
        if scene and record_to is not None:
            raise ValueError("a scene cannot be recorded: leave out record_to, or scene")
        self.pack, self.seed, self.player, self.scene = pack, seed, player, bool(scene)
        self.bots = bots                # "playbook", "kernel" or None for the session's default
        self.exit_when_client_leaves = exit_when_client_leaves
        self.log = log
        self.replay, self.record_to, self.start = replay, record_to, start
        self.mode = "replay" if replay is not None else "lobby" if lobby else "solo"
        self.min_players = max(1, int(min_players))
        self.lag = max(0.0, float(lag_ms)) / 2000.0          # seconds each way
        self.speed = 1.0
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((host, port))
        self.listener.listen(16)
        self.listener.setblocking(False)
        self.port = self.listener.getsockname()[1]
        self.clients = {}               # id -> Client
        self.next_id = 1
        self.session = None             # the round being played, or None in the lobby
        self.rounds = 0
        self.lobby_dirty = False
        self.fingerprint = fingerprint(pack)
        self.tuner = tuner
        self.paused = False             # tuning: the round is held still
        self._tune_dirty = set()        # files changed since the pack was last loaded
        self._tune_files = False        # ...and some of them were changed on disk, not by a slider
        self._tune_at = 0.0             # when a slider last moved
        self._tune_first = 0.0          # when the first change not yet loaded was made
        self._tune_look = 0.0

    # ----------------------------------------------------------- sending
    def send(self, client, msg):
        """Queue a message (a dict, or JSON text already made) for one view."""
        if client.gone:
            return
        data = (msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":"))).encode("utf-8") + b"\n"
        client.outbox.append((time.perf_counter() + self.lag, data))

    def broadcast(self, msg, only_in_match=False):
        text = json.dumps(msg, separators=(",", ":"))
        for c in self.clients.values():
            if c.in_match or not only_in_match:
                self.send(c, text)

    def flush(self, client):
        now = time.perf_counter()
        while client.outbox and client.outbox[0][0] <= now:
            client.out += client.outbox.popleft()[1]
        if not client.out:
            return
        try:
            sent = client.sock.send(client.out)
            del client.out[:sent]
        except BlockingIOError:
            pass
        except OSError:
            client.gone = True
        if len(client.out) > 4_000_000:          # this view is not keeping up at all: let it go
            client.gone = True

    # ------------------------------------------------------------- lobby
    def slots(self):
        """Every hero in the build, by team, and who has picked it."""
        taken = {c.claim: c for c in self.clients.values() if c.claim}
        out = []
        for team, ids in self.pack.teams.items():
            for hid in ids:
                hdef = self.pack.heroes[hid]
                c = taken.get(hid)
                out.append({"hero": hid, "name": hdef.get("name", hid), "role": hdef.get("role", ""), "team": team,
                            "player": c.name if c else None, "ready": bool(c and c.ready), "by": c.id if c else None})
        return out

    def lobby_message(self, client):
        players = [c for c in self.clients.values() if c.claim]
        waiting = ""
        if self.session is not None:
            waiting = "A round is being played. Pick a free hero to join it, or watch."
        elif len(players) < self.min_players:
            waiting = f"Waiting for players: {len(players)} of {self.min_players} have picked a hero."
        elif not all(c.ready for c in players):
            waiting = "Waiting for: " + ", ".join(c.name for c in players if not c.ready)
        return {"type": "lobby", "phase": "match" if self.session is not None else "lobby", "slots": self.slots(),
                "watching": [c.name for c in self.clients.values() if not c.claim],
                "you": {"id": client.id, "name": client.name, "claim": client.claim, "ready": client.ready},
                "min_players": self.min_players, "waiting": waiting}

    def send_lobby(self):
        for c in self.clients.values():
            if not c.in_match:
                self.send(c, self.lobby_message(c))
        self.lobby_dirty = False

    def maybe_start(self):
        """In the lobby: begin the round once everyone who picked a hero is ready."""
        if self.mode != "lobby" or self.session is not None:
            return
        players = [c for c in self.clients.values() if c.claim]
        if len(players) >= self.min_players and all(c.ready for c in players):
            self.start_round()

    # ------------------------------------------------------------ rounds
    def start_round(self, start=None):
        self.save_replay()
        if self.mode == "replay":
            self.session = Session(self.pack, self.replay.header["seed"], replay=self.replay)
            self.skip_to(self.start if start is None else start)
        else:
            self.session = Session(self.pack, self.seed + self.rounds, record=self.record_to is not None,
                                   scene=self.scene, bots=self.bots)
            if self.tuner is not None:
                self.session.sound_root = self.tuner.sound_root
            for c in self.clients.values():
                if c.claim:
                    self.session.set_control(c.claim, c.name)
        self.rounds += 1
        for c in self.clients.values():
            self.enter(c)
        names = ", ".join(f"{c.name} as {c.claim}" for c in self.clients.values() if c.claim) or "bots only"
        self.log(f"round {self.rounds} started: {names}")

    def enter(self, client):
        """Bring one view into the round in progress."""
        viewer = self.session.add_viewer(client.id, client.claim if self.mode != "replay" else None)
        client.in_match = True
        hello = self.session.hello(viewer)
        if self.tuner is not None:
            hello["tuning"] = True
        self.send(client, hello)
        if self.tuner is not None:
            self.send_tunables(client)

    def end_round(self):
        """Back to the lobby (lobby mode), keeping everyone's hero but not their ready mark."""
        self.save_replay()
        self.session = None
        for c in self.clients.values():
            c.in_match = False
            c.ready = False
        self.lobby_dirty = True

    def skip_to(self, seconds):
        """Run a replay forward to a moment without showing the ticks in between."""
        world = self.session.world
        target = min(int(max(0.0, seconds) / world.dt), max(0, self.replay.ticks - 1))
        while world.tick < target:
            self.session.step(quiet=True)

    def save_replay(self):
        """Keep the round that just ended (or was left) as a replay file."""
        session = self.session
        if session is None or session.recorder is None or self.record_to is None:
            return
        try:
            path = session.recorder.save(self.record_to)
        except OSError as exc:
            self.log(f"could not save the replay: {exc}")
            return
        if path is not None:
            self.log(f"replay saved: {path}  ({path.stat().st_size / 1024:.1f} KB)")

    def announce(self, note):
        """Tell everyone in the round who is playing whom, with a line for the kill feed."""
        if self.session is not None:
            self.broadcast({"type": "roster", "players": self.session.roster(), "note": note}, only_in_match=True)

    # ------------------------------------------------------------- tuning
    def send_tunables(self, client=None):
        """Tell a view (or every view) what the tuning panel's sliders are."""
        for c in ([client] if client is not None else list(self.clients.values())):
            if c.in_match:
                self.send(c, {"type": "tunables", "groups": self.tuner.tunables(self.pack, c.claim),
                              "changed": len(self.tuner.changes), "paused": self.paused})

    def tune_note(self, text, bad=False):
        self.log(("tuning: " if not bad else "tuning problem: ") + text)
        self.broadcast({"type": "tune_note", "text": text, "bad": bad, "changed": len(self.tuner.changes)},
                       only_in_match=True)

    def tune_message(self, client, msg):
        """A request from a view's tuning panel."""
        kind = msg.get("type")
        tuner = self.tuner
        if kind == "tune":
            try:
                key = tuner.set(msg.get("id"), float(msg.get("value")))
            except (TypeError, ValueError):
                key = None
            if key is not None:
                if not self._tune_dirty:
                    self._tune_first = time.perf_counter()
                self._tune_dirty.add(key)
                self._tune_at = time.perf_counter()
        elif kind == "tune_reset":
            keys = tuner.reset(msg.get("id"))
            if keys:
                self._tune_dirty |= keys
                self._tune_files = True         # the panel's sliders need to be told
        elif kind == "tune_export":
            try:
                folder, lines = tuner.export()
            except OSError as exc:
                self.tune_note(f"could not export: {exc}", bad=True)
                return
            if folder is None:
                self.tune_note("Nothing to export: no slider has been moved.")
            else:
                self.tune_note(f"Exported {sum(1 for l in lines if not l.startswith(' '))} file(s) to {folder}")
        elif kind == "tune_restart":
            if self.session is not None:
                self.start_round()
                self.tune_note("Round restarted.")
        elif kind == "tune_pause":
            self.paused = bool(msg.get("value", not self.paused))
            self.broadcast({"type": "tune_note", "text": "Paused." if self.paused else "Running.", "bad": False,
                            "changed": len(tuner.changes), "paused": self.paused}, only_in_match=True)

    def tune_tick(self, now):
        """Tuning: notice saved files, and load the pack again when something has changed."""
        if now >= self._tune_look:
            self._tune_look = now + 0.25
            changed = self.tuner.poll()
            if changed:
                self._tune_dirty |= changed
                self._tune_files = True
        # loading a pack takes a tenth of a second, so a slider being dragged is not
        # followed step by step: the change is taken when it rests, or twice a second
        if self._tune_dirty and (now - self._tune_at >= 0.1 or now - self._tune_first >= 0.5):
            self.apply_tuning()

    def apply_tuning(self):
        from ..packs import PackError
        from ..tuning import SOUNDS
        keys, from_files = self._tune_dirty, self._tune_files
        self._tune_dirty, self._tune_files = set(), False
        session = self.session
        what = ", ".join(sorted(k.rsplit("/", 1)[-1] for k in keys))
        if SOUNDS in keys and session is not None:
            session._hello = None
            try:
                self.broadcast({"type": "sounds", "sounds": session.sound_table()}, only_in_match=True)
            except Exception as exc:                    # a sound list that does not parse
                self.tune_note(f"sounds.yaml was not applied: {exc}", bad=True)
        if keys != {SOUNDS}:
            try:
                pack = self.tuner.load()
            except PackError as exc:
                first = (exc.problems[0] if getattr(exc, "problems", None) else str(exc)).strip()
                more = len(getattr(exc, "problems", ())) - 1
                self.tune_note(f"Not applied ({what}): {first}" + (f"  (+{more} more)" if more > 0 else ""), bad=True)
                return
            except Exception as exc:                    # anything else a half-edited file can do
                self.tune_note(f"Not applied ({what}): {exc}", bad=True)
                return
            self.pack = pack
            if session is not None:
                reason = session.retune(pack)
                if reason is not None:
                    self.start_round()
                    self.tune_note(f"Round restarted: {reason}.")
                    return
                self.broadcast({"type": "retuned", "heroes": session.hello(next(iter(session.viewers.values())))["heroes"]
                                if session.viewers else {}}, only_in_match=True)
        self.tune_note(f"Applied: {what}")
        if from_files:                                  # a slider's own change needs no telling back
            self.send_tunables()

    # ----------------------------------------------------------- arrivals
    def accept(self):
        while True:
            try:
                sock, addr = self.listener.accept()
            except (BlockingIOError, OSError):
                return
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setblocking(False)
            client = Client(self.next_id, sock)
            self.next_id += 1
            self.clients[client.id] = client
            self.log(f"view {client.id} connected from {addr[0]}")
            self.send(client, {"type": "welcome", "protocol": PROTOCOL, "id": client.id, "mode": self.mode,
                               "build": self.pack.build.get("name", ""), "map": self.pack.map.get("name", ""),
                               "fingerprint": self.fingerprint})
            if self.mode == "lobby":
                self.lobby_dirty = True
            elif self.mode == "replay":
                if self.session is None:
                    self.start_round()
                else:
                    self.enter(client)
            else:                                    # solo: the first view plays, later ones watch
                if self.session is None:
                    client.claim = self.player
                    self.start_round()
                else:
                    self.enter(client)

    def remove(self, client):
        client.gone = True
        try:
            client.sock.close()
        except OSError:
            pass
        self.clients.pop(client.id, None)
        self.log(f"view {client.id} ({client.name}) left")
        if self.session is not None:
            self.session.viewers.pop(client.id, None)
            if client.claim and self.mode != "replay":
                self.session.set_control(client.claim, None)        # a bot takes over
                self.announce(f"{client.name} left; a bot is playing {self.pack.heroes[client.claim].get('name', client.claim)}")
            if not self.clients:
                if self.mode == "lobby":
                    self.end_round()                 # nobody is here: stop, and wait in the lobby
                else:
                    self.save_replay()
        self.lobby_dirty = True

    # ----------------------------------------------------------- messages
    def read(self, client):
        try:
            while True:
                chunk = client.sock.recv(65536)
                if not chunk:
                    client.gone = True
                    break
                client.inbuf += chunk
        except BlockingIOError:
            pass
        except OSError:
            client.gone = True
        due = time.perf_counter() + self.lag
        while b"\n" in client.inbuf:
            line, client.inbuf = client.inbuf.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                client.inbox.append((due, msg))

    def handle(self, client, msg):
        kind = msg.get("type")
        session = self.session
        if self.tuner is not None and isinstance(kind, str) and kind.startswith("tune"):
            self.tune_message(client, msg)
        elif kind == "input":
            if session is not None and client.in_match and client.claim:
                session.apply_input(client.claim, msg)
        elif kind == "choose":
            if session is not None and client.in_match and client.claim:
                session.apply_choice(client.claim, msg)
        elif kind == "name":
            name = str(msg.get("name", "")).strip()[:16] or client.name
            taken = {c.name for c in self.clients.values() if c is not client}
            base, n = name, 2
            while name in taken:
                name = f"{base} {n}"
                n += 1
            client.name = name
            self.lobby_dirty = True
        elif kind == "claim" and self.mode == "lobby":
            hero = msg.get("hero")
            if hero not in self.pack.heroes or any(c.claim == hero for c in self.clients.values() if c is not client):
                self.lobby_dirty = True              # somebody got there first: show the truth
                return
            previous = client.claim
            client.claim = hero
            client.ready = False
            if session is not None:                  # joining a round in progress: take over from the bot
                if previous and previous != hero:
                    session.set_control(previous, None)
                session.set_control(hero, client.name)
                session.viewers.pop(client.id, None)
                self.enter(client)
                self.announce(f"{client.name} joined as {self.pack.heroes[hero].get('name', hero)}")
            self.lobby_dirty = True
        elif kind == "unclaim" and self.mode == "lobby":
            if client.claim and session is not None:
                session.set_control(client.claim, None)
                self.announce(f"{client.name} is now watching")
            client.claim = None
            client.ready = False
            self.lobby_dirty = True
        elif kind == "ready" and self.mode == "lobby":
            client.ready = bool(msg.get("value", True)) and client.claim is not None
            self.lobby_dirty = True
        elif kind == "watch" and self.mode == "lobby":
            if session is not None and not client.in_match:      # watch the round in progress
                self.enter(client)
        elif kind == "restart":
            if self.mode == "replay":
                self.start_round(start=0.0)
            elif self.mode == "solo":
                self.start_round()                   # playing alone: a new round whenever asked
            elif session is not None and session.world.state["match"]["phase"] == "over":
                self.end_round()                     # with others: back to the lobby once it is decided
        elif kind == "speed" and self.mode == "replay":          # 0 pauses a replay
            try:
                self.speed = max(0.0, min(8.0, float(msg.get("value", 1.0))))
            except (TypeError, ValueError):
                pass
        elif kind == "seek" and self.mode == "replay" and session is not None:
            try:
                by = float(msg.get("by", 0.0))
            except (TypeError, ValueError):
                return
            if by >= 0:
                self.skip_to(session.world.time + by)        # forward: just run ahead
            else:
                self.start_round(start=session.world.time + by)   # backward: start over and run to there

    # ---------------------------------------------------------------- loop
    def run(self, wait_for_client=None, give_up=None):
        """Serve until interrupted. `wait_for_client` is how many seconds to wait
        for the first view before giving up (None = forever). `give_up()` can
        return True to stop waiting early (the view we started has gone)."""
        where = "this computer only" if self.listener.getsockname()[0] == "127.0.0.1" else "any address"
        self.log(f"game server on port {self.port} ({self.mode}, reachable from {where}): waiting for views")
        started = time.perf_counter()
        had_client = False
        next_tick = time.perf_counter()
        try:
            while True:
                self.accept()
                had_client = had_client or bool(self.clients)
                if not self.clients:
                    if had_client and self.exit_when_client_leaves:
                        return 0
                    if not had_client and ((wait_for_client and time.perf_counter() - started > wait_for_client)
                                           or (give_up is not None and give_up())):
                        self.log("no view connected; stopping")
                        return 1
                    time.sleep(0.05)
                    next_tick = time.perf_counter()
                    continue
                now = time.perf_counter()
                for client in list(self.clients.values()):
                    self.read(client)
                    while client.inbox and client.inbox[0][0] <= now and not client.gone:
                        self.handle(client, client.inbox.popleft()[1])
                for client in [c for c in self.clients.values() if c.gone]:
                    self.remove(client)
                self.maybe_start()
                if self.tuner is not None:
                    self.tune_tick(now)
                session = self.session
                dt = 1.0 / 60.0
                if session is not None:
                    dt = session.world.dt
                    held = self.paused or (self.mode == "replay"
                                           and (self.speed <= 0 or session.world.tick >= self.replay.ticks))
                    if not held:
                        session.step()
                        if session.recorder is not None and session.world.state["match"]["phase"] == "over":
                            self.save_replay()       # the round is decided: keep it now
                    phase = session.world.state["match"]["phase"]
                    texts = session.states(include_board=session.world.tick % 30 == 0 or phase == "over")
                    for key, text in texts.items():
                        client = self.clients.get(key)
                        if client is not None and client.in_match:
                            self.send(client, text)
                    if self.mode == "replay" and self.speed > 0:
                        dt /= self.speed
                if self.lobby_dirty:
                    self.send_lobby()
                for client in self.clients.values():
                    self.flush(client)
                next_tick += dt
                now = time.perf_counter()
                if next_tick < now - 0.25:           # fell far behind (a stall): do not try to catch up
                    next_tick = now
                elif next_tick > now:
                    time.sleep(next_tick - now)
        except KeyboardInterrupt:
            return 0
        finally:
            self.save_replay()
            if self.tuner is not None:
                self.tuner.close()                   # the working copy; exports are kept
            for client in list(self.clients.values()):
                try:
                    client.sock.close()
                except OSError:
                    pass
            self.listener.close()
