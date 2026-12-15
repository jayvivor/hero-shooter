//! Abilities: turning a hero file's `abilities` block into effects.
//!
//! An ability is a trigger, a cost, a cooldown and a list of steps. Steps find
//! targets (ray, swing, burst), create entities (deploy) or act on the hero
//! (self). Whatever they do to anyone is requested as an effect and goes
//! through the ruleset.
//!
//! Everything an ability needs to remember between ticks (cooldowns, where it
//! is in its step list, an active swing) is kept on the hero, so the world
//! can be snapshotted mid-ability.
use crate::conditions::holds;
use crate::contracts::{submit, Effect, Hit};
use crate::defs::*;
use crate::effects::{accepts, apply_effects, is_helpful, pick_on_hit, relation};
use crate::forms::input_of;
use crate::ruleset::{self, Ctx};
use crate::shapes;
use crate::things;
use crate::vecm::{self, pymax, radians, V3, PI};
use crate::world::{AbState, Entity, Event, HeroState, Kind, Phase, Seq, Swing, World};

/// Seconds a button press is remembered if the ability is not ready yet.
const BUFFER: f64 = 0.2;

pub fn init_ab(hdef: &HeroDef) -> Vec<AbState> {
    hdef.abilities.iter().map(|_| AbState { cd: 0.0, timer: 0.0, charge: 0.0 }).collect()
}

/// Where several abilities are options for one slot, the one in use: the first, to begin with.
pub fn init_loadout(hdef: &HeroDef) -> Vec<(Slot, usize)> {
    let mut out: Vec<(Slot, usize)> = Vec::new();
    for (ai, ab) in hdef.abilities.iter().enumerate() {
        if ab.option && !out.iter().any(|(s, _)| *s == ab.slot) {
            out.push((ab.slot, ai));
        }
    }
    out
}

pub fn make_ctx(hero: u32, ability: &Name, event: Option<Event>) -> Ctx {
    Ctx { hero, source: hero, ability: Some(ability.clone()), pos: None, event, scale: 1.0, speed: 1.0 }
}

/// Does the hero have this ability right now? Not if its form leaves it out,
/// and not if it is an option for its slot that is not the one chosen.
pub fn in_use(h: &HeroState, hdef: &HeroDef, ai: usize) -> bool {
    if hdef.inactive[ai] {
        return false;
    }
    let ab = &hdef.abilities[ai];
    !ab.option || h.loadout.iter().any(|(s, i)| *s == ab.slot && *i == ai)
}

/// Change which option a slot uses (a wizard preparing spells). Allowed when
/// the hero file's `loadout` rule says so. Returns true if it changed.
pub fn choose(world: &mut World, id: u32, slot: Slot, ability: &str) -> bool {
    let pack = world.pack.clone();
    let (def, alive, busy) = {
        let h = world.entities[&id].h();
        (h.def, h.alive, h.seq.is_some())
    };
    let hdef = &pack.heroes[def];
    let Some(ai) = hdef.ability_index(ability) else { return false };
    let ab = &hdef.abilities[ai];
    if !ab.option || ab.slot != slot || hdef.inactive[ai] {
        return false;
    }
    if alive {
        if busy || !holds(world, id, None, &hdef.loadout_when) {
            return false;
        }
    } else if !hdef.loadout_while_defeated {
        return false;
    }
    let h = world.ent_mut(id).unwrap().h_mut();
    match h.loadout.iter_mut().find(|(s, _)| *s == slot) {
        Some((_, cur)) if *cur == ai => return false,
        Some((_, cur)) => *cur = ai,
        None => h.loadout.push((slot, ai)),
    }
    world.emit(Event::LoadoutChanged { hero: id, slot, ability: ab.key.clone() });
    true
}

/// The step list an ability is in the middle of: its own, or the branch of an
/// `if` step inside it. `path` is (index of the if, true for `do`, where to
/// carry on afterwards), outermost first.
fn steps_at<'a>(base: &'a [Step], path: &[(usize, bool, usize)]) -> &'a [Step] {
    let mut steps = base;
    for (index, branch, _) in path {
        steps = match steps.get(*index) {
            Some(Step::If { do_, else_, .. }) => {
                if *branch {
                    do_
                } else {
                    else_
                }
            }
            _ => &[],
        };
    }
    steps
}

// ------------------------------------------------------------------ systems

pub fn abilities_system(world: &mut World) {
    let pack = world.pack.clone();
    let dt = world.dt;
    let playing = world.m.phase == Phase::Playing;
    for id in world.hero_ids() {
        let buttons = input_of(world, &world.entities[&id]).buttons;
        let (prev, can_act, has_seq, def) = {
            let e = world.ent_mut(id).unwrap();
            let can_act = ruleset::can_act(e, &pack.rules);
            let h = e.h_mut();
            for a in h.ab.iter_mut() {
                if a.cd > 0.0 {
                    a.cd = pymax(0.0, a.cd - dt);
                }
            }
            if !playing || !h.alive {
                h.prev_buttons = buttons;
                h.buffer.clear();
                continue;
            }
            if !can_act {
                // a stun interrupts whatever was running
                h.set_seq(None);
                h.set_swing(None);
            }
            (h.prev_buttons, can_act, h.seq.is_some(), h.def)
        };
        let mut def = def;
        if has_seq {
            advance(world, id, &pack.heroes[def], true);
            def = world.entities[&id].h().def; // a step may have changed the hero's form
        }
        let hdef = &pack.heroes[def];
        for (ai, ab) in hdef.abilities.iter().enumerate() {
            if !in_use(world.entities[&id].h(), hdef, ai) {
                continue;
            }
            let slot = ab.slot;
            if slot == Slot::Passive {
                if let Trigger::Every(every) = ab.trigger {
                    let a = &mut world.ent_mut(id).unwrap().h_mut().ab[ai];
                    a.timer += dt;
                    if a.timer >= every {
                        a.timer -= every;
                        run_steps(world, &make_ctx(id, &ab.key, None), &ab.steps);
                    }
                }
                continue;
            }
            if !can_act || !ruleset::can_use(&world.entities[&id], slot) {
                continue;
            }
            let (down, was) = (buttons & slot.bit() != 0, prev & slot.bit() != 0);
            let mut drawn = 1.0;
            if let Some(charge) = &ab.charge {
                // held to build up, let go to fire: the longer, the stronger
                let a = &mut world.ent_mut(id).unwrap().h_mut().ab[ai];
                let held_for = a.charge;
                a.charge = if down { vecm::pymin(held_for + dt, charge.max) } else { 0.0 };
                drawn = held_for / charge.max;
            }
            let want = {
                let buf = &mut world.ent_mut(id).unwrap().h_mut().buffer;
                let in_buf = |buf: &Vec<(Slot, f64)>| buf.iter().any(|(s, _)| *s == slot);
                match ab.trigger {
                    Trigger::Press => {
                        if down && !was {
                            set_buffer(buf, slot);
                        }
                        in_buf(buf)
                    }
                    Trigger::Hold => {
                        // fires again for as long as the button is down
                        if down && !was && ab.held.is_none() {
                            set_buffer(buf, slot); // a tap just before it is ready still counts
                        }
                        down || in_buf(buf)
                    }
                    _ => was && !down, // release
                }
            };
            if want && try_activate(world, id, hdef, ai, drawn) {
                world.ent_mut(id).unwrap().h_mut().buffer.retain(|(s, _)| *s != slot);
            }
            if world.entities[&id].h().def != def {
                break; // that ability changed the hero's form: its other abilities wait a tick
            }
        }
        let h = world.ent_mut(id).unwrap().h_mut();
        for b in h.buffer.iter_mut() {
            b.1 -= dt;
        }
        h.buffer.retain(|b| b.1 > 0.0);
        h.prev_buttons = buttons;
    }
}

fn set_buffer(buf: &mut Vec<(Slot, f64)>, slot: Slot) {
    match buf.iter_mut().find(|(s, _)| *s == slot) {
        Some(b) => b.1 = BUFFER,
        None => buf.push((slot, BUFFER)),
    }
}

/// Start an ability if it is ready and its cost can be paid. `drawn` is how
/// far a charged ability was drawn, 0 to 1 (1 for everything else).
fn try_activate(world: &mut World, id: u32, hdef: &HeroDef, ai: usize, drawn: f64) -> bool {
    let ab = &hdef.abilities[ai];
    let held = ab.held; // an entity that exists only while held
    if let Some(held) = held {
        if things::find_owned(world, id, held).is_some() {
            return true;
        }
    }
    {
        let e = &world.entities[&id];
        let h = e.h();
        if h.seq.is_some() {
            return false;
        }
        if h.ab[ai].cd > 0.0 {
            return false;
        }
        for (res, amount) in &ab.cost {
            if ruleset::resource(e, res) < *amount {
                if &**res == "ammo" {
                    auto_reload(world, id, hdef);
                }
                return false;
            }
        }
        if let Some(held) = held {
            if let Some(pool) = &hdef.entities[held].absorbs_into {
                if ruleset::resource(e, pool) <= 0.0 {
                    return false;
                }
            }
        }
    }
    for (res, amount) in &ab.cost {
        // a cost is a request too
        let body = EffectBody::Resource { resource: res.clone(), delta: -amount };
        submit(world, Effect::new(EffectKind::Resource, id, id, id, Some(ab.key.clone()), vec![name("cost")], body));
    }
    {
        let e = world.ent_mut(id).unwrap();
        e.h_mut().ab[ai].cd = ab.cooldown;
        e.animation = ab.animation.clone();
        e.animation_time = 0.0;
    }
    world.emit(Event::AbilityUsed { hero: id, ability: ab.key.clone(), slot: ab.slot });
    let seq = Seq {
        ability: ai,
        i: 0,
        wait: ab.cast_time,
        cond: None,
        air: false,
        timeout: 0.0,
        path: Vec::new(),
        drawn: if ab.charge.is_some() { Some(drawn) } else { None },
    };
    world.ent_mut(id).unwrap().h_mut().set_seq(Some(seq));
    advance(world, id, hdef, false);
    true
}

fn auto_reload(world: &mut World, id: u32, hdef: &HeroDef) {
    for (ai, ab) in hdef.abilities.iter().enumerate() {
        if ab.slot == Slot::Reload {
            let h = world.entities[&id].h();
            if h.seq.is_none() && h.ab[ai].cd <= 0.0 {
                try_activate(world, id, hdef, ai, 1.0);
            }
            return;
        }
    }
}

/// Run the current ability's steps until one of them has to wait.
fn advance(world: &mut World, id: u32, hdef: &HeroDef, tick: bool) {
    let dt = world.dt;
    let (gen, ability, drawn) = {
        let e = world.ent_mut(id).unwrap();
        let grounded = e.grounded();
        let h = e.h_mut();
        let gen = h.seq_gen;
        let Some(seq) = h.seq.as_mut() else { return };
        if tick {
            if seq.wait > 0.0 {
                seq.wait -= dt;
            }
            if seq.cond.as_deref() == Some("landed") {
                seq.timeout -= dt;
                if !grounded {
                    seq.air = true;
                } else if seq.air {
                    seq.cond = None;
                }
                if seq.timeout <= 0.0 {
                    seq.cond = None;
                }
            }
        }
        (gen, seq.ability, seq.drawn)
    };
    let ab = &hdef.abilities[ability];
    let base = &ab.steps;
    let mut ctx = make_ctx(id, &ab.key, None);
    if let (Some(drawn), Some(charge)) = (drawn, &ab.charge) {
        // a charged ability: how hard it hits and how fast it flies
        ctx.scale = charge.min + (1.0 - charge.min) * drawn;
        ctx.speed = charge.speed_min + (1.0 - charge.speed_min) * drawn;
    }
    loop {
        let (index, steps) = {
            let h = world.ent_mut(id).unwrap().h_mut();
            let seq = h.seq.as_mut().unwrap();
            if !(seq.wait <= 1e-9 && seq.cond.is_none()) {
                return;
            }
            let steps = steps_at(base, &seq.path);
            if seq.i >= steps.len() {
                if let Some((_, _, resume)) = seq.path.pop() {
                    seq.i = resume; // the end of an `if` branch: carry on after the `if`
                    continue;
                }
                h.set_seq(None);
                return;
            }
            let index = seq.i;
            seq.i += 1;
            match &steps[index] {
                Step::Wait(t) => seq.wait = *t,
                Step::WaitFor(cond) => {
                    seq.cond = Some(cond.clone());
                    seq.air = false;
                    seq.timeout = 3.0;
                }
                Step::Swing(sw) => {
                    seq.wait = sw.active;
                    let path = seq.path.clone();
                    h.set_swing(Some(Swing { ability, index, time: sw.active, hit: Vec::new(), path }));
                }
                _ => {}
            }
            (index, steps)
        };
        match &steps[index] {
            Step::Wait(_) | Step::WaitFor(_) | Step::Swing(_) => {}
            Step::If { when, do_, else_ } => {
                let yes = holds(world, id, None, when);
                if !(if yes { do_ } else { else_ }).is_empty() {
                    let seq = world.ent_mut(id).unwrap().h_mut().seq.as_mut().unwrap();
                    seq.path.push((index, yes, seq.i));
                    seq.i = 0;
                }
            }
            step => exec_step(world, &ctx, step),
        }
        if world.entities[&id].h().seq_gen != gen {
            return; // defeated or interrupted by its own step
        }
    }
}

/// Run steps that cannot wait (passives, an entity's on_end).
pub fn run_steps(world: &mut World, ctx: &Ctx, steps: &[Step]) {
    for step in steps {
        match step {
            Step::Wait(_) | Step::WaitFor(_) | Step::Swing(_) => continue,
            Step::If { when, do_, else_ } => {
                if !world.entities.contains_key(&ctx.hero) {
                    continue;
                }
                // in a reaction, the conditions' target is whoever the event was about
                let target = match &ctx.event {
                    Some(Event::EffectApplied { target, .. }) | Some(Event::Defeated { target, .. }) | Some(Event::MarkLost { target, .. }) => Some(*target),
                    _ => None,
                };
                let branch = if holds(world, ctx.hero, target, when) { do_ } else { else_ };
                if !branch.is_empty() {
                    run_steps(world, ctx, branch);
                }
            }
            _ => exec_step(world, ctx, step),
        }
    }
}

fn exec_step(world: &mut World, ctx: &Ctx, step: &Step) {
    match step {
        Step::Ray(body) => do_ray(world, ctx, body),
        Step::Cone(body) => do_cone(world, ctx, body),
        Step::Burst(body) => do_burst(world, ctx, body),
        Step::Deploy(body) => {
            things::deploy(world, ctx, body, None);
        }
        Step::SelfFx(effects) => {
            if world.entities.contains_key(&ctx.hero) {
                apply_effects(world, ctx, effects, Some(ctx.hero), None, 1.0, None, false);
            }
        }
        Step::Script(hook) => run_script(world, ctx, *hook),
        Step::Wait(_) | Step::WaitFor(_) | Step::Swing(_) | Step::If { .. } => {}
    }
}

/// Attack shapes held out in front of a hero for a short while.
pub fn swings_system(world: &mut World) {
    let pack = world.pack.clone();
    let dt = world.dt;
    for id in world.hero_ids() {
        let (gen, sw_ability, sw_index, sw_path, hit_already, def) = {
            let h = world.ent_mut(id).unwrap().h_mut();
            let Some(sw) = &h.swing else { continue };
            if !h.alive {
                h.set_swing(None);
                continue;
            }
            (h.swing_gen, sw.ability, sw.index, sw.path.clone(), sw.hit.clone(), h.def)
        };
        let ab = &pack.heroes[def].abilities[sw_ability];
        let Some(Step::Swing(body)) = steps_at(&ab.steps, &sw_path).get(sw_index) else { continue };
        let ctx = make_ctx(id, &ab.key, None);
        let (shape, eye) = {
            let hero = &world.entities[&id];
            let sized = ruleset::swing_shape(hero, &body.shape);
            (shapes::make(&sized, hero.pos, hero.yaw, Some(body.at.unwrap_or([0.0, 1.0, 1.0])), false), hero.eye())
        };
        let sides = body.affects;
        let targets = world.query_overlaps(&shape, &|w: &World, e: &Entity| !hit_already.contains(&e.id) && accepts(w, &w.entities[&id], e, sides));
        for tid in targets {
            let Some(target) = world.ent(tid) else { continue };
            let point = centre_of(world, target);
            if !target.solid && !world.los(eye, point) {
                continue;
            }
            let hero = &world.entities[&id];
            let rel = relation(hero, target);
            let origin = hero.pos;
            world.ent_mut(id).unwrap().h_mut().swing.as_mut().unwrap().hit.push(tid);
            let hit = Hit { target: tid, shape: None, tags: Vec::new(), point, distance: vecm::dist(eye, point) };
            apply_effects(world, &ctx, pick_on_hit(&body.hits, rel), Some(tid), Some(hit), 1.0, Some(origin), false);
            if world.entities[&id].h().swing_gen != gen {
                break;
            }
        }
        let h = world.ent_mut(id).unwrap().h_mut();
        if h.swing_gen == gen {
            let sw = h.swing.as_mut().unwrap();
            sw.time -= dt;
            if sw.time <= 0.0 {
                h.set_swing(None);
            }
        }
    }
}

/// Passive abilities that react to an event.
pub fn on_event(world: &mut World, event: &Event) {
    if world.m.phase != Phase::Playing {
        return;
    }
    let pack = world.pack.clone();
    let event_name = event.name();
    if !pack.heroes.iter().any(|h| h.abilities.iter().any(|a| matches!(&a.trigger, Trigger::Event { event, .. } if &**event == event_name))) {
        return;
    }
    for id in world.hero_ids() {
        let (alive, def) = {
            let h = world.entities[&id].h();
            (h.alive, h.def)
        };
        if !alive {
            continue;
        }
        for (ai, ab) in pack.heroes[def].abilities.iter().enumerate() {
            let Trigger::Event { event: en, where_ } = &ab.trigger else { continue };
            if &**en != event_name || pack.heroes[def].inactive[ai] {
                continue;
            }
            if where_.iter().all(|(k, v)| event.field_is(k, v, id)) {
                run_steps(world, &make_ctx(id, &ab.key, Some(event.clone())), &ab.steps);
            }
        }
    }
}

// -------------------------------------------------------------------- steps

/// The point the hero is looking at, stopped by the world.
pub fn aim_point(world: &World, hero: &Entity, max_range: f64) -> V3 {
    let o = hero.eye();
    let d = vecm::forward(hero.yaw, hero.pitch);
    let t = match world.raycast_solids(o, d, max_range) {
        None => max_range,
        Some((t, _)) => pymax(t - 0.05, 0.0),
    };
    vecm::add(o, vecm::scale(d, t))
}

pub fn centre_of(world: &World, e: &Entity) -> V3 {
    match world.hit_shapes_of(e).next() {
        Some((_, _, shape)) => shapes::centre(&shape),
        None => [e.pos[0], e.pos[1] + 0.9, e.pos[2]],
    }
}

fn falloff(spec: &Option<Falloff>, distance: f64) -> f64 {
    let Some(spec) = spec else { return 1.0 };
    if distance <= spec.start {
        return 1.0;
    }
    if distance >= spec.end {
        return spec.min;
    }
    1.0 + (spec.min - 1.0) * (distance - spec.start) / (spec.end - spec.start)
}

/// An instant line from the hero's eye: hitscan.
fn do_ray(world: &mut World, ctx: &Ctx, body: &RayDef) {
    let Some(hero) = world.ent(ctx.hero) else { return };
    let hid = hero.id;
    let origin = hero.eye();
    let max_range = body.range;
    let (wider, wilder) = ruleset::aim_change(hero); // steadied or rattled by a status
    let radius = body.radius.unwrap_or(0.0) + wider;
    let spread = radians(body.spread + wilder);
    let sides = body.affects;
    let helpful = is_helpful(body.hits.all());
    for _ in 0..body.count {
        let (mut yaw, mut pitch, team, hero_pos) = {
            let hero = &world.entities[&hid];
            (hero.yaw, hero.pitch, hero.team, hero.pos)
        };
        if spread > 0.0 {
            let angle = world.rng.uniform(0.0, 2.0 * PI);
            let off = spread * world.rng.random().sqrt();
            yaw += angle.cos() * off;
            pitch += angle.sin() * off;
        }
        let d = vecm::forward(yaw, pitch);
        let mut reach = match world.raycast_solids(origin, d, max_range) {
            None => max_range,
            Some((t, _)) => t,
        };
        let mut hits = world.query_hits(origin, d, reach + 1e-3, radius, &|w: &World, e: &Entity| accepts(w, &w.entities[&hid], e, sides));
        let any = !hits.is_empty();
        if any && !body.pierce {
            hits.truncate(1);
            reach = hits[0].0;
        }
        for (t, tid, shape_name, tags) in hits {
            let point = vecm::add(origin, vecm::scale(d, t));
            let (rel, kind) = {
                let target = &world.entities[&tid];
                (relation(&world.entities[&hid], target), target.kind)
            };
            let hit = Hit { target: tid, shape: Some(shape_name), tags, point, distance: t };
            apply_effects(world, ctx, pick_on_hit(&body.hits, rel), Some(tid), Some(hit), falloff(&body.falloff, t) * ctx.scale, Some(hero_pos), false);
            if kind != Kind::Hero {
                // a piercing shot goes through heroes, not through objects
                reach = t;
                break;
            }
        }
        world.emit(Event::Ray {
            hero: hid,
            team,
            start: origin,
            end: vecm::add(origin, vecm::scale(d, reach)),
            radius,
            hit: any,
            helpful,
            ability: ctx.ability.clone(),
        });
    }
}

/// A one-tick sphere: an explosion, a shout, a pulse of healing.
fn do_burst(world: &mut World, ctx: &Ctx, body: &BurstDef) {
    let Some(hero) = world.ent(ctx.hero) else { return };
    let hid = hero.id;
    let team = hero.team;
    let at = match &body.at {
        Some(a) => &**a,
        None => {
            if ctx.source == ctx.hero {
                "self"
            } else {
                "here"
            }
        }
    };
    let c: V3 = match at {
        "self" => [hero.pos[0], hero.pos[1] + 1.0, hero.pos[2]],
        "aim_point" => aim_point(world, hero, body.range.unwrap_or(20.0)),
        "ground_at_aim" => {
            let p = aim_point(world, hero, body.range.unwrap_or(20.0));
            [p[0], world.ground_below(p) + 0.3, p[2]]
        }
        "attacker" => {
            // in a reaction: round whoever set it off
            let foe = match &ctx.event {
                Some(Event::Parried { attacker, .. }) => world.ent(*attacker),
                _ => None,
            };
            let Some(foe) = foe else { return };
            [foe.pos[0], foe.pos[1] + 1.0, foe.pos[2]]
        }
        _ => {
            // here: where the source entity is
            let p = ctx.pos.unwrap_or(hero.pos);
            [p[0], p[1] + 0.2, p[2]]
        }
    };
    let radius = body.radius;
    let sides = body.affects;
    let sphere = shapes::Shape::Sphere { cx: c[0], cy: c[1], cz: c[2], r: radius };
    let targets = world.query_overlaps(&sphere, &|w: &World, e: &Entity| accepts(w, &w.entities[&hid], e, sides));
    for tid in targets {
        let Some(target) = world.ent(tid) else { continue };
        let point = centre_of(world, target);
        if tid != hid && !target.solid && !world.los(c, point) {
            continue; // walls block explosions
        }
        let rel = relation(&world.entities[&hid], target);
        let hit = Hit { target: tid, shape: None, tags: Vec::new(), point, distance: vecm::dist(c, point) };
        apply_effects(world, ctx, pick_on_hit(&body.hits, rel), Some(tid), Some(hit), ctx.scale, Some(c), false);
    }
    world.emit(Event::Burst { hero: hid, team, at: c, radius, helpful: is_helpful(body.hits.all()), ability: ctx.ability.clone() });
}

/// Everything in front of the hero, out to `range` and within `angle` degrees
/// of where it aims, that it can see. `falloff` weakens damage AND healing
/// with distance (on a ray it weakens damage only).
fn do_cone(world: &mut World, ctx: &Ctx, body: &ConeDef) {
    let Some(hero) = world.ent(ctx.hero) else { return };
    let hid = hero.id;
    let origin = hero.eye();
    let hero_pos = hero.pos;
    let team = hero.team;
    let reach = body.range;
    let d = vecm::forward(hero.yaw, hero.pitch);
    let inside = radians(body.angle).cos();
    let sides = body.affects;
    let sphere = shapes::Shape::Sphere { cx: origin[0], cy: origin[1], cz: origin[2], r: reach };
    let targets = world.query_overlaps(&sphere, &|w: &World, e: &Entity| e.id != hid && accepts(w, &w.entities[&hid], e, sides));
    for tid in targets {
        let Some(target) = world.ent(tid) else { continue };
        let point = centre_of(world, target);
        let to = vecm::sub(point, origin);
        let distance = vecm::length(to);
        if distance > reach {
            continue;
        }
        if distance > 1e-6 && (to[0] * d[0] + to[1] * d[1] + to[2] * d[2]) / distance < inside {
            continue;
        }
        if !target.solid && !world.los(origin, point) {
            continue;
        }
        let rel = relation(&world.entities[&hid], target);
        let hit = Hit { target: tid, shape: None, tags: Vec::new(), point, distance };
        apply_effects(world, ctx, pick_on_hit(&body.hits, rel), Some(tid), Some(hit), falloff(&body.falloff, distance) * ctx.scale, Some(hero_pos), true);
    }
    world.emit(Event::Cone {
        hero: hid,
        team,
        start: origin,
        end: vecm::add(origin, vecm::scale(d, reach)),
        angle: body.angle,
        helpful: is_helpful(body.hits.all()),
        ability: ctx.ability.clone(),
    });
}

// ------------------------------------------------------------------ scripts

/// The pack's Python hooks, built in. A hook requests effects like everything
/// else; it cannot write to an entity directly.
fn run_script(world: &mut World, ctx: &Ctx, hook: Hook) {
    match hook {
        Hook::Lifesteal => {
            // heal for 20% of the damage just dealt to an enemy hero
            let Some(Event::EffectApplied { amount, target, .. }) = &ctx.event else { return };
            let dealt = *amount;
            let is_hero = world.ent(*target).is_some_and(|t| t.kind == Kind::Hero);
            if dealt <= 0.0 || !is_hero {
                return;
            }
            let effect = EffectDef {
                kind: EffectKind::Resource,
                to: To::Target,
                tags: Vec::new(),
                body: EffectBody::Resource { resource: name("health"), delta: 0.2 * dealt },
                when: Vec::new(),
            };
            apply_effects(world, ctx, &[effect], Some(ctx.hero), None, 1.0, None, false);
        }
    }
}
