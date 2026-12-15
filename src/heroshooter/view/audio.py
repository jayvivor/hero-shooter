"""Sound for the debug view.

The simulation knows nothing about sound. Each frame the view hands this
module the events the kernel emitted (an ability was used, an effect landed,
a hero was defeated) and it picks a sound name for each one. Names map to
files in packs/sounds/sounds.yaml.

Sounds from the hero you control play at full volume. Everything else gets
quieter with distance and leans left or right of the camera.

With numpy installed, sounds are trimmed, evened out in loudness and
pitch-shifted when they load. Without it they play as recorded.
"""
import math
import random

try:
    import pygame
except ImportError:                     # fine for the game server, which only works out what should sound
    pygame = None

from ..kernel import vec
from ..packs import load_sound_list
from ..stdlib.effects import all_effect_lists, is_helpful

try:
    import numpy as np
except ImportError:                     # sound still works, just less polished
    np = None

REF_DISTANCE = 9.0       # metres at which a sound is at half volume
MAX_DISTANCE = 48.0      # beyond this a sound is not played at all
STEP_RANGE = 14.0        # other heroes' footsteps are only played inside this
STRIDE = 2.1             # metres walked between footsteps
LOUDNESS = 0.22          # the level every sound is evened out to
CHANNELS = 32


def default_sound(hdef, ab):
    """The sound for an ability that does not name one, guessed from what it does."""
    if ab.get("slot") == "reload":
        return "reload"
    steps = ab.get("do") or []
    first = steps[0] if steps and isinstance(steps[0], dict) else {}
    kind, body = next(iter(first.items()), (None, None))
    body = body if isinstance(body, dict) else {}
    if kind == "ray":
        helpful = is_helpful(all_effect_lists(body))
        stream = ab.get("trigger") == "hold" and float(ab.get("cooldown", 0.0)) <= 0.2
        if stream:
            return "heal_beam" if helpful else "beam"
        return "heal_shot" if helpful else "shot_light"
    if kind == "swing":
        return "swing_light"
    if kind == "deploy":
        ent = (hdef.get("entities") or {}).get(body.get("entity"), {})
        return "throw" if ent.get("motion") == "ballistic" else None    # placed things sound when they appear
    if kind == "self":
        return "buff"
    return None                          # a burst makes its own sound when it goes off


def level_out(a):
    """Cut the silence before a sound and bring it to the common loudness.
    Takes and returns samples as a float array [n, channels] on the 16-bit scale."""
    if a.size == 0:
        return None
    a = a.reshape(len(a), -1)
    level = np.abs(a).max(axis=1)
    peak = float(level.max())
    if peak <= 0:
        return None
    start = max(0, int(np.argmax(level > 0.04 * peak)) - 48)
    a = a[start:].copy()
    sq = (a.mean(axis=1) / 32768.0) ** 2
    win = min(len(sq), 2205)                                       # the loudest twentieth of a second
    run = np.cumsum(np.concatenate(([0.0], sq)))
    rms = math.sqrt(float((run[win:] - run[:-win]).max()) / win) if len(sq) > win else math.sqrt(float(sq.mean()))
    a *= min(LOUDNESS / max(rms, 1e-5), 0.97 * 32768.0 / peak)
    return a


def bake_sounds(pack_root, log=print):
    """Write a trimmed, levelled .wav of every file in the sound list to
    packs/sounds/baked, for views that cannot do that work themselves (Godot).
    Needs pygame and numpy."""
    import wave
    from pathlib import Path
    if pygame is None or np is None:
        raise RuntimeError("baking sounds needs pygame and numpy")
    if not pygame.mixer.get_init():
        pygame.mixer.init(44100, -16, 2, 512)
    rate, _, channels = pygame.mixer.get_init()
    root = Path(pack_root) / "sounds"
    out_dir = root / "baked"
    out_dir.mkdir(exist_ok=True)
    done = 0
    names = sorted({f for entry in load_sound_list(pack_root).values() for f in entry.get("files") or ()})
    for fname in names:
        try:
            a = pygame.sndarray.array(pygame.mixer.Sound(str(root / "files" / fname))).astype(np.float32)
        except (pygame.error, FileNotFoundError) as exc:
            log(f"  {fname}: skipped ({exc})")
            continue
        a = level_out(a)
        if a is None:
            log(f"  {fname}: skipped (silent)")
            continue
        fade = min(len(a), 220)
        a[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
        with wave.open(str(out_dir / (Path(fname).stem + ".wav")), "wb") as w:
            w.setnchannels(a.shape[1])
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(np.ascontiguousarray(a.astype("<i2")).tobytes())
        done += 1
    log(f"{done} sounds written to {out_dir}")
    return done


class Audio:
    def __init__(self, pack, volume=0.8, sink=None):
        """With `sink`, nothing is played here: each sound that should be heard is
        handed to sink(cue) instead. The game server uses this to tell a remote
        view (Godot) what to play."""
        self.sink = sink
        self.enabled = False
        self.muted = False
        self.master = volume
        self.sounds = {}                 # name -> (entry, [pygame Sound, ...])
        self.played = {}                 # name -> how many times (for tests and the curious)
        self.last = {}                   # (source, name) -> when it last started
        self.streams = {}                # (source, name) -> a sustained sound that is still going
        self.strides = {}                # hero id -> metres walked since the last footstep
        self.was_ult_ready = False
        self.destroyed = set()           # deployables that were broken, so their removal is not also an expiry
        self.flat = False
        self.listener = ((0.0, 0.0, 0.0), 0.0, None)
        self.rng = random.Random(7)      # sound choices must not touch the simulation's dice
        if sink is not None:
            self.sounds = {name: (entry, []) for name, entry in load_sound_list(pack.root).items()}
            self.enabled = True
            self.flat = True             # the remote view decides what is in earshot
            return
        if pygame is None:
            return
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(44100, -16, 2, 512)
            pygame.mixer.set_num_channels(CHANNELS)
        except pygame.error:
            return                       # no sound device: stay silent
        folder = pack.root / "sounds" / "files"
        for name, entry in load_sound_list(pack.root).items():
            variants = []
            for fname in entry.get("files") or []:
                try:
                    base = pygame.mixer.Sound(str(folder / fname))
                except (pygame.error, FileNotFoundError):
                    continue
                variants.extend(self._prepare(base, entry))
            if variants:
                self.sounds[name] = (entry, variants)
        self.enabled = bool(self.sounds)

    # ------------------------------------------------------------ loading
    def _prepare(self, sound, entry):
        """Trim, even out and pitch one file. Returns one Sound per pitch variant."""
        if np is None:
            return [sound]
        try:
            a = pygame.sndarray.array(sound).astype(np.float32)
        except (pygame.error, ValueError):
            return [sound]
        a = level_out(a)
        if a is None:
            return []
        pitch = float(entry.get("pitch", 1.0))
        vary = float(entry.get("vary", 0.0))
        out = []
        for p in ((pitch * (1 - vary), pitch, pitch * (1 + vary)) if vary else (pitch,)):
            b = a
            if abs(p - 1.0) > 1e-3:
                idx = np.arange(0.0, len(a) - 1, p)
                lo = idx.astype(np.intp)
                frac = (idx - lo)[:, None]
                b = a[lo] * (1 - frac) + a[lo + 1] * frac
            fade = min(len(b), 220)                                    # no click at the very end
            b = b.copy()
            b[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
            out.append(pygame.sndarray.make_sound(np.ascontiguousarray(b.astype(np.int16))))
        return out

    # ------------------------------------------------------------ playing
    def set_listener(self, pos, yaw, own_id, flat=False):
        """Where the camera is. `flat` is for the overview: only map distance counts."""
        self.listener = (pos, yaw, own_id)
        self.flat = flat

    def _levels(self, pos):
        """(left, right) volume for a sound at a position, or None if out of earshot."""
        (lx, ly, lz), yaw, _ = self.listener
        dx, dy, dz = pos[0] - lx, pos[1] - ly, pos[2] - lz
        if self.flat:
            dy = 0.0
            ref = REF_DISTANCE * 3
        else:
            ref = REF_DISTANCE
        d = math.sqrt(dx * dx + dy * dy + dz * dz)
        if d > MAX_DISTANCE:
            return None
        v = 1.0 / (1.0 + (d / ref) ** 2)
        side = (dx * math.cos(yaw) - dz * math.sin(yaw)) / d if d > 0.5 else 0.0     # -1 left .. +1 right
        return v * (1.0 - 0.6 * max(0.0, side)), v * (1.0 - 0.6 * max(0.0, -side))

    def play(self, name, pos=None, source=None, scale=1.0, everywhere=False):
        """Play a sound by name. `pos` places it in the world; `source` is the entity
        making it (your own hero's sounds are never faded by distance)."""
        if not self.enabled or self.muted or name not in self.sounds:
            return False
        if self.sink is not None:
            own = source is not None and source == self.listener[2]
            self.sink({"n": name, "p": pos, "s": source, "o": own, "k": scale, "e": everywhere})
            return True
        entry, variants = self.sounds[name]
        now = pygame.time.get_ticks() / 1000.0
        key = (source, name)
        own = source is not None and source == self.listener[2]
        if own or pos is None or everywhere:
            levels = (1.0, 1.0)
        else:
            levels = self._levels(pos)
            if levels is None:
                return False
        vol = self.master * float(entry.get("volume", 0.7)) * scale
        left, right = levels[0] * vol, levels[1] * vol
        if entry.get("sustain"):
            stream = self.streams.get(key)
            if stream is not None:
                stream["last"] = now
                stream["pos"] = pos
                if now - stream["start"] < stream["length"] * 0.85:
                    return True          # still going: just keep it alive
        elif now - self.last.get(key, -9.0) < float(entry.get("gap", 0.04)):
            return False
        if max(left, right) < 0.01:
            return False
        sound = self.rng.choice(variants)
        channel = pygame.mixer.find_channel(own)        # your own sounds may take over a busy channel
        if channel is None:
            return False
        channel.set_volume(left, right)
        channel.play(sound)
        self.last[key] = now
        self.played[name] = self.played.get(name, 0) + 1
        if entry.get("sustain"):
            self.streams[key] = {"channel": channel, "sound": sound, "start": now, "last": now,
                                 "length": sound.get_length(), "pos": pos, "vol": vol, "own": own}
        return True

    def update(self):
        """Once a frame: fade out beams and flames that have stopped firing."""
        if not self.enabled or self.sink is not None:
            return
        now = pygame.time.get_ticks() / 1000.0
        for key, s in list(self.streams.items()):
            ch = s["channel"]
            if ch.get_sound() is not s["sound"] or not ch.get_busy():
                del self.streams[key]
            elif now - s["last"] > 0.22 or self.muted:
                ch.fadeout(140)
                del self.streams[key]
            elif not s["own"] and s["pos"] is not None:
                levels = self._levels(s["pos"])
                if levels is not None:
                    ch.set_volume(levels[0] * s["vol"], levels[1] * s["vol"])

    def toggle(self):
        self.muted = not self.muted
        if self.muted and self.enabled:
            pygame.mixer.stop()
        return not self.muted

    # ------------------------------------------------- game events to sounds
    def on_event(self, world, ev, me):
        """Turn one kernel event into sound. `me` is the controlled hero, or None."""
        if not self.enabled:
            return
        name = ev["name"]
        ents = world.entities
        my_id = me.id if me is not None else None
        if name == "ability_used":
            hero = ents.get(ev["hero"])
            if hero is None:
                return
            hdef = world.pack.heroes[hero.def_key]
            ab = hdef["abilities"][ev["ability"]]
            sound = ab["sound"] if "sound" in ab else default_sound(hdef, ab)
            if sound:
                self.play(sound, hero.pos, hero.id)
            if ab.get("slot") == "ultimate":
                self.play("ult", hero.pos, hero.id, everywhere=True)
        elif name == "effect_applied":
            target = ents.get(ev["target"])
            if target is None or ev["amount"] <= 0:
                return
            if ev["type"] == "damage":
                if target.kind != "hero":
                    self.play("shield_hit", target.pos, target.id)
                elif target.id == my_id:
                    self.play("hurt", source=my_id)
                elif ev["instigator"] == my_id and my_id is not None:
                    self.play("crit_marker" if ev["crit"] else "hit_marker")
                else:
                    self.play("impact", target.pos, target.id)
            elif (ev["type"] == "resource" and ev["resource"] == "health" and target.id == my_id
                  and ev["instigator"] != my_id):
                self.play("heal", source=my_id)
        elif name == "defeated":
            victim = ents.get(ev["target"])
            if victim is not None:
                self.play("death", victim.pos, victim.id)
            if ev["instigator"] == my_id and my_id is not None and ev["target"] != my_id:
                self.play("kill")
        elif name == "burst":
            hero = ents.get(ev["hero"])
            ab = world.pack.heroes[hero.def_key]["abilities"].get(ev.get("ability"), {}) if hero is not None else {}
            if ab.get("slot") != "passive":          # an aura that pulses every second stays quiet
                self.play("heal_burst" if ev["helpful"] else "explosion", ev["at"])
        elif name == "entity_spawned":
            e = ents.get(ev["id"])
            owner = ents.get(ev["owner"])
            if e is None or owner is None:
                return
            edef = self._thing_def(world, ev["def_key"])
            sound = edef["sound"] if "sound" in edef else (None if edef.get("motion") == "ballistic" else "deploy")
            if sound:
                self.play(sound, e.pos, e.id)
        elif name == "entity_destroyed":
            self.destroyed.add(ev["id"])
            self.play("break", ev["pos"])
        elif name == "entity_removed":
            if ev["id"] in self.destroyed:
                self.destroyed.discard(ev["id"])
            else:                        # a placed thing that ran out of time (not a projectile, not a lowered shield)
                edef = self._thing_def(world, ev["def_key"])
                if edef.get("motion") in ("static", "scripted") and edef.get("lifetime"):
                    self.play("expire", ev["pos"])
        elif name == "jumped":
            hero = ents.get(ev["hero"])
            if hero is not None:
                self.play("jump", hero.pos, hero.id)
        elif name == "landed":
            hero = ents.get(ev["hero"])
            if hero is not None and hero.state.get("alive", True):
                self.play("land", hero.pos, hero.id)
        elif name == "respawned":
            if ev["hero"] == my_id:
                self.play("respawn", source=my_id)
        elif name == "objective":
            if ev.get("sound"):
                self.play(ev["sound"])
        elif name == "noise":           # something that keeps making a sound: a decoy's footsteps
            self.play(ev["sound"], ev["pos"], ev["id"])
        elif name == "parried":
            hero = ents.get(ev["hero"])
            if hero is not None:
                self.play("block", hero.pos, hero.id)
        elif name == "round_started":
            self.play("round_start")
        elif name == "round_over":
            lost = me is not None and ev.get("winner") not in (None, me.team)
            self.play("defeat" if lost else "victory")

    @staticmethod
    def _thing_def(world, def_key):
        if not isinstance(def_key, tuple):
            return {}
        return (world.pack.heroes.get(def_key[0], {}).get("entities") or {}).get(def_key[1], {})

    def frame(self, world, me, dt):
        """Once a frame: footsteps, and the chime when your ultimate is ready."""
        if not self.enabled:
            return
        for h in world.heroes():
            if not h.state.get("alive", True) or not h.grounded:
                self.strides[h.id] = STRIDE * 0.5
                continue
            speed = math.hypot(h.vel[0], h.vel[2])
            if speed < 1.5:
                self.strides[h.id] = STRIDE * 0.5          # the first step comes quickly
                continue
            walked = self.strides.get(h.id, 0.0) + speed * dt
            if walked >= STRIDE:
                walked = 0.0
                own = me is not None and h.id == me.id
                if own:
                    self.play("step", h.pos, h.id)
                elif self.flat or vec.dist(h.pos, self.listener[0]) < STEP_RANGE:
                    self.play("step", h.pos, h.id, scale=0.55)     # other people's feet are quieter than yours
            self.strides[h.id] = walked
        if me is not None:
            ready = False
            for ab in world.pack.heroes[me.def_key]["abilities"].values():
                cost = (ab.get("cost") or {}).get("ult_charge")
                if ab.get("slot") == "ultimate" and cost:
                    ready = world.ruleset.resource(me, "ult_charge") >= cost
            if ready and not self.was_ult_ready:
                self.play("ult_ready")
            self.was_ult_ready = ready
        self.update()
