//! The interop contract: shapes every pack shares and no pack may change.
//!
//! Heroes request, the ruleset decides. A hero never changes a resource,
//! applies a status or moves another entity directly. It builds an Effect and
//! submits it, and the effect travels the same six steps every time:
//!
//!   1. an ability creates it
//!   2. the source's statuses can change it
//!   3. the ruleset can change or cancel it
//!   4. the target's statuses can change it
//!   5. the ruleset applies it
//!   6. an "effect_applied" event reports what actually happened
use crate::defs::{EffectBody, EffectKind, Name};
use crate::ruleset;
use crate::vecm::V3;
use crate::world::{Event, World};

/// Which shape was hit, and where.
#[derive(Clone, Debug)]
pub struct Hit {
    pub target: u32,
    pub shape: Option<Name>,
    pub tags: Vec<Name>,
    pub point: V3,
    pub distance: f64,
}

/// The envelope every effect travels in.
#[derive(Clone, Debug)]
pub struct Effect {
    pub kind: EffectKind,
    /// The entity that delivered it (a hero, a bullet, a zone).
    pub source: u32,
    /// The hero who gets the credit.
    pub instigator: u32,
    pub target: u32,
    pub ability: Option<Name>,
    pub tags: Vec<Name>,
    pub hit: Option<Hit>,
    pub body: EffectBody,
    pub crit: bool,
    // what a move effect is told about where it came from
    pub origin: Option<V3>,
    pub aim: Option<V3>,
    pub instigator_pos: Option<V3>,
    pub hit_pos: Option<V3>,
    pub cancelled: bool,
    pub reason: &'static str,
}

impl Effect {
    pub fn new(kind: EffectKind, source: u32, instigator: u32, target: u32, ability: Option<Name>, tags: Vec<Name>, body: EffectBody) -> Effect {
        Effect {
            kind,
            source,
            instigator,
            target,
            ability,
            tags,
            hit: None,
            body,
            crit: false,
            origin: None,
            aim: None,
            instigator_pos: None,
            hit_pos: None,
            cancelled: false,
            reason: "",
        }
    }

    pub fn cancel(&mut self, reason: &'static str) {
        self.cancelled = true;
        self.reason = reason;
    }

    pub fn has_tag(&self, tag: &str) -> bool {
        self.tags.iter().any(|t| &**t == tag)
    }
}

/// What actually happened to an effect.
#[derive(Clone, Debug, Default)]
pub struct Outcome {
    pub amount: f64,
    pub blocked: bool,
    pub crit: bool,
    pub defeated: bool,
}

impl Outcome {
    pub fn amount(amount: f64) -> Outcome {
        Outcome { amount, ..Default::default() }
    }

    pub fn blocked() -> Outcome {
        Outcome { blocked: true, ..Default::default() }
    }
}

/// Send an effect down the six-step path.
pub fn submit(world: &mut World, mut effect: Effect) -> Outcome {
    ruleset::source_modify(world, &mut effect); // step 2
    if !effect.cancelled {
        ruleset::review(world, &mut effect); // step 3
    }
    if !effect.cancelled {
        ruleset::target_modify(world, &mut effect); // step 4
    }
    let result = if effect.cancelled { Outcome::blocked() } else { ruleset::apply(world, &effect) }; // step 5
    let mut tags = effect.tags.clone();
    tags.sort();
    tags.dedup();
    let (resource, status) = match &effect.body {
        EffectBody::Resource { resource, .. } => (Some(resource.clone()), None),
        EffectBody::Status { status, .. } => (None, Some(status.clone())),
        _ => (None, None),
    };
    world.emit(Event::EffectApplied {
        // step 6
        kind: effect.kind,
        source: effect.source,
        instigator: effect.instigator,
        target: effect.target,
        ability: effect.ability.clone(),
        tags,
        shape: effect.hit.as_ref().and_then(|h| h.shape.clone()),
        resource,
        status,
        amount: result.amount,
        blocked: result.blocked,
        crit: result.crit,
        defeated: result.defeated,
    });
    result
}
