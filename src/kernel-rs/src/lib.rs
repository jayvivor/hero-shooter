//! The hero shooter kernel, in Rust.
//!
//! This is a port of the Python prototype's kernel, standard library and pack
//! loader. It reads the same pack files and, from the same seed, plays the
//! same round tick for tick (see `tools/parity.py`).
//!
//! - kernel: `world`, `shapes`, `physics`, `vecm`, `pyrand`
//! - contract: `contracts` (the effect envelope and its six-step path)
//! - standard library: `ruleset`, `effects`, `abilities`, `things`, `walker`, `nav`, `bots`
//! - content: `defs` (typed pack content), `loader` (reading builds)
//! - extras: `stats`, `replay` (playback), `trace`
pub mod abilities;
pub mod bots;
pub mod conditions;
pub mod contracts;
pub mod defs;
pub mod effects;
pub mod forms;
pub mod loader;
pub mod nav;
pub mod physics;
pub mod pyrand;
pub mod replay;
pub mod rides;
pub mod ruleset;
pub mod shapes;
pub mod stats;
pub mod things;
pub mod trace;
pub mod tune;
pub mod vecm;
pub mod walker;
pub mod world;

use std::sync::Arc;

use defs::{Motion, Pack, ShapeDef};
use loader::PackError;
use vecm::radians;
use world::{Controller, HeroState, Input, Kind, World};

/// Make a world from a pack. `player` is the hero id a person controls; every
/// other hero is a bot. Returns the world and the player's hero, if any.
pub fn create_world(pack: Arc<Pack>, seed: i64, player: Option<&str>) -> Result<(World, Option<u32>), PackError> {
    let mut world = World::new(pack.clone(), seed);
    world.bot_profiles = Arc::new(pack.heroes.iter().map(bots::profiles).collect());
    world.batch = true;

    for s in &pack.map.solids {
        world.spawn(Kind::Solid, |e| {
            e.name = defs::name(&s.name);
            e.pos = s.at;
            e.yaw = radians(s.yaw);
            e.body = Some(ShapeDef::boxed(s.size));
            e.solid = true;
        });
    }

    let mut player_hero = None;
    for (team, (_, members)) in pack.teams.iter().enumerate() {
        for &def in members {
            let hdef = &pack.heroes[def];
            let is_player = player == Some(hdef.id.as_str());
            let bot = bots::BotState::new(&mut world.rng, [0.0, 0.0, 0.0]);
            let state = HeroState {
                def,
                alive: true,
                statuses: Vec::new(),
                statuses_gen: 0,
                cleared_statuses: Vec::new(),
                ab: abilities::init_ab(hdef),
                seq: None,
                seq_gen: 0,
                swing: None,
                swing_gen: 0,
                buffer: Vec::new(),
                prev_buttons: 0,
                forced: None,
                launch: 0.0,
                bot,
                controller: if is_player { Controller::Human } else { Controller::Bot },
                input: Input::default(),
                eye_height: hdef.eye_height,
                grounded: false,
                movement: hdef.movement.clone(),
                base_def: def,
                form: None,
                loadout: abilities::init_loadout(hdef),
                driven_by: None,
                driving: None,
                true_team: None,
                turn_rate: 0.0,
                parry_seen: (0, Vec::new()),
                air_jumps: 0,
                jump_held: false,
                at_wall: None,
                stood_y: None,
                riding: None,
            };
            let id = world.spawn(Kind::Hero, |e| {
                e.name = defs::name(&hdef.name);
                e.team = Some(team as u8);
                e.body = Some(ShapeDef::capsule(hdef.height, hdef.radius));
                e.hit_shapes = hdef.hit_shapes.clone();
                e.mass = hdef.mass;
                e.motion = Motion::Walker;
                e.res = ruleset::init_resources(&pack.rules, &hdef.resources);
                ruleset::add_shared_pools(&pack.rules, &mut e.res);
                e.hero = Some(Box::new(state));
            });
            forms::init_hero(&mut world, id);
            if is_player {
                player_hero = Some(id);
            }
        }
    }
    if let (Some(p), None) = (player, player_hero) {
        return Err(PackError(vec![format!("hero {p:?} is not in this build")]));
    }
    world.batch = false;
    world.rebuild_solids();
    world.rebuild_lists();

    ruleset::setup(&mut world);
    for id in world.hero_ids() {
        let team = world.entities[&id].team.unwrap();
        let (pos, yaw) = ruleset::spawn_point(&mut world, team);
        let e = world.ent_mut(id).unwrap();
        e.pos = pos;
        e.yaw = yaw;
        e.h_mut().input.yaw = yaw;
    }
    Ok((world, player_hero))
}

/// A short hash of this kernel's source files, made when it is built. Part of
/// a replay's fingerprint: a different kernel may play the same inputs differently.
pub const SOURCE: &str = env!("HS_KERNEL_SOURCE");
