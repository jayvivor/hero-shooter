//! The base ruleset: what resources, statuses and effects mean by default.
//!
//! A ruleset is the authority on meaning. Heroes only request effects; this
//! module decides what each one does. The numbers come from the pack's
//! `ruleset.yaml`. The standard pack's scoring and win condition (a Python
//! class in the prototype) are built in as `Scoring::TeamDeathmatch`.
//!
//! All match state lives in `world.m`, and all per-entity state on the
//! entity, so the kernel can snapshot and restore it.
use std::sync::Arc;

use crate::contracts::{submit, Effect, Outcome};
use crate::defs::*;
use crate::forms;
use crate::nav::NavGrid;
pub use crate::rides::riders_of;
use crate::rides;
use crate::things;
use crate::vecm::{self, hypot, pymax, pymin, pymod, radians, PI, V3};
use crate::walker;
use crate::world::{Entity, Event, Flag, FlagState, Hill, HillStage, Kind, Phase, Pool, Status, World};

const STATUS_TAG: &str = "status";

// --------------------------------------------------------------------- setup

pub fn setup(world: &mut World) {
    let teams = world.pack.teams.len();
    world.m.phase = Phase::Warmup;
    world.m.countdown = world.pack.rules.warmup;
    world.m.time = 0.0;
    world.m.scores = vec![0; teams];
    world.m.winner = None;
    world.m.respawns.clear();
    world.m.reveals.clear();
    world.m.spawn_index = vec![0; teams];
    world.m.packs = world.pack.map.zones.iter().filter(|z| z.name == "health").map(|_| 0.0).collect();
    world.m.flag = None;
    world.m.hill = None;
    let pack = world.pack.clone();
    match pack.rules.scoring {
        Scoring::Capture => {
            let home = zone(&pack, "flag", None).expect("capture the flag needs a `flag` zone").at;
            world.m.flag = Some(Flag { state: FlagState::Home, pos: [home.0, 0.0, home.1], carrier: None, timer: 0.0, hold: 0.0 });
        }
        Scoring::Hill => {
            world.m.hill =
                Some(Hill {
                    owner: None,
                    claimer: None,
                    claim: 0.0,
                    meter: vec![0.0; teams],
                    secure: 0.0,
                    stage: HillStage::Normal,
                    penalty: 0.0,
                    open: world.pack.rules.unlock_time <= 0.0,
                });
        }
        _ => {}
    }
}

// ------------------------------------------------------ game mode: objectives
// A map can name areas ("zones": a circle on the ground, sometimes owned by a
// team). The modes that play around them keep all their state in `world.m`,
// like everything else, so it is in snapshots and replays with no extra work.

/// The first zone with this name (and, if given, this team).
pub fn zone<'a>(pack: &'a Pack, name: &str, team: Option<&str>) -> Option<&'a Zone> {
    pack.map.zones.iter().find(|z| z.name == name && (team.is_none() || z.team.as_deref() == team))
}

/// (team, the living heroes of that team standing in the zone), teams in the
/// order their first hero was found. Height does not matter.
pub fn teams_in(world: &World, zone: &Zone) -> Vec<(u8, Vec<u32>)> {
    let mut found: Vec<(u8, Vec<u32>)> = Vec::new();
    for h in world.heroes() {
        if h.alive_flag() && hypot(h.pos[0] - zone.at.0, h.pos[2] - zone.at.1) <= zone.radius {
            let team = h.team.unwrap_or(0);
            match found.iter_mut().find(|f| f.0 == team) {
                Some(f) => f.1.push(h.id),
                None => found.push((team, vec![h.id])),
            }
        }
    }
    found
}

/// Tell every view something about the objective (a feed line, a sound).
fn announce(world: &mut World, text: String, team: Option<u8>, sound: &'static str, big: bool) {
    world.emit(Event::Objective { text, team, sound: Some(sound), big });
}

/// Once a tick while a round is being played: the game mode's own rules.
pub fn tick_mode(world: &mut World, dt: f64) {
    match world.pack.rules.scoring {
        Scoring::Capture => {
            let mut flag = world.m.flag.take().expect("capture the flag keeps a flag");
            tick_capture(world, &mut flag, dt);
            world.m.flag = Some(flag);
        }
        Scoring::Hill => {
            let mut hill = world.m.hill.take().expect("king of the hill keeps a hill");
            tick_hill(world, &mut hill, dt);
            world.m.hill = Some(hill);
        }
        _ => {}
    }
}

fn send_flag_home(pack: &Pack, flag: &mut Flag) {
    let home = zone(pack, "flag", None).expect("capture the flag needs a `flag` zone").at;
    *flag = Flag { state: FlagState::Home, pos: [home.0, 0.0, home.1], carrier: None, timer: 0.0, hold: 0.0 };
}

fn drop_flag(world: &mut World, flag: &mut Flag, who: Option<String>) {
    flag.state = FlagState::Dropped;
    flag.carrier = None;
    flag.hold = 0.0;
    flag.timer = world.pack.rules.flag_return_time.unwrap_or(20.0);
    announce(world, format!("{} dropped the flag", who.unwrap_or_else(|| "Someone".into())), None, "break", false);
}

/// Capture the flag: one flag starts in the middle. Touch it to carry it; it
/// drops where its carrier is defeated. Hold it in your team's goal with no
/// enemy inside to score, after which it is gone for a while.
fn tick_capture(world: &mut World, flag: &mut Flag, dt: f64) {
    let pack = world.pack.clone();
    let rules = &pack.rules;
    match flag.state {
        FlagState::Away => {
            flag.timer -= dt;
            if flag.timer <= 0.0 {
                send_flag_home(&pack, flag);
                announce(world, "The flag is back in the middle".into(), None, "round_start", true);
            }
        }
        FlagState::Carried => {
            let found = flag.carrier.and_then(|c| world.ent(c));
            let Some(carrier) = found.filter(|c| c.alive_flag()) else {
                let who = found.map(|c| c.name.to_string());
                drop_flag(world, flag, who);
                return;
            };
            let (id, team, who) = (carrier.id, carrier.team.unwrap_or(0), carrier.name.to_string());
            flag.pos = carrier.pos;
            let team_name = pack.team_name(team);
            let goal = zone(&pack, "goal", Some(team_name)).expect("capture the flag needs a goal for each team");
            let inside = teams_in(world, goal);
            let holding = inside.iter().any(|(t, ids)| *t == team && ids.contains(&id));
            let contested = inside.iter().any(|(t, _)| *t != team);
            flag.hold = if holding && !contested { flag.hold + dt } else { 0.0 };
            if flag.hold >= rules.capture_time {
                world.m.scores[team as usize] += 1;
                flag.state = FlagState::Away;
                flag.carrier = None;
                flag.hold = 0.0;
                flag.timer = rules.flag_downtime;
                announce(world, format!("{who} captured the flag for {team_name}"), Some(team), "victory", true);
                if world.m.scores[team as usize] >= rules.score_to_win {
                    end_round(world, Some(team));
                }
            }
        }
        FlagState::Home | FlagState::Dropped => {
            // at home or lying where it fell: the first hero to touch it takes it
            let [fx, fy, fz] = flag.pos;
            let mut taker: Option<(u32, String, Option<u8>)> = None;
            let mut best = rules.pickup_radius;
            for h in world.heroes() {
                if !h.alive_flag() || (h.pos[1] - fy).abs() > 2.5 {
                    continue;
                }
                let d = hypot(h.pos[0] - fx, h.pos[2] - fz);
                if d <= best {
                    taker = Some((h.id, h.name.to_string(), h.team));
                    best = d;
                }
            }
            if let Some((id, who, team)) = taker {
                flag.state = FlagState::Carried;
                flag.carrier = Some(id);
                flag.hold = 0.0;
                flag.timer = 0.0;
                announce(world, format!("{who} has the flag"), team, "pickup", false);
            } else if flag.state == FlagState::Dropped && rules.flag_return_time.unwrap_or(0.0) > 0.0 {
                flag.timer -= dt;
                if flag.timer <= 0.0 {
                    send_flag_home(&pack, flag);
                    announce(world, "The flag went back to the middle".into(), None, "expire", false);
                }
            }
        }
    }
}

/// King of the hill: a team claims the hill by standing on it alone for a
/// while, and keeps it until the other team does the same. Owning it fills a
/// meter; with a full meter the owner wins once no enemy has touched the hill
/// for a moment. Three time limits stop a fight lasting for ever.
fn tick_hill(world: &mut World, hill: &mut Hill, dt: f64) {
    let pack = world.pack.clone();
    let rules = &pack.rules;
    let transfer = rules.transfer_time;
    let area = zone(&pack, "hill", None).expect("king of the hill needs a `hill` zone");
    let on_hill: Vec<u8> = teams_in(world, area).into_iter().map(|f| f.0).collect();

    // the hill cannot be claimed until `unlock_time` into the round, so getting there first is not enough
    if !hill.open && world.m.time >= rules.unlock_time {
        hill.open = true;
        announce(world, "The hill is open".into(), None, "ult_ready", true);
    }

    // claiming: one team on the hill, alone, that does not already own it
    let alone = if on_hill.len() == 1 && hill.open { Some(on_hill[0]) } else { None };
    if alone.is_some() && alone != hill.owner {
        if hill.claimer != alone {
            hill.claimer = alone;
            hill.claim = 0.0;
        }
        hill.claim += dt;
        if hill.claim >= transfer {
            hill.owner = alone;
            hill.claimer = None;
            hill.claim = 0.0;
            hill.secure = 0.0;
            announce(world, format!("{} holds the hill", pack.team_name(alone.unwrap())), alone, "buff", true);
        }
    } else {
        hill.claimer = None;
        hill.claim = 0.0;
    }

    if let Some(owner) = hill.owner {
        let o = owner as usize;
        let was = hill.meter[o];
        hill.meter[o] = pymin(100.0, was + 100.0 * dt / rules.fill_time);
        world.m.scores[o] = hill.meter[o] as i64;
        if hill.meter[o] >= 100.0 {
            if was < 100.0 {
                announce(world, format!("{} must clear the hill to win", pack.team_name(owner)), Some(owner), "ult_ready", true);
            }
            let enemy_on_hill = on_hill.iter().any(|t| *t != owner);
            hill.secure = if enemy_on_hill { 0.0 } else { hill.secure + dt };
            if hill.secure >= transfer {
                end_round(world, Some(owner));
                return;
            }
        }
    }

    // the three time limits
    let t = world.m.time;
    if hill.stage == HillStage::Normal && t >= rules.soft_limit {
        hill.stage = HillStage::Soft;
        announce(world, "Overtime: every defeat makes respawns slower".into(), None, "ult_ready", true);
    }
    if hill.stage == HillStage::Soft && t >= rules.firm_limit {
        hill.stage = HillStage::Firm;
        announce(world, "Sudden death: no more respawns".into(), None, "ult_ready", true);
    }
}

/// Seconds until a defeated hero comes back, or None for not at all.
fn respawn_delay(world: &mut World) -> Option<f64> {
    let rules = &world.pack.rules;
    let (respawn_time, penalty) = (rules.respawn_time, rules.overtime_penalty);
    match world.m.hill.as_mut() {
        Some(hill) if rules.scoring == Scoring::Hill => {
            if hill.stage == HillStage::Firm {
                return None;
            }
            if hill.stage == HillStage::Soft {
                hill.penalty += penalty;
            }
            Some(respawn_time + hill.penalty)
        }
        _ => Some(respawn_time),
    }
}

/// Where the game mode wants this bot: (x, z, how close is close enough), or
/// None to leave it to fight as it likes.
pub fn bot_goal(world: &World, hero: &Entity, grid: &mut Option<Arc<NavGrid>>) -> Option<(f64, f64, f64)> {
    let pack = &world.pack;
    match pack.rules.scoring {
        Scoring::Capture => {
            let flag = world.m.flag.as_ref()?;
            if flag.state == FlagState::Away {
                let home = zone(pack, "flag", None)?.at;
                return Some((home.0, home.1, 12.0)); // wait near the middle
            }
            if flag.state != FlagState::Carried {
                return Some((flag.pos[0], flag.pos[2], 0.6)); // go and touch it
            }
            let carrier = world.ent(flag.carrier?)?;
            let goal = zone(pack, "goal", carrier.team.map(|t| pack.team_name(t)))?;
            if carrier.id == hero.id {
                Some((goal.at.0, goal.at.1, goal.radius * 0.4))
            } else if carrier.team == hero.team {
                Some((carrier.pos[0], carrier.pos[2], 7.0)) // stay with the carrier
            } else if hero.id % 2 == 1 {
                Some((goal.at.0, goal.at.1, goal.radius * 0.6)) // half the team stands in the goal to block it
            } else {
                Some((carrier.pos[0], carrier.pos[2], 9.0)) // the rest hunt the carrier
            }
        }
        Scoring::Hill => {
            // each bot gets its own spot on the hill, so they do not all push for the middle
            let z = zone(pack, "hill", None)?;
            let g = grid.get_or_insert_with(|| Arc::new(NavGrid::new(world))).clone();
            for k in 0..8 {
                let angle = pymod(hero.id as f64 * 2.399963 + k as f64 * 0.785398, 2.0 * PI);
                let x = z.at.0 + angle.sin() * z.radius * 0.6;
                let y = z.at.1 + angle.cos() * z.radius * 0.6;
                let (ix, iz) = g.cell_of(x, y);
                if g.free(ix, iz) {
                    return Some((x, y, 1.5));
                }
            }
            Some((z.at.0, z.at.1, z.radius * 0.8))
        }
        _ => None,
    }
}

/// Create an entity's pools from its definition. A pool this ruleset has
/// never heard of is a plain number between zero and its max.
pub fn init_resources(rules: &Rules, resdefs: &[(Name, ResDef)]) -> Vec<(Name, Pool)> {
    resdefs
        .iter()
        .map(|(name, d)| {
            let top = d.max;
            let start = d.start.or_else(|| rules.resource(name).and_then(|r| r.start)).unwrap_or(Start::Max);
            let value = match start {
                Start::Max => top,
                Start::Value(v) => v,
            };
            (name.clone(), Pool { value, max: top, start: value, regen: d.regen, regen_delay: d.regen_delay, since: 999.0 })
        })
        .collect()
}

/// Give a hero the pools the ruleset says every hero has (a resource with a
/// `max` of its own), unless the hero's file already lists them.
pub fn add_shared_pools(rules: &Rules, pools: &mut Vec<(Name, Pool)>) {
    for (rname, rule) in &rules.resources {
        let Some(top) = rule.max else { continue };
        if pools.iter().any(|(n, _)| &**n == rname.as_str()) {
            continue;
        }
        let value = match rule.start {
            Some(Start::Max) => top,
            Some(Start::Value(v)) => v,
            None => 0.0,
        };
        pools.push((name(rname), Pool { value, max: top, start: value, regen: 0.0, regen_delay: 0.0, since: 999.0 }));
    }
}

// ------------------------------------------------------------------- queries

pub fn resource(e: &Entity, name: &str) -> f64 {
    e.pool(name).map(|p| p.value).unwrap_or(0.0)
}

pub fn fraction(e: &Entity, name: &str) -> f64 {
    match e.pool(name) {
        Some(p) if p.max > 0.0 => p.value / p.max,
        _ => 0.0,
    }
}

pub fn is_alive(e: &Entity) -> bool {
    e.active && e.alive_flag()
}

pub fn has_status(e: &Entity, name: &str) -> bool {
    e.hero.as_ref().is_some_and(|h| h.has_status(name))
}

pub fn strength(e: &Entity, name: &str) -> f64 {
    e.hero.as_ref().and_then(|h| h.statuses.iter().find(|(n, _)| &**n == name)).map(|(_, s)| s.strength).unwrap_or(0.0)
}

/// Does the hero hold a status whose rule says so (`stops: [move]`, `stops: [act]`)?
fn stopped(e: &Entity, rules: &Rules, pick: fn(&StatusRule) -> bool) -> bool {
    e.hero.as_ref().is_some_and(|h| h.statuses.iter().any(|(n, _)| rules.status(n).is_some_and(pick)))
}

pub fn can_act(e: &Entity, rules: &Rules) -> bool {
    !(has_status(e, "stunned") || has_status(e, "channeling") || (rules.any_stops && stopped(e, rules, |r| r.stops_act)))
}

pub fn can_move(e: &Entity, rules: &Rules) -> bool {
    !(has_status(e, "stunned")
        || has_status(e, "rooted")
        || has_status(e, "channeling")
        || (rules.any_stops && stopped(e, rules, |r| r.stops_move)))
}

/// May this hero use the ability in this slot? `silenced` leaves only plain
/// attacks; `pacified` leaves nothing (but the hero can still move).
pub fn can_use(e: &Entity, slot: Slot) -> bool {
    if has_status(e, "pacified") {
        return false;
    }
    matches!(slot, Slot::Primary | Slot::Melee | Slot::Reload) || !has_status(e, "silenced")
}

/// How a hero's statuses change its aim: (metres added to the width of its
/// shots, degrees of scatter added to them). `inspired` steadies, `mocked`
/// rattles; their strengths cancel.
pub fn aim_change(e: &Entity) -> (f64, f64) {
    let net = strength(e, "inspired") - strength(e, "mocked");
    if net == 0.0 {
        (0.0, 0.0)
    } else if net > 0.0 {
        (0.5 * net, 0.0)
    } else {
        (0.0, 5.0 * -net)
    }
}

/// A melee shape, made larger by `inspired` and smaller by `mocked`.
pub fn swing_shape(e: &Entity, shape: &ShapeDef) -> ShapeDef {
    let net = strength(e, "inspired") - strength(e, "mocked");
    let mut out = shape.clone();
    if net == 0.0 {
        return out;
    }
    let k = pymax(0.25, 1.0 + net);
    out.size = out.size.map(|s| [s[0] * k, s[1] * k, s[2] * k]);
    out.radius = out.radius.map(|r| r * k);
    out.height = out.height.map(|h| h * k);
    out
}

/// A hero turned something aside. Reported once per attacker per tick,
/// however many effects that one blow carried.
pub fn note_parry(world: &mut World, hero: u32, attacker: u32) {
    let tick = world.tick;
    let Some(h) = world.ent_mut(hero).and_then(|e| e.hero.as_mut()) else { return };
    if h.parry_seen.0 != tick || h.parry_seen.1.is_empty() {
        h.parry_seen = (tick, Vec::new());
    }
    if h.parry_seen.1.contains(&attacker) {
        return;
    }
    h.parry_seen.1.push(attacker);
    world.emit(Event::Parried { hero, attacker });
}

/// The heroes a team cannot see: those standing inside another team's veil.
/// A team that has a reveal sees everyone.
pub fn hidden_from(world: &World, team: Option<u8>) -> Vec<u32> {
    let mut hidden = Vec::new();
    if world.m.revealed(team) {
        return hidden;
    }
    for id in world.thing_ids() {
        let e = &world.entities[&id];
        if e.team.is_none() || e.team == team || !e.t().veil {
            continue;
        }
        let (h, t) = e.t().def;
        let reveal = world.pack.heroes[h].entities[t].veil_reveal;
        for hid in &e.t().inside {
            let Some(hero) = world.ent(*hid).filter(|h| h.kind == Kind::Hero && h.team != team) else { continue };
            if hidden.contains(hid) {
                continue;
            }
            // a veil that fails up close: one of the team standing near enough sees through it for all of them
            let near = reveal.is_some_and(|r| world.heroes().any(|v| v.team == team && v.alive_flag() && vecm::dist(v.pos, hero.pos) <= r));
            if !near {
                hidden.push(*hid);
            }
        }
    }
    hidden
}

pub fn move_speed_scale(e: &Entity) -> f64 {
    let mut k = 1.0;
    if has_status(e, "slowed") {
        k *= pymax(0.1, 1.0 - strength(e, "slowed"));
    }
    if has_status(e, "hasted") {
        k *= 1.0 + strength(e, "hasted");
    }
    k
}

// ------------------------------------------- the effect path, steps 2 to 5

/// Step 2: the source's statuses can change the effect.
pub fn source_modify(world: &World, eff: &mut Effect) {
    if eff.kind == EffectKind::Damage && !eff.has_tag(STATUS_TAG) {
        if let Some(src) = world.ent(eff.instigator) {
            if has_status(src, "damage_boost") {
                let k = 1.0 + strength(src, "damage_boost");
                if let EffectBody::Damage { amount } = &mut eff.body {
                    *amount *= k;
                }
            }
        }
    }
}

/// Step 3: the ruleset can change or cancel the effect.
pub fn review(world: &World, eff: &mut Effect) {
    let Some(target) = world.ent(eff.target).filter(|t| is_alive(t)) else {
        eff.cancel("no target");
        return;
    };
    if eff.kind == EffectKind::Damage {
        if world.m.phase != Phase::Playing {
            eff.cancel("round not in play");
            return;
        }
        let rules = &world.pack.rules;
        if let Some(inst) = world.ent(eff.instigator) {
            if target.team.is_some() && target.team == inst.team && !rules.friendly_fire {
                eff.cancel("friendly fire is off");
                return;
            }
            if inst.kind == Kind::Hero && inst.id != target.id {
                let source = target.id;
                if inst.h().statuses.iter().any(|(n, s)| &**n == "charmed" && s.source == source) {
                    eff.cancel("charmed");
                    return;
                }
            }
        }
        let critical = eff.hit.as_ref().is_some_and(|h| h.tags.iter().any(|t| &**t == "critical"));
        if critical && !eff.has_tag(STATUS_TAG) {
            if let EffectBody::Damage { amount } = &mut eff.body {
                *amount *= rules.critical_multiplier;
            }
            eff.crit = true;
        }
    }
}

/// Step 4: the target's statuses can change the effect.
pub fn target_modify(world: &mut World, eff: &mut Effect) {
    let parried = {
        let target = &world.entities[&eff.target];
        target.kind == Kind::Hero
            && eff.instigator != eff.target
            && matches!(eff.kind, EffectKind::Damage | EffectKind::Status | EffectKind::Move)
            && !eff.has_tag(STATUS_TAG)
            && has_status(target, "parrying")
            && world.ent(eff.instigator).is_some_and(|inst| inst.team != target.team)
    };
    if parried {
        eff.cancel("parried");
        note_parry(world, eff.target, eff.instigator);
        return;
    }
    let target = &world.entities[&eff.target];
    if eff.kind == EffectKind::Damage {
        if has_status(target, "invulnerable") {
            eff.cancel("invulnerable");
            return;
        }
        let status_tick = eff.has_tag(STATUS_TAG);
        let instigator = eff.instigator;
        if let EffectBody::Damage { amount } = &mut eff.body {
            if has_status(target, "damage_resist") {
                *amount *= pymax(0.0, 1.0 - strength(target, "damage_resist"));
            }
            if has_status(target, "vulnerable") {
                *amount *= 1.0 + strength(target, "vulnerable");
            }
            if target.kind == Kind::Hero && !status_tick {
                if let Some((_, mark)) = target.h().statuses.iter().find(|(n, _)| &**n == "marked") {
                    if mark.source == instigator {
                        *amount *= 1.0 + mark.strength;
                    }
                }
            }
        }
    } else if eff.kind == EffectKind::Move && eff.instigator != eff.target && has_status(target, "unstoppable") {
        eff.cancel("unstoppable");
    }
}

/// Step 5: the ruleset applies the effect.
pub fn apply(world: &mut World, eff: &Effect) -> Outcome {
    match &eff.body {
        EffectBody::Damage { amount } => apply_damage(world, eff, *amount),
        EffectBody::Resource { resource, delta } => apply_resource(world, eff, resource, *delta),
        EffectBody::Status { status, duration, strength, remove } => apply_status(world, eff, status, *duration, *strength, *remove),
        EffectBody::Move(mv) => walker::apply_move(world, eff, mv),
        EffectBody::Deploy(body) => {
            let pos = world.entities[&eff.target].pos;
            let ctx = Ctx { hero: eff.instigator, source: eff.source, ability: eff.ability.clone(), pos: Some(pos), event: None, scale: 1.0, speed: 1.0 };
            let made = things::deploy(world, &ctx, body, Some(eff.target));
            Outcome::amount(if made.is_some() { 1.0 } else { 0.0 })
        }
        EffectBody::Perception { reveal, duration } => {
            let team = world.ent(eff.instigator).map(|e| e.team);
            let (Some(team), true) = (team, *reveal) else { return Outcome::blocked() };
            let duration = duration.unwrap_or(5.0);
            if let Some(team) = team {
                match world.m.reveals.iter_mut().find(|(t, _)| *t == team) {
                    Some((_, left)) => *left = pymax(*left, duration),
                    None => world.m.reveals.push((team, pymax(0.0, duration))),
                }
            }
            Outcome::amount(duration)
        }
        EffectBody::Kit(kit) => apply_kit(world, eff, kit),
        EffectBody::Custom(custom) => apply_custom(world, eff, custom),
    }
}

/// Changes to what a hero is and can do: its form, its cooldowns, who drives it.
fn apply_kit(world: &mut World, eff: &Effect, kit: &KitDef) -> Outcome {
    let target = eff.target;
    if world.entities[&target].kind != Kind::Hero {
        return Outcome::blocked(); // only heroes have kits
    }
    let done = |ok: bool| Outcome::amount(if ok { 1.0 } else { 0.0 });
    match kit {
        KitDef::Form { name, duration } => done(forms::enter(world, target, name, None, *duration, false)),
        KitDef::Cycle(names) => {
            let now = forms::form_name(world, &world.entities[&target]);
            let next = match names.iter().position(|n| *n == now) {
                Some(i) => names[(i + 1) % names.len()].clone(),
                None => match names.first() {
                    Some(n) => n.clone(),
                    None => return Outcome::blocked(),
                },
            };
            done(forms::enter(world, target, &next, None, None, false))
        }
        KitDef::Cooldown { ability, set, start } => {
            let pack = world.pack.clone();
            let e = world.ent_mut(target).unwrap();
            let hdef = &pack.heroes[e.h().def];
            let Some(i) = hdef.ability_index(ability) else { return Outcome::blocked() };
            let cd = if *start { hdef.abilities[i].cooldown } else { *set };
            e.h_mut().ab[i].cd = cd;
            Outcome::amount(cd)
        }
        KitDef::Possess { form, duration } => {
            let driver = eff.instigator;
            if !world.ent(driver).is_some_and(|d| d.kind == Kind::Hero) || !forms::possess(world, driver, target, form, *duration) {
                return Outcome::blocked();
            }
            let held = world.entities[&target].h().form.as_ref().and_then(|f| f.time).unwrap_or(3600.0);
            let st = Status { time: held, strength: 1.0, tick: 0.0, source: driver, ability: eff.ability.clone() };
            let h = world.ent_mut(driver).unwrap().h_mut();
            match h.statuses.iter_mut().find(|(n, _)| &**n == "channeling") {
                Some((_, cur)) => *cur = st,
                None => h.statuses.push((name("channeling"), st)),
            }
            Outcome::amount(1.0)
        }
        KitDef::Ride { offset, hold, duration } => done(rides::mount(world, eff.instigator, target, *offset, hold, *duration)),
        KitDef::Dismount => done(rides::dismount(world, target, true)),
        KitDef::Unknown => Outcome::blocked(),
    }
}

/// `custom`: effects with rules of their own.
fn apply_custom(world: &mut World, eff: &Effect, custom: &CustomDef) -> Outcome {
    let (team, at) = {
        let target = &world.entities[&eff.target];
        (target.team, target.pos)
    };
    match custom {
        // Defeated allies of the target within `radius` of it stand up where
        // they fell, with `health` (a fraction) of their health.
        CustomDef::Revive { radius, health } => {
            let mut count = 0.0;
            for id in world.hero_ids() {
                let e = &world.entities[&id];
                if e.alive_flag() || e.team != team || hypot(e.pos[0] - at[0], e.pos[2] - at[2]) > *radius {
                    continue;
                }
                world.m.respawns.retain(|r| r.0 != id);
                let e = world.ent_mut(id).unwrap();
                if let Some(pool) = e.pool_mut("health") {
                    pool.value = pool.max * health;
                }
                e.h_mut().alive = true;
                let yaw = e.yaw;
                world.emit(Event::Respawned { hero: id, yaw });
                count += 1.0;
            }
            Outcome::amount(count)
        }
        // Take the largest maximum health among the target and its living
        // allies within `radius`, and share that much healing between them.
        // Whatever one of them cannot use goes round again to the rest.
        CustomDef::SharedHeal { radius } => {
            let group: Vec<u32> = world
                .heroes()
                .filter(|h| h.alive_flag() && h.team == team && h.pool("health").is_some() && hypot(h.pos[0] - at[0], h.pos[2] - at[2]) <= *radius)
                .map(|h| h.id)
                .collect();
            if group.is_empty() {
                return Outcome::amount(0.0);
            }
            let pools: Vec<(f64, f64)> = group.iter().map(|id| world.entities[id].pool("health").map(|p| (p.max, p.value)).unwrap()).collect();
            let mut left = pools.iter().fold(f64::NEG_INFINITY, |best, p| if p.0 > best { p.0 } else { best });
            let mut need: Vec<f64> = pools.iter().map(|p| p.0 - p.1).collect();
            let mut got = vec![0.0; group.len()];
            let mut wanting: Vec<usize> = (0..group.len()).filter(|i| need[*i] > 1e-9).collect();
            while !wanting.is_empty() && left > 1e-9 {
                let share = left / wanting.len() as f64;
                let mut still = Vec::new();
                for &i in &wanting {
                    let give = pymin(share, need[i]);
                    got[i] += give;
                    need[i] -= give;
                    left -= give;
                    if need[i] > 1e-9 {
                        still.push(i);
                    }
                }
                if still.len() == wanting.len() {
                    break; // everyone took a full share: nothing is left over
                }
                wanting = still;
            }
            let mut total = 0.0;
            for (i, id) in group.iter().enumerate() {
                if got[i] > 0.0 {
                    let body = EffectBody::Resource { resource: name("health"), delta: got[i] };
                    submit(world, Effect::new(EffectKind::Resource, eff.source, eff.instigator, *id, eff.ability.clone(), Vec::new(), body));
                    total += got[i];
                }
            }
            Outcome::amount(total)
        }
        CustomDef::Unknown => Outcome::blocked(),
    }
}

fn apply_damage(world: &mut World, eff: &Effect, amount: f64) -> Outcome {
    let amount = pymax(0.0, amount);
    let (absorb, owner, kind) = {
        let target = &world.entities[&eff.target];
        (target.thing.as_ref().and_then(|t| t.absorbs_into.clone()), target.owner, target.kind)
    };
    if let Some(absorb) = absorb {
        if !owner.and_then(|o| world.ent(o)).is_some_and(|o| o.pool(&absorb).is_some()) {
            return Outcome::blocked();
        }
        let (window, age) = {
            let t = world.entities[&eff.target].t();
            (t.parry_window, t.age)
        };
        if window > 0.0 && age < window {
            // raised just in time: a perfect parry
            note_parry(world, owner.unwrap(), eff.instigator);
            return Outcome::blocked();
        }
        let pool = owner.and_then(|o| world.ent_mut(o)).and_then(|o| o.pool_mut(&absorb)).unwrap();
        let dealt = pymin(amount, pool.value);
        pool.value -= dealt;
        pool.since = 0.0;
        if pool.value <= 0.0 {
            destroy_thing(world, eff.target, eff.instigator);
        }
        return Outcome::amount(dealt);
    }
    // Pools the ruleset puts in front of health take the hit first, in order.
    // Each one that holds anything pays for as much of the hit as it can, at
    // its own price; whatever share it could not pay for goes on to the next.
    let pack = world.pack.clone();
    let (mut left, mut soaked) = (amount, 0.0);
    for layer in &pack.rules.absorb {
        if left <= 0.0 {
            break;
        }
        let Some(pool) = world.ent_mut(eff.target).and_then(|t| t.pool_mut(&layer.pool)).filter(|p| p.value > 0.0) else { continue };
        pool.since = 0.0;
        let cost = left * (1.0 - layer.reduce) - pymin(layer.block, left * 0.5);
        if cost <= 0.0 {
            left = 0.0; // shrugged off entirely
            break;
        }
        let take = pymin(cost, pool.value);
        pool.value -= take;
        soaked += take;
        left *= 1.0 - take / cost;
    }
    let absorbed = soaked > 0.0 && left <= 0.0;
    let Some(pool) = world.ent_mut(eff.target).and_then(|t| t.pool_mut("health")) else {
        return if soaked > 0.0 { Outcome::amount(soaked) } else { Outcome::blocked() };
    };
    let dealt = if absorbed { 0.0 } else { pymin(left, pool.value) };
    if !absorbed {
        pool.value -= dealt;
        pool.since = 0.0;
    }
    let emptied = !absorbed && pool.value <= 0.0;
    let dealt = dealt + soaked;
    let mut result = Outcome { amount: dealt, crit: eff.crit, ..Default::default() };
    if dealt > 0.0 && kind == Kind::Hero && pack.rules.any_breaks {
        // statuses that end when their holder is hurt (sleep)
        let h = world.ent_mut(eff.target).unwrap().h_mut();
        h.statuses.retain(|(n, _)| !pack.rules.status(n).is_some_and(|r| r.breaks_on_damage));
    }
    if emptied {
        if kind == Kind::Hero && forms::breaks(world, eff.target) {
            return result; // that was a form's health: the form is gone, the hero is not
        }
        result.defeated = true;
        if kind == Kind::Hero {
            declare_defeat(world, eff.target, eff.instigator, eff.ability.clone());
        } else {
            destroy_thing(world, eff.target, eff.instigator);
        }
    }
    result
}

fn apply_resource(world: &mut World, eff: &Effect, name: &Name, delta: f64) -> Outcome {
    let target = world.ent_mut(eff.target).unwrap();
    let kind = target.kind;
    let Some(pool) = target.pool_mut(name) else { return Outcome::blocked() };
    let before = pool.value;
    pool.value = pymin(pool.max, pymax(0.0, before + delta));
    let change = pool.value - before;
    if change < 0.0 {
        pool.since = 0.0;
    }
    if change > 0.0 && world.pack.rules.resource(name).is_some_and(|r| r.decay > 0.0) {
        world.ent_mut(eff.target).unwrap().pool_mut(name).unwrap().since = 0.0; // topped up: it holds before it fades again
    }
    let pool = world.ent_mut(eff.target).unwrap().pool_mut(name).unwrap();
    if &**name == "health" && pool.value <= 0.0 && kind == Kind::Hero {
        declare_defeat(world, eff.target, eff.instigator, eff.ability.clone());
    }
    Outcome::amount(change)
}

fn apply_status(world: &mut World, eff: &Effect, name: &Name, duration: Option<f64>, strength: Option<f64>, remove: bool) -> Outcome {
    let rule = world.pack.rules.status(name).cloned();
    let Some(hero) = world.ent_mut(eff.target).and_then(|t| t.hero.as_mut()) else {
        return Outcome::blocked(); // target cannot hold statuses
    };
    if &**name == "all" && remove {
        // `status: all, remove: true`: everything goes, the good with the bad
        let count = hero.statuses.len() as f64;
        hero.statuses.clear();
        return Outcome::amount(count);
    }
    let Some(rule) = rule else { return Outcome::blocked() }; // unknown status
    let statuses = &mut hero.statuses;
    let at = statuses.iter().position(|(n, _)| n == name);
    if remove {
        return Outcome::amount(match at {
            Some(i) => {
                statuses.remove(i);
                1.0
            }
            None => 0.0,
        });
    }
    let strength = strength.or(rule.default_strength).unwrap_or(1.0);
    let duration = duration.expect("a status effect needs a duration");
    match at {
        Some(i) => {
            let cur = &mut statuses[i].1;
            cur.time = pymax(cur.time, duration);
            cur.strength = pymax(cur.strength, strength);
            cur.source = eff.instigator;
        }
        None => statuses.push((name.clone(), Status { time: duration, strength, tick: 0.0, source: eff.instigator, ability: eff.ability.clone() })),
    }
    Outcome::amount(duration)
}

// ------------------------------------------------------------------ per tick

pub fn tick(world: &mut World) {
    let dt = world.dt;
    if world.m.phase == Phase::Warmup {
        world.m.countdown -= dt;
        if world.m.countdown <= 0.0 {
            world.m.phase = Phase::Playing;
            world.emit(Event::RoundStarted);
        }
        return;
    }
    if world.m.phase != Phase::Playing {
        return;
    }
    world.m.time += dt;
    for r in world.m.reveals.iter_mut() {
        r.1 -= dt;
    }
    world.m.reveals.retain(|r| r.1 > 0.0);
    tick_resources(world, dt);
    forms::tick(world, dt);
    tick_statuses(world, dt);
    tick_respawns(world, dt);
    tick_outside(world);
    tick_zones(world, dt);
    tick_mode(world, dt);
    check_round_end(world);
}

/// A map with `outside: defeat` defeats any hero that has left it. It counts
/// as the hero's own doing, so in a deathmatch the other side scores.
fn tick_outside(world: &mut World) {
    if !world.pack.map.outside_defeats {
        return;
    }
    for id in world.hero_ids() {
        let gone = {
            let e = &world.entities[&id];
            e.alive_flag() && !world.pack.map.inside(e.pos[0], e.pos[2])
        };
        if gone {
            declare_defeat(world, id, id, None);
            if world.m.phase != Phase::Playing {
                return;
            }
        }
    }
}

/// Two kinds of area any map can have, in any game mode.
///
/// A zone named `safe` makes the heroes standing in it immune to damage (only
/// its own team's, if the zone names a team), and for `safe_linger` seconds
/// after they step out.
///
/// A zone named `health` is a health pack: the first hurt hero to touch it
/// gets `health_pack_amount` health, and it is gone for `health_pack_time`
/// seconds. A hero at full health leaves it where it is.
fn tick_zones(world: &mut World, dt: f64) {
    let pack = world.pack.clone();
    let (linger, amount, wait) = (pack.rules.safe_linger, pack.rules.health_pack_amount, pack.rules.health_pack_time);
    let mut k = 0;
    for zone in &pack.map.zones {
        let (x, z) = zone.at;
        if zone.name == "safe" {
            let team = zone.team.as_deref().and_then(|t| pack.team_index(t));
            for id in world.hero_ids() {
                let e = world.ent_mut(id).unwrap();
                let named = zone.team.is_none() || (team.is_some() && e.team == team);
                if e.alive_flag() && named && hypot(e.pos[0] - x, e.pos[2] - z) <= zone.radius {
                    let h = e.h_mut();
                    match h.statuses.iter_mut().find(|(n, _)| &**n == "invulnerable") {
                        Some((_, cur)) => cur.time = pymax(cur.time, linger),
                        None => {
                            let st = Status { time: linger, strength: 1.0, tick: 0.0, source: id, ability: None };
                            h.statuses.push((name("invulnerable"), st));
                        }
                    }
                }
            }
        } else if zone.name == "health" {
            if world.m.packs[k] > 0.0 {
                world.m.packs[k] = pymax(0.0, world.m.packs[k] - dt);
            } else {
                for id in world.hero_ids() {
                    let hurt = {
                        let e = &world.entities[&id];
                        e.alive_flag()
                            && e.pool("health").is_some_and(|p| p.value < p.max)
                            && hypot(e.pos[0] - x, e.pos[2] - z) <= zone.radius
                    };
                    if hurt {
                        let body = EffectBody::Resource { resource: name("health"), delta: amount };
                        submit(world, Effect::new(EffectKind::Resource, id, id, id, None, Vec::new(), body));
                        world.m.packs[k] = wait;
                        break;
                    }
                }
            }
            k += 1;
        }
    }
}

fn tick_resources(world: &mut World, dt: f64) {
    let pack = world.pack.clone();
    let passive = pack.rules.resource("ult_charge").map(|r| r.passive_gain).unwrap_or(0.0) * dt;
    // pools that fade by themselves (bonus health): name, points per second, seconds before it starts
    let fading: Vec<(&str, f64, f64)> =
        pack.rules.resources.iter().filter(|(_, r)| r.decay > 0.0).map(|(n, r)| (n.as_str(), r.decay, r.decay_delay)).collect();
    for e in world.entities.values_mut() {
        if e.res.is_empty() {
            continue;
        }
        for (pname, pool) in e.res.iter_mut() {
            if pool.regen > 0.0 {
                pool.since += dt;
                if pool.since >= pool.regen_delay && pool.value < pool.max {
                    pool.value = pymin(pool.max, pool.value + pool.regen * dt);
                }
            }
            if let Some((_, rate, delay)) = fading.iter().find(|(n, _, _)| *n == &**pname) {
                if pool.regen <= 0.0 {
                    pool.since += dt;
                }
                if pool.value > 0.0 && pool.since >= *delay {
                    pool.value = pymax(0.0, pool.value - rate * dt);
                }
            }
        }
        if passive != 0.0 && e.kind == Kind::Hero && e.alive_flag() {
            if let Some(p) = e.pool_mut("ult_charge") {
                p.value = pymin(p.max, p.value + passive);
            }
        }
    }
}

fn tick_statuses(world: &mut World, dt: f64) {
    let pack = world.pack.clone();
    for id in world.hero_ids() {
        let (names, gen) = {
            let h = world.entities[&id].h();
            if h.statuses.is_empty() {
                continue;
            }
            (h.statuses.iter().map(|(n, _)| n.clone()).collect::<Vec<_>>(), h.statuses_gen)
        };
        for sname in names {
            // The prototype keeps working through the statuses a hero had when
            // this loop began, even if a defeat part-way through cleared them.
            let fire = {
                let h = world.ent_mut(id).unwrap().h_mut();
                let list = if h.statuses_gen == gen { &mut h.statuses } else { &mut h.cleared_statuses };
                let Some((_, st)) = list.iter_mut().find(|(n, _)| *n == sname) else { continue };
                st.time -= dt;
                let mut fire = None;
                if let Some(interval) = pack.rules.status(&sname).and_then(|r| r.tick) {
                    st.tick += dt;
                    if st.tick >= interval {
                        st.tick -= interval;
                        fire = Some((interval, st.strength, st.source, st.ability.clone()));
                    }
                }
                (fire, st.time <= 0.0)
            };
            if let Some((interval, strength, source, ability)) = fire.0 {
                status_tick(world, id, &sname, strength, source, ability, interval);
            }
            if fire.1 {
                let h = world.ent_mut(id).unwrap().h_mut();
                h.statuses.retain(|(n, _)| *n != sname);
            }
        }
        world.ent_mut(id).unwrap().h_mut().cleared_statuses.clear();
    }
}

/// Statuses that do something on a timer.
fn status_tick(world: &mut World, hero: u32, sname: &str, strength: f64, source: u32, ability: Option<Name>, interval: f64) {
    if sname == "burning" {
        let tags = vec![name(STATUS_TAG), name("fire")];
        submit(world, Effect::new(EffectKind::Damage, source, source, hero, ability, tags, EffectBody::Damage { amount: strength * interval }));
    } else if sname == "regenerating" {
        let body = EffectBody::Resource { resource: name("health"), delta: strength * interval };
        submit(world, Effect::new(EffectKind::Resource, source, source, hero, ability, vec![name(STATUS_TAG)], body));
    }
}

fn tick_respawns(world: &mut World, dt: f64) {
    let ids: Vec<u32> = world.m.respawns.iter().map(|r| r.0).collect();
    for hid in ids {
        let Some(i) = world.m.respawns.iter().position(|r| r.0 == hid) else { continue };
        world.m.respawns[i].1 -= dt;
        if world.m.respawns[i].1 <= 0.0 {
            world.m.respawns.remove(i);
            respawn(world, hid);
        }
    }
}

pub fn check_round_end(world: &mut World) {
    if world.pack.rules.scoring == Scoring::Hill {
        let firm = world.m.hill.as_ref().is_some_and(|h| h.stage == HillStage::Firm);
        if world.m.time >= world.pack.rules.hard_limit {
            end_round(world, None); // a draw, whatever the meters say
        } else if firm && world.m.respawns.is_empty() && !world.heroes().any(|h| h.alive_flag()) {
            end_round(world, None); // nobody is left to finish it
        }
        return;
    }
    if let Some(limit) = world.pack.rules.round_time {
        if world.m.time >= limit {
            let best = *world.m.scores.iter().max().unwrap();
            let leaders: Vec<usize> = (0..world.m.scores.len()).filter(|t| world.m.scores[*t] == best).collect();
            end_round(world, if leaders.len() == 1 { Some(leaders[0] as u8) } else { None });
        }
    }
}

pub fn end_round(world: &mut World, winner: Option<u8>) {
    if world.m.phase == Phase::Over {
        return;
    }
    world.m.phase = Phase::Over;
    world.m.winner = winner;
    let scores = world.m.scores.clone();
    world.emit(Event::RoundOver { winner, scores });
}

// -------------------------------------------------------------------- events

/// The ruleset watches what happens. Here: ultimate charge from damage dealt
/// and healing done.
pub fn on_event(world: &mut World, event: &Event) {
    if world.pack.any_ends_on {
        // deployables that end when their owner acts, or is hurt (a cloak)
        match event {
            Event::AbilityUsed { hero, .. } => end_things_of(world, *hero, |d| d.ends_on_act),
            Event::EffectApplied { kind: EffectKind::Damage, target, amount, blocked: false, .. } if *amount > 0.0 => {
                end_things_of(world, *target, |d| d.ends_on_hurt)
            }
            _ => {}
        }
    }
    let Event::EffectApplied { kind, instigator, target, resource, amount, blocked, .. } = event else { return };
    if *blocked || *amount <= 0.0 {
        return;
    }
    let (Some(inst), Some(tgt)) = (world.ent(*instigator), world.ent(*target)) else { return };
    if inst.id == tgt.id || tgt.kind != Kind::Hero {
        return;
    }
    if inst.pool("ult_charge").is_none() {
        return;
    }
    let rule = world.pack.rules.resource("ult_charge");
    let mut gain = 0.0;
    if *kind == EffectKind::Damage && inst.team != tgt.team {
        gain = amount * rule.map(|r| r.gain_per_damage).unwrap_or(0.0);
    } else if *kind == EffectKind::Resource && resource.as_deref() == Some("health") && inst.team == tgt.team {
        gain = amount * rule.map(|r| r.gain_per_healing).unwrap_or(0.0);
    }
    if gain != 0.0 {
        let pool = world.ent_mut(*instigator).unwrap().pool_mut("ult_charge").unwrap();
        pool.value = pymin(pool.max, pool.value + gain);
    }
}

/// End the deployables of `owner` that `pick` chooses. One made this very
/// tick is left alone: the ability that made it is not what ends it.
fn end_things_of(world: &mut World, owner: u32, pick: fn(&EntityDef) -> bool) {
    let pack = world.pack.clone();
    for id in world.thing_ids() {
        let Some(e) = world.ent(id).filter(|e| e.owner == Some(owner)) else { continue };
        let (h, t) = e.t().def;
        if e.t().age > 0.0 && pick(&pack.heroes[h].entities[t]) {
            things::end_entity(world, id, true);
        }
    }
}

// --------------------------------------------------------- defeat and respawn

/// Only the ruleset decides a hero is defeated.
pub fn declare_defeat(world: &mut World, hero: u32, instigator: u32, ability: Option<Name>) {
    let marked_by = {
        let h = world.ent_mut(hero).unwrap().h_mut();
        if !h.alive {
            return;
        }
        h.alive = false;
        h.statuses.iter().find(|(n, _)| &**n == "marked").map(|(_, s)| s.source)
    };
    if let Some(source) = marked_by {
        // whoever marked this hero hears that the mark is gone
        world.emit(Event::MarkLost { hero: source, target: hero, reason: "defeated" });
    }
    forms::on_defeat(world, hero);
    {
        let e = world.ent_mut(hero).unwrap();
        let h = e.h_mut();
        h.cleared_statuses = std::mem::take(&mut h.statuses);
        h.statuses_gen += 1;
        h.set_seq(None);
        h.set_swing(None);
        h.forced = None;
        e.vel = [0.0, 0.0, 0.0];
    }
    if let Some(wait) = respawn_delay(world) {
        match world.m.respawns.iter_mut().find(|r| r.0 == hero) {
            Some(r) => r.1 = wait,
            None => world.m.respawns.push((hero, wait)),
        }
    }
    world.emit(Event::Defeated { target: hero, instigator, ability });
    on_defeat(world, hero, instigator);
}

/// Scoring: a defeat scores a point for the other side (team deathmatch).
fn on_defeat(world: &mut World, hero: u32, instigator: u32) {
    if world.pack.rules.scoring == Scoring::Capture {
        // the flag drops where its carrier fell
        if world.m.flag.as_ref().is_some_and(|f| f.state == FlagState::Carried && f.carrier == Some(hero)) {
            let mut flag = world.m.flag.take().unwrap();
            let (pos, who) = {
                let e = &world.entities[&hero];
                (e.pos, e.name.to_string())
            };
            flag.pos = pos;
            drop_flag(world, &mut flag, Some(who));
            world.m.flag = Some(flag);
        }
        return;
    }
    if world.pack.rules.scoring != Scoring::TeamDeathmatch {
        return;
    }
    let hero_team = world.entities[&hero].team;
    let inst_team = world.ent(instigator).map(|e| e.team);
    let scorer = match inst_team {
        Some(t) if t != hero_team => t,
        _ => {
            let others: Vec<u8> = (0..world.m.scores.len() as u8).filter(|t| Some(*t) != hero_team).collect();
            if others.len() == 1 { Some(others[0]) } else { None }
        }
    };
    let Some(scorer) = scorer else { return };
    world.m.scores[scorer as usize] += 1;
    if world.m.scores[scorer as usize] >= world.pack.rules.score_to_win {
        end_round(world, Some(scorer));
    }
}

pub fn destroy_thing(world: &mut World, thing: u32, by: u32) {
    let Some(e) = world.ent(thing) else { return };
    let ev = Event::EntityDestroyed { id: thing, by, def: e.thing.as_ref().map(|t| t.def), pos: e.pos };
    world.emit(ev);
    things::end_entity(world, thing, false);
}

/// Next spawn position and facing for a team.
pub fn spawn_point(world: &mut World, team: u8) -> (V3, f64) {
    let pack = world.pack.clone();
    let team_name = pack.team_name(team);
    let spawns = &pack.map.spawns.iter().find(|(t, _)| t == team_name).expect("map has no spawns for a team").1;
    let index = &mut world.m.spawn_index[team as usize];
    let spot = &spawns[*index % spawns.len()];
    *index += 1;
    (spot.at, radians(spot.yaw))
}

pub fn respawn(world: &mut World, hero: u32) {
    let team = world.entities[&hero].team.expect("a hero has a team");
    let (pos, yaw) = spawn_point(world, team);
    let pack = world.pack.clone();
    let e = world.ent_mut(hero).unwrap();
    e.pos = pos;
    e.yaw = yaw;
    e.pitch = 0.0;
    e.vel = [0.0, 0.0, 0.0];
    for (rname, pool) in e.res.iter_mut() {
        let keep = pack.rules.resource(rname).map(|r| r.keep_on_respawn).unwrap_or(false);
        if !keep {
            pool.value = pool.start;
        }
    }
    let h = e.h_mut();
    h.input.yaw = yaw;
    h.input.pitch = 0.0;
    h.alive = true;
    h.riding = None;
    let protect = pack.rules.spawn_protection;
    if protect > 0.0 {
        let st = Status { time: protect, strength: 1.0, tick: 0.0, source: hero, ability: None };
        match h.statuses.iter_mut().find(|(n, _)| &**n == "invulnerable") {
            Some((_, cur)) => *cur = st,
            None => h.statuses.push((name("invulnerable"), st)),
        }
    }
    world.emit(Event::Respawned { hero, yaw });
}

/// Who is acting. `hero` gets the credit; `source` delivers the effect.
#[derive(Clone, Debug)]
pub struct Ctx {
    pub hero: u32,
    pub source: u32,
    pub ability: Option<Name>,
    pub pos: Option<V3>,
    pub event: Option<Event>,
    /// A charged ability: how hard it hits (1 for everything else).
    pub scale: f64,
    /// A charged ability: how fast what it throws flies (1 for everything else).
    pub speed: f64,
}
