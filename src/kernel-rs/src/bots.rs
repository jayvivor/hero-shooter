//! A basic bot: enough to make every hero walk, aim and use its whole kit.
//!
//! Bots only fill in a hero's input (move, aim, buttons), exactly as a player
//! would. They read each ability's steps to guess what it is for; they are
//! not clever and are not meant to be.
//!
//! Everything a bot remembers is in the hero's `BotState`.
use std::sync::Arc;

use crate::defs::*;
use crate::effects::is_helpful;
use crate::nav::NavGrid;
use crate::pyrand::PyRandom;
use crate::ruleset;
use crate::vecm::{self, hypot, pymax, pymin, V3, PI};
use crate::world::{Controller, Entity, Phase, World};

const SLOT_ORDER: [Slot; 14] = [
    Slot::Ultimate,
    Slot::Ability8,
    Slot::Ability7,
    Slot::Ability6,
    Slot::Ability5,
    Slot::Ability4,
    Slot::Ability3,
    Slot::Ability2,
    Slot::Ability1,
    Slot::Secondary,
    Slot::Melee,
    Slot::Primary,
    Slot::Interact,
    Slot::Reload,
];
const DEFENSIVE: [&str; 5] = ["damage_resist", "regenerating", "unstoppable", "rooted", "invulnerable"];
/// Radians of random aim error, re-rolled a few times a second.
const AIM_ERROR: f64 = 0.035;
/// Radians per second.
const TURN_RATE: f64 = 7.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum Mode {
    #[default]
    Hold,
    Path,
    Strafe,
    Retreat,
}

#[derive(Clone, Debug, Default)]
pub struct BotState {
    pub think: f64,
    pub aim: Option<u32>,
    pub feet: bool,
    pub lob: Option<(f64, f64)>,
    pub aim_off: (f64, f64),
    pub hold: u16,
    pub tap: Vec<(Slot, i32)>,
    pub jump: i32,
    pub mode: Mode,
    pub goal: Option<(f64, f64)>,
    pub path: Vec<(f64, f64)>,
    pub repath: f64,
    pub strafe: f64,
    pub strafe_t: f64,
    pub stuck: f64,
    pub last: V3,
    pub unstick: f64,
    pub unstick_dir: (f64, f64),
}

impl BotState {
    pub fn new(rng: &mut PyRandom, pos: V3) -> BotState {
        BotState { think: rng.uniform(0.0, 0.2), strafe: 1.0, last: pos, ..Default::default() }
    }
}

// ------------------------------------------------------- reading the kit

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Use {
    SelfBuff,
    Engage,
    Escape,
    Reload,
    EnemyAim,
    AllyAim,
    EitherAim,
    EnemiesNear,
    AlliesNear,
    HoldBarrier,
    ZoneAlly,
    ZoneSelf,
    Wall,
}

/// How a bot should use one ability.
#[derive(Clone, Debug)]
pub struct Profile {
    pub ability: usize,
    pub slot: Slot,
    pub hold: bool,
    pub cost: Vec<(Name, f64)>,
    pub kind: Use,
    pub range: f64,
    pub radius: f64,
    pub lob: Option<(f64, f64)>,
    pub heal: bool,
    pub defensive: bool,
    pub feet: bool,
    pub cone: f64,
    pub near: f64,
    pub far: f64,
    pub min: i64,
    /// A charged ability: how long a bot holds it before letting go, in seconds.
    pub draw: Option<f64>,
}

fn status_of(e: &EffectDef) -> Option<&str> {
    match &e.body {
        EffectBody::Status { status, .. } => Some(status),
        _ => None,
    }
}

/// (helps, harms): what an entity does to the people it touches.
pub fn entity_tone(hdef: &HeroDef, edef: &EntityDef, depth: usize) -> (bool, bool) {
    let mut lists = edef.hits.all();
    for rule in &edef.on_enter {
        lists.extend(rule.effects.iter());
    }
    for fx in [&edef.while_inside, &edef.on_tick].into_iter().flatten() {
        lists.extend(fx.effects.iter());
    }
    if let Some((_, strike)) = edef.behaviour.as_ref().and_then(|b| b.strike.as_ref()) {
        lists.extend(strike.iter()); // something that goes and hits people
    }
    let mut helps = is_helpful(lists.iter().copied());
    let mut harms = lists.iter().any(|e| matches!(e.kind, EffectKind::Damage | EffectKind::Move))
        || lists.iter().any(|e| {
            e.kind == EffectKind::Status && {
                let s = status_of(e).unwrap_or("");
                !DEFENSIVE.contains(&s) && s != "damage_boost" && s != "hasted"
            }
        });
    for step in edef.on_end.iter().flatten() {
        match step {
            Step::Burst(body) => {
                let sub = body.hits.all();
                let sub_helps = is_helpful(sub.iter().copied());
                helps = helps || sub_helps;
                harms = harms || (sub.iter().any(|e| matches!(e.kind, EffectKind::Damage | EffectKind::Move | EffectKind::Status)) && !sub_helps);
            }
            Step::Deploy(body) if depth < 3 => {
                let (h2, m2) = entity_tone(hdef, &hdef.entities[body.entity], depth + 1);
                helps = helps || h2;
                harms = harms || m2;
            }
            _ => {}
        }
    }
    (helps, harms)
}

fn heals<'a>(effects: impl IntoIterator<Item = &'a EffectDef>) -> bool {
    effects.into_iter().any(|e| match &e.body {
        EffectBody::Resource { resource, delta } => &**resource == "health" && *delta > 0.0,
        EffectBody::Status { status, .. } => &**status == "regenerating",
        _ => false,
    })
}

/// Guess how a bot should use one ability.
fn classify(hdef: &HeroDef, index: usize, ab: &AbilityDef) -> Profile {
    let slot = ab.slot;
    let mut p = Profile {
        ability: index,
        slot,
        hold: matches!(ab.trigger, Trigger::Hold),
        cost: ab.cost.clone(),
        kind: Use::SelfBuff,
        range: 0.0,
        radius: 0.0,
        lob: None,
        heal: false,
        defensive: false,
        feet: false,
        cone: 0.1,
        near: 0.0,
        far: 0.0,
        min: if slot == Slot::Ultimate { 2 } else { 1 },
        // held to draw: a bot holds it for most of the draw
        draw: ab.charge.as_ref().map(|c| c.max * 0.7),
    };
    let nothing = [Step::Wait(0.0)];
    let mut steps: &[Step] = &ab.steps;
    // judge an ability that starts with a choice by its first branch
    while let Some(Step::If { do_, else_, .. }) = steps.first() {
        steps = if !do_.is_empty() {
            do_
        } else if !else_.is_empty() {
            else_
        } else {
            &nothing
        };
    }
    match &steps[0] {
        Step::SelfFx(effects) => {
            let moves: Vec<&MoveDef> = effects
                .iter()
                .filter_map(|e| match &e.body {
                    EffectBody::Move(m) => Some(m),
                    _ => None,
                })
                .collect();
            let follow_up = steps.len() > 1 && matches!(steps[1], Step::Swing(_) | Step::Burst(_) | Step::WaitFor(_));
            if !moves.is_empty() && follow_up {
                p.kind = Use::Engage;
                p.near = 3.0;
                p.far = 11.0;
            } else if !moves.is_empty() && moves[0].direction.as_deref() == Some("back") {
                p.kind = Use::Escape;
            } else if !moves.is_empty() {
                p.kind = Use::Engage;
                p.near = 5.0;
                p.far = 14.0;
            } else if slot == Slot::Reload {
                p.kind = Use::Reload;
            } else {
                let statuses: Vec<&str> = effects.iter().filter_map(status_of).collect();
                p.defensive = !statuses.is_empty() && statuses.iter().all(|s| DEFENSIVE.contains(s));
            }
        }
        Step::Ray(body) => {
            if body.affects & ENEMIES != 0 {
                p.kind = Use::EnemyAim;
                p.range = body.range * 0.9;
                p.cone = 0.06 + body.radius.unwrap_or(0.0) * 0.15;
            } else {
                p.kind = Use::AllyAim;
                p.range = body.range * 0.9;
                p.cone = 0.15;
                p.heal = heals(body.hits.all());
            }
        }
        Step::Cone(body) => {
            let (enemies, allies) = (body.affects & ENEMIES != 0, body.affects & ALLIES != 0);
            p.kind = if enemies && allies {
                Use::EitherAim
            } else if enemies {
                Use::EnemyAim
            } else {
                Use::AllyAim
            };
            p.range = body.range * 0.9;
            p.cone = 0.25;
            p.heal = heals(body.hits.all());
        }
        Step::Swing(body) => {
            let at = body.at.unwrap_or([0.0, 1.0, 1.0]);
            let reach = at[2]
                + match body.shape.kind {
                    ShapeKind::Box => body.shape.size.unwrap()[2] / 2.0,
                    _ => body.shape.radius.unwrap(),
                };
            p.kind = Use::EnemyAim;
            p.range = reach * 0.85;
            p.cone = 0.5;
        }
        Step::Burst(body) => {
            let effects = body.hits.all();
            if body.at.as_deref().unwrap_or("self") == "self" {
                p.kind = if is_helpful(effects.iter().copied()) { Use::AlliesNear } else { Use::EnemiesNear };
                p.radius = body.radius;
                p.heal = heals(effects);
            } else {
                p.kind = Use::EnemyAim;
                p.range = body.range.unwrap_or(20.0) * 0.9;
                p.cone = 0.2;
            }
        }
        Step::Deploy(body) => {
            let edef = &hdef.entities[body.entity];
            let at = body.at.unwrap_or(Place::Muzzle);
            let (helps, harms) = entity_tone(hdef, edef, 0);
            if body.while_held {
                p.kind = Use::HoldBarrier;
            } else if at == Place::Muzzle {
                let speed = edef.speed.unwrap_or(20.0);
                let gs = edef.gravity_scale.unwrap_or(1.0);
                let reach = if gs > 0.05 {
                    p.lob = Some((speed, gs));
                    pymin(0.8 * speed * speed / (18.0 * gs), 30.0)
                } else {
                    pymin(speed * edef.lifetime.unwrap_or(2.0), 40.0) * 0.9
                };
                p.kind = if helps && harms {
                    Use::EitherAim
                } else if helps {
                    Use::AllyAim
                } else {
                    Use::EnemyAim
                };
                p.range = reach;
                p.cone = 0.08;
                p.heal = helps;
            } else if at == Place::GroundAtAim || at == Place::AimPoint {
                p.range = body.range.unwrap_or(20.0);
                p.feet = true;
                if helps {
                    p.kind = Use::ZoneAlly;
                    p.cone = 0.3;
                } else if harms {
                    p.kind = Use::EnemyAim;
                    p.cone = 0.25;
                } else {
                    p.kind = Use::Wall;
                    p.cone = 0.3;
                }
            } else {
                p.kind = Use::ZoneSelf;
            }
        }
        _ => {}
    }
    p
}

/// A hero definition's ability profiles (in the order a bot considers them)
/// and the distance it likes to fight at.
pub fn profiles(hdef: &HeroDef) -> (Vec<Profile>, f64) {
    let mut found: Vec<Profile> =
        hdef.abilities.iter().enumerate().filter(|(_, ab)| ab.slot != Slot::Passive).map(|(i, ab)| classify(hdef, i, ab)).collect();
    found.sort_by_key(|p| SLOT_ORDER.iter().position(|s| *s == p.slot).unwrap());
    let pref = match found.iter().find(|p| p.slot == Slot::Primary) {
        Some(primary) if primary.kind == Use::EnemyAim => pymin(pymax(primary.range * 0.7, 1.2), 22.0),
        _ => 12.0,
    };
    (found, pref)
}

// ------------------------------------------------------------- thinking

/// Bots decide what to press.
pub fn controllers_system(world: &mut World) {
    for id in world.hero_ids() {
        if world.entities[&id].h().controller == Controller::Bot {
            think(world, id);
        }
    }
}

fn think(world: &mut World, id: u32) {
    let playing = world.m.phase == Phase::Playing;
    let dt = world.dt;
    let decide_now = {
        let h = world.ent_mut(id).unwrap().h_mut();
        if !h.alive || !playing {
            h.input.buttons = 0;
            h.input.move_x = 0.0;
            h.input.move_z = 0.0;
            h.bot.hold = 0;
            h.bot.tap.clear();
            return;
        }
        h.bot.think -= dt;
        h.bot.think <= 0.0
    };
    if decide_now {
        let interval = 0.12 + world.rng.random() * 0.06;
        world.ent_mut(id).unwrap().h_mut().bot.think = interval;
        decide(world, id, interval);
    }
    steer(world, id);
}

fn chest(h: &Entity) -> V3 {
    [h.pos[0], h.pos[1] + h.body.as_ref().unwrap().height.unwrap() * 0.6, h.pos[2]]
}

fn aim_angles(world: &World, hero: &Entity, target: &Entity, feet: bool, lob: Option<(f64, f64)>) -> (f64, f64) {
    let eye = hero.eye();
    let p = if feet { [target.pos[0], target.pos[1] + 0.05, target.pos[2]] } else { chest(target) };
    let (mut yaw, mut pitch) = vecm::yaw_pitch_to(eye, p);
    if target.id == hero.id {
        yaw = hero.h().input.yaw;
    }
    if let Some((speed, gs)) = lob {
        // the launch angle that lands an arcing shot on the target (low arc)
        let g = world.gravity * gs;
        let dx = vecm::dist_xz(eye, p);
        let dy = p[1] - eye[1];
        if g > 0.0 && speed > 0.0 && dx > 0.5 {
            let v2 = speed * speed;
            let disc = v2 * v2 - g * (g * dx * dx + 2.0 * dy * v2);
            pitch = if disc >= 0.0 { (v2 - disc.sqrt()).atan2(g * dx) } else { PI / 4.0 };
        }
    }
    (yaw, pitch)
}

pub fn nav(world: &mut World) -> Arc<NavGrid> {
    if world.nav.is_none() {
        world.nav = Some(Arc::new(NavGrid::new(world)));
    }
    world.nav.clone().unwrap()
}

fn decide(world: &mut World, id: u32, interval: f64) {
    let pack = world.pack.clone();
    let profiles = world.bot_profiles.clone();
    let mut rng = std::mem::replace(&mut world.rng, PyRandom::placeholder());
    let mut st = std::mem::take(&mut world.ent_mut(id).unwrap().h_mut().bot);
    let mut grid: Option<Arc<NavGrid>> = world.nav.clone();
    {
        let w: &World = world;
        let hero = &w.entities[&id];
        let hs = hero.h();
        let (profs, pref) = &profiles[hs.def];
        let pref = *pref;
        let eye = hero.eye();
        let mut enemies: Vec<&Entity> = w.heroes().filter(|h| h.team != hero.team && h.h().alive).collect();
        if ruleset::has_status(hero, "blinded") {
            enemies.clear(); // sees nobody
        } else {
            let hidden = ruleset::hidden_from(w, hero.team);
            if !hidden.is_empty() {
                enemies.retain(|h| !hidden.contains(&h.id));
            }
        }
        let allies: Vec<&Entity> = w.heroes().filter(|h| h.team == hero.team && h.id != id && h.h().alive).collect();
        let revealed = w.m.revealed(hero.team);
        let sees = |h: &Entity| w.los(eye, chest(h));
        let dist = |h: &Entity| vecm::dist(hero.pos, h.pos);
        let nearest = |list: &[&'_ Entity]| -> Option<usize> {
            let mut best: Option<(usize, f64)> = None;
            for (i, h) in list.iter().enumerate() {
                let d = dist(h);
                if best.is_none_or(|b| d < b.1) {
                    best = Some((i, d));
                }
            }
            best.map(|b| b.0)
        };

        let mut enemy: Option<&Entity> = None;
        let mut best = 1e9;
        for h in &enemies {
            let score = if sees(h) || revealed { dist(h) } else { dist(h) + 25.0 };
            if score < best {
                enemy = Some(h);
                best = score;
            }
        }
        let enemy_dist = enemy.map(dist).unwrap_or(1e9);
        let enemy_vis = enemy.is_some_and(sees);
        let in_combat = enemy_vis && enemy_dist < 30.0;

        let mut needy: Option<&Entity> = None;
        let mut worst = 0.85;
        for h in &allies {
            let f = ruleset::fraction(h, "health");
            if f < worst && dist(h) < 30.0 && sees(h) {
                needy = Some(h);
                worst = f;
            }
        }
        let my_hp = ruleset::fraction(hero, "health");

        // Should this ability be used now? Returns (use it, aim target).
        let want = |p: &Profile, rng: &mut PyRandom| -> (bool, Option<&Entity>) {
            match p.kind {
                Use::EnemyAim => (enemy_vis && enemy_dist <= p.range, enemy),
                Use::AllyAim => {
                    if p.heal {
                        return (needy.is_some_and(|n| dist(n) <= p.range), needy);
                    }
                    let ally = nearest(&allies).map(|i| allies[i]);
                    (in_combat && ally.is_some_and(|a| dist(a) <= p.range && sees(a)), ally)
                }
                Use::EitherAim => {
                    if needy.is_some_and(|n| dist(n) <= p.range) {
                        return (true, needy);
                    }
                    (enemy_vis && enemy_dist <= p.range, enemy)
                }
                Use::EnemiesNear => {
                    let n = enemies.iter().filter(|h| dist(h) <= p.radius * 0.85).count() as i64;
                    (n >= p.min, None)
                }
                Use::AlliesNear => {
                    let group: Vec<&&Entity> = allies.iter().filter(|h| dist(h) <= p.radius * 0.9).collect();
                    if p.heal {
                        let hurt = group.iter().filter(|h| ruleset::fraction(h, "health") < 0.75).count() as i64 + (my_hp < 0.75) as i64;
                        return (hurt >= p.min, None);
                    }
                    (in_combat && !group.is_empty(), None)
                }
                Use::SelfBuff => {
                    if p.defensive {
                        (in_combat && my_hp < 0.65, None)
                    } else {
                        (in_combat && enemy_dist < 25.0, None)
                    }
                }
                Use::Escape => (enemy_vis && enemy_dist < 6.0, None),
                Use::Engage => (enemy_vis && p.near < enemy_dist && enemy_dist < p.far, enemy),
                Use::Reload => match hero.pool("ammo") {
                    Some(pool) if pool.value < pool.max => (pool.value <= 0.0 || (pool.value < pool.max * 0.35 && !in_combat), None),
                    _ => (false, None),
                },
                Use::HoldBarrier => (in_combat && hero.pool("barrier").is_none_or(|pool| pool.value > pool.max * 0.15), None),
                Use::ZoneSelf => (in_combat && enemy_dist < 20.0, None),
                Use::ZoneAlly => {
                    let mut who = needy.filter(|n| dist(n) <= p.range);
                    if who.is_none() && my_hp < 0.6 && in_combat {
                        who = Some(hero);
                    }
                    (who.is_some(), who)
                }
                Use::Wall => (enemy_vis && 5.0 < enemy_dist && enemy_dist < p.range + 5.0 && rng.random() < 0.3, enemy),
            }
        };

        let mut aim: Option<&Entity> = None;
        let (mut feet, mut lob) = (false, None);
        let mut hold = 0u16;
        let mut pressed = false;
        let busy = hs.seq.is_some();
        let hdef = &pack.heroes[hs.def];
        for p in profs {
            if !crate::abilities::in_use(hs, hdef, p.ability) {
                continue; // not in this form, or not the option chosen for its slot
            }
            if hs.ab[p.ability].cd > 0.05 {
                continue;
            }
            if p.cost.iter().any(|(res, amount)| ruleset::resource(hero, res) < *amount) {
                continue;
            }
            let (use_it, target) = want(p, &mut rng);
            if !use_it {
                continue;
            }
            if let Some(target) = target {
                if aim.is_some_and(|a| a.id != target.id) {
                    continue; // already turning toward someone else
                }
                if aim.is_none() {
                    aim = Some(target);
                    feet = p.feet;
                    lob = p.lob;
                }
                let (yaw, pitch) = aim_angles(w, hero, target, p.feet, p.lob);
                let off = vecm::angle_diff(yaw, hs.input.yaw).abs() + (pitch - hs.input.pitch).abs();
                if off > p.cone + 0.05 {
                    continue; // not lined up yet; keep turning
                }
            }
            if p.hold {
                hold |= p.slot.bit();
            } else if !pressed && !busy {
                let ticks = match p.draw {
                    Some(draw) => 3.max((draw / w.dt) as i32),
                    None => 3,
                };
                match st.tap.iter_mut().find(|(s, _)| *s == p.slot) {
                    Some(t) => t.1 = ticks,
                    None => st.tap.push((p.slot, ticks)),
                }
                pressed = true;
            }
        }
        if aim.is_none() && enemy.is_some() {
            aim = enemy;
        }
        st.aim = aim.map(|a| a.id);
        st.feet = feet;
        st.lob = lob;
        st.hold = hold;
        st.aim_off = (rng.gauss(0.0, AIM_ERROR), rng.gauss(0.0, AIM_ERROR * 0.6));

        // ---- where to go
        let mut goal: Option<V3> = None;
        let mut mode = Mode::Hold;
        if pack.heroes[hs.def].role == "healer" && !allies.is_empty() {
            let anchor = needy.unwrap_or_else(|| allies[nearest(&allies).unwrap()]);
            if dist(anchor) > 9.0 || !sees(anchor) {
                goal = Some(anchor.pos);
                mode = Mode::Path;
            } else if enemy_vis && enemy_dist < 5.0 {
                mode = Mode::Retreat;
            } else {
                mode = Mode::Strafe;
            }
        } else if let Some(enemy) = enemy {
            if !enemy_vis || enemy_dist > pref {
                goal = Some(enemy.pos);
                mode = Mode::Path;
            } else if pref > 6.0 && enemy_dist < pref * 0.45 {
                mode = Mode::Retreat;
            } else {
                mode = Mode::Strafe;
            }
        }
        // the game mode may want this bot somewhere (a flag, a hill): it walks there, still
        // shooting at whatever it sees, and once there it fights without wandering off
        if let Some((ox, oz, near)) = ruleset::bot_goal(w, hero, &mut grid) {
            if !(pack.heroes[hs.def].role == "healer" && !allies.is_empty() && mode == Mode::Path) {
                if hypot(hero.pos[0] - ox, hero.pos[2] - oz) > near {
                    goal = Some([ox, 0.0, oz]);
                    mode = Mode::Path;
                } else if mode == Mode::Path || mode == Mode::Retreat {
                    mode = if enemy_vis { Mode::Strafe } else { Mode::Hold };
                }
            }
        }
        st.mode = mode;

        let here = (hero.pos[0], hero.pos[2]);
        st.repath -= interval;
        if mode == Mode::Path {
            let goal = goal.unwrap();
            let target_xz = (goal[0], goal[2]);
            let g = grid.get_or_insert_with(|| Arc::new(NavGrid::new(w))).clone();
            let stale = match st.goal {
                None => true,
                Some(old) => st.repath <= 0.0 || hypot(old.0 - target_xz.0, old.1 - target_xz.1) > 3.0,
            };
            if stale {
                st.goal = Some(target_xz);
                st.repath = 0.6;
                st.path = if g.clear_line(here, target_xz) { vec![target_xz] } else { g.path(here, target_xz) };
            }
            while st.path.len() > 1 && hypot(st.path[0].0 - here.0, st.path[0].1 - here.1) < 0.9 {
                st.path.remove(0);
            }
            // skip ahead to the furthest waypoint in a straight line
            let mut i = st.path.len().min(4) as i64 - 1;
            while i > 0 {
                if g.clear_line(here, st.path[i as usize]) {
                    st.path.drain(..i as usize);
                    break;
                }
                i -= 1;
            }
            let moved = hypot(hero.pos[0] - st.last[0], hero.pos[2] - st.last[2]);
            st.stuck = if moved < interval * 1.0 { st.stuck + interval } else { 0.0 };
            if st.stuck > 0.6 {
                // walked into something: hop and sidestep
                st.stuck = 0.0;
                st.jump = 3;
                let angle = rng.uniform(0.0, 2.0 * PI);
                st.unstick = 0.5;
                st.unstick_dir = (angle.cos(), angle.sin());
            }
        } else {
            st.goal = None;
            st.stuck = 0.0;
        }
        st.last = hero.pos;
        st.strafe_t -= interval;
        if st.strafe_t <= 0.0 {
            st.strafe_t = rng.uniform(0.6, 1.8);
            st.strafe = [-1.0, 1.0][rng.choice_index(2)];
        }
        if in_combat && rng.random() < 0.02 {
            st.jump = 2;
        }
    }
    world.nav = grid;
    world.rng = rng;
    world.ent_mut(id).unwrap().h_mut().bot = st;
}

/// Every tick: turn toward the aim target, set the move axes and buttons.
fn steer(world: &mut World, id: u32) {
    let dt = world.dt;
    let mut st = std::mem::take(&mut world.ent_mut(id).unwrap().h_mut().bot);
    let (yaw, pitch, mut mv) = {
        let w: &World = world;
        let hero = &w.entities[&id];
        let inp = &hero.h().input;
        let target = st.aim.and_then(|a| w.ent(a));
        let mut mv = (0.0, 0.0);
        let here = (hero.pos[0], hero.pos[2]);
        if st.unstick > 0.0 {
            st.unstick -= dt;
            mv = st.unstick_dir;
        } else if st.mode == Mode::Path && !st.path.is_empty() {
            let (dx, dz) = (st.path[0].0 - here.0, st.path[0].1 - here.1);
            let n = hypot(dx, dz);
            if n > 0.05 {
                mv = (dx / n, dz / n);
            }
        }
        let (yaw, pitch) = match target {
            Some(t) if t.alive_flag() => {
                let (y, p) = aim_angles(w, hero, t, st.feet, st.lob);
                (y + st.aim_off.0, p + st.aim_off.1)
            }
            _ => {
                if mv != (0.0, 0.0) {
                    (mv.0.atan2(mv.1), 0.0)
                } else {
                    (inp.yaw, 0.0)
                }
            }
        };
        (yaw, pitch, mv)
    };
    let h = world.ent_mut(id).unwrap().h_mut();
    let inp = &mut h.input;
    let turn = TURN_RATE * dt;
    inp.yaw += vecm::clamp(vecm::angle_diff(yaw, inp.yaw), -turn, turn);
    inp.pitch = vecm::clamp(inp.pitch + vecm::clamp(pitch - inp.pitch, -turn, turn), -1.4, 1.4);

    let (s, c) = (inp.yaw.sin(), inp.yaw.cos());
    if st.unstick <= 0.0 {
        if st.mode == Mode::Strafe {
            mv = (c * st.strafe, -s * st.strafe);
        } else if st.mode == Mode::Retreat {
            mv = (-s + c * st.strafe * 0.5, -c - s * st.strafe * 0.5);
        }
    }
    inp.move_x = mv.0 * c - mv.1 * s;
    inp.move_z = mv.0 * s + mv.1 * c;

    let mut buttons = st.hold;
    for t in st.tap.iter_mut() {
        buttons |= t.0.bit();
        t.1 -= 1;
    }
    st.tap.retain(|t| t.1 > 0);
    if st.jump > 0 {
        st.jump -= 1;
        buttons |= Slot::Jump.bit();
    }
    inp.buttons = buttons;
    h.bot = st;
}
