"""The interop contract: shapes every pack shares and no pack may change.

Heroes request, the ruleset decides. A hero never changes a resource, applies
a status or moves another entity directly. It builds an Effect and submits
it, and the effect travels the same six steps every time:

  1. an ability creates it
  2. the source's statuses can change it
  3. the ruleset can change or cancel it
  4. the target's statuses can change it
  5. the ruleset applies it
  6. an "effect_applied" event reports what actually happened

The shapes are pinned here. What they mean is up to the ruleset.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# The closed list of effect types. "custom" carries a free payload and is
# ignored by packs that do not know it.
EFFECT_TYPES = ("damage", "resource", "move", "status", "deploy", "perception", "kit", "custom")

# Pinned fields per type (everything else in Effect.data is free):
#   damage      amount
#   resource    resource, delta
#   move        kind (push | pull | teleport), plus direction/speed/lift or toward/stop_distance
#   status      status, duration, strength   (or status, remove)
#   deploy      entity, at
#   perception  reveal | hide, audience, duration
#   kit         grant | remove | transform
#   custom      name

SIDES = ("enemies", "allies", "self", "all")

# Events the standard library raises (provisional list):
#   ability_used     hero, ability, slot
#   effect_applied   type, source, instigator, target, ability, tags, amount, blocked, ...
#   defeated         target, instigator, ability
#   respawned        hero
#   landed           hero
#   entity_spawned   id, def_key, owner
#   entity_removed   id, def_key, pos
#   entity_destroyed id, by
#   round_started / round_over (winner, scores)
#   ray, burst       cosmetic: what the view needs to draw a shot or an explosion


@dataclass
class Hit:
    """Which shape was hit, and where."""
    target: int
    shape: str | None = None
    tags: tuple = ()
    point: tuple = (0.0, 0.0, 0.0)
    distance: float = 0.0


@dataclass
class Effect:
    """The envelope every effect travels in."""
    type: str                 # one of EFFECT_TYPES
    source: int               # the entity that delivered it (a hero, a bullet, a zone)
    instigator: int           # the hero who gets the credit
    target: int
    ability: str | None = None
    tags: set = field(default_factory=set)
    hit: Hit | None = None
    data: dict = field(default_factory=dict)
    cancelled: bool = False
    reason: str = ""

    def cancel(self, reason):
        self.cancelled = True
        self.reason = reason


def submit(world, effect):
    """Send an effect down the six-step path. Returns the result dict."""
    ruleset = world.ruleset
    ruleset.source_modify(world, effect)                 # step 2
    if not effect.cancelled:
        ruleset.review(world, effect)                    # step 3
    if not effect.cancelled:
        ruleset.target_modify(world, effect)             # step 4
    if effect.cancelled:
        result = {"blocked": True, "amount": 0.0, "reason": effect.reason}
    else:
        result = ruleset.apply(world, effect) or {}      # step 5
    world.emit(                                          # step 6
        "effect_applied",
        type=effect.type,
        source=effect.source,
        instigator=effect.instigator,
        target=effect.target,
        ability=effect.ability,
        tags=sorted(effect.tags),
        shape=effect.hit.shape if effect.hit else None,
        resource=effect.data.get("resource"),
        status=effect.data.get("status"),
        amount=result.get("amount", 0.0),
        blocked=result.get("blocked", False),
        crit=result.get("crit", False),
        defeated=result.get("defeated", False),
    )
    return result
