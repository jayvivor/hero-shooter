"""The playbook: the vocabulary of states, and how each role and sub-role uses it.

This is the file to edit to change how bots play.

  STATES     every word of the vocabulary: when a bot is in it (`enter`,
             `stay`) and what it does there (`act`, which answers with an
             Intent for the hands).
  GENERIC    the tree every bot has.
  ROLES      what a tank, a damage hero and a healer change.
  SUBROLES   what each of the ten sub-roles changes, and where it stands.
  HEROES     what one hero changes. QUIRKS: what one player's style changes.

A layer lists, for a branch of the tree, the states that branch may be in, in
priority order: the first whose condition holds wins and the LAST is the
default. A state that is not listed is simply not part of that hero's play:
the vocabulary is shared, nobody uses all of it.

In a condition, `b` is the bot (brain.Bot): b.low, b.ahead, b.seen,
b.cooldowns_ready and so on.

Every order also says how hard to attack (`commit`, see hands.Intent): "poke"
is the basic attack only, "pressure" (what an order means when it does not
say) spends cooldowns but not the ultimate and expects no kill, and "all" is
going for the kill. Where a bot stands is always measured from where the two
teams are, never from the map: only Touch, Clump, Bunker and the Stall states
look at the objective.
"""
import math

from . import sense
from .brain import Layer, State
from .hands import ALL, NO_ATTACK, Intent

FIGHT = ALL
AREA = frozenset({"area", "defend", "escape", "barrier"})
HEAL = frozenset({"heal", "buff", "defend", "escape"})
SURVIVE = frozenset({"defend", "escape", "heal"})


def xz(e):
    return (e["pos"][0], e["pos"][2])


def objective(b):
    g = b.goal
    return (g[0], g[1]) if g is not None else None


def toward_enemy(b, spot, metres):
    """A point `metres` from `spot` toward the enemy's centre."""
    c = b.theirs.centre
    dx, dz = c[0] - spot[0], c[2] - spot[1]
    n = max((dx * dx + dz * dz) ** 0.5, 0.01)
    return b.v.walkable(spot[0] + dx / n * metres, spot[1] + dz / n * metres)


def area_ready(b):
    return b.has_ready(lambda p: p.area)


def stop_ready(b):
    return b.has_ready(lambda p: p.stop)


# ------------------------------------------------------------ the vocabulary
STATES = {}


def state(name, enter=None, stay=None, about=""):
    """Add a bottom-level state: the decorated function is what it does."""
    def add(act):
        STATES[name] = State(name=name, act=act, enter=enter, stay=stay, about=about)
        return act
    return add


def branch(name, children, enter=None, stay=None, about=""):
    STATES[name] = State(name=name, children=list(children), enter=enter, stay=stay, about=about)


# ---- spawn: dead, or walking back
@state("stage", about="walk to my waiting spot and wait there for the team")
def _(b):
    return Intent(spot=b.spot("wait"), move="go", commit="poke")


@state("touch", enter=lambda b: b.time_low and b.has_objective and not b.we_hold_objective,
       about="go straight to the objective to touch it at the last second")
def _(b):
    return Intent(spot=objective(b), move="go", commit="poke")


# ---- regroup: the fight is decided
@state("stabilize", about="fall back to the waiting spot, heal up, reload, wait for respawns")
def _(b):
    return Intent(spot=b.spot("wait"), move="go", commit="poke")


@state("suffocate",
       enter=lambda b: b.theirs.many_dead and not b.mine.many_dead
       and all(sense.health(h) >= b.th["full"] for h in b.mine.alive),
       stay=lambda b: b.theirs.many_dead and not b.mine.many_dead,
       about="push up toward the enemy spawn and hold them there")
def _(b):
    home = b.v.spawn(b.v.other(b.team))
    c = b.mine.centre
    dx, dz = c[0] - home[0], c[2] - home[2]
    n = max((dx * dx + dz * dz) ** 0.5, 0.01)
    return Intent(spot=b.v.walkable(home[0] + dx / n * 14.0, home[2] + dz / n * 14.0), leash=10.0)


@state("clump", enter=lambda b: b.time_low and b.has_objective and b.we_hold_objective,
       about="everyone stacks on the objective to hold it to the end")
def _(b):
    return Intent(spot=objective(b), leash=5.0, commit="all")


# ---- push: take their ground
@state("melt", about="keep steady damage on the target the team is shooting")
def _(b):
    return Intent(spot=b.spot("push"), leash=14.0, target=b.focus(), commit="all")


def prey(b):
    """The low enemy I am on: the one I picked, for as long as it is alive and still hurt."""
    e = b.v.heroes.get(b.memo.get("prey"))
    if e is None or not sense.alive(e) or sense.health(e) >= b.th["high"] or b.dist(e) > 35.0:
        b.memo.pop("prey", None)
        return None
    return e


def in_hand(b, e, slack=1.0):
    """Is it where I can hit it: in sight and within my reach?"""
    return b.sees(e) and b.dist(e) <= max(b.kit.reach, 4.0) * slack


@state("pounce",
       enter=lambda b: b.low_enemy is not None and (b.v.role(b.low_enemy) == "healer" or b.cooldowns_ready),
       stay=lambda b: prey(b) is not None and in_hand(b, prey(b), 1.3) and not b.cooldowns_spent,
       about="burst down a low enemy now, spending cooldowns")
def _(b):
    if prey(b) is None and b.low_enemy is not None:
        b.memo["prey"] = b.low_enemy["id"]
    return Intent(target=prey(b), commit="all")


@state("tom",
       enter=lambda b: prey(b) is not None and not in_hand(b, prey(b), 1.3) and not b.behind and not b.low,
       stay=lambda b: prey(b) is not None and not in_hand(b, prey(b), 0.8) and not b.behind and not b.low,
       about="chase a fleeing target, while following is safe")
def _(b):
    return Intent(target=prey(b), move="charge", commit="all")


@state("splash", enter=area_ready,
       about="aggressively direct damage at a part of the fight, usually a deployable")
def _(b):
    back = b.backliner()
    return Intent(spot=b.spot("push"), leash=14.0, target=back, point=xz(back) if back else None, commit="all")


def contested(b):
    """The enemy I went to move, for as long as it is alive and still where it was."""
    note = b.memo.get("contest")
    e = b.v.heroes.get(note[0]) if note else None
    if e is None or not sense.alive(e) or all(x["id"] != e["id"] for x in b.enemies):
        b.memo.pop("contest", None)
        return None
    left = math.hypot(e["pos"][0] - note[1][0], e["pos"][2] - note[1][1]) > 10.0 or not b.apart(e, 6.0)
    if left:                            # it gave the spot up, or went back to its team: done
        b.memo.pop("contest", None)
        return None
    return e


def uncontested(b, e):
    """Is no teammate already on their way to move this enemy? One is enough."""
    return not any(o.state == "contest" and (o.memo.get("contest") or (None,))[0] == e["id"]
                   for o in b.v.memory["bots"].values() if o.team == b.team and o.id != b.id)


@state("contest",
       enter=lambda b: b.mobile and b.high and b.role != "healer" and b.off_angle_enemy is not None
       and uncontested(b, b.off_angle_enemy),
       stay=lambda b: contested(b) is not None and not b.hurt and b.time_in_state < 12.0,
       about="go to an enemy on an off-angle and start a fight there, to make it leave: no kill expected")
def _(b):
    if contested(b) is None:
        e = b.off_angle_enemy
        if e is None:
            return None                 # it has already gone: think again
        b.memo["contest"] = (e["id"], xz(e))
    # get in its face: close enough that staying there is not worth it
    return Intent(target=contested(b), reach=min(b.kit.reach, 8.0), commit="pressure")


# ---- playmaking: taking a chance before the team is ahead
# A bot adds up the signs that a play is on. If they come to its nerve (a
# threshold, 1.0 unless a layer says otherwise) it commits: it enters Push
# early, in Gamble, and its teammates enter Push to back it. Change the
# weights here, or a bot's nerve in its layer, to make bots bolder or safer.
CUES = {
    # about the enemy it would go for
    "out_of_position": 0.4,     # none of its own team within 7 m
    "unhealable": 0.2,          # none of its healers can see it, or it has none left
    "stopped": 0.5,             # it is stunned, asleep, frozen or rooted
    "hurt": 0.3,                # it is under 55% health
    "is_tank": -0.4,            # a tank is a poor thing to gamble on
    # about the moment
    "healers_busy": 0.4,        # one of their healers is low: they are healing each other, not the team
    "barrier_down": 0.3,        # a barrier of theirs is nearly gone
    "ult_ready": 0.3,           # I have my ultimate
    "edge": 0.2,                # we are already a little ahead
}
STOPPED = ("stunned", "asleep", "frozen", "rooted")
GAMBLE_REST = 8.0               # seconds after one gamble before it will take another


def opening(b):
    """The best chance to make a play right now: (enemy, score, [the cues that
    held]), or None when the signs do not come to this bot's nerve. Only a
    healthy bot that is not behind, and not a healer, takes chances."""
    def find():
        if b.behind or not b.high or b.role == "healer" or not b.seen:
            return None
        if b.v.now - b.memo.get("gambled", -1e9) < GAMBLE_REST:
            return None
        moment = []
        healers = b.theirs.healers
        if any(sense.health(h) < b.th["low"] for h in healers):
            moment.append("healers_busy")
        for e in b.enemies:
            pool = e["state"].get("res", {}).get("barrier")
            if pool and pool["max"] > 0 and pool["value"] <= pool["max"] * 0.15:
                moment.append("barrier_down")
                break
        if any(p.slot == "ultimate" for p in b.ready):
            moment.append("ult_ready")
        if b.advantage >= 0.4:
            moment.append("edge")
        strike = b.kit.reach + (14.0 if b.mobile else 6.0)      # how far away a play can start
        best = None
        for e in b.seen:
            if b.dist(e) > strike:
                continue
            cues = list(moment)
            if b.apart(e, 7.0):
                cues.append("out_of_position")
            if not any(h["id"] != e["id"] and b.v.sees(h, e) for h in healers):
                cues.append("unhealable")
            if any(s in e["state"]["statuses"] for s in STOPPED):
                cues.append("stopped")
            if sense.health(e) < 0.55:
                cues.append("hurt")
            if b.v.role(e) == "tank":
                cues.append("is_tank")
            score = sum(CUES[c] for c in cues)
            if best is None or score > best[1]:
                best = (e, score, cues)
        return best if best is not None and best[1] >= b.th["nerve"] - 1e-9 else None
    return b._memo("opening", find)


def gamble_on(b):
    """The enemy my play is on, while it lives and I can still know where it is."""
    note = b.memo.get("gamble")
    e = b.v.heroes.get(note[0]) if note else None
    if e is None or not sense.alive(e) or all(x["id"] != e["id"] for x in b.enemies):
        return None
    return e


def gamble_holds(b):
    """A play lasts until it works, I am low, or it has plainly not worked:
    7 seconds, or 12 if the target is under half health by then."""
    if b.memo.get("gamble_at") != b.since:      # decided, but its hands have not started yet
        return opening(b) is not None
    e = gamble_on(b)
    if e is None or b.low or b.dist(e) > 30.0:
        return False
    return b.time_in_state < (12.0 if sense.health(e) < 0.5 else 7.0)


def play_called(b):
    """Is a teammate near me making a play, or has one just used an ultimate? Time to back it."""
    if b.behind or b.low:
        return False
    note = b.recent("friend_ult", 3.0)
    f = b.v.heroes.get(note[1]) if note else None
    if f is not None and f["id"] != b.id and sense.alive(f) and b.dist(f) < 30.0:
        return True
    return any(o.state == "gamble" and o.team == b.team and o.id != b.id and b.dist(b.v.heroes[o.id]) < 30.0
               for o in b.v.memory["bots"].values())


@state("gamble", enter=lambda b: opening(b) is not None, stay=gamble_holds,
       about="take a chance: commit on an opening before the team is ahead")
def _(b):
    if b.memo.get("gamble_at") != b.since:      # just decided: remember whom, and why
        found = opening(b)
        if found is None:
            return None                 # the moment passed before it began: think again
        e, score, cues = found
        b.memo["gamble_at"] = b.since
        b.memo["gamble"] = (e["id"], tuple(cues), round(score, 2))
        b.plays.append((b.v.now, e["id"], tuple(cues)))
    b.memo["gambled"] = b.v.now
    e = gamble_on(b)
    if e is None:
        return None                     # it is dead or gone: think again
    return Intent(target=e, commit="all")


@state("enable", enter=lambda b: b.committed_friend is not None,
       about="back a teammate who has committed")
def _(b):
    f = b.committed_friend
    other = b.v.memory["bots"].get(f["id"]) if f else None
    target = other.hands.intent.target if other is not None and other.hands is not None else None
    return Intent(spot=xz(f) if f else None, leash=9.0, target=target, friend=f, commit="all")


# ---- hold: keep our ground
@state("chip", about="do projectile damage without necessarily chasing a kill")
def _(b):
    return Intent(spot=b.spot("hold"), leash=6.0, commit="poke")


@state("snipe", about="pick off fragile targets from long range")
def _(b):
    return Intent(spot=b.spot("hold"), leash=3.0, target=b.fragile(), reach=60.0)


@state("zone", enter=area_ready,
       about="direct damage at an area of the map, with or without targets in it")
def _(b):
    # the ground the enemy has to cross to reach us: just ahead of their front
    return Intent(spot=b.spot("hold"), leash=6.0, point=b.place("front_line", "them"), allow=ALL | {"area"},
                  commit="poke")


@state("anchor", about="hold at the distance that best defends against projectiles")
def _(b):
    return Intent(spot=b.spot("hold"), leash=4.0, target=b.focus())


@state("brawl", about="fight within melee distance of the enemy front line")
def _(b):
    front = min(b.enemies, key=lambda e: sense.dist(e["pos"], b.mine.centre)) if b.enemies else None
    return Intent(spot=b.spot("hold"), leash=10.0, target=front)


@state("bunker", about="area control as a tank: defend one specific area of the map")
def _(b):
    here = objective(b) or b.spot("hold")
    return Intent(spot=here, leash=5.0, point=toward_enemy(b, here, 7.0), allow=ALL | {"area"})


@state("harass", about="jump on their backline, spend cooldowns, get out")
def _(b):
    return Intent(target=b.backliner(), move="fight", commit="all")


@state("disable", enter=lambda b: b.committing_enemy is not None and stop_ready(b),
       about="stop an enemy who is committing onto us")
def _(b):
    return Intent(target=b.committing_enemy, allow=ALL | {"stop"})


@state("shelter", enter=lambda b: b.hurt and bool(b.mine.healers) and b.role != "healer",
       stay=lambda b: not b.high and bool(b.mine.healers) and b.time_in_state < 10.0,
       about="stand behind cover and wait to be healed, giving up no space")
def _(b):
    return Intent(spot=b.cover(), move="still", allow=NO_ATTACK | {"barrier"})


@state("healbot", about="heal whoever is most hurt, nothing else")
def _(b):
    f = b.needy
    stand = b.spot("hold") if f is None or b.dist(f) < 12.0 else xz(f)
    return Intent(spot=stand, move="go", friend=f, allow=HEAL)


@state("pocket",
       enter=lambda b: any(sense.health(f) < b.th["low"] for f in b.friends),
       about="put everything into keeping one friend alive")
def _(b):
    if not b.friends:
        return None
    f = min(b.friends, key=sense.health)
    return Intent(spot=xz(f), leash=9.0, friend=f, only_friend=True, allow=HEAL)


@state("pattycake",
       enter=lambda b: b.other_healer is not None and sense.health(b.other_healer) < b.th["low"],
       stay=lambda b: b.other_healer is not None and not (sense.health(b.other_healer) >= b.th["high"] and b.high),
       about="two healers healing each other")
def _(b):
    f = b.other_healer
    if f is None:
        return None
    return Intent(spot=xz(f), leash=7.0, friend=f, only_friend=True, allow=HEAL)


# ---- pull: give ground, least first
@state("concede", about="give up just as much space as is needed to keep fighting")
def _(b):
    note = b.memo.get("concede")
    if not note or b.v.now - note[0] > 4.0:       # step back again every few seconds while still here
        me, c = b.me["pos"], b.theirs.centre
        dx, dz = me[0] - c[0], me[2] - c[2]
        n = max((dx * dx + dz * dz) ** 0.5, 0.01)
        note = (b.v.now, b.v.walkable(me[0] + dx / n * 6.0, me[2] + dz / n * 6.0))
        b.memo["concede"] = note
    return Intent(spot=note[1], leash=4.0)


@state("reposition", about="go to the spot my sub-role names for this situation")
def _(b):
    situation = "retreat" if b.was("pull") else "push" if b.was("push") else "hold"
    return Intent(spot=b.spot(situation), move="go", commit="poke")


@state("replenish", enter=lambda b: b.low and bool(b.mine.healers) and b.role != "healer",
       stay=lambda b: not b.high and bool(b.mine.healers),
       about="go looking for my healers: a form of retreat")
def _(b):
    healer = min(b.mine.healers, key=b.dist) if b.mine.healers else None
    return Intent(spot=xz(healer) if healer else b.spot("retreat"), move="go", commit="poke")


@state("kite", about="back away while shooting whoever follows")
def _(b):
    return Intent(spot=b.spot("retreat"), move="go", target=b.attacker)


@state("scurry", enter=lambda b: b.on_my_own and b.chased and not b.high,
       about="run away until the chaser cannot see me")
def _(b):
    return Intent(spot=b.hiding_place(), move="flee", allow=frozenset({"escape", "defend"}))


@state("scavenge", enter=lambda b: b.on_my_own and not b.high,
       stay=lambda b: b.on_my_own and not b.recovered and not b.chased,
       about="go to a health pack when I am on my own and trying not to stagger")
def _(b):
    return Intent(spot=b.place("health_pack", "us"), move="go", allow=NO_ATTACK)


@state("feed",
       enter=lambda b: b.alone and b.hp < 0.25 and sum(1 for e in b.seen if b.dist(e) < 10.0) >= 2
       and b.time_in_state > 3.0,
       about="die on purpose, quickly, to respawn with the team")
def _(b):
    return Intent(move="charge", allow=frozenset())


@state("peel", enter=lambda b: b.dived_friend is not None,
       stay=lambda b: b.dived_friend is not None or b.time_in_state < 1.5,
       about="turn back and get an attacker off a friend")
def _(b):
    if b.dived_friend is None:
        return None                     # nobody to peel for any more: think again
    friend, attacker = b.dived_friend
    return Intent(spot=xz(friend), leash=8.0, target=attacker, allow=ALL | {"stop"})


@state("jerry", about="survive for as long as possible, on the point if there is one: not trying for kills")
def _(b):
    here = objective(b) if b.time_low else None
    if here is None:
        return Intent(spot=b.spot("retreat"), move="go", allow=SURVIVE)
    return Intent(spot=here, leash=4.0, allow=SURVIVE)


# ---- stall: keep the objective contested
@state("aggrostall", about="stall by attacking the most vulnerable enemy on the point")
def _(b):
    return Intent(spot=objective(b), leash=5.0, target=b.weakest_on_objective(), commit="all")


# ------------------------------------------------------------- the branches
def fight_reached_me(b):
    return b.attacker is not None or any(b.dist(e) < 16.0 for e in b.seen)


branch("root", ["spawn", "regroup", "fight"])
branch("spawn", ["touch", "stage"],
       enter=lambda b: not b.alive,
       stay=lambda b: not b.alive or not (b.in_position("wait") or fight_reached_me(b) or b.time_in_state > 20.0),
       about="dead, or walking back")
branch("regroup", ["clump", "suffocate", "stabilize"],
       enter=lambda b: b.mine.many_dead or b.theirs.many_dead,
       about="the fight is decided, either way")
branch("fight", ["stall", "pull", "push", "hold"], about="with the team")
branch("stall", ["jerry", "aggrostall"],
       enter=lambda b: b.time_low and b.has_objective and not b.we_hold_objective,
       about="keep the objective contested")


def must_pull(b):
    """I am low, or we lost a tank, a healer or many while they are all healthy."""
    if b.low:
        return True
    lost = (b.mine.had_tank and not b.mine.tanks) or (b.mine.has_healers and not b.mine.healers) or b.mine.many_dead
    return lost and all(sense.health(e) >= b.th["high"] for e in b.theirs.alive) and bool(b.theirs.alive)


branch("pull", ["feed", "scurry", "scavenge", "replenish", "reposition", "concede"],
       enter=must_pull, stay=lambda b: (not b.recovered) or b.behind,
       about="get out of danger")
def early_push(b):
    """Push before we are ahead: I see an opening (if taking chances is part of my play), or a teammate called one."""
    return ("gamble" in b.states["push"].children and opening(b) is not None) or play_called(b)


branch("push", ["pounce", "gamble", "tom", "enable", "splash", "reposition", "melt"],
       enter=lambda b: b.ahead or early_push(b),
       stay=lambda b: b.advantage >= b.th["ahead"] * 0.5 or (b.was("gamble") and gamble_holds(b)) or play_called(b),
       about="take their ground")
branch("hold", ["disable", "shelter", "reposition", "chip"], about="keep our ground")

# reposition as the generic layer uses it: only when well away from the spot
STATES["reposition"] = STATES["reposition"].but(
    enter=lambda b: b.away_from(b.spot("retreat" if b.was("pull") else "push" if b.was("push") else "hold"), 12.0)
    and not b.seen,
    stay=lambda b: not b.in_position("retreat" if b.was("pull") else "push" if b.was("push") else "hold")
    and not b.seen)
STATES["jerry"] = STATES["jerry"].but(
    enter=lambda b: b.role == "healer" or (b.low and b.cooldowns_spent))

GENERIC = Layer(
    name="generic",
    states=STATES,
    places={"push": ("midline", "us"), "hold": ("midline", "us"),
            "retreat": ("backline", "us"), "wait": ("backline", "us")},
)

# ---------------------------------------------------------------- the roles
ROLES = {
    # attack, hold if outmatched, retreat if low. Gives ground in the smallest step that works.
    "tank": Layer(
        name="tank",
        branches={
            # Contest is for a tank that can get there: the state itself asks for a leap or a dash
            "hold": ["peel", "disable", "shelter", "contest", "reposition", "anchor"],
            "push": ["pounce", "gamble", "contest", "reposition", "melt"],
            "pull": ["scurry", "scavenge", "replenish", "concede"],
        },
        states={
            # a tank does not pull because a teammate died: only when low itself, or when behind
            "pull": STATES["pull"].but(enter=lambda b: b.low or b.behind,
                                       stay=lambda b: (b.low and not b.recovered) or b.behind),
        },
    ),
    # attack, retreat if outmatched; in a duel, fight if it is fair and leave if it is not
    "dps": Layer(
        name="damage",
        branches={
            "hold": ["pounce", "tom", "disable", "shelter", "zone", "reposition", "chip"],
            "pull": ["feed", "scurry", "scavenge", "replenish", "kite"],
        },
        states={
            "pull": STATES["pull"].but(
                enter=lambda b: must_pull(b) or (
                    b.attacker is not None and len([e for e in b.seen if b.dist(e) < 9.0]) == 1
                    and b.hp < sense.health(b.attacker) - 0.15)),
            # a damage hero mends only once nobody is following
            "replenish": STATES["replenish"].but(
                enter=lambda b: b.low and bool(b.mine.healers) and not b.chased),
        },
    ),
    # healbot; attack if an enemy is low; back to healing once things are stable
    "healer": Layer(
        name="healer",
        branches={
            "hold": ["pattycake", "pocket", "reposition", "healbot"],
            "push": ["pattycake", "pocket", "pounce", "enable"],
            "pull": ["jerry"],
            "stall": ["jerry"],
        },
        states={
            # a healer leaves when it is low, alone, or has an attacker on top of it
            "pull": STATES["pull"].but(
                enter=lambda b: b.low or b.alone or (b.attacker is not None and b.dist(b.attacker) < 10.0),
                stay=lambda b: b.alone or (b.attacker is not None and b.dist(b.attacker) < 12.0) or
                (b.low and not b.recovered)),
            "pounce": STATES["pounce"].but(
                enter=lambda b: b.low_enemy is not None and all(sense.health(f) >= b.th["high"] for f in b.friends),
                stay=lambda b: b.low_enemy is not None and all(sense.health(f) >= b.th["low"] for f in b.friends)),
            "enable": STATES["enable"].but(
                enter=None,
                act=lambda b: Intent(spot=b.spot("push"), leash=8.0, friend=b.needy, allow=HEAL | {"attack"})),
            "jerry": STATES["jerry"].but(enter=None),
        },
    ),
}

# ------------------------------------------------------------ the sub-roles
def _dive_out(b):
    """Back out to our backline after a dive."""
    return Intent(spot=b.spot("retreat"), move="go", target=b.attacker, commit="poke")


SUBROLES = {
    "shield_tank": Layer(
        name="shield tank",
        places={"push": ("front_line", "them"), "hold": ("front_line", "us"),
                "retreat": ("midline", "us"), "wait": ("midline", "us")},
        states={
            # its barrier is its health bar for the team: it shelters when the barrier runs down
            "shelter": STATES["shelter"].but(
                enter=lambda b: (b.pool("barrier") or (1, 1))[0] <= (b.pool("barrier") or (1, 1))[1] * 0.15
                or (b.hurt and bool(b.mine.healers)),
                stay=lambda b: ((b.pool("barrier") or (1, 1))[0] < (b.pool("barrier") or (1, 1))[1] * 0.6
                                or (not b.high and bool(b.mine.healers))) and b.time_in_state < 10.0,
                act=lambda b: Intent(spot=b.cover(), move="still", allow=NO_ATTACK)),
        },
    ),
    "brawl_tank": Layer(
        name="brawl tank",
        thresholds={"nerve": 0.8},
        places={"push": ("backline", "them"), "hold": ("front_line", "them"),
                "retreat": ("midline", "us"), "wait": ("midline", "us")},
        branches={
            "hold": ["pounce", "peel", "contest", "brawl"],
            "push": ["splash", "pounce", "gamble", "contest", "tom"],
            "pull": ["scurry", "scavenge", "replenish", "concede"],
        },
        states={
            "pull": STATES["pull"].but(enter=lambda b: b.low, stay=lambda b: not b.recovered),
            # when ahead it runs through to their backline
            "tom": STATES["tom"].but(enter=None,
                                     act=lambda b: Intent(target=b.backliner(), move="fight", commit="all")),
        },
    ),
    # in and out: driven by its cooldowns more than by who is ahead
    "dive_tank": Layer(
        name="dive tank",
        thresholds={"nerve": 0.8},
        places={"push": ("backline", "them"), "hold": ("backline", "them"),
                "retreat": ("backline", "us"), "wait": ("flank", "them")},
        branches={
            "fight": ["stall", "hold"],
            "hold": ["peel", "pounce", "gamble", "contest", "harass", "lurk", "scurry", "back_out"],
        },
        states={
            "lurk": State("lurk", act=lambda b: Intent(spot=b.spot("wait"), move="go", commit="poke"),
                          enter=lambda b: b.cooldowns_ready and b.high and not b.in_position("wait")
                          and not any(b.dist(e) < 14.0 for e in b.seen),
                          about="wait on their flank"),
            "harass": STATES["harass"].but(
                enter=lambda b: b.cooldowns_ready and b.high,
                stay=lambda b: not b.cooldowns_spent and not b.low),
            "pounce": STATES["pounce"].but(
                enter=lambda b: b.was("harass") and b.low_enemy is not None and b.dist(b.low_enemy) < 10.0),
            "peel": STATES["peel"].but(enter=lambda b: b.dived_friend is not None and not b.was("harass")
                                       and b.dist(b.dived_friend[0]) < 20.0),
            "scurry": STATES["scurry"].but(enter=lambda b: b.low and b.chased),
            "back_out": State("back_out", act=_dive_out, about="back out to our backline"),
        },
    ),
    "denial_tank": Layer(
        name="denial tank",
        places={"push": ("off_angle", "them"), "hold": ("off_angle", "us"),
                "retreat": ("midline", "us"), "wait": ("off_angle", "us")},
        branches={
            "hold": ["disable", "shelter", "bunker"],
            "push": ["reposition", "splash", "melt"],
            "pull": ["scurry", "scavenge", "replenish", "concede"],
        },
    ),
    # the assassin: burst, then hide. It heals from packs, not healers
    "flank_dps": Layer(
        name="flank damage",
        thresholds={"nerve": 0.7},
        places={"push": ("backline", "them"), "hold": ("backline", "them"),
                "retreat": ("health_pack", "us"), "wait": ("flank", "them")},
        branches={
            "fight": ["stall", "hold"],
            "hold": ["tom", "pounce", "gamble", "contest", "scurry", "scavenge", "lurk"],
        },
        states={
            "lurk": State("lurk", act=lambda b: Intent(spot=b.spot("wait"), move="go", commit="poke"),
                          about="wait on their flank, unseen"),
            "pounce": STATES["pounce"].but(
                enter=lambda b: b.cooldowns_ready and b.high and b.backliner() is not None and (
                    b.low_enemy is not None
                    or all(sense.dist(b.backliner()["pos"], o["pos"]) > 7.0
                           for o in b.theirs.alive if o["id"] != b.backliner()["id"])
                    or b.in_position("wait")),
                # it stays on its target until it is hurt itself, or has nothing left and the target is not dying
                stay=lambda b: not b.hurt and bool(b.enemies) and not (
                    b.cooldowns_spent and b.low_enemy is None and b.time_in_state > 3.0),
                act=lambda b: Intent(target=b.low_enemy or b.backliner(), commit="all")),
            "scurry": STATES["scurry"].but(
                enter=lambda b: (b.cooldowns_spent or b.hurt) and b.chased,
                stay=lambda b: b.chased and not b.recovered),
            "scavenge": STATES["scavenge"].but(
                enter=lambda b: b.hurt or (b.cooldowns_spent and not b.high),
                stay=lambda b: not b.recovered,
                act=lambda b: Intent(spot=b.spot("retreat"), move="go", allow=NO_ATTACK)),
        },
    ),
    # the rifleman: the plain damage cycle
    "midrange_dps": Layer(
        name="midrange damage",
        places={"push": ("midline", "us"), "hold": ("midline", "us"),
                "retreat": ("backline", "us"), "wait": ("backline", "us")},
    ),
    # never walks forward: pushing changes whom it shoots, not where it stands
    "sniper_dps": Layer(
        name="sniper damage",
        places={"push": ("off_angle", "us"), "hold": ("off_angle", "us"),
                "retreat": ("backline", "us"), "wait": ("off_angle", "us")},
        branches={
            "hold": ["pounce", "reposition", "snipe"],
            "push": ["pounce", "reposition", "snipe"],
            "pull": ["kite"],
        },
        states={
            "pull": STATES["pull"].but(
                enter=lambda b: b.low or any(b.dist(e) < 8.0 for e in b.seen),
                stay=lambda b: any(b.dist(e) < 12.0 for e in b.seen) or (b.low and not b.recovered)),
            "pounce": STATES["pounce"].but(enter=lambda b: b.low_enemy is not None,
                                           stay=lambda b: b.low_enemy is not None,
                                           act=lambda b: Intent(spot=b.spot("hold"), leash=3.0,
                                                                target=b.low_enemy, reach=60.0, commit="all")),
            "reposition": STATES["reposition"].but(
                enter=lambda b: b.away_from(b.spot("hold"), 6.0) and not b.seen,
                stay=lambda b: not b.in_position("hold")),
        },
    ),
    "flight_dps": Layer(
        name="flight damage",
        places={"push": ("midline", "us"), "hold": ("backline", "us"),
                "retreat": ("flank", "us"), "wait": ("backline", "us")},
        branches={
            "hold": ["zone", "reposition", "chip"],
            "push": ["reposition", "splash", "melt"],
            "pull": ["replenish", "reposition"],
        },
    ),
    # never attacks; when it pulls it goes all the way home
    "main_healer": Layer(
        name="main healer",
        places={"push": ("midline", "us"), "hold": ("backline", "us"),
                "retreat": ("spawn", "us"), "wait": ("backline", "us")},
        branches={"push": ["pattycake", "pocket", "enable"]},
        states={
            "enable": STATES["enable"].but(
                enter=None, act=lambda b: Intent(spot=b.spot("push"), move="go", friend=b.needy, allow=HEAL)),
        },
    ),
    # heals when someone needs it and shoots when nobody does
    "hybrid_healer": Layer(
        name="hybrid healer",
        places={"push": ("midline", "us"), "hold": ("midline", "us"),
                "retreat": ("backline", "us"), "wait": ("backline", "us")},
        branches={
            "hold": ["pattycake", "pocket", "healbot", "pounce", "chip"],
            "push": ["pattycake", "pocket", "healbot", "pounce", "melt"],
            "pull": ["jerry", "kite"],
        },
        states={
            # it fights back: it pulls only when low or alone, not because it is being shot at
            "pull": STATES["pull"].but(enter=lambda b: b.low or b.alone,
                                       stay=lambda b: b.alone or not b.recovered),
            "healbot": STATES["healbot"].but(enter=lambda b: b.needy is not None),
            "pounce": STATES["pounce"].but(enter=lambda b: b.low_enemy is not None,
                                           stay=lambda b: b.low_enemy is not None),
            "jerry": STATES["jerry"].but(enter=lambda b: b.alone),
        },
    ),
}

# A hero whose kit the guess in kit.py reads wrongly: hero id -> sub-role.
SUBROLE_OF = {
    "wizard": "midrange_dps",       # it can cast Fly, but it is not an airborne hero
    "warlock": "midrange_dps",
}

# The hero layer and the quirk layer. Nothing is written for either yet.
#   HEROES["bolt"] = Layer(name="bolt", states={...})
#   QUIRKS["patient"] = Layer(name="patient", thresholds={"low": 0.5})
#   QUIRKS["bold"] = Layer(name="bold", thresholds={"nerve": 0.6})      # takes chances on weaker signs
HEROES = {}
QUIRKS = {}


def layers_for(hero_id, role, subrole, quirks=()):
    """The cascade for one bot, weakest first: generic, role, sub-role, hero, quirk."""
    out = [GENERIC]
    if role in ROLES:
        out.append(ROLES[role])
    if subrole in SUBROLES:
        out.append(SUBROLES[subrole])
    if hero_id in HEROES:
        out.append(HEROES[hero_id])
    out.extend(QUIRKS[q] for q in quirks)
    return out
