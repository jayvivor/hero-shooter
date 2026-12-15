//! Riding: one hero carried by another.
//!
//! A rider goes wherever its carrier goes and does not move itself. It still
//! aims, still uses its abilities, and is still hit on its own shapes. It
//! gets off by jumping, when its time is up, or when either of the two is
//! defeated or changes sides. A hero cannot ride a rider, and a hero that is
//! being ridden cannot ride.
use crate::defs::{Name, Slot};
use crate::forms;
use crate::ruleset;
use crate::vecm::{self, pymax, V3};
use crate::world::{Event, Kind, Ride, Status, World};

/// Upward speed of the hop off a carrier, metres per second.
const HOP: f64 = 5.0;

/// The heroes riding this one.
pub fn riders_of(world: &World, carrier: u32) -> impl Iterator<Item = u32> + '_ {
    world.heroes().filter(move |h| h.h().riding.as_ref().is_some_and(|r| r.carrier == carrier)).map(|h| h.id)
}

/// `rider` climbs onto `carrier`. False if it cannot.
pub fn mount(world: &mut World, rider: u32, carrier: u32, offset: V3, hold: &[(Name, f64)], duration: Option<f64>) -> bool {
    let ok = match (world.ent(rider), world.ent(carrier)) {
        (Some(r), Some(c)) if rider != carrier && r.kind == Kind::Hero && c.kind == Kind::Hero => {
            ruleset::is_alive(r)
                && ruleset::is_alive(c)
                && r.team == c.team
                && r.h().riding.is_none()
                && c.h().riding.is_none()
                && r.h().driven_by.is_none()
                && c.h().driven_by.is_none()
        }
        _ => false,
    };
    if !ok || riders_of(world, rider).next().is_some() {
        return false;
    }
    let e = world.ent_mut(rider).unwrap();
    e.vel = [0.0, 0.0, 0.0];
    let h = e.h_mut();
    h.riding = Some(Ride { carrier, offset, hold: hold.to_vec(), time: duration });
    h.forced = None;
    h.jump_held = true; // a jump already held down is not a request to get off
    world.emit(Event::Mounted { hero: rider, carrier });
    place(world, rider);
    true
}

/// `rider` gets off. With `hop` it jumps clear; without, it just drops.
pub fn dismount(world: &mut World, rider: u32, hop: bool) -> bool {
    let Some(ride) = world.ent_mut(rider).and_then(|e| e.hero.as_mut()).and_then(|h| h.riding.take()) else { return false };
    let carried = world.ent(ride.carrier).map(|c| c.vel).unwrap_or([0.0, 0.0, 0.0]);
    let e = world.ent_mut(rider).unwrap();
    e.vel = [carried[0], if hop { HOP } else { 0.0 }, carried[2]];
    e.h_mut().grounded = false;
    world.emit(Event::Dismounted { hero: rider, carrier: ride.carrier });
    true
}

/// Before heroes move: riders whose ride is over get off.
pub fn tick(world: &mut World, dt: f64) {
    for id in world.hero_ids() {
        let Some(ride) = world.entities[&id].h().riding.clone() else { continue };
        let rider = &world.entities[&id];
        let carrier_ok = world.ent(ride.carrier).is_some_and(|c| ruleset::is_alive(c) && c.team == rider.team && c.h().riding.is_none());
        if !ruleset::is_alive(rider) || !carrier_ok {
            dismount(world, id, false);
            continue;
        }
        let jump = forms::input_of(world, rider).has(Slot::Jump);
        let h = world.ent_mut(id).unwrap().h_mut();
        let pressed = jump && !h.jump_held;
        h.jump_held = jump;
        let over = match h.riding.as_mut().and_then(|r| r.time.as_mut()) {
            Some(t) => {
                *t -= dt;
                *t <= 0.0
            }
            None => false,
        };
        if pressed || over {
            dismount(world, id, pressed);
        }
    }
}

/// Put a rider where its carrier is, and keep up the statuses the ride holds.
fn place(world: &mut World, id: u32) {
    let Some(ride) = world.entities[&id].h().riding.clone() else { return };
    let Some((pos, yaw, vel, grounded)) = world.ent(ride.carrier).map(|c| (c.pos, c.yaw, c.vel, c.h().grounded)) else { return };
    let e = world.ent_mut(id).unwrap();
    e.pos = vecm::local_to_world(pos, yaw, ride.offset);
    e.vel = vel;
    let h = e.h_mut();
    h.grounded = grounded;
    h.forced = None;
    for (sname, strength) in &ride.hold {
        match h.statuses.iter_mut().find(|(n, _)| n == sname) {
            Some((_, cur)) => {
                cur.time = pymax(cur.time, 0.1);
                cur.strength = pymax(cur.strength, *strength);
            }
            None => h.statuses.push((sname.clone(), Status { time: 0.1, strength: *strength, tick: 0.0, source: id, ability: None })),
        }
    }
}

/// After heroes have moved: every rider goes to its carrier.
pub fn follow(world: &mut World) {
    for id in world.hero_ids() {
        if world.entities[&id].h().riding.is_some() {
            place(world, id);
        }
    }
}
