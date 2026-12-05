//! Things heroes create: projectiles, zones, barriers, walls.
//!
//! Each is an ordinary entity built from the `entities` block of a hero file.
//! This module creates them and runs their behaviour each tick.
use crate::abilities::{aim_point, run_steps};
use crate::contracts::Hit;
use crate::defs::*;
use crate::effects::{accepts, apply_effects, pick_on_hit, relation};
use crate::physics;
use crate::ruleset::{self, Ctx};
use crate::shapes;
use crate::vecm::{self, pymax};
use crate::world::{Entity, Event, Kind, ThingState, World};

fn thing_ctx(e: &Entity) -> Ctx {
    Ctx { hero: e.owner.unwrap_or(0), source: e.id, ability: e.t().ability.clone(), pos: Some(e.pos), event: None }
}

/// The first entity of this kind that the hero owns, if any.
pub fn find_owned(world: &World, hero: u32, entity: usize) -> Option<u32> {
    let key = (world.entities[&hero].h().def, entity);
    world.entities.values().find(|e| e.thing.as_ref().is_some_and(|t| t.def == key) && e.owner == Some(hero)).map(|e| e.id)
}

/// Create an entity for a `deploy` step or effect.
pub fn deploy(world: &mut World, ctx: &Ctx, body: &DeployDef, target: Option<u32>) -> Option<u32> {
    let pack = world.pack.clone();
    let owner = world.ent(ctx.hero)?;
    let owner_id = owner.id;
    let hdef_index = owner.h().def;
    let hdef = &pack.heroes[hdef_index];
    let edef = &hdef.entities[body.entity];
    let key = (hdef_index, body.entity);
    let held = body.while_held;
    let mut mine: Vec<u32> = world
        .entities
        .values()
        .filter(|e| e.thing.as_ref().is_some_and(|t| t.def == key) && e.owner == Some(owner_id))
        .map(|e| e.id)
        .collect();
    if held && !mine.is_empty() {
        return Some(mine[0]);
    }
    if let Some(limit) = edef.limit.filter(|l| *l != 0) {
        while mine.len() as i64 >= limit {
            let oldest = mine.remove(0);
            end_entity(world, oldest, false);
        }
    }

    let owner = &world.entities[&owner_id];
    let src = world.ent(ctx.source);
    let mut yaw = owner.yaw;
    let mut vel = [0.0, 0.0, 0.0];
    let is_static = edef.motion == Motion::Static;
    let target_ent = target.and_then(|t| world.ent(t));
    let mut pos = match (body.at.unwrap_or(Place::Muzzle), target_ent) {
        (Place::Muzzle, _) => {
            let d = vecm::forward(owner.yaw, owner.pitch);
            let eye = owner.eye();
            // do not start on the far side of a wall
            let along = match world.raycast_solids(eye, d, 0.6) {
                None => 0.6,
                Some((blocked, _)) => pymax(blocked - 0.15, 0.0),
            };
            vel = vecm::scale(d, edef.speed.unwrap_or(0.0));
            vecm::add(eye, vecm::scale(d, along))
        }
        (Place::Self_, _) => owner.pos,
        (Place::AimPoint, _) => aim_point(world, owner, body.range.unwrap_or(20.0)),
        (Place::GroundAtAim, _) => {
            let p = aim_point(world, owner, body.range.unwrap_or(20.0));
            [p[0], world.ground_below(p), p[2]]
        }
        (Place::Target, Some(t)) => t.pos,
        _ => {
            // here: where the source entity ended
            let p = ctx.pos.unwrap_or(match src {
                Some(s) => s.pos,
                None => owner.pos,
            });
            if let Some(s) = src {
                if s.id != owner_id {
                    yaw = s.yaw;
                }
            }
            if is_static {
                [p[0], world.ground_below([p[0], p[1] + 0.3, p[2]]), p[2]]
            } else {
                p
            }
        }
    };

    let attached_to = match edef.attached_to.as_deref() {
        Some("owner") => Some(owner_id),
        Some("target") => target_ent.map(|t| t.id),
        _ => None,
    };
    let offset = edef.offset;
    if let (Some(off), None) = (offset, attached_to) {
        pos = vecm::local_to_world(pos, yaw, off);
    }
    let team = owner.team;
    let held_slot = if held {
        let ability = ctx.ability.as_deref().and_then(|a| hdef.ability_index(a)).expect("a held entity is deployed by an ability");
        Some(hdef.abilities[ability].slot)
    } else {
        None
    };
    let res = if edef.resources.is_empty() { Vec::new() } else { ruleset::init_resources(&pack.rules, &edef.resources) };
    let state = ThingState {
        def: key,
        ability: ctx.ability.clone(),
        inside: Vec::new(),
        timer: 0.0,
        tick_timer: 0.0,
        hit: Vec::new(),
        age: 0.0,
        held_slot,
        absorbs_into: edef.absorbs_into.clone(),
    };
    let id = world.spawn(Kind::Thing, |e| {
        e.name = edef.name.clone();
        e.owner = Some(owner_id);
        e.team = team;
        e.pos = pos;
        e.yaw = yaw;
        e.attached_to = attached_to;
        e.offset = offset;
        e.body = edef.body_shape.clone();
        e.hit_shapes = edef.hit_shapes.clone();
        e.solid = edef.solid;
        e.solid_to = edef.solid_to;
        e.sensor = edef.sensor.clone();
        e.hittable_by = edef.hittable_by;
        e.motion = edef.motion;
        e.vel = vel;
        e.gravity_scale = edef.gravity_scale.unwrap_or(1.0);
        e.drag = edef.drag;
        e.bounce = edef.bounce;
        e.on_contact = edef.on_contact.clone();
        e.lifetime = edef.lifetime;
        e.res = res;
        e.thing = Some(Box::new(state));
    });
    world.emit(Event::EntitySpawned { id, def: key, owner: owner_id });
    Some(id)
}

/// Remove an entity, optionally running its `on_end` steps where it was.
pub fn end_entity(world: &mut World, id: u32, run_on_end: bool) {
    let Some(e) = world.remove(id) else { return };
    if run_on_end {
        let pack = world.pack.clone();
        let (h, t) = e.t().def;
        if let Some(steps) = &pack.heroes[h].entities[t].on_end {
            if !steps.is_empty() {
                run_steps(world, &thing_ctx(&e), steps);
            }
        }
    }
}

pub fn things_system(world: &mut World) {
    let pack = world.pack.clone();
    let dt = world.dt;
    for id in world.thing_ids() {
        let Some(e) = world.ent_mut(id) else { continue }; // removed earlier this tick
        let (h, t) = e.t().def;
        let edef = &pack.heroes[h].entities[t];
        let owner_id = e.owner.unwrap_or(0);
        e.t_mut().age += dt;
        if let Some(parent_id) = e.attached_to {
            let parent = world.ent(parent_id).filter(|p| ruleset::is_alive(p)).map(|p| (p.pos, p.yaw));
            let Some((ppos, pyaw)) = parent else {
                end_entity(world, id, false);
                continue;
            };
            let e = world.ent_mut(id).unwrap();
            e.yaw = pyaw;
            e.pos = match e.offset {
                Some(off) => vecm::local_to_world(ppos, pyaw, off),
                None => ppos,
            };
        }
        let e = &world.entities[&id];
        if let Some(slot) = e.t().held_slot {
            let pool = e.t().absorbs_into.as_ref();
            let keep = world.ent(owner_id).is_some_and(|owner| {
                ruleset::is_alive(owner)
                    && ruleset::can_act(owner)
                    && owner.h().input.has(slot)
                    && !pool.is_some_and(|p| ruleset::resource(owner, p) <= 0.0)
            });
            if !keep {
                end_entity(world, id, false);
                continue;
            }
        }
        let e = world.ent_mut(id).unwrap();
        if let Some(left) = e.lifetime.as_mut() {
            *left -= dt;
            if *left <= 0.0 {
                end_entity(world, id, true);
                continue;
            }
        }
        if e.motion == Motion::Ballistic && step_projectile(world, id, edef, owner_id) {
            continue;
        }
        let Some(e) = world.ent(id) else { continue };
        if e.sensor.is_some() {
            step_sensor(world, id, edef, owner_id);
        }
        if let Some(tick) = &edef.on_tick {
            let Some(e) = world.ent_mut(id) else { continue };
            let every = tick.every.expect("on_tick needs `every`");
            let st = e.t_mut();
            st.tick_timer += dt;
            if st.tick_timer >= every {
                st.tick_timer -= every;
                let target = match e.attached_to {
                    Some(a) => world.ent(a).map(|x| x.id),
                    None => world.ent(owner_id).map(|x| x.id),
                };
                let ctx = thing_ctx(&world.entities[&id]);
                apply_effects(world, &ctx, &tick.effects, target, None, 1.0, None);
            }
        }
    }
}

/// Move a ballistic entity one tick. Returns true if it ended.
fn step_projectile(world: &mut World, id: u32, edef: &EntityDef, owner_id: u32) -> bool {
    let gravity = world.gravity;
    let dt = world.dt;
    let (mv, p0, body_r, mode, ctx) = {
        let e = world.ent_mut(id).unwrap();
        let mv = physics::integrate_ballistic(gravity, e, dt);
        let body_r = e.body.as_ref().and_then(|b| b.radius).unwrap_or(0.1);
        let mode = e.on_contact.clone();
        (mv, e.pos, body_r, mode, thing_ctx(e))
    };
    let length = vecm::length(mv);
    if length < 1e-9 {
        return false;
    }
    let d = [mv[0] / length, mv[1] / length, mv[2] / length];
    let world_hit = world.raycast_solids(p0, d, length + body_r);
    let contact = world_hit.map(|(t, _)| pymax(t - body_r, 0.0));
    let reach = contact.unwrap_or(length);
    let attack = edef.attack_shape.as_ref();
    let mode = mode.as_deref().unwrap_or("destroy");

    if attack.is_some() || mode == "destroy" {
        // with an attack shape it hits what it affects; without one it still
        // goes off when it runs into an enemy
        let radius = match attack {
            Some(a) => a.radius.unwrap_or(body_r),
            None => body_r,
        };
        let sides = edef.affects.unwrap_or(ENEMIES);
        let already = world.entities[&id].t().hit.clone();
        let hits = world.query_hits(p0, d, reach, radius, &|w: &World, t: &Entity| {
            t.id != id && !already.contains(&t.id) && accepts(w, &w.entities[&owner_id], t, sides)
        });
        for (t_hit, tid, shape_name, tags) in hits {
            let point = vecm::add(p0, vecm::scale(d, t_hit));
            if attack.is_some() {
                let (rel, kind) = match world.ent(tid) {
                    Some(target) => (relation(&world.entities[&owner_id], target), target.kind),
                    None => continue,
                };
                let hit = Hit { target: tid, shape: Some(shape_name), tags, point, distance: t_hit };
                apply_effects(world, &ctx, pick_on_hit(&edef.hits, rel), Some(tid), Some(hit), 1.0, Some(point));
                if edef.after_hit.as_deref().unwrap_or("destroy") != "destroy" && kind == Kind::Hero {
                    // pierces heroes, stops at objects
                    if let Some(e) = world.ent_mut(id) {
                        e.t_mut().hit.push(tid);
                    }
                    continue;
                }
            }
            if let Some(e) = world.ent_mut(id) {
                e.pos = point;
            }
            end_entity(world, id, true);
            return true;
        }
    }

    let Some(e) = world.ent_mut(id) else { return true };
    if let (Some(contact), Some((_, normal))) = (contact, world_hit) {
        let e = world.ent_mut(id).unwrap();
        e.pos = vecm::add(p0, vecm::scale(d, contact));
        if mode == "destroy" {
            end_entity(world, id, true);
            return true;
        }
        if mode == "bounce" {
            let v = physics::reflect(e.vel, normal, e.bounce);
            e.pos = vecm::add(e.pos, vecm::scale(normal, 0.02));
            if vecm::length(v) < 1.0 {
                e.vel = [0.0, 0.0, 0.0];
                e.motion = Motion::Static;
            } else {
                e.vel = v;
            }
            return false;
        }
        e.vel = [0.0, 0.0, 0.0]; // stop or stick
        e.motion = Motion::Static;
        return false;
    }
    e.pos = vecm::add(p0, mv);
    false
}

/// A shape that notices who is inside it.
fn step_sensor(world: &mut World, id: u32, edef: &EntityDef, owner_id: u32) {
    let dt = world.dt;
    let (shape, prev, ctx) = {
        let e = &world.entities[&id];
        let sd = e.sensor.as_ref().unwrap();
        (shapes::make(sd, e.pos, e.yaw, None, sd.kind != ShapeKind::Sphere), e.t().inside.clone(), thing_ctx(e))
    };
    let inside = world.query_overlaps(&shape, &|_w: &World, t: &Entity| t.id != id && t.team.is_some() && ruleset::is_alive(t));
    let run = |world: &mut World, fx: &SensorFx, tid: u32| {
        let Some(t) = world.ent(tid) else { return };
        let Some(owner) = world.ent(owner_id) else { return };
        if !accepts(world, owner, t, fx.affects) {
            return;
        }
        let hit = Hit { target: tid, shape: None, tags: Vec::new(), point: t.pos, distance: 0.0 };
        let origin = world.ent(id).map(|e| e.pos).unwrap_or(ctx.pos.unwrap());
        apply_effects(world, &ctx, &fx.effects, Some(tid), Some(hit), 1.0, Some(origin));
    };
    if let Some(enter) = &edef.on_enter {
        for tid in &inside {
            if !prev.contains(tid) {
                run(world, enter, *tid);
            }
        }
    }
    if let Some(during) = &edef.while_inside {
        let every = during.every.expect("while_inside needs `every`");
        let fire = match world.ent_mut(id) {
            Some(e) => {
                let st = e.t_mut();
                st.timer += dt;
                if st.timer >= every {
                    st.timer -= every;
                    true
                } else {
                    false
                }
            }
            None => false,
        };
        if fire {
            for tid in &inside {
                run(world, during, *tid);
            }
        }
    }
    if let Some(e) = world.ent_mut(id) {
        let mut ids = inside.clone();
        ids.sort();
        e.t_mut().inside = ids;
    }
}
