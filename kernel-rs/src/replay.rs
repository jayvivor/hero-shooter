//! Playing back matches the prototype recorded.
//!
//! A replay does not store what happened. It stores what is needed to make
//! it happen again: the seed, who was playing which hero from which tick,
//! and what each player pressed on which tick. This module reads the
//! prototype's `.rep` files (see `heroshooter/replay.py` for the layout),
//! feeds a world the recorded input and compares the checksums the recorder
//! took every few seconds. Recording is still done by the Python server.
use std::collections::HashMap;
use std::io::Read;
use std::path::Path;
use std::sync::Arc;

use crate::defs::Pack;
use crate::world::{Controller, Entity, Phase, World};

const MAGIC: &[u8] = b"HSREP1\n";
const VERSION: i64 = 2;
/// Players named by seat ("blue:0"), with the teams in the header.
const SEAT_VERSION: i64 = 3;
const ANGLE: f64 = std::f64::consts::PI / 32767.0;

/// One tick of input as a replay stores it: move x, move z, yaw, pitch, buttons.
pub type Packed = (i8, i8, i32, i32, u8);

pub struct Replay {
    pub seed: i64,
    pub ticks: u64,
    pub build: String,
    pub recorded: String,
    pub players: Vec<String>,
    /// Version 3 only: the teams the match was played with (team, hero ids).
    pub teams: Option<Vec<(String, Vec<String>)>>,
    /// True if players are named by seat, not by hero id.
    pub by_seat: bool,
    /// hero id (or seat) -> tick -> input
    inputs: HashMap<String, HashMap<u64, Packed>>,
    /// tick -> (hero id, is a player)
    control: HashMap<u64, Vec<(String, bool)>>,
    checks: HashMap<u64, u32>,
    last: Option<u32>,
    pub input_changes: usize,
}

/// Give a hero the input a packed record stands for.
pub fn apply_packed(hero: &mut Entity, packed: Packed) {
    let (qx, qz, qy, qp, mask) = packed;
    let inp = &mut hero.h_mut().input;
    inp.move_x = qx as f64 / 127.0;
    inp.move_z = qz as f64 / 127.0;
    inp.yaw = qy as f64 * ANGLE;
    inp.pitch = qp as f64 * ANGLE;
    inp.buttons = mask;
}

/// Hand a hero to a player or back to a bot. A player starts with nothing
/// pressed, whatever the bot was doing a moment ago.
pub fn take_control(hero: &mut Entity, human: bool) {
    let h = hero.h_mut();
    h.controller = if human { Controller::Human } else { Controller::Bot };
    if human {
        h.input.move_x = 0.0;
        h.input.move_z = 0.0;
        h.input.buttons = 0;
    }
}

/// A number that changes if anything important about the world differs
/// (the same number `heroshooter.replay.checksum` computes).
pub fn checksum(world: &World) -> u32 {
    let mut data: Vec<u8> = Vec::new();
    data.extend_from_slice(&(world.tick as u32).to_le_bytes());
    for h in world.heroes() {
        data.extend_from_slice(&h.id.to_le_bytes());
        let health = h.pool("health").map(|p| p.value).unwrap_or(0.0);
        for x in [h.pos[0], h.pos[1], h.pos[2], h.yaw, health] {
            data.extend_from_slice(&x.to_le_bytes());
        }
    }
    let mut scores: Vec<(&str, i64)> = world.pack.teams.iter().enumerate().map(|(i, (t, _))| (t.as_str(), world.m.scores[i])).collect();
    scores.sort();
    for (team, score) in scores {
        data.extend_from_slice(format!("{team}{score}").as_bytes());
    }
    let mut crc = flate2::Crc::new();
    crc.update(&data);
    crc.sum()
}

fn decode_inputs(data: &[u8], at: &mut usize) -> Result<HashMap<u64, Packed>, String> {
    let need = |at: usize, n: usize| if at + n <= data.len() { Ok(()) } else { Err("the file ends early".to_string()) };
    need(*at, 4)?;
    let n = u32::from_le_bytes(data[*at..*at + 4].try_into().unwrap()) as usize;
    *at += 4;
    need(*at, n * 11)?;
    let (ticks, xs, zs, masks, yaws, pitches) = (*at, *at + n * 4, *at + n * 5, *at + n * 6, *at + n * 7, *at + n * 9);
    *at += n * 11;
    let mut out = HashMap::new();
    let (mut tick, mut yaw, mut pitch) = (0u64, 0u16, 0u16);
    for i in 0..n {
        tick += u32::from_le_bytes(data[ticks + i * 4..ticks + i * 4 + 4].try_into().unwrap()) as u64;
        yaw = yaw.wrapping_add(u16::from_le_bytes(data[yaws + i * 2..yaws + i * 2 + 2].try_into().unwrap()));
        pitch = pitch.wrapping_add(u16::from_le_bytes(data[pitches + i * 2..pitches + i * 2 + 2].try_into().unwrap()));
        out.insert(tick, (data[xs + i] as i8, data[zs + i] as i8, yaw as i16 as i32, pitch as i16 as i32, data[masks + i]));
    }
    Ok(out)
}

impl Replay {
    pub fn read(path: &Path) -> Result<Replay, String> {
        let raw = std::fs::read(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
        if !raw.starts_with(MAGIC) {
            return Err(format!("{} is not a replay file", path.display()));
        }
        let mut body = Vec::new();
        flate2::read::ZlibDecoder::new(&raw[MAGIC.len()..])
            .read_to_end(&mut body)
            .map_err(|e| format!("{} is damaged: {e}", path.display()))?;
        let split = body.iter().position(|b| *b == b'\n').ok_or(format!("{} is damaged: no header", path.display()))?;
        let h: serde_json::Value =
            serde_json::from_slice(&body[..split]).map_err(|e| format!("{} is damaged: {e}", path.display()))?;
        let records = &body[split + 1..];
        let version = h["version"].as_i64().unwrap_or(0);
        let mut players: Vec<String> = Vec::new();
        let mut control: HashMap<u64, Vec<(String, bool)>> = HashMap::new();
        if version == 1 {
            // one player, in control from the first tick
            if let Some(p) = h["player"].as_str() {
                players.push(p.to_string());
                control.entry(0).or_default().push((p.to_string(), true));
            }
        } else if version != VERSION && version != SEAT_VERSION {
            return Err(format!("{} is replay version {version}; this program reads up to {SEAT_VERSION}", path.display()));
        } else {
            players = h["players"].as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default();
            for c in h["control"].as_array().into_iter().flatten() {
                let (Some(tick), Some(hero), Some(mode)) = (c[0].as_u64(), c[1].as_str(), c[2].as_str()) else { continue };
                control.entry(tick).or_default().push((hero.to_string(), mode == "human"));
            }
        }
        let mut inputs = HashMap::new();
        let mut at = 0usize;
        let mut input_changes = 0;
        for p in &players {
            let stream = decode_inputs(records, &mut at).map_err(|e| format!("{} is damaged: {e}", path.display()))?;
            input_changes += stream.len();
            inputs.insert(p.clone(), stream);
        }
        let mut checks = HashMap::new();
        for c in h["checks"].as_array().into_iter().flatten() {
            if let (Some(tick), Some(value)) = (c[0].as_u64(), c[1].as_u64()) {
                checks.insert(tick, value as u32);
            }
        }
        let teams = h["teams"].as_object().map(|t| {
            t.iter()
                .map(|(team, ids)| (team.clone(), ids.as_array().into_iter().flatten().filter_map(|x| x.as_str().map(String::from)).collect()))
                .collect()
        });
        Ok(Replay {
            teams,
            by_seat: version == SEAT_VERSION,
            seed: h["seed"].as_i64().ok_or("the replay has no seed")?,
            ticks: h["ticks"].as_u64().ok_or("the replay has no length")?,
            build: h["build"].as_str().unwrap_or("").to_string(),
            recorded: h["recorded"].as_str().unwrap_or("?").to_string(),
            players,
            inputs,
            control,
            checks,
            last: h["final"].as_u64().map(|v| v as u32),
            input_changes,
        })
    }

    /// Before a tick is played: hand heroes to players or bots as recorded,
    /// and give each played hero the input recorded for this tick.
    pub fn feed(&self, world: &mut World, heroes: &HashMap<String, u32>) {
        let tick = world.tick;
        for (hero_id, human) in self.control.get(&tick).into_iter().flatten() {
            if let Some(e) = heroes.get(hero_id).and_then(|id| world.ent_mut(*id)) {
                take_control(e, *human);
            }
        }
        for (hero_id, stream) in &self.inputs {
            if let (Some(packed), Some(id)) = (stream.get(&tick), heroes.get(hero_id)) {
                apply_packed(world.ent_mut(*id).unwrap(), *packed);
            }
        }
    }

    /// After a tick: Some(matches) if this tick has a checksum to compare.
    pub fn check(&self, world: &World) -> Option<bool> {
        let mut want = self.checks.get(&world.tick).copied();
        if world.tick == self.ticks {
            want = self.last.or(want);
        }
        want.map(|w| w == checksum(world))
    }
}

/// Which entity plays each hero id.
pub fn heroes_by_id(world: &World) -> HashMap<String, u32> {
    world.heroes().map(|h| (world.hero_def(h).id.clone(), h.id)).collect()
}

/// Which entity sits in each seat: "blue:0" is the first hero on blue.
pub fn heroes_by_seat(world: &World) -> HashMap<String, u32> {
    let mut count: HashMap<u8, usize> = HashMap::new();
    let mut out = HashMap::new();
    for h in world.heroes() {
        let team = h.team.unwrap_or(0);
        let n = count.entry(team).or_insert(0);
        out.insert(format!("{}:{}", world.pack.team_name(team), *n), h.id);
        *n += 1;
    }
    out
}

/// Play a replay through with no view. Returns the world, the first tick
/// that did not match (if any) and how many checksums were compared.
pub fn run_headless(replay: &Replay, pack: Arc<Pack>, mut each_tick: impl FnMut(&World)) -> Result<(World, Option<u64>, usize), String> {
    let (mut world, _) = crate::create_world(pack, replay.seed, None).map_err(|e| e.to_string())?;
    let heroes = if replay.by_seat { heroes_by_seat(&world) } else { heroes_by_id(&world) };
    let (mut drifted, mut compared) = (None, 0);
    each_tick(&world);
    while world.tick < replay.ticks {
        replay.feed(&mut world, &heroes);
        world.step();
        each_tick(&world);
        if let Some(same) = replay.check(&world) {
            compared += 1;
            if !same && drifted.is_none() {
                drifted = Some(world.tick);
            }
        }
    }
    Ok((world, drifted, compared))
}

/// `replay FILE`: re-run a recorded match and say whether it came out the same.
pub fn cmd_replay(build: &Path, rest: &[String], _force: bool) -> Result<i32, String> {
    let Some(file) = rest.first() else {
        return Err("usage: heroshooter-kernel replay FILE.rep [--build FILE]".into());
    };
    let replay = Replay::read(Path::new(file))?;
    // a version 3 replay carries its own teams
    let options = crate::loader::LoadOptions { teams: replay.teams.clone(), all_heroes: false };
    let pack = Arc::new(crate::loader::load_build_with(build, &options).map_err(|e| e.to_string())?);
    let (world, drifted, compared) = run_headless(&replay, pack.clone(), |_| {})?;
    let winner = match world.m.winner {
        Some(t) => format!("{} won", pack.team_name(t)),
        None => (if world.m.phase == Phase::Over { "draw" } else { "not finished" }).to_string(),
    };
    let who = if replay.players.is_empty() {
        "nobody (bots only)".to_string()
    } else if replay.by_seat {
        format!("{} seats", replay.players.len())
    } else {
        replay.players.join(", ")
    };
    println!("{}  recorded {}  played by {who}", file, replay.recorded);
    match drifted {
        None => {
            println!(
                "identical: {} ticks, {} input changes, {compared} checksums matched ({winner})",
                replay.ticks, replay.input_changes
            );
            Ok(0)
        }
        Some(tick) => {
            println!("DIFFERENT from tick {tick} ({:.1}s): this is not the match that was recorded", tick as f64 * world.dt);
            Ok(1)
        }
    }
}
