//! Tuning: putting changed pack numbers into a match that is already running.
//!
//! A match reads almost everything from its pack as it goes, so swapping the
//! pack changes damage, cooldowns, ranges and rules at once. What a hero
//! copied from its definition when it was made (how fast it walks, how big
//! it is, how much health it can hold) is copied again here.
//!
//! Only numbers may differ. A match keeps places in the pack (hero 3,
//! ability 2 of it), so a pack with different heroes, abilities, deployables,
//! resources or a different map cannot be swapped in: `retune` says why, and
//! the caller starts a new match instead.
use std::sync::Arc;

use crate::bots;
use crate::defs::{HeroDef, Pack, ShapeDef};
use crate::ruleset;
use crate::world::World;

fn names<T>(items: &[T], name: impl Fn(&T) -> String) -> Vec<String> {
    items.iter().map(name).collect()
}

fn same_shape(old: &HeroDef, new: &HeroDef) -> Result<(), String> {
    let who = &old.id;
    if names(&old.abilities, |a| a.key.to_string()) != names(&new.abilities, |a| a.key.to_string()) {
        return Err(format!("{who}: its abilities are not the same ones"));
    }
    if names(&old.abilities, |a| format!("{:?}", a.slot)) != names(&new.abilities, |a| format!("{:?}", a.slot)) {
        return Err(format!("{who}: an ability moved to another slot"));
    }
    if names(&old.entities, |e| e.name.to_string()) != names(&new.entities, |e| e.name.to_string()) {
        return Err(format!("{who}: its deployables are not the same ones"));
    }
    if names(&old.resources, |(n, _)| n.to_string()) != names(&new.resources, |(n, _)| n.to_string()) {
        return Err(format!("{who}: its resources are not the same ones"));
    }
    if old.form != new.form || old.root != new.root || old.inactive != new.inactive {
        return Err(format!("{who}: its forms are not the same ones"));
    }
    Ok(())
}

/// Why this pack cannot replace the one a match is running on, if it cannot.
pub fn mismatch(old: &Pack, new: &Pack) -> Result<(), String> {
    if old.rules.tick_rate != new.rules.tick_rate {
        return Err("the tick rate changed".into());
    }
    if old.teams != new.teams || names(&old.heroes, |h| h.id.clone()) != names(&new.heroes, |h| h.id.clone()) {
        return Err("the heroes or teams in the build changed".into());
    }
    for (a, b) in old.heroes.iter().zip(&new.heroes) {
        same_shape(a, b)?;
    }
    if format!("{:?}", old.map) != format!("{:?}", new.map) {
        return Err("the map changed".into());
    }
    if names(&old.rules.resources, |(n, _)| n.clone()) != names(&new.rules.resources, |(n, _)| n.clone()) {
        return Err("the ruleset's resources are not the same ones".into());
    }
    if old.rules.mode != new.rules.mode {
        return Err("the game mode changed".into());
    }
    Ok(())
}

/// Carry on the match with this pack's numbers. Err: the reason a new match is needed.
pub fn retune(world: &mut World, pack: Arc<Pack>) -> Result<(), String> {
    mismatch(&world.pack, &pack)?;
    world.gravity = pack.rules.gravity;
    world.bot_profiles = Arc::new(pack.heroes.iter().map(bots::profiles).collect());
    for id in world.hero_ids() {
        let e = world.ent_mut(id).unwrap();
        let def = e.h().def;
        let hdef = &pack.heroes[def];
        // what the hero copied from the definition of the form it is in
        e.body = Some(ShapeDef::capsule(hdef.height, hdef.radius));
        e.hit_shapes = hdef.hit_shapes.clone();
        e.mass = hdef.mass;
        // its pools: the new size, keeping how full each one is
        let mut fresh = ruleset::init_resources(&pack.rules, &hdef.resources);
        ruleset::add_shared_pools(&pack.rules, &mut fresh);
        for (name, pool) in e.res.iter_mut() {
            if let Some((_, new)) = fresh.iter().find(|(n, _)| n == name) {
                if pool.max > 0.0 && new.max != pool.max {
                    pool.value = pool.value / pool.max * new.max;
                }
                pool.max = new.max;
                pool.start = new.start;
                pool.regen = new.regen;
                pool.regen_delay = new.regen_delay;
                pool.value = pool.value.min(pool.max);
            }
        }
        let h = e.h_mut();
        h.eye_height = hdef.eye_height;
        h.movement = hdef.movement.clone();
    }
    world.pack = pack;
    Ok(())
}
