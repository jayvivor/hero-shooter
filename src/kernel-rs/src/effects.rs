//! Turning the effect lists in a hero file into Effect requests.
use crate::conditions::{holds, mark_of};
use crate::contracts::{submit, Effect, Hit, Outcome};
use crate::defs::*;
use crate::ruleset::{self, Ctx};
use crate::vecm::{self, pymax, V3};
use crate::world::{Entity, Event, Kind, World};

const HELPFUL_STATUSES: [&str; 6] = ["regenerating", "damage_boost", "damage_resist", "invulnerable", "hasted", "unstoppable"];

/// How entity a sees entity b, as a side bit: SELF, ALLIES, ENEMIES, or 0 for neutral.
pub fn relation(a: &Entity, b: &Entity) -> u8 {
    if a.id == b.id {
        return SELF;
    }
    match (a.team, b.team) {
        (Some(x), Some(y)) => {
            if x == y {
                ALLIES
            } else if a.kind == Kind::Hero && a.h().statuses.iter().any(|(n, s)| &**n == "charmed" && s.source == b.id) {
                ALLIES // a charmed hero treats the one who charmed it as a friend
            } else {
                ENEMIES
            }
        }
        _ => 0,
    }
}

/// May an action by `instigator` that affects `sides` touch `target`?
pub fn accepts(_world: &World, instigator: &Entity, target: &Entity, sides: u8) -> bool {
    if !ruleset::is_alive(target) {
        return false;
    }
    let rel = relation(instigator, target);
    if rel == 0 {
        return false;
    }
    if sides & ALL == 0 && sides & rel == 0 {
        return false;
    }
    if let Some(allowed) = target.hittable_by {
        if allowed & ALL == 0 && allowed & rel == 0 {
            return false;
        }
    }
    true
}

/// The effect list for a hit, allowing a split by side.
pub fn pick_on_hit(lists: &HitLists, rel: u8) -> &[EffectDef] {
    if let Some(l) = &lists.on_hit {
        return l;
    }
    let side = if rel == ENEMIES { &lists.on_hit_enemy } else { &lists.on_hit_ally };
    side.as_deref().unwrap_or(&[])
}

/// Rough guess at whether an effect list helps its target (used for colours
/// in the view and for bot decisions, never for rules).
pub fn is_helpful<'a>(effects: impl IntoIterator<Item = &'a EffectDef>) -> bool {
    for e in effects {
        match &e.body {
            EffectBody::Resource { resource, delta } if &**resource == "health" && *delta > 0.0 => return true,
            EffectBody::Status { status, remove, .. } if HELPFUL_STATUSES.contains(&&**status) && !*remove => return true,
            _ => {}
        }
    }
    false
}

/// Where a hero looking this way could stand: the ground under the point it
/// aims at, kept `room` back from whatever the aim runs into.
pub fn aim_spot(world: &World, hero: &Entity, max_range: f64, room: f64) -> V3 {
    let o = hero.eye();
    let d = vecm::forward(hero.yaw, hero.pitch);
    let t = match world.raycast_solids(o, d, max_range) {
        None => max_range,
        Some((t, _)) => pymax(t - room, 0.0),
    };
    let p = vecm::add(o, vecm::scale(d, t));
    [p[0], world.ground_below(p), p[2]]
}

/// Request each effect in the list. `target` is the default target; an
/// effect can redirect itself with `to: self | owner | attached | attacker |
/// mark`, and can carry a `when:` condition. `scale` multiplies damage (and
/// health changes too, with `scale_all`).
#[allow(clippy::too_many_arguments)]
pub fn apply_effects(
    world: &mut World,
    ctx: &Ctx,
    effects: &[EffectDef],
    target: Option<u32>,
    hit: Option<Hit>,
    scale: f64,
    origin: Option<V3>,
    scale_all: bool,
) -> Vec<Outcome> {
    let mut results = Vec::with_capacity(effects.len());
    // the prototype holds on to the target object, so its last position stays
    // readable even after an earlier effect in the list has removed it
    let mut target_pos = target.and_then(|t| world.ent(t)).map(|t| t.pos);
    for def in effects {
        if !def.when.is_empty() && !holds(world, ctx.hero, target, &def.when) {
            continue;
        }
        let mut tid = target;
        match def.to {
            To::Attacker => {
                tid = match &ctx.event {
                    Some(Event::Parried { attacker, .. }) => Some(*attacker),
                    _ => None,
                }
            }
            To::Mark => tid = if world.entities.contains_key(&ctx.hero) { mark_of(world, ctx.hero) } else { None },
            To::Self_ => tid = Some(ctx.hero),
            To::Owner => {
                tid = Some(match world.ent(ctx.source).and_then(|s| s.owner).filter(|o| *o != 0) {
                    Some(o) => o,
                    None => ctx.hero,
                })
            }
            To::Attached => tid = world.ent(ctx.source).and_then(|s| s.attached_to),
            To::Target => {}
        }
        let Some(tid) = tid.filter(|t| world.entities.contains_key(t)) else { continue };
        let mut eff = Effect::new(def.kind, ctx.source, ctx.hero, tid, ctx.ability.clone(), def.tags.clone(), def.body.clone());
        eff.hit = hit.clone();
        match &mut eff.body {
            EffectBody::Damage { amount } => *amount *= scale,
            EffectBody::Resource { delta, .. } if scale_all => *delta *= scale,
            EffectBody::Move(mv) => {
                if mv.point_aim {
                    // a teleport to where the hero is looking
                    if let Some(hero) = world.ent(ctx.hero) {
                        let room = world.entities[&tid].body.as_ref().and_then(|b| b.radius).unwrap_or(0.4) + 0.1;
                        mv.to_point = Some(aim_spot(world, hero, mv.range.unwrap_or(12.0), room));
                    }
                }
                if let Some(o) = origin {
                    eff.origin = Some(o);
                } else if let Some(src) = world.ent(ctx.source) {
                    eff.origin = Some(src.pos);
                }
                if let Some(hero) = world.ent(ctx.hero) {
                    eff.aim = Some(vecm::forward(hero.yaw, hero.pitch));
                    eff.instigator_pos = Some(hero.pos);
                }
                if let Some(t) = target {
                    if let Some(e) = world.ent(t) {
                        target_pos = Some(e.pos);
                    }
                    eff.hit_pos = target_pos;
                }
            }
            _ => {}
        }
        results.push(submit(world, eff));
    }
    results
}
