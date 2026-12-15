"""The debug view: a window, a camera, keyboard and mouse.

The view only reads the world and writes one thing: the controlled hero's
input (move, aim, buttons). That is the same boundary the real presentation
layer will have.
"""
import math
import time

import pygame

from ..kernel import vec
from ..stats import Stats
from ..stdlib import bots
from ..stdlib.abilities import swing_body
from .audio import Audio
from .hud import BAD, DIM, GOLD, GOOD, WHITE, Hud, team_color
from .render3d import Renderer

try:
    from . import models as model_draw
except ImportError:                     # numpy is missing: heroes are drawn from their hit shapes
    model_draw = None

SENSITIVITY = 0.0022
CAMERAS = ["first_person", "third_person", "top_down"]
STATUS_RING = {"burning": (255, 140, 40), "slowed": (110, 170, 255), "stunned": (255, 235, 90),
               "rooted": (150, 110, 70), "regenerating": (90, 220, 130), "invulnerable": (255, 255, 255),
               "damage_boost": (255, 90, 200), "damage_resist": (150, 200, 230), "hasted": (160, 255, 200),
               "unstoppable": (230, 180, 90)}
HELP_PLAY = "WASD move   mouse aim   LMB RMB F SHIFT E C Q abilities   R reload   SPACE jump   CTRL down   V camera   H hit shapes   N sound   TAB scores   ESC quit"
# the buttons beyond the first seven, and their keys (the same as the Godot view's)
MORE_KEYS = ((pygame.K_f, "melee"), (pygame.K_c, "ability_3"), (pygame.K_x, "ability_4"), (pygame.K_z, "ability_5"),
             (pygame.K_g, "ability_6"), (pygame.K_t, "ability_7"), (pygame.K_b, "ability_8"), (pygame.K_y, "interact"))
HELP_WATCH = "V overview / follow   LEFT RIGHT switch hero   H hit shapes   N sound   TAB scores   ESC quit"


def lighten(color, k):
    return tuple(int(c + (255 - c) * k) for c in color)


class View:
    def __init__(self, screen, world, hero, camera, audio=None):
        self.screen = screen
        self.audio = audio                      # sound, or None when it is switched off
        self.world = world
        self.hero = hero                        # the hero the human controls, or None when watching
        self.w, self.h = screen.get_size()
        self.renderer = Renderer(world, self.w, self.h)
        self.hud = Hud(screen)
        self.stats = Stats(world)
        world.keep_frame_events = True
        if hero is not None:
            self.mode = camera or world.ruleset.cfg.get("camera", "first_person")
            self.yaw, self.pitch = hero.yaw, 0.0
        else:
            self.mode = "overview" if camera in (None, "top_down") else camera
            self.yaw = self.pitch = 0.0
        self.follow = 0
        self.models = {}                        # hero id -> baked model, or None
        self.anim = {}                          # hero entity id -> which clip is playing and since when
        self.died = {}                          # hero entity id -> when it was defeated
        self.held = {}                          # hero entity id -> ability whose entity is being held
        self.show_shapes = False                # H: draw hit shapes instead of models
        self.fx = []
        self.feed = []
        for h in world.heroes():                # load models now, not in the middle of a fight
            self.model_for(h)
        self.hit_flash = 0.0
        self.hit_crit = False
        self.killer = None
        self.grab(self.mode in ("first_person", "third_person") and hero is not None)

    # ------------------------------------------------------------- input
    def grab(self, on):
        self.grabbed = on
        try:
            pygame.mouse.set_visible(not on)
            pygame.event.set_grab(on)
            pygame.mouse.get_rel()
        except pygame.error:
            pass

    def cycle_camera(self):
        if self.hero is not None:
            self.mode = CAMERAS[(CAMERAS.index(self.mode) + 1) % len(CAMERAS)]
            self.grab(self.mode != "top_down")
        else:
            self.mode = "third_person" if self.mode == "overview" else "overview"

    def target(self):
        """The hero the camera is attached to."""
        if self.hero is not None:
            return self.hero
        heroes = self.world.heroes()
        return heroes[self.follow % len(heroes)]

    def read_input(self):
        """Turn keys and mouse into the controlled hero's input."""
        hero = self.hero
        if hero is None:
            return
        keys = pygame.key.get_pressed()
        mouse = pygame.mouse.get_pressed()
        fwd = (1.0 if keys[pygame.K_w] else 0.0) - (1.0 if keys[pygame.K_s] else 0.0)
        side = (1.0 if keys[pygame.K_d] else 0.0) - (1.0 if keys[pygame.K_a] else 0.0)
        if self.mode == "top_down":
            # the cursor aims; W is up the screen, which is +z
            cam = self.renderer.cam
            mx, my = pygame.mouse.get_pos()
            d = cam.screen_ray(mx, my)
            if d[1] < -1e-6:
                t = (1.0 - cam.pos[1]) / d[1]
                px, pz = cam.pos[0] + d[0] * t, cam.pos[2] + d[2] * t
                dx, dz = px - hero.pos[0], pz - hero.pos[2]
                if dx * dx + dz * dz > 0.04:
                    self.yaw = math.atan2(dx, dz)
                    self.pitch = math.atan2(1.0 - hero.eye_height, math.hypot(dx, dz))
            s, c = math.sin(self.yaw), math.cos(self.yaw)
            move_x = side * c - fwd * s
            move_z = side * s + fwd * c
        else:
            if self.grabbed:
                dx, dy = pygame.mouse.get_rel()
                self.yaw += dx * SENSITIVITY
                self.pitch = vec.clamp(self.pitch - dy * SENSITIVITY, -1.5, 1.5)
            move_x, move_z = side, fwd
        buttons = []
        if mouse[0]:
            buttons.append("primary")
        if mouse[2]:
            buttons.append("secondary")
        if keys[pygame.K_LSHIFT] or keys[pygame.K_RSHIFT]:
            buttons.append("ability_1")
        if keys[pygame.K_e]:
            buttons.append("ability_2")
        if keys[pygame.K_q]:
            buttons.append("ultimate")
        if keys[pygame.K_r]:
            buttons.append("reload")
        if keys[pygame.K_SPACE]:
            buttons.append("jump")
        if keys[pygame.K_LCTRL] or keys[pygame.K_RCTRL]:
            buttons.append("crouch")
        for key, slot in MORE_KEYS:
            if keys[key]:
                buttons.append(slot)
        inp = hero.input
        inp["move_x"], inp["move_z"] = move_x, move_z
        inp["yaw"], inp["pitch"] = self.yaw, self.pitch
        inp["buttons"] = buttons

    # ------------------------------------------------------------ events
    def take_events(self):
        world = self.world
        now = world.time
        me = self.hero
        for ev in world.drain_frame_events():
            name = ev["name"]
            if self.audio is not None:
                self.audio.on_event(world, ev, me)
            if name == "ray":
                col = GOOD if ev["helpful"] else lighten(team_color(ev["team"]), 0.45)
                self.fx.append({"kind": "ray", "t": 0.09, "start": ev["start"], "end": ev["end"],
                                "color": col, "width": 4 if ev["radius"] > 0.2 else 2, "hero": ev["hero"]})
            elif name == "burst":
                self.fx.append({"kind": "burst", "t": 0.3, "at": ev["at"], "radius": ev["radius"],
                                "color": GOOD if ev["helpful"] else (255, 170, 60)})
            elif name == "defeated":
                victim = world.entities.get(ev["target"])
                killer = world.entities.get(ev["instigator"])
                if victim is not None:
                    self.died[victim.id] = now
                    who = killer.name if killer is not None else "the world"
                    self.feed.append((now, f"{who}  >  {victim.name}",
                                      team_color(killer.team) if killer is not None else DIM))
                    if me is not None and victim.id == me.id:
                        self.killer = who
            elif name == "effect_applied" and me is not None:
                if (ev["instigator"] == me.id and ev["type"] == "damage" and ev["amount"] > 0
                        and ev["target"] != me.id):
                    self.hit_flash = 0.18
                    self.hit_crit = ev["crit"]
            elif name == "respawned":
                self.died.pop(ev["hero"], None)
                if me is not None and ev["hero"] == me.id:
                    self.yaw, self.pitch = ev["yaw"], 0.0
        self.feed = self.feed[-8:]
        self.fx = self.fx[-150:]

    # ------------------------------------------------------------ camera
    def update_camera(self):
        cam = self.renderer.cam
        world = self.world
        x0, z0, x1, z1 = self.renderer.bounds
        if self.mode == "overview":
            span = max((x1 - x0) / 2 / cam.tx, (z1 - z0) / 2 / cam.ty)
            cam.pos = ((x0 + x1) / 2, span * 1.04, (z0 + z1) / 2)
            cam.yaw, cam.pitch = 0.0, -math.pi / 2 + 1e-4
            return
        t = self.target()
        own = self.hero is not None and t.id == self.hero.id
        yaw = self.yaw if own else t.yaw
        pitch = self.pitch if own else t.pitch
        alive = t.state.get("alive", True)
        if self.mode == "top_down":
            cam.pos = (t.pos[0], t.pos[1] + 27.0, t.pos[2])
            cam.yaw, cam.pitch = 0.0, -math.pi / 2 + 1e-4
            return
        eye = t.eye()
        if self.mode == "first_person" and alive:
            cam.pos = eye
        else:                                   # third person, also used while defeated
            back = vec.forward(yaw, pitch)
            d = vec.norm((-back[0], -back[1] + 0.22, -back[2]))
            dist = 2.9 * t.body["height"]       # far enough back to see the whole hero, whatever its size
            hit, _ = world.raycast_solids(eye, d, dist + 0.3)
            if hit is not None:
                dist = max(0.6, hit - 0.3)
            x, y, z = vec.add(eye, vec.scale(d, dist))
            cam.pos = (x, max(y, t.pos[1] + 1.0), z)      # never sink below the hero's knees
        cam.yaw, cam.pitch = yaw, pitch

    # ------------------------------------------------------------- scene
    def model_for(self, e):
        """The baked model for a hero, if there is one and numpy is available."""
        if model_draw is None or self.show_shapes:
            return None
        key = e.state.get("base_def", e.def_key)        # a hero in another form keeps its own model here
        if key not in self.models:
            path = self.world.pack.root / "heroes" / "models" / "baked" / f"{key}.npz"
            try:
                self.models[key] = model_draw.BakedModel(path) if path.exists() else None
            except (OSError, KeyError, ValueError):
                self.models[key] = None
        return self.models[key]

    def clip_speed(self, e, model, clip):
        """Play an attack clip faster when the ability can be used again before
        the clip would finish, so each use shows a whole swing."""
        cache = self.world.cache.setdefault("clip_speed", {})
        key = (e.def_key, clip)
        if key not in cache:
            gaps = [float(ab.get("cooldown", 0.0)) + float(ab.get("cast_time", 0.0))
                    for ab in self.world.pack.heroes[e.def_key]["abilities"].values()
                    if ab.get("animation") == clip and ab["trigger"] in ("press", "hold")]
            gap = min(gaps) if gaps else 0.0
            length = model.duration(clip)
            cache[key] = min(2.5, length / gap) if 0.25 <= gap < length else 1.0
        return cache[key]

    def pose_for(self, e, model):
        """Pick the animation clip and time for a hero from what it is doing."""
        slots = (e.model or {}).get("animations") or {}
        now = self.world.time
        st = self.anim.setdefault(e.id, {"clip": None, "start": 0.0, "last": 0.0, "trigger": -9.0})
        if not e.state.get("alive", True):
            st["clip"] = None
            return model.pose(slots.get("defeat"), now - self.died.get(e.id, now), loop=False)
        held = self.held.get(e.id)
        if held:                                  # a held ability (a raised shield) loops its clip
            clip = self.world.pack.heroes[e.def_key]["abilities"][held].get("animation")
            if clip in model.clips:
                return model.pose(clip, now, loop=True)
        clip = e.animation
        if clip in model.clips and e.animation_time * self.clip_speed(e, model, clip) < model.duration(clip):
            retriggered = e.animation_time < st["last"]
            if st["clip"] != clip:
                st["clip"], st["start"], st["trigger"] = clip, now - e.animation_time, now
            elif retriggered:
                if now - st["trigger"] >= 0.25:   # a fresh use: start the clip again
                    st["start"] = now - e.animation_time
                st["trigger"] = now               # rapid re-use (a held beam): keep the clip flowing
            st["last"] = e.animation_time
            return model.pose(clip, (now - st["start"]) * self.clip_speed(e, model, clip), loop=True)
        st["clip"] = None
        st["last"] = 0.0
        if not e.grounded:
            return model.pose(slots.get("jump"), now, loop=True)
        if math.hypot(e.vel[0], e.vel[2]) > 0.8:
            return model.pose(slots.get("run"), now, loop=True)
        return model.pose(slots.get("idle"), now + e.id * 0.37, loop=True)

    def draw_hero(self, e, r):
        alive = e.state.get("alive", True)
        model = self.model_for(e)
        col = team_color(e.team)
        x, y, z = e.pos
        if model is not None:
            if not alive and e.id not in self.died:
                return
            scale = e.body["height"] / model.height
            lod = model_draw.pick_lod(model, vec.dist(r.cam.pos, e.pos))
            model_draw.add_model(r, model, self.pose_for(e, model), e.pos, e.yaw, scale, lod)
            top = y + model.top * scale + 0.2
            if alive:
                r.ring((x, y + 0.04, z), e.body["radius"] + 0.12, col, 3, 14)   # team colour at the feet
        elif not alive:
            return
        else:
            top = y + e.body["height"] + 0.3
            for name, sd in e.hit_shapes.items():   # no model: draw the hero from its hit shapes
                if not sd.get("enabled", True):
                    continue
                at = sd.get("at", (0.0, 0.0, 0.0))
                cx, cy, cz = vec.local_to_world(e.pos, e.yaw, at)
                tint = lighten(col, 0.4) if "critical" in sd.get("tags", ()) else col
                if sd["shape"] == "capsule":
                    r.prism(cx, cy - sd["height"] / 2, cz, sd["radius"], sd["height"], e.yaw, tint)
                elif sd["shape"] == "sphere":
                    r.prism(cx, cy - sd["radius"], cz, sd["radius"], sd["radius"] * 2, e.yaw, tint)
                else:
                    w, h, d = sd["size"]
                    r.box(cx, cy - h / 2, cz, w / 2, h, d / 2, e.yaw, tint)
            gx, gy, gz = vec.local_to_world(e.pos, e.yaw, (0.24, e.eye_height - 0.4, 0.4))
            r.box(gx, gy, gz, 0.05, 0.1, 0.3, e.yaw, (46, 48, 56))      # a stand-in weapon: shows facing
        if not alive:
            return
        ring_r = e.body["radius"] + 0.22
        for i, name in enumerate(e.state["statuses"]):
            color = STATUS_RING.get(name)
            if color:
                r.ring((x, y + 0.1 + 0.12 * i, z), ring_r, color, 2, 12)
        frac = self.world.ruleset.fraction(e, "health")
        label = e.name
        hud = self.hud

        def draw(surface, sx, sy, depth, col=col, frac=frac, label=label):
            if depth > 45:
                return
            wbar = 54
            hud.bar(int(sx - wbar / 2), int(sy), wbar, 6, frac, GOOD if frac > 0.5 else GOLD if frac > 0.25 else BAD)
            hud.text(label, 16, col, sx, sy - 9, "center")

        r.label((x, top, z), draw)

    def tone(self, e):
        """Colour for a deployed thing: green if it helps, orange if it harms."""
        cache = self.world.cache.setdefault("view_tone", {})
        if e.def_key not in cache:
            hdef = self.world.pack.heroes[e.def_key[0]]
            cache[e.def_key] = bots._entity_tone(hdef, hdef["entities"][e.def_key[1]])
        helps, harms = cache[e.def_key]
        return GOOD if helps else (255, 150, 60) if harms else team_color(e.team)

    def draw_thing(self, e, r):
        col = tuple(e.color) if e.color else self.tone(e)
        drawn = False
        x, y, z = e.pos
        if e.solid and e.body and e.body["shape"] == "box":
            w, h, d = e.body["size"]
            r.box(x, y, z, w / 2, h, d / 2, e.yaw, lighten(team_color(e.team), 0.55), outline=team_color(e.team))
            drawn = True
        elif e.motion == "ballistic" or (e.body and e.body["shape"] == "sphere"):
            r.disc(e.pos, max((e.body or {}).get("radius", 0.1), 0.12), col)
            drawn = True
        if e.sensor:
            sd = e.sensor
            if sd["shape"] in ("sphere", "capsule"):
                r.ring((x, y + 0.06, z), sd["radius"], col, 3)
                r.ring((x, y + 0.06, z), sd["radius"] * (0.55 + 0.4 * ((self.world.time * 0.8) % 1.0)), col, 1)
            elif sd["shape"] == "box":
                w, h, d = sd["size"]
                r.box_outline(x, y, z, w / 2, h, d / 2, e.yaw, col, 2, hatch=True)
            drawn = True
        if e.hit_shapes and not e.solid:
            tcol = team_color(e.team)
            for name, sd in e.hit_shapes.items():
                cx, cy, cz = vec.local_to_world(e.pos, e.yaw, sd.get("at", (0.0, 0.0, 0.0)))
                if sd["shape"] == "box":
                    w, h, d = sd["size"]
                    r.box_outline(cx, cy - h / 2, cz, w / 2, h, d / 2, e.yaw, tcol, 2, hatch=True)
                else:
                    r.ring((cx, cy, cz), sd.get("radius", 0.3), tcol, 2, 12)
            drawn = True
        if e.attached_to is not None and not drawn:
            parent = self.world.entities.get(e.attached_to)
            if parent is not None:
                r.ring((parent.pos[0], parent.pos[1] + 0.5, parent.pos[2]), parent.body["radius"] + 0.3, col, 3, 12)
            drawn = True
        if not drawn:
            r.disc((x, y + 0.2, z), 0.15, col)
        pool = e.state.get("res", {}).get("health")
        if pool and pool["value"] < pool["max"]:
            frac = pool["value"] / pool["max"]
            hud = self.hud
            top = y + (e.body["size"][1] if e.body and e.body["shape"] == "box" else 1.2) + 0.2
            r.label((x, top, z), lambda s, sx, sy, depth, frac=frac: hud.bar(int(sx - 27), int(sy), 54, 5, frac, WHITE))

    def draw_fx(self, r, dt):
        cam = r.cam
        me = self.hero
        fp = self.mode == "first_person" and me is not None and me.state.get("alive", True)
        keep = []
        for fx in self.fx:
            fx["t"] -= dt
            if fx["t"] <= 0:
                continue
            keep.append(fx)
            if fx["kind"] == "ray":
                start = fx["start"]
                if fp and fx["hero"] == me.id:       # your own shots start at the "gun", not between the eyes
                    start = (cam.pos[0] + cam.r[0] * 0.22 - cam.u[0] * 0.2 + cam.fwd[0] * 0.5,
                             cam.pos[1] - cam.u[1] * 0.2 + cam.fwd[1] * 0.5,
                             cam.pos[2] + cam.r[2] * 0.22 - cam.u[2] * 0.2 + cam.fwd[2] * 0.5)
                r.line(start, fx["end"], fx["color"], fx["width"], depth_at=fx["end"])
            else:
                p = 1.0 - fx["t"] / 0.3
                at = fx["at"]
                r.ring(at, fx["radius"] * (0.3 + 0.7 * p), fx["color"], 3)
                r.ring((at[0], max(at[1] - 0.8, 0.05), at[2]), fx["radius"] * (0.2 + 0.6 * p), fx["color"], 1)
        self.fx = keep
        for h in self.world.heroes():               # melee shapes, while they are out
            sw = h.state.get("swing")
            if not sw or not h.state.get("alive", True):
                continue
            body = swing_body(self.world.pack.heroes[h.def_key], sw)
            cx, cy, cz = vec.local_to_world(h.pos, h.yaw, body.get("at", (0.0, 1.0, 1.0)))
            sh = body["shape"]
            if sh["shape"] == "box":
                w, hh, d = sh["size"]
                r.box_outline(cx, cy - hh / 2, cz, w / 2, hh, d / 2, h.yaw, (255, 236, 170), 2)
            else:
                r.ring((cx, cy, cz), sh["radius"], (255, 236, 170), 2)

    def draw(self, dt, fps, sim_ms):
        world = self.world
        r = self.renderer
        me = self.hero
        self.update_camera()
        if self.audio is not None:                  # sound is heard from where the camera's hero stands
            if self.mode == "overview":
                self.audio.set_listener(r.cam.pos, 0.0, None, flat=True)
            else:
                t = self.target()
                self.audio.set_listener(t.eye(), r.cam.yaw, t.id)
            self.audio.frame(world, me, dt)
        r.begin(self.screen)
        r.draw_world()
        hidden = None                               # in first person, the camera's own hero is not drawn
        if self.mode == "first_person":
            t = self.target()
            if t.state.get("alive", True):
                hidden = t.id
        self.held = {e.owner: e.state.get("ability") for e in world.things() if e.state.get("held_slot")}
        for e in world.entities.values():
            if e.kind == "solid":
                continue
            if e.kind == "hero":
                if e.id != hidden:
                    self.draw_hero(e, r)
            else:
                self.draw_thing(e, r)
        self.draw_fx(r, dt)
        r.flush()

        hud = self.hud
        match = world.state["match"]
        team = me.team if me is not None else None
        if team is not None and team in match["reveals"]:        # a reveal: enemies show through walls
            for h in world.heroes():
                if h.team != team and h.state.get("alive", True):
                    p = r.cam.project((h.pos[0], h.pos[1] + 1.0, h.pos[2]))
                    if p:
                        x, y = int(p[0]), int(p[1])
                        pygame.draw.polygon(self.screen, BAD, ((x, y - 12), (x + 9, y), (x, y + 12), (x - 9, y)), 2)

        hud.score(world)
        hud.feed(self.feed, world.time)
        if self.mode != "overview":
            hud.minimap(world, self, self.target())
        hud.text(f"{fps:.0f} fps   sim {sim_ms:.1f} ms", 16, DIM, 14, 12 if self.mode == "overview" else 160)
        self.hit_flash = max(0.0, self.hit_flash - dt)
        phase = match["phase"]
        if me is not None:
            alive = me.state.get("alive", True)
            if alive:
                hud.vitals(world, me)
                hud.abilities(world, me)
                if self.mode != "top_down":
                    hud.crosshair(self.hit_flash, self.hit_crit)
            elif phase == "playing":
                left = match["respawns"].get(me.id, 0.0)
                hud.big_message("DEFEATED", f"by {self.killer or 'someone'}   respawn in {math.ceil(left)}", BAD)
            hud.help_line(HELP_PLAY)
        else:
            hud.help_line(HELP_WATCH)
            if self.mode != "overview":
                hud.text(f"following {self.target().name}", 24, WHITE, hud.w // 2, 80, "center")
        if phase == "warmup":
            hud.big_message(str(max(1, math.ceil(match["countdown"]))), "get ready")
        elif phase == "over":
            winner = match["winner"]
            title = f"{winner.upper()} WINS" if winner else "DRAW"
            hud.scoreboard(world, self.stats, title, "ENTER play again     ESC quit")
        elif pygame.key.get_pressed()[pygame.K_TAB]:
            hud.scoreboard(world, self.stats, "Scores")


def run(make_world, camera=None, size=(1280, 720), screenshot=None, frames=0, skip=0.0, follow=0,
        sound=True, volume=0.8):
    """Open the window and run rounds until the player quits.

    make_world() returns (world, controlled hero or None).
    """
    pygame.mixer.pre_init(44100, -16, 2, 512)        # a small buffer, so sounds are not late
    pygame.init()
    screen = pygame.display.set_mode(size)
    pygame.display.set_caption("Hero shooter prototype")
    clock = pygame.time.Clock()
    world, hero = make_world()
    for _ in range(int(skip / world.dt)):            # testing aid: let the bots play before the first frame
        world.step()
    audio = Audio(world.pack, volume) if sound else None
    view = View(screen, world, hero, camera, audio)
    view.follow = follow
    acc = 0.0
    sim_ms = 0.0
    frame = 0
    draw_total = 0.0
    running = True
    while running:
        dt = min(clock.tick(120) / 1000.0, 0.1)
        if screenshot:
            dt = 1.0 / 60.0
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False
            elif ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    running = False
                elif ev.key == pygame.K_v:
                    view.cycle_camera()
                elif ev.key == pygame.K_m:
                    view.grab(not view.grabbed)
                elif ev.key == pygame.K_h:
                    view.show_shapes = not view.show_shapes
                elif ev.key == pygame.K_n and audio is not None:
                    audio.toggle()
                elif ev.key == pygame.K_RIGHT:
                    view.follow += 1
                elif ev.key == pygame.K_LEFT:
                    view.follow -= 1
                elif ev.key == pygame.K_RETURN and world.state["match"]["phase"] == "over":
                    mode = view.mode
                    world, hero = make_world()
                    view = View(screen, world, hero, mode, audio)
        view.read_input()
        acc += dt
        steps = 0
        t0 = time.perf_counter()
        while acc >= world.dt and steps < 4:
            world.step()
            acc -= world.dt
            steps += 1
        if steps == 4:
            acc = 0.0                                # too slow to keep up: drop the backlog
        if steps:
            sim_ms = sim_ms * 0.9 + (time.perf_counter() - t0) / steps * 100.0
        view.take_events()
        t1 = time.perf_counter()
        view.draw(dt, clock.get_fps(), sim_ms)
        draw_total += time.perf_counter() - t1
        pygame.display.flip()
        frame += 1
        if screenshot and frame >= max(frames, 1):
            pygame.image.save(screen, screenshot)
            print(f"saved {screenshot}; drawing took {draw_total / frame * 1000:.1f} ms per frame")
            running = False
    pygame.quit()
    return 0
