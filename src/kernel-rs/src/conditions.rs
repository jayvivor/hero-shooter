//! Conditions: the `when:` on an `if` step, on an effect, or on a loadout.
//!
//! A condition is a list of questions, and every one has to be true. Each is
//! asked about the hero doing the thing and, where there is one, the target
//! it is being done to. What each question means is written out in
//! `heroshooter/stdlib/conditions.py`; this is the same list.
use crate::defs::Cond;
use crate::ruleset;
use crate::vecm::{self, hypot, V3};
use crate::world::{Entity, Kind, World};

/// Radians of pitch that count as looking down.
const LOOK_DOWN: f64 = -0.7;
/// Radians per second that count as turning.
const TURN_RATE: f64 = 5.0;
/// Metres per second that count as moving.
const MOVING: f64 = 0.5;
/// A hero sees what is within 60 degrees of where it faces.
const VIEW_COS: f64 = 0.5;

pub fn chest(e: &Entity) -> V3 {
    [e.pos[0], e.pos[1] + 1.0, e.pos[2]]
}

/// The living hero that carries this hero's mark, if any.
pub fn mark_of(world: &World, hero: u32) -> Option<u32> {
    world.heroes().find(|h| h.alive_flag() && marked_by(h, hero)).map(|h| h.id)
}

fn marked_by(e: &Entity, hero: u32) -> bool {
    e.hero.as_ref().is_some_and(|h| h.statuses.iter().any(|(n, s)| &**n == "marked" && s.source == hero))
}

/// Is `other` in front of `viewer`, with nothing solid between them?
pub fn sees(world: &World, viewer: &Entity, other: &Entity) -> bool {
    let (dx, dz) = (other.pos[0] - viewer.pos[0], other.pos[2] - viewer.pos[2]);
    let d = hypot(dx, dz);
    if d > 1e-6 {
        let f = vecm::forward(viewer.yaw, 0.0);
        if (dx * f[0] + dz * f[2]) / d < VIEW_COS {
            return false;
        }
    }
    world.los(viewer.eye(), chest(other))
}

/// The other heroes on a hero's team.
fn allies<'a>(world: &'a World, me: &'a Entity) -> impl Iterator<Item = &'a Entity> {
    world.heroes().filter(move |h| h.id != me.id && h.team == me.team)
}

/// Is this entity the hero with this id (whatever form it is in)?
fn is_hero(world: &World, e: &Entity, id: &str) -> bool {
    world.pack.heroes[e.h().base_def].id == id
}

/// True if every line of `when` is true (an empty one always is).
pub fn holds(world: &World, hero: u32, target: Option<u32>, when: &[Cond]) -> bool {
    if when.is_empty() {
        return true;
    }
    let Some(me) = world.ent(hero) else { return false };
    let target = target.and_then(|t| world.ent(t));
    for cond in when {
        let ok = match cond {
            Cond::Form(want) => world.hero_def(me).form.as_deref().unwrap_or("base") == &**want,
            Cond::SelfHas(s) => ruleset::has_status(me, s),
            Cond::SelfLacks(s) => !ruleset::has_status(me, s),
            Cond::TargetHas(s) => target.is_some_and(|t| ruleset::has_status(t, s)),
            Cond::TargetLacks(s) => !target.is_some_and(|t| ruleset::has_status(t, s)),
            Cond::SelfHealthBelow(x) => ruleset::fraction(me, "health") < *x,
            Cond::SelfHealthFull(want) => (ruleset::fraction(me, "health") >= 1.0) == *want,
            Cond::TargetHealthBelow(x) => target.is_some_and(|t| ruleset::fraction(t, "health") < *x),
            Cond::CooldownsReady(want) => me.h().ab.iter().all(|a| a.cd <= 0.0) == *want,
            Cond::ResourceAtLeast(list) => list.iter().all(|(name, amount)| ruleset::resource(me, name) >= *amount),
            Cond::Airborne(want) => !me.h().grounded == *want,
            Cond::LookingDown(want) => (me.pitch <= LOOK_DOWN) == *want,
            Cond::Turning(want) => (me.h().turn_rate.abs() >= TURN_RATE) == *want,
            Cond::TargetMoving(want) => target.is_some_and(|t| (hypot(t.vel[0], t.vel[2]) > MOVING) == *want),
            Cond::TargetSeesMe(want) => target.is_some_and(|t| t.kind == Kind::Hero && sees(world, t, me)) == *want,
            Cond::HasMark(want) => mark_of(world, hero).is_some() == *want,
            Cond::LosToMark(want) => {
                let seen = mark_of(world, hero).and_then(|m| world.ent(m)).is_some_and(|m| world.los(me.eye(), chest(m)));
                seen == *want
            }
            Cond::TargetIsMark(want) => target.is_some_and(|t| marked_by(t, hero)) == *want,
            Cond::AllyOnTeam(ids) => ids.iter().all(|want| allies(world, me).any(|a| is_hero(world, a, want))),
            Cond::AllyNear { hero: who, range } => allies(world, me).any(|a| {
                a.alive_flag() && who.as_ref().is_none_or(|w| is_hero(world, a, w)) && vecm::dist(a.pos, me.pos) <= *range
            }),
            Cond::Riding(want) => me.h().riding.is_some() == *want,
            Cond::Carrying(want) => ruleset::riders_of(world, hero).next().is_some() == *want,
        };
        if !ok {
            return false;
        }
    }
    true
}
