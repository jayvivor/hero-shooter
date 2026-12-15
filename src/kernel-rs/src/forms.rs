//! Forms: a hero turned, for a while, into a different version of itself.
//!
//! A hero file can list `forms`. The loader makes every form a hero
//! definition of its own ("hero@form"), so being in a form is nothing more
//! than pointing the hero at that definition. Also here, because it is the
//! same switch aimed at someone else: one hero driving another (`possess`).
//!
//! A line-for-line port of `heroshooter/stdlib/forms.py`.
use crate::defs::*;
use crate::ruleset;
use crate::vecm::pymax;
use crate::world::{AbState, Entity, Event, FormState, Input, Pool, Status, World};

/// Put a new hero in the form it always starts in, if its file names one.
pub fn init_hero(world: &mut World, id: u32) {
    let start = world.hero_def(&world.entities[&id]).default_form.clone();
    if let Some(start) = start {
        enter(world, id, &start, None, None, true);
    }
}

/// The input that moves this hero: its own, or its driver's.
pub fn input_of(world: &World, hero: &Entity) -> Input {
    let h = hero.h();
    if let Some(driver) = h.driven_by {
        if let Some(d) = world.ent(driver).and_then(|d| d.hero.as_ref()) {
            return d.input.clone();
        }
    }
    h.input.clone()
}

pub fn form_name(world: &World, hero: &Entity) -> Name {
    world.hero_def(hero).form.clone().unwrap_or_else(|| name("base"))
}

/// Give a hero the body, hit shapes and movement of a definition.
fn apply_def(e: &mut Entity, hdef: &HeroDef) {
    e.body = Some(ShapeDef::capsule(hdef.height, hdef.radius));
    e.hit_shapes = hdef.hit_shapes.clone();
    e.mass = hdef.mass;
    let h = e.h_mut();
    h.eye_height = hdef.eye_height;
    h.movement = hdef.movement.clone();
}

fn switch(world: &mut World, id: u32, def: usize) {
    let pack = world.pack.clone();
    let e = world.ent_mut(id).unwrap();
    let old = &pack.heroes[e.h().def];
    let new = &pack.heroes[def];
    e.h_mut().def = def;
    apply_def(e, new);
    // whatever was running stops if the new form does not have it: an ability part-way
    // through its steps, and a swing still held out after its ability has finished
    let other = new.root != old.root;
    let h = e.h_mut();
    let seq_gone = h.seq.as_ref().is_some_and(|seq| other || new.inactive[seq.ability]);
    let swing_gone = h.swing.as_ref().is_some_and(|sw| other || new.inactive[sw.ability]);
    if seq_gone {
        h.set_seq(None);
        h.set_swing(None);
    } else if swing_gone {
        h.set_swing(None);
    }
}

/// Put a hero into a form (`base` for none). `root` is the hero definition
/// the form comes from, when it is not the hero's own. Returns false if
/// there is no such form.
pub fn enter(world: &mut World, id: u32, form: &str, root: Option<usize>, duration: Option<f64>, quiet: bool) -> bool {
    let pack = world.pack.clone();
    let base = world.entities[&id].h().base_def;
    if world.entities[&id].h().form.is_some() {
        restore(world, id);
    }
    let root = root.unwrap_or(base);
    let mut form: Name = name(form);
    if &*form == "base" && root == base {
        if let Some(home) = &pack.heroes[base].default_form {
            form = home.clone();
        }
    }
    if &*form == "base" {
        switch(world, id, base);
        if !quiet {
            world.emit(Event::FormChanged { hero: id, form });
        }
        return true;
    }
    let Some(def) = pack.heroes[root].form_ids.iter().find(|(n, _)| *n == form).map(|(_, i)| *i) else {
        return false;
    };
    let new = &pack.heroes[def];
    let fdef = &new.form_def;
    let mut state = FormState { name: form.clone(), root, time: duration.or(fdef.duration), saved_health: None, saved_ab: None };
    {
        let e = world.ent_mut(id).unwrap();
        if root != base {
            // somebody else's kit: put this hero's own cooldowns aside
            let h = e.h_mut();
            let fresh = new.abilities.iter().map(|_| AbState { cd: 0.0, timer: 0.0, charge: 0.0 }).collect();
            state.saved_ab = Some(std::mem::replace(&mut h.ab, fresh));
            h.buffer.clear();
        }
        if let Some(top) = fdef.health {
            // a health pool of its own; the hero's waits underneath
            if let Some(pool) = e.pool_mut("health") {
                let own = Pool { value: top, max: top, start: top, regen: 0.0, regen_delay: 0.0, since: 999.0 };
                state.saved_health = Some(std::mem::replace(pool, own));
            }
        }
    }
    switch(world, id, def);
    world.ent_mut(id).unwrap().h_mut().form = Some(state);
    if !quiet {
        world.emit(Event::FormChanged { hero: id, form });
    }
    true
}

/// Undo what the current form put aside. The caller chooses the next definition.
fn restore(world: &mut World, id: u32) {
    {
        let e = world.ent_mut(id).unwrap();
        let Some(state) = e.h_mut().form.take() else { return };
        if let Some(pool) = state.saved_health {
            if let Some(slot) = e.pool_mut("health") {
                *slot = pool;
            }
        }
        if let Some(ab) = state.saved_ab {
            let h = e.h_mut();
            h.ab = ab;
            h.set_seq(None);
            h.set_swing(None);
            h.buffer.clear();
        }
    }
    release(world, id);
}

/// Back to the hero's own shape (or the form it always starts in).
pub fn leave(world: &mut World, id: u32, quiet: bool) {
    if world.entities[&id].h().form.is_none() {
        return;
    }
    enter(world, id, "base", None, None, quiet);
}

/// Called when a hero's health reaches zero. If that health belonged to a
/// form, the form ends and the hero carries on with its own. True then.
pub fn breaks(world: &mut World, id: u32) -> bool {
    let form = match world.ent(id).and_then(|e| e.hero.as_ref()).and_then(|h| h.form.as_ref()) {
        Some(f) if f.saved_health.is_some() => f.name.clone(),
        _ => return false,
    };
    leave(world, id, false);
    world.emit(Event::FormBroken { hero: id, form });
    true
}

/// A defeated hero is nobody's puppet and in no form.
pub fn on_defeat(world: &mut World, id: u32) {
    let driving = world.ent_mut(id).unwrap().h_mut().driving.take();
    if let Some(victim) = driving {
        if world.ent(victim).and_then(|v| v.hero.as_ref()).is_some_and(|v| v.driven_by == Some(id)) {
            leave(world, victim, false);
        }
    }
    if world.entities[&id].h().form.is_some() {
        leave(world, id, true);
    }
    release(world, id);
}

/// `driver` takes over `victim`, who takes the form `form` from the driver's file.
pub fn possess(world: &mut World, driver: u32, victim: u32, form: &str, duration: Option<f64>) -> bool {
    let Some(v) = world.ent(victim).and_then(|v| v.hero.as_ref()) else { return false };
    if victim == driver || v.driven_by.is_some() {
        return false;
    }
    let (old, root, team) = {
        let d = &world.entities[&driver];
        (d.h().driving, d.h().base_def, d.team)
    };
    if let Some(old) = old {
        if world.entities.contains_key(&old) {
            leave(world, old, false);
        }
    }
    if !enter(world, victim, form, Some(root), duration, false) {
        return false;
    }
    let v = world.ent_mut(victim).unwrap();
    let was = v.team;
    v.team = team;
    let h = v.h_mut();
    h.driven_by = Some(driver);
    h.true_team = was;
    world.ent_mut(driver).unwrap().h_mut().driving = Some(victim);
    true
}

/// Give a driven hero back to itself.
pub fn release(world: &mut World, id: u32) {
    let e = world.ent_mut(id).unwrap();
    let Some(driver) = e.h_mut().driven_by.take() else { return };
    if let Some(team) = e.h_mut().true_team.take() {
        e.team = Some(team);
    }
    if let Some(d) = world.ent_mut(driver).and_then(|d| d.hero.as_mut()) {
        if d.driving == Some(id) {
            d.driving = None;
            d.statuses.retain(|(n, _)| &**n != "channeling");
        }
    }
}

/// Once a tick, from the ruleset: forms run out, the statuses a form holds
/// are kept up, and a driver who stops channelling lets go.
pub fn tick(world: &mut World, dt: f64) {
    let pack = world.pack.clone();
    for id in world.hero_ids() {
        let (driver, def) = {
            let h = world.entities[&id].h();
            if h.form.is_none() || !h.alive {
                continue;
            }
            (h.driven_by, h.def)
        };
        if let Some(driver) = driver {
            let holding = world.ent(driver).is_some_and(|d| ruleset::is_alive(d) && ruleset::has_status(d, "channeling"));
            if !holding {
                leave(world, id, false);
                continue;
            }
        }
        let over = {
            let form = world.ent_mut(id).unwrap().h_mut().form.as_mut().unwrap();
            match form.time.as_mut() {
                Some(t) => {
                    *t -= dt;
                    *t <= 0.0
                }
                None => false,
            }
        };
        if over {
            leave(world, id, false);
            continue;
        }
        let h = world.ent_mut(id).unwrap().h_mut();
        for (sname, strength) in &pack.heroes[def].form_def.statuses {
            match h.statuses.iter_mut().find(|(n, _)| n == sname) {
                Some((_, cur)) => {
                    cur.time = pymax(cur.time, 0.1);
                    cur.strength = pymax(cur.strength, *strength);
                }
                None => h.statuses.push((sname.clone(), Status { time: 0.1, strength: *strength, tick: 0.0, source: id, ability: None })),
            }
        }
    }
}
