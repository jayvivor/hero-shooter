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
use crate::vecm::{self, hypot, pymax, pymin, V3};
use crate::world::{Entity, Event, Kind, ThingState, World};

fn thing_ctx(e: &Entity) -> Ctx {
    // thrown by a charged ability: it hits as hard as it was drawn
    let scale = e.t().scale.unwrap_or(1.0);
    Ctx { hero: e.owner.unwrap_or(0), source: e.id, ability: e.t().ability.clone(), pos: Some(e.pos), event: None, scale, speed: 1.0 }
}

/// The first entity of this kind that the hero owns, if any.
pub fn find_owned(world: &World, hero: u32, entity: usize) -> Option<u32> {
    let key = (world.hero_def(&world.entities[&hero]).root, entity);
    world.entities.values().find(|e| e.thing.as_ref().is_some_and(|t| t.def == key) && e.owner == Some(hero)).map(|e| e.id)
}

/// Create an entity for a `deploy` step or effect. With a `grid` it lays out
/// that many, centred on the place.
pub fn deploy(world: &mut World, ctx: &Ctx, body: &DeployDef, target: Option<u32>) -> Option<u32> {
    let Some((across, deep, gap)) = body.grid else {
        return deploy_one(world, ctx, body, target, body.offset);
    };
    let [ox, oy, oz] = body.offset.unwrap_or([0.0, 0.0, 0.0]);
    let mut made = None;
    for iz in 0..deep {
        for ix in 0..across {
            let off = [ox + (ix as f64 - (across - 1) as f64 / 2.0) * gap, oy, oz + (iz as f64 - (deep - 1) as f64 / 2.0) * gap];
            made = deploy_one(world, ctx, body, target, Some(off)).or(made);
        }
    }
    made
}

fn deploy_one(world: &mut World, ctx: &Ctx, body: &DeployDef, target: Option<u32>, step_offset: Option<V3>) -> Option<u32> {
    let pack = world.pack.clone();
    let owner = world.ent(ctx.hero)?;
    let owner_id = owner.id;
    let hdef_index = owner.h().def;
    let hdef = &pack.heroes[hdef_index];
    let edef = &hdef.entities[body.entity];
    // the hero file it comes from, whatever form the hero is in
    let key = (hdef.root, body.entity);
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
    let attacker = match &ctx.event {
        Some(Event::Parried { attacker, .. }) => world.ent(*attacker),
        _ => None,
    };
    let place = match (body.at.unwrap_or(Place::Muzzle), attacker) {
        (Place::Attacker, None) => Place::Here,
        (place, _) => place,
    };
    let mut pos = match (place, target_ent) {
        (Place::Attacker, _) => attacker.unwrap().pos,
        (Place::Muzzle, _) => {
            let d = vecm::forward(owner.yaw, owner.pitch);
            let eye = owner.eye();
            // do not start on the far side of a wall
            let along = match world.raycast_solids(eye, d, 0.6) {
                None => 0.6,
                Some((blocked, _)) => pymax(blocked - 0.15, 0.0),
            };
            vel = vecm::scale(d, edef.speed.unwrap_or(0.0) * ctx.speed);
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
    if let Some(off) = step_offset {
        // the step's own offset: one square of a grid, say
        let p = vecm::local_to_world(pos, yaw, off);
        pos = if is_static { [p[0], world.ground_below([p[0], p[1] + 0.3, p[2]]), p[2]] } else { p };
    }
    let team = owner.team;
    let wider = if edef.attack_shape.is_some() && edef.motion == Motion::Ballistic { ruleset::aim_change(owner).0 } else { 0.0 };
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
        scale: Some(ctx.scale),
        parry_window: edef.parry_window.unwrap_or(0.0),
        veil: edef.veil,
        wider,
        seek: 0.0,
        strike: 0.0,
        path: Vec::new(),
        quarry: None,
        noise: 0.0,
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
                    && ruleset::can_act(owner, &pack.rules)
                    && crate::forms::input_of(world, owner).has(slot)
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
        let motion = e.motion;
        if motion == Motion::Ballistic && step_projectile(world, id, edef, owner_id) {
            continue;
        }
        if motion == Motion::Seeker {
            step_seeker(world, id, edef, owner_id);
        }
        let Some(e) = world.ent(id) else { continue };
        if e.sensor.is_some() && step_sensor(world, id, edef, owner_id) {
            continue;
        }
        if let Some((sound, every)) = &edef.noise {
            // a sound it keeps making (a decoy's footsteps): views hear it, the game does not
            let Some(e) = world.ent_mut(id) else { continue };
            let pos = e.pos;
            let t = e.t_mut();
            t.noise += dt;
            if t.noise >= *every {
                t.noise -= *every;
                world.emit(Event::Noise { id, pos, sound: sound.clone() });
            }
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
                apply_effects(world, &ctx, &tick.effects, target, None, 1.0, None, false);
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
        } + world.entities[&id].t().wider;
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
                apply_effects(world, &ctx, pick_on_hit(&edef.hits, rel), Some(tid), Some(hit), ctx.scale, Some(point), false);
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

/// An entity that moves by itself: it mirrors its owner, or it hunts the
/// nearest enemy and strikes it when in reach. It walks round walls the way
/// bots do, on the same grid. (`_step_seeker` in things.py.)
fn step_seeker(world: &mut World, id: u32, edef: &EntityDef, owner_id: u32) {
    let Some(b) = &edef.behaviour else { return };
    let dt = world.dt;
    let (r, h) = {
        let body = world.entities[&id].body.as_ref();
        (body.and_then(|s| s.radius).unwrap_or(0.4), body.and_then(|s| s.height).unwrap_or(1.6))
    };
    let Some(owner) = world.ent(owner_id) else { return };
    let (owner_vel, owner_pos) = (owner.vel, owner.pos);
    if b.mirror {
        let (dx, dz) = (-owner_vel[0] * dt, -owner_vel[2] * dt);
        if dx != 0.0 || dz != 0.0 {
            physics::collide_move(world, id, dx, 0.0, dz, r, h, 0.4);
            world.ent_mut(id).unwrap().yaw = dx.atan2(dz);
        }
        return;
    }
    let (seek, mut quarry) = {
        let st = world.ent_mut(id).unwrap().t_mut();
        st.strike = pymax(0.0, st.strike - dt);
        st.seek -= dt;
        (st.seek, st.quarry)
    };
    if quarry.is_some_and(|q| !world.ent(q).is_some_and(ruleset::is_alive)) {
        quarry = None;
    }
    if seek <= 0.0 || quarry.is_none() {
        quarry = pick_quarry(world, id, owner_id, b);
        let here = world.entities[&id].pos;
        let goal = quarry.map(|q| world.entities[&q].pos).unwrap_or(owner_pos);
        let path = crate::bots::nav(world).path((here[0], here[2]), (goal[0], goal[2]));
        let st = world.ent_mut(id).unwrap().t_mut();
        st.seek = 0.4;
        st.quarry = quarry;
        st.path = path;
    }
    let here = world.entities[&id].pos;
    if let Some(q) = quarry {
        let qpos = world.entities[&q].pos;
        if vecm::dist_xz(here, qpos) <= b.reach {
            if let Some((every, effects)) = &b.strike {
                if world.entities[&id].t().strike <= 0.0 {
                    world.ent_mut(id).unwrap().t_mut().strike = *every;
                    let ctx = thing_ctx(&world.entities[&id]);
                    let hit = Hit { target: q, shape: None, tags: Vec::new(), point: qpos, distance: 0.0 };
                    apply_effects(world, &ctx, effects, Some(q), Some(hit), 1.0, Some(here), false);
                }
            }
            return;
        }
    } else if vecm::dist_xz(here, owner_pos) <= 3.0 {
        return; // nothing to hunt: wait beside its owner
    }
    let next = {
        let st = world.ent_mut(id).unwrap().t_mut();
        while st.path.first().is_some_and(|p| hypot(p.0 - here[0], p.1 - here[2]) < 0.5) {
            st.path.remove(0);
        }
        st.path.first().copied()
    };
    let Some(next) = next else { return };
    let (dx, dz) = (next.0 - here[0], next.1 - here[2]);
    let d = hypot(dx, dz);
    let step = pymin(b.speed * dt, d);
    physics::collide_move(world, id, dx / d * step, 0.0, dz / d * step, r, h, 0.4);
    let p = world.entities[&id].pos;
    let ground = world.ground_below([p[0], p[1] + 0.5, p[2]]);
    let e = world.ent_mut(id).unwrap();
    e.pos = [p[0], ground + b.hover, p[2]];
    e.yaw = dx.atan2(dz);
}

/// What a hunting entity goes for: the nearest of the first kind in its
/// `targets` list that has anything in range.
fn pick_quarry(world: &World, id: u32, owner_id: u32, b: &Behaviour) -> Option<u32> {
    let e = &world.entities[&id];
    let owner = &world.entities[&owner_id];
    let hidden = ruleset::hidden_from(world, e.team);
    for &things in &b.targets {
        let ids = if things { world.thing_ids() } else { world.hero_ids() };
        let (mut best, mut best_d) = (None, b.leash);
        for tid in ids {
            let t = &world.entities[&tid];
            if tid == id || hidden.contains(&tid) || !accepts(world, owner, t, ENEMIES) {
                continue;
            }
            if things && t.pool("health").is_none() && t.t().absorbs_into.is_none() {
                continue; // only things that can be broken
            }
            let d = vecm::dist_xz(e.pos, t.pos);
            if d < best_d {
                (best, best_d) = (Some(tid), d);
            }
        }
        if best.is_some() {
            return best;
        }
    }
    None
}

/// A shape that notices who is inside it. Returns true if that ended the
/// entity (an `on_enter` rule with `then: destroy`).
fn step_sensor(world: &mut World, id: u32, edef: &EntityDef, owner_id: u32) -> bool {
    let dt = world.dt;
    let (shape, prev, ctx) = {
        let e = &world.entities[&id];
        let sd = e.sensor.as_ref().unwrap();
        (shapes::make(sd, e.pos, e.yaw, None, sd.kind != ShapeKind::Sphere), e.t().inside.clone(), thing_ctx(e))
    };
    let inside = world.query_overlaps(&shape, &|_w: &World, t: &Entity| t.id != id && t.team.is_some() && ruleset::is_alive(t));
    let run = |world: &mut World, affects: u8, effects: &[EffectDef], tid: u32| -> bool {
        let Some(t) = world.ent(tid) else { return false };
        let Some(owner) = world.ent(owner_id) else { return false };
        if !accepts(world, owner, t, affects) {
            return false;
        }
        let hit = Hit { target: tid, shape: None, tags: Vec::new(), point: t.pos, distance: 0.0 };
        let origin = world.ent(id).map(|e| e.pos).unwrap_or(ctx.pos.unwrap());
        apply_effects(world, &ctx, effects, Some(tid), Some(hit), 1.0, Some(origin), false);
        true
    };
    // one rule, or a list of them (one per side, say)
    let mut spent = false;
    for rule in &edef.on_enter {
        for tid in &inside {
            if !prev.contains(tid) && run(world, rule.affects, &rule.effects, *tid) && rule.destroy {
                spent = true;
            }
        }
    }
    if spent {
        end_entity(world, id, false);
        return true;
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
                run(world, during.affects, &during.effects, *tid);
            }
        }
    }
    if let Some(e) = world.ent_mut(id) {
        let mut ids = inside.clone();
        ids.sort();
        e.t_mut().inside = ids;
    }
    false
}
