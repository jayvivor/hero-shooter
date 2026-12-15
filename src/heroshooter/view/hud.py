"""The debug view's heads-up display: health, abilities, score, kill feed."""
import math

import pygame

from ..stdlib.abilities import in_use

WHITE = (240, 240, 240)
DIM = (170, 175, 185)
DARK = (18, 20, 26)
GOOD = (96, 214, 124)
BAD = (240, 96, 84)
GOLD = (250, 204, 96)
TEAM_COLORS = {"blue": (84, 142, 255), "red": (255, 98, 84)}
SPARE_COLORS = [(110, 210, 150), (230, 190, 90), (190, 120, 230), (120, 210, 220)]
KEYS = {"primary": "LMB", "secondary": "RMB", "melee": "F", "ability_1": "SHIFT", "ability_2": "E", "ability_3": "C",
        "ability_4": "X", "ability_5": "Z", "ability_6": "G", "ability_7": "T", "ability_8": "B", "interact": "Y",
        "ultimate": "Q", "reload": "R"}
SLOT_ORDER = ["primary", "secondary", "melee", "ability_1", "ability_2", "ability_3", "ability_4", "ability_5",
              "ability_6", "ability_7", "ability_8", "interact", "ultimate"]


def team_color(team):
    if team in TEAM_COLORS:
        return TEAM_COLORS[team]
    return SPARE_COLORS[hash(team) % len(SPARE_COLORS)]


class Hud:
    def __init__(self, screen):
        self.screen = screen
        self.w, self.h = screen.get_size()
        self.fonts = {size: pygame.font.Font(None, size) for size in (16, 20, 24, 32, 48, 96)}
        self.cache = {}
        self.shade = pygame.Surface((self.w, self.h), pygame.SRCALPHA)

    # ------------------------------------------------------------ helpers
    def text(self, s, size, color, x, y, anchor="topleft", shadow=True):
        key = (s, size, color)
        img = self.cache.get(key)
        if img is None:
            if len(self.cache) > 600:
                self.cache.clear()
            img = self.cache[key] = self.fonts[size].render(s, True, color)
        rect = img.get_rect(**{anchor: (int(x), int(y))})
        if shadow:
            dark = self.cache.get((s, size, DARK))
            if dark is None:
                dark = self.cache[(s, size, DARK)] = self.fonts[size].render(s, True, DARK)
            self.screen.blit(dark, rect.move(1, 1))
        self.screen.blit(img, rect)
        return rect

    def panel(self, rect, alpha=140):
        box = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
        box.fill((10, 12, 18, alpha))
        self.screen.blit(box, (rect[0], rect[1]))

    def bar(self, x, y, w, h, frac, color, back=(30, 32, 40)):
        pygame.draw.rect(self.screen, back, (x, y, w, h))
        if frac > 0:
            pygame.draw.rect(self.screen, color, (x, y, int(w * min(frac, 1.0)), h))
        pygame.draw.rect(self.screen, DARK, (x, y, w, h), 1)

    # --------------------------------------------------------------- parts
    def score(self, world):
        m = world.state["match"]
        limit = world.ruleset.match_cfg.get("round_time")
        t = max(0.0, limit - m["time"]) if limit else m["time"]
        teams = list(m["scores"])
        mid = self.w // 2
        self.panel((mid - 170, 6, 340, 44))
        self.text(f"{int(t // 60)}:{int(t % 60):02d}", 32, WHITE, mid, 28, "center")
        if len(teams) >= 2:
            self.text(f"{teams[0].upper()}  {m['scores'][teams[0]]}", 32, team_color(teams[0]), mid - 55, 28, "midright")
            self.text(f"{m['scores'][teams[1]]}  {teams[1].upper()}", 32, team_color(teams[1]), mid + 55, 28, "midleft")
        goal = world.ruleset.match_cfg.get("score_to_win")
        if goal:
            self.text(f"first to {goal}", 16, DIM, mid, 58, "center")

    def feed(self, lines, now):
        y = 12
        for when, text, color in lines[-6:]:
            if now - when > 7.0:
                continue
            rect = self.text(text, 20, color, self.w - 14, y, "topright")
            y = rect.bottom + 4

    def minimap(self, world, view, me):
        x0, z0, x1, z1 = view.renderer.bounds
        mw = 190
        k = mw / (x1 - x0)
        mh = int((z1 - z0) * k)
        ox, oy = 12, 12
        self.panel((ox - 4, oy - 4, mw + 8, mh + 8), 150)

        def at(x, z):
            return (ox + (x - x0) * k, oy + (z1 - z) * k)

        for s in world.solids:
            if s.y1 < 0.5:
                continue
            pts = []
            for lx, lz in ((-s.hx, -s.hz), (s.hx, -s.hz), (s.hx, s.hz), (-s.hx, s.hz)):
                pts.append(at(s.cx + lx * s.c + lz * s.s, s.cz - lx * s.s + lz * s.c))
            pygame.draw.polygon(self.screen, (120, 126, 138) if s.y1 > 1.6 else (92, 98, 108), pts)
        for h in world.heroes():
            if not h.state.get("alive", True):
                continue
            px, py = at(h.pos[0], h.pos[2])
            col = team_color(h.team)
            if me is not None and h.id == me.id:
                f = (math.sin(h.yaw), math.cos(h.yaw))
                tip = (px + f[0] * 8, py - f[1] * 8)
                left = (px - f[1] * 4 - f[0] * 3, py - f[0] * 4 + f[1] * 3)
                right = (px + f[1] * 4 - f[0] * 3, py + f[0] * 4 + f[1] * 3)
                pygame.draw.polygon(self.screen, WHITE, (tip, left, right))
            else:
                pygame.draw.circle(self.screen, col, (int(px), int(py)), 3)

    def vitals(self, world, me):
        x, y = 16, self.h - 44
        pools = me.state["res"]
        health = pools["health"]
        frac = health["value"] / health["max"]
        col = GOOD if frac > 0.5 else GOLD if frac > 0.25 else BAD
        self.bar(x, y, 280, 24, frac, col)
        self.text(f"{math.ceil(health['value'])} / {int(health['max'])}", 24, WHITE, x + 140, y + 12, "center")
        y -= 6
        for name, pool in pools.items():            # hero-only pools get a small bar each
            if name in ("health", "ammo", "ult_charge"):
                continue
            y -= 20
            self.bar(x, y, 280, 16, pool["value"] / pool["max"], (84, 150, 210))
            self.text(f"{name}  {int(pool['value'])} / {int(pool['max'])}", 16, WHITE, x + 140, y + 8, "center")
        statuses = me.state["statuses"]
        if statuses:
            y -= 24
            line = "   ".join(f"{n.upper()} {st['time']:.1f}" for n, st in statuses.items())
            self.text(line, 20, GOLD, x, y)
        ammo = pools.get("ammo")
        if ammo:
            self.text(f"{int(ammo['value'])}", 48, WHITE, self.w - 80, self.h - 52, "midright")
            self.text(f"/ {int(ammo['max'])}", 24, DIM, self.w - 72, self.h - 46, "midleft")
        self.text(me.name, 20, team_color(me.team), x, self.h - 16, "midleft")

    def abilities(self, world, me):
        rs = world.ruleset
        hdef = world.pack.heroes[me.def_key]
        # the abilities this hero has right now: its form's, and for a slot with options the one picked
        slots = {ab["slot"]: (name, ab) for name, ab in hdef["abilities"].items() if in_use(me, hdef, name, ab)}
        shown = [s for s in SLOT_ORDER if s in slots]
        bw, bh, gap = 124, 56, 8
        if len(shown) * (bw + gap) > self.w - 40:                 # many abilities: narrower boxes
            bw = max(84, (self.w - 40) // len(shown) - gap)
        total = len(shown) * bw + (len(shown) - 1) * gap
        x = (self.w - total) // 2
        y = self.h - bh - 14
        for slot in shown:
            name, ab = slots[slot]
            cd = me.state["ab"][name]["cd"]
            cost = ab.get("cost") or {}
            affordable = all(rs.resource(me, r) >= a for r, a in cost.items())
            ready = cd <= 0 and affordable
            self.panel((x, y, bw, bh), 170)
            if slot == "ultimate" and "ult_charge" in cost:
                frac = rs.resource(me, "ult_charge") / cost["ult_charge"]
                pygame.draw.rect(self.screen, GOLD if frac >= 1 else (120, 100, 50),
                                 (x, y + bh - 6, int(bw * min(frac, 1.0)), 6))
            elif cd > 0 and ab.get("cooldown", 0) > 0.5:
                frac = cd / ab["cooldown"]
                pygame.draw.rect(self.screen, (70, 76, 92), (x, y + bh - 6, int(bw * (1 - frac)), 6))
            pygame.draw.rect(self.screen, WHITE if ready else (70, 74, 84), (x, y, bw, bh), 2 if ready else 1)
            self.text(KEYS[slot], 16, GOLD if ready else DIM, x + 6, y + 5)
            label = ab.get("name", name)
            most = 15 if bw >= 124 else max(6, bw // 9)
            if len(label) > most:
                label = label[:most - 1] + "."
            self.text(label, 20, WHITE if ready else DIM, x + bw // 2, y + 30, "center")
            if cd > 0.5:
                self.text(f"{cd:.0f}" if cd >= 1 else f"{cd:.1f}", 24, WHITE, x + bw - 8, y + 6, "topright")
            elif slot == "ultimate" and "ult_charge" in cost and not affordable:
                pct = int(100 * rs.resource(me, "ult_charge") / cost["ult_charge"])
                self.text(f"{pct}%", 20, DIM, x + bw - 8, y + 5, "topright")
            x += bw + gap

    def crosshair(self, hit_flash, crit):
        cx, cy = self.w // 2, self.h // 2
        col = WHITE
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            pygame.draw.line(self.screen, DARK, (cx + dx * 5, cy + dy * 5), (cx + dx * 13, cy + dy * 13), 4)
            pygame.draw.line(self.screen, col, (cx + dx * 5, cy + dy * 5), (cx + dx * 13, cy + dy * 13), 2)
        pygame.draw.circle(self.screen, col, (cx, cy), 2)
        if hit_flash > 0:
            c = BAD if crit else WHITE
            for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                pygame.draw.line(self.screen, c, (cx + dx * 8, cy + dy * 8), (cx + dx * 16, cy + dy * 16), 3)

    def big_message(self, title, sub=None, color=WHITE):
        self.text(title, 96, color, self.w // 2, self.h * 0.30, "center")
        if sub:
            self.text(sub, 32, WHITE, self.w // 2, self.h * 0.30 + 62, "center")

    def scoreboard(self, world, stats, title=None, footer=None):
        rows = sorted(stats.per.values(), key=lambda r: (r["team"], -r["elims"], -r["damage"]))
        w, h = 620, 96 + 26 * len(rows) + (30 if footer else 0)
        x, y = (self.w - w) // 2, (self.h - h) // 2 + 40
        self.panel((x, y, w, h), 215)
        if title:
            self.text(title, 32, WHITE, x + w // 2, y + 26, "center")
        cols = [("HERO", 20, "topleft"), ("ELIMS", 300, "topright"), ("DEATHS", 390, "topright"),
                ("DAMAGE", 490, "topright"), ("HEALING", 600, "topright")]
        yy = y + 56
        for label, cx, anchor in cols:
            self.text(label, 16, DIM, x + cx, yy, anchor)
        yy += 22
        for row in rows:
            col = team_color(row["team"])
            values = [row["name"], str(row["elims"]), str(row["deaths"]),
                      f"{row['damage']:.0f}", f"{row['healing']:.0f}"]
            for (label, cx, anchor), value in zip(cols, values):
                self.text(value, 24, col if label == "HERO" else WHITE, x + cx, yy, anchor)
            yy += 26
        if footer:
            self.text(footer, 20, GOLD, x + w // 2, y + h - 22, "center")

    def help_line(self, text):
        self.text(text, 16, DIM, self.w // 2, self.h - 84, "center")
