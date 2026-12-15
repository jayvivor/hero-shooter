"""The hands: turning what a state wants into what a hero presses.

A bottom-level state answers with an `Intent`: where to be, whom to fight,
whom to help, and which kinds of ability it may use. `Hands` carries that out
for any kit, using the profiles `kit.py` read from the hero file: it walks
the route, aims (leading nothing, but arcing lobbed shots), and presses each
ability when its profile says the moment is right.

Deciding what to press is done a few times a second; turning and walking are
done every tick.
"""
import math
from dataclasses import dataclass

from ..kernel import vec
from . import sense

AIM_ERROR = 0.035       # radians of random aim error, re-rolled each time it decides
TURN_RATE = 7.0         # radians per second
ALL = frozenset({"attack", "engage", "escape", "defend", "heal", "buff", "barrier"})
BASIC = ("primary", "melee")    # the slots a hero attacks with when it is only poking
NO_ATTACK = frozenset({"escape", "defend", "heal", "buff"})


@dataclass
class Intent:
    """What a state wants done this moment."""
    spot: tuple = None          # (x, z) to be at. None: wherever the fight takes me
    leash: float = None         # how far from the spot fighting may pull me. None: no limit
    target: dict = None         # the enemy to fight. None: the nearest I can see
    friend: dict = None         # the friend to help first. None: whoever needs it most
    only_friend: bool = False   # help nobody but `friend`
    point: tuple = None         # a ground point (x, z) to put area abilities on, target or not
    allow: frozenset = ALL      # attack engage escape defend heal buff barrier, and area / stop
                                # (area, stop: attack only with abilities that cover ground / that stop)
    move: str = "fight"         # fight: keep my distance from the target
                                # go: walk to the spot, fighting on the way
                                # still: walk to the spot and stand there
                                # flee: run to the spot, not fighting
                                # charge: run straight at the target
    reach: float = None         # the distance to fight at. None: the kit's own
    commit: str = "pressure"    # how hard to attack. It limits attacking abilities only, never
                                # healing, defending or escaping.
                                #   poke: the basic attack, nothing that has a cooldown
                                #   pressure: cooldowns too, but not the ultimate. No kill is expected
                                #   all: everything, the ultimate included. Going for the kill


def category(p):
    """Which permission an ability needs."""
    if p.kind == "reload":
        return "reload"
    if p.kind == "hold_barrier":
        return "barrier"
    if p.kind in ("engage", "escape"):
        return p.kind
    if p.kind == "self_buff":
        return "defend" if p.defensive else "attack"
    if p.kind in ("ally_aim", "allies_near", "zone_ally"):
        return "heal" if p.heal else "buff"
    return "attack"


def permitted(p, allow, commit="all"):
    need = category(p)
    if need == "reload":
        return True
    if need not in ("attack", "engage"):
        return need in allow
    # an attacking ability: is it allowed at all, and is the state committed enough to spend it?
    asked = need == "attack" and (("area" in allow and p.area) or ("stop" in allow and p.stop))
    if need not in allow and not asked:
        return False
    if p.slot == "ultimate":
        return commit == "all"
    if commit == "poke":
        return p.slot in BASIC or asked     # what the state asked for by name is not held back
    return True


class Hands:
    def __init__(self, bot, rng):
        self.bot = bot
        self.rng = rng
        self.wait = rng.uniform(0.0, 0.2)       # until it next decides
        self.aim = None                         # entity id, or ("point", x, y, z)
        self.feet = False
        self.lob = None
        self.aim_off = (0.0, 0.0)
        self.hold = []
        self.tap = {}
        self.jump = 0
        self.mode = "hold"                      # hold | path | strafe | retreat
        self.goal = None
        self.path = []
        self.repath = 0.0
        self.strafe = 1.0
        self.strafe_t = 0.0
        self.stuck = 0.0
        self.last = None
        self.unstick = 0.0
        self.unstick_dir = (0.0, 0.0)
        self.intent = Intent()

    # ---------------------------------------------------------------- aiming
    def _angles(self, me, target_pos, feet, lob, gravity):
        e = sense.eye(me)
        p = target_pos
        yaw, pitch = vec.yaw_pitch_to(e, p)
        if lob:
            speed, gs = lob
            g = gravity * gs
            dx = math.hypot(p[0] - e[0], p[2] - e[2])
            dy = p[1] - e[1]
            if g > 0 and speed > 0 and dx > 0.5:
                v2 = speed * speed
                disc = v2 * v2 - g * (g * dx * dx + 2.0 * dy * v2)
                pitch = math.atan2(v2 - math.sqrt(disc), g * dx) if disc >= 0 else math.pi / 4
        return yaw, pitch

    @staticmethod
    def _where(target, feet):
        if isinstance(target, tuple):
            return target[1:]
        if feet:
            return (target["pos"][0], target["pos"][1] + 0.05, target["pos"][2])
        return sense.chest(target)

    # -------------------------------------------------------------- deciding
    def decide(self, interval):
        """A few times a second: pick the target, choose what to press, and choose how to move."""
        b, it, rng = self.bot, self.intent, self.rng
        v, me = b.v, b.me
        gravity = float((v.pack.ruleset_cfg.get("world") or {}).get("gravity", 18.0))
        enemies, friends = b.enemies, b.friends
        revealed = b.team in v.match.get("reveals", {})

        enemy = it.target if it.target is not None and sense.alive(it.target) else None
        if enemy is None:
            best = 1e9
            for h in enemies:
                score = b.dist(h) if (b.sees(h) or revealed) else b.dist(h) + 25.0
                if score < best:
                    enemy, best = h, score
        enemy_dist = b.dist(enemy) if enemy else 1e9
        enemy_vis = bool(enemy) and b.sees(enemy)
        in_combat = enemy_vis and enemy_dist < 30.0

        needy = it.friend if it.friend is not None and sense.alive(it.friend) else None
        if needy is not None and sense.health(needy) >= 0.98:
            needy = None
        if needy is None and not it.only_friend:
            needy = b.needy
        my_hp = b.hp
        point = None
        if it.point is not None:
            point = ("point", it.point[0], 0.05, it.point[1])
            point_dist = math.hypot(it.point[0] - me["pos"][0], it.point[1] - me["pos"][2])

        def want(p):
            """Should this ability be used now? Returns (use it, what to aim at)."""
            kind = p.kind
            if kind == "enemy_aim":
                if point is not None and p.area:
                    seen = v.k.los(sense.eye(me), point[1:]) or p.lob is not None
                    return (point_dist <= p.range and seen, point)
                return (enemy_vis and enemy_dist <= p.range, enemy)
            if kind == "ally_aim":
                if p.heal:
                    return (needy is not None and b.dist(needy) <= p.range, needy)
                ally = it.friend or (min(friends, key=b.dist) if friends else None)
                return (in_combat and ally is not None and b.dist(ally) <= p.range and b.sees(ally), ally)
            if kind == "either_aim":
                if needy is not None and b.dist(needy) <= p.range and "heal" in it.allow:
                    return (True, needy)
                if "attack" in it.allow or ("area" in it.allow and p.area) or ("stop" in it.allow and p.stop):
                    return (enemy_vis and enemy_dist <= p.range, enemy)
                return (False, None)
            if kind == "enemies_near":
                n = sum(1 for h in enemies if b.dist(h) <= p.radius * 0.85)
                return (n >= p.min, None)
            if kind == "allies_near":
                group = [h for h in friends if b.dist(h) <= p.radius * 0.9]
                if p.heal:
                    hurt = sum(1 for h in group if sense.health(h) < 0.75) + (my_hp < 0.75)
                    return (hurt >= p.min, None)
                return (in_combat and len(group) >= 1, None)
            if kind == "self_buff":
                if p.defensive:
                    return ((in_combat or b.attacker is not None) and my_hp < 0.65, None)
                return (in_combat and enemy_dist < 25.0, None)
            if kind == "escape":
                return (enemy_vis and enemy_dist < 6.0, None)
            if kind == "engage":
                return (enemy_vis and p.near < enemy_dist < p.far, enemy)
            if kind == "reload":
                pool = b.pool("ammo")
                if pool is None or pool[0] >= pool[1]:
                    return (False, None)
                return (pool[0] <= 0 or (pool[0] < pool[1] * 0.35 and not in_combat), None)
            if kind == "hold_barrier":
                pool = b.pool("barrier")
                return (in_combat and (pool is None or pool[0] > pool[1] * 0.15), None)
            if kind == "zone_self":
                if point is not None and p.area:
                    return (point_dist < 6.0, None)
                return (in_combat and enemy_dist < 20.0, None)
            if kind == "zone_ally":
                who = needy if needy is not None and b.dist(needy) <= p.range else None
                if who is None and my_hp < 0.6 and in_combat:
                    who = me
                return (who is not None, who)
            if kind == "wall":
                return (enemy_vis and 5.0 < enemy_dist < p.range + 5.0 and rng.random() < 0.3, enemy)
            return (False, None)

        aim, feet, lob = None, False, None
        hold, pressed = [], False
        busy = me["state"]["seq"] is not None
        yaw_now, pitch_now = me["input"]["yaw"], me["input"]["pitch"]
        for p in b.ready:
            if not permitted(p, it.allow, it.commit):
                continue
            use, target = want(p)
            if not use:
                continue
            if target is not None:
                key = target if isinstance(target, tuple) else target["id"]
                if aim is not None and aim != key:
                    continue                    # already turning toward something else
                if aim is None:
                    aim, feet, lob = key, p.feet, p.lob
                if key == me["id"]:
                    yaw, pitch = yaw_now, -1.2 if p.feet else pitch_now
                else:
                    yaw, pitch = self._angles(me, self._where(target, p.feet), p.feet, p.lob, gravity)
                off = abs(vec.angle_diff(yaw, yaw_now)) + abs(pitch - pitch_now)
                if off > p.cone + 0.05:
                    continue                    # not lined up yet: keep turning
            if p.trigger == "hold":
                hold.append(p.slot)
            elif not pressed and not busy:
                self.tap[p.slot] = max(3, int(p.draw / v.dt)) if p.draw else 3
                pressed = True
        fights = "attack" in it.allow or "area" in it.allow or "stop" in it.allow
        if aim is None and enemy is not None and fights and it.move != "flee":
            aim = enemy["id"]
        self.aim, self.feet, self.lob, self.hold = aim, feet, lob, hold
        self.aim_off = (rng.gauss(0.0, AIM_ERROR), rng.gauss(0.0, AIM_ERROR * 0.6))

        # ---- where to go
        here = (me["pos"][0], me["pos"][2])
        reach = it.reach if it.reach is not None else b.kit.reach
        goal, mode = None, "hold"
        spot_far = it.spot is not None and math.hypot(it.spot[0] - here[0], it.spot[1] - here[1])
        if it.move in ("go", "flee", "still"):
            if it.spot is not None and spot_far > (1.0 if it.move == "still" else 2.0):
                goal, mode = it.spot, "path"
            elif it.move == "go" and enemy_vis and fights:
                mode = "strafe"
        elif it.move == "charge":
            if enemy is not None:
                goal, mode = (enemy["pos"][0], enemy["pos"][2]), "path"
        else:                                   # fight
            if it.spot is not None and it.leash is not None and spot_far > it.leash:
                goal, mode = it.spot, "path"
            elif enemy is not None and fights:
                if not enemy_vis or enemy_dist > reach:
                    target_xz = (enemy["pos"][0], enemy["pos"][2])
                    held = it.spot is not None and it.leash is not None and math.hypot(
                        target_xz[0] - it.spot[0], target_xz[1] - it.spot[1]) > it.leash + reach
                    if held:                    # the target is beyond my leash: wait for it at the spot
                        if spot_far > 2.0:
                            goal, mode = it.spot, "path"
                        else:
                            mode = "strafe" if enemy_vis else "hold"
                    else:
                        goal, mode = target_xz, "path"
                elif reach > 6.0 and enemy_dist < reach * 0.45:
                    mode = "retreat"
                else:
                    mode = "strafe"
            elif it.spot is not None and spot_far > 2.0:
                goal, mode = it.spot, "path"
            elif needy is not None and (b.dist(needy) > 9.0 or not b.sees(needy)) and "heal" in it.allow:
                goal, mode = (needy["pos"][0], needy["pos"][2]), "path"
        self.mode = mode

        self.repath -= interval
        if mode == "path":
            old = self.goal
            if old is None or self.repath <= 0 or math.hypot(old[0] - goal[0], old[1] - goal[1]) > 3.0:
                self.goal = goal
                self.repath = 0.6
                self.path = list(v.k.path(here, goal)) or [goal]
            path = self.path
            while len(path) > 1 and math.hypot(path[0][0] - here[0], path[0][1] - here[1]) < 0.9:
                path.pop(0)
            for i in range(min(4, len(path)) - 1, 0, -1):       # skip to the furthest corner in a straight line
                if v.k.clear_line(here, path[i]):
                    del path[:i]
                    break
            if self.last is not None:
                moved = math.hypot(me["pos"][0] - self.last[0], me["pos"][2] - self.last[2])
                self.stuck = self.stuck + interval if moved < interval * 1.0 else 0.0
            if self.stuck > 0.6:                # walked into something: hop and sidestep
                self.stuck = 0.0
                self.jump = 3
                angle = rng.uniform(0.0, 2.0 * math.pi)
                self.unstick = 0.5
                self.unstick_dir = (math.cos(angle), math.sin(angle))
        else:
            self.goal = None
            self.stuck = 0.0
        self.last = me["pos"]
        self.strafe_t -= interval
        if self.strafe_t <= 0:
            self.strafe_t = rng.uniform(0.6, 1.8)
            self.strafe = rng.choice((-1.0, 1.0))
        if in_combat and rng.random() < 0.02:
            self.jump = 2

    # ------------------------------------------------------------ every tick
    def steer(self):
        """Turn toward what it is aiming at, walk, and press. Returns
        (move x, move z, yaw, pitch, buttons) as a player would send them."""
        b = self.bot
        v, me = b.v, b.me
        dt = v.dt
        gravity = float((v.pack.ruleset_cfg.get("world") or {}).get("gravity", 18.0))
        here = (me["pos"][0], me["pos"][2])
        move = (0.0, 0.0)
        if self.unstick > 0:
            self.unstick -= dt
            move = self.unstick_dir
        elif self.mode == "path" and self.path:
            dx, dz = self.path[0][0] - here[0], self.path[0][1] - here[1]
            n = math.hypot(dx, dz)
            if n > 0.05:
                move = (dx / n, dz / n)

        yaw_now, pitch_now = me["input"]["yaw"], me["input"]["pitch"]
        target = None
        if isinstance(self.aim, tuple):
            target = self.aim
        elif self.aim is not None:
            e = v.heroes.get(self.aim)
            target = e if e is not None and sense.alive(e) else None
        if target is not None and not (not isinstance(target, tuple) and target["id"] == me["id"]):
            yaw, pitch = self._angles(me, self._where(target, self.feet), self.feet, self.lob, gravity)
            yaw += self.aim_off[0]
            pitch += self.aim_off[1]
        elif target is not None:                # aiming at myself: look at my own feet
            yaw, pitch = yaw_now, -1.2 if self.feet else pitch_now
        elif move != (0.0, 0.0):
            yaw, pitch = math.atan2(move[0], move[1]), 0.0
        else:
            yaw, pitch = yaw_now, 0.0
        turn = TURN_RATE * dt
        yaw_now += vec.clamp(vec.angle_diff(yaw, yaw_now), -turn, turn)
        pitch_now = vec.clamp(pitch_now + vec.clamp(pitch - pitch_now, -turn, turn), -1.4, 1.4)

        s, c = math.sin(yaw_now), math.cos(yaw_now)
        if self.unstick <= 0:
            if self.mode == "strafe":
                move = (c * self.strafe, -s * self.strafe)
            elif self.mode == "retreat":
                move = (-s + c * self.strafe * 0.5, -c - s * self.strafe * 0.5)
        mx = move[0] * c - move[1] * s
        mz = move[0] * s + move[1] * c

        buttons = list(self.hold)
        for slot in list(self.tap):
            buttons.append(slot)
            self.tap[slot] -= 1
            if self.tap[slot] <= 0:
                del self.tap[slot]
        if self.jump > 0:
            self.jump -= 1
            buttons.append("jump")
        return mx, mz, yaw_now, pitch_now, buttons

    def rest(self):
        """Dead, or the round is not being played: press nothing."""
        self.hold, self.tap, self.mode, self.aim = [], {}, "hold", None
        me = self.bot.me
        return 0.0, 0.0, me["input"]["yaw"], me["input"]["pitch"], []
