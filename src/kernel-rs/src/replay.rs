//! Playing back matches the prototype recorded.
//!
//! A replay does not store what happened. It stores what is needed to make
//! it happen again: the seed, who was playing which hero from which tick,
//! and what each player pressed on which tick. This module reads the
//! prototype's `.rep` files (see `heroshooter/replay.py` for the layout),
//! feeds a world the recorded input and compares the checksums the recorder
//! took every few seconds. It also writes them: the bytes of a replay file
//! are put together here and nowhere else. (What goes in the header, and
//! when a round is worth keeping, is decided by whoever records it.)
use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::Path;
use std::sync::Arc;

use crate::defs::{Pack, Slot};
use crate::world::{Controller, Entity, Phase, World};

const MAGIC: &[u8] = b"HSREP1\n";
/// Players named by hero id. Two bytes of buttons per record, named in the header.
const VERSION: i64 = 4;
/// Players named by seat ("blue:0"), with the teams in the header. Buttons as in version 4.
const SEAT_VERSION: i64 = 5;
/// The same two, as they were before the header said what the buttons are: one byte of buttons
/// per record, always meaning OLD_BUTTONS. Version 1 (one player, no `control` list) is the same.
const OLD_VERSION: i64 = 2;
const OLD_SEAT_VERSION: i64 = 3;
/// What the bits mean in every version 1 to 3 file. Never change this list.
const OLD_BUTTONS: [&str; 7] = ["primary", "secondary", "ability_1", "ability_2", "ultimate", "reload", "jump"];
const ANGLE: f64 = std::f64::consts::PI / 32767.0;

/// One tick of input as a replay stores it: move x, move z, yaw, pitch, buttons.
pub type Packed = (i8, i8, i32, i32, u16);

pub struct Replay {
    pub seed: i64,
    pub ticks: u64,
    pub build: String,
    pub recorded: String,
    pub players: Vec<String>,
    /// Seat replays only: the teams the match was played with (team, hero ids).
    pub teams: Option<Vec<(String, Vec<String>)>>,
    /// True if players are named by seat, not by hero id.
    pub by_seat: bool,
    /// hero id (or seat) -> tick -> input
    inputs: HashMap<String, HashMap<u64, Packed>>,
    /// tick -> (hero id, is a player)
    control: HashMap<u64, Vec<(String, bool)>>,
    /// tick -> (hero id, slot, ability): a player changed which option a slot uses
    choices: HashMap<u64, Vec<(String, Slot, String)>>,
    checks: HashMap<u64, u32>,
    last: Option<u32>,
    pub input_changes: usize,
    /// Buttons the file has pressed that this kernel does not have; those presses are left out.
    pub unknown_buttons: Vec<String>,
    /// What each bit of a record's buttons meant in the file.
    pub buttons: Vec<String>,
    header: String,
    /// The file's size in bytes.
    pub size: usize,
}

/// One player's input records as a replay file stores them (the layout of versions 4 and 5):
/// a count, then one column per field. `rows` need not be in order.
pub fn encode_inputs(rows: &[(u64, Packed)]) -> Vec<u8> {
    let mut rows: Vec<(u64, Packed)> = rows.to_vec();
    rows.sort_by_key(|r| r.0);
    let n = rows.len();
    let mut out = Vec::with_capacity(4 + n * 12);
    out.extend_from_slice(&(n as u32).to_le_bytes());
    let mut last = 0u64;
    for (tick, _) in &rows {
        out.extend_from_slice(&((tick - last) as u32).to_le_bytes());
        last = *tick;
    }
    out.extend(rows.iter().map(|(_, p)| p.0 as u8));
    out.extend(rows.iter().map(|(_, p)| p.1 as u8));
    for (_, p) in &rows {
        out.extend_from_slice(&p.4.to_le_bytes());
    }
    for column in [2usize, 3] {
        let mut last = 0i32;
        for (_, p) in &rows {
            let v = if column == 2 { p.2 } else { p.3 };
            out.extend_from_slice(&((v - last) as u16).to_le_bytes());
            last = v;
        }
    }
    out
}

/// Write a replay file: the header (one line of JSON, which must list `players` in the
/// order of `streams`) and each player's input records.
pub fn write_file(path: &Path, header: &str, streams: &[Vec<(u64, Packed)>]) -> Result<(), String> {
    if header.contains('\n') {
        return Err("a replay's header is one line".to_string());
    }
    let mut body = header.as_bytes().to_vec();
    body.push(b'\n');
    for rows in streams {
        body.extend(encode_inputs(rows));
    }
    let mut packed = flate2::write::ZlibEncoder::new(MAGIC.to_vec(), flate2::Compression::best());
    packed.write_all(&body).map_err(|e| format!("cannot pack the replay: {e}"))?;
    let bytes = packed.finish().map_err(|e| format!("cannot pack the replay: {e}"))?;
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder).map_err(|e| format!("cannot make {}: {e}", folder.display()))?;
    }
    std::fs::write(path, bytes).map_err(|e| format!("cannot write {}: {e}", path.display()))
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

/// One player's block of input records. `wide`: two bytes of buttons per record (versions 4 and
/// 5), else one. `bits[i]` is this kernel's bit for the file's bit i, or None if it has no such
/// button; a press of one of those is left out and its bit number is noted in `unknown`.
fn decode_inputs(data: &[u8], at: &mut usize, wide: bool, bits: &[Option<u16>], unknown: &mut u16) -> Result<HashMap<u64, Packed>, String> {
    let need = |at: usize, n: usize| if at + n <= data.len() { Ok(()) } else { Err("the file ends early".to_string()) };
    need(*at, 4)?;
    let n = u32::from_le_bytes(data[*at..*at + 4].try_into().unwrap()) as usize;
    *at += 4;
    let mask_width = if wide { 2 } else { 1 };
    let record = 10 + mask_width;
    need(*at, n * record)?;
    let (ticks, xs, zs, masks) = (*at, *at + n * 4, *at + n * 5, *at + n * 6);
    let (yaws, pitches) = (masks + n * mask_width, masks + n * mask_width + n * 2);
    *at += n * record;
    let mut out = HashMap::new();
    let (mut tick, mut yaw, mut pitch) = (0u64, 0u16, 0u16);
    for i in 0..n {
        tick += u32::from_le_bytes(data[ticks + i * 4..ticks + i * 4 + 4].try_into().unwrap()) as u64;
        yaw = yaw.wrapping_add(u16::from_le_bytes(data[yaws + i * 2..yaws + i * 2 + 2].try_into().unwrap()));
        pitch = pitch.wrapping_add(u16::from_le_bytes(data[pitches + i * 2..pitches + i * 2 + 2].try_into().unwrap()));
        let in_file: u16 = if wide {
            u16::from_le_bytes(data[masks + i * 2..masks + i * 2 + 2].try_into().unwrap())
        } else {
            data[masks + i] as u16
        };
        let mut mask = 0u16;
        for bit in 0..16 {
            if in_file & (1 << bit) != 0 {
                match bits.get(bit).copied().flatten() {
                    Some(mine) => mask |= mine,
                    None => *unknown |= 1 << bit,
                }
            }
        }
        out.insert(tick, (data[xs + i] as i8, data[zs + i] as i8, yaw as i16 as i32, pitch as i16 as i32, mask));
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
        } else if ![OLD_VERSION, OLD_SEAT_VERSION, VERSION, SEAT_VERSION].contains(&version) {
            return Err(format!("{} is replay version {version}; this program reads up to {SEAT_VERSION}", path.display()));
        } else {
            players = h["players"].as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default();
            for c in h["control"].as_array().into_iter().flatten() {
                let (Some(tick), Some(hero), Some(mode)) = (c[0].as_u64(), c[1].as_str(), c[2].as_str()) else { continue };
                control.entry(tick).or_default().push((hero.to_string(), mode == "human"));
            }
        }
        // what each bit of a record's buttons means: named in the header from version 4 on,
        // fixed before that
        let wide = version >= VERSION;
        let names: Vec<String> = if wide {
            let list = h["buttons"].as_array().ok_or(format!("{} is damaged: it does not say what its buttons are", path.display()))?;
            list.iter().map(|x| x.as_str().unwrap_or("").to_string()).collect()
        } else {
            OLD_BUTTONS.iter().map(|s| s.to_string()).collect()
        };
        let bits: Vec<Option<u16>> =
            names.iter().map(|n| Slot::parse(n).filter(|s| *s != Slot::Passive).map(|s| s.bit())).collect();
        let mut unknown = 0u16;
        let mut inputs = HashMap::new();
        let mut at = 0usize;
        let mut input_changes = 0;
        for p in &players {
            let stream = decode_inputs(records, &mut at, wide, &bits, &mut unknown)
                .map_err(|e| format!("{} is damaged: {e}", path.display()))?;
            input_changes += stream.len();
            inputs.insert(p.clone(), stream);
        }
        let unknown_buttons: Vec<String> = (0..16usize)
            .filter(|bit| unknown & (1 << bit) != 0)
            .map(|bit| names.get(bit).cloned().unwrap_or_else(|| format!("bit {bit}")))
            .collect();
        let mut choices: HashMap<u64, Vec<(String, Slot, String)>> = HashMap::new();
        for c in h["choices"].as_array().into_iter().flatten() {
            let (Some(tick), Some(hero), Some(slot), Some(ability)) = (c[0].as_u64(), c[1].as_str(), c[2].as_str().and_then(Slot::parse), c[3].as_str())
            else {
                continue;
            };
            choices.entry(tick).or_default().push((hero.to_string(), slot, ability.to_string()));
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
            by_seat: version == SEAT_VERSION || version == OLD_SEAT_VERSION,
            seed: h["seed"].as_i64().ok_or("the replay has no seed")?,
            ticks: h["ticks"].as_u64().ok_or("the replay has no length")?,
            build: h["build"].as_str().unwrap_or("").to_string(),
            recorded: h["recorded"].as_str().unwrap_or("?").to_string(),
            players,
            inputs,
            control,
            choices,
            checks,
            last: h["final"].as_u64().map(|v| v as u32),
            input_changes,
            unknown_buttons,
            buttons: names,
            header: String::from_utf8_lossy(&body[..split]).into_owned(),
            size: raw.len(),
        })
    }

    /// The header exactly as the file has it (one line of JSON).
    pub fn header(&self) -> &str {
        &self.header
    }

    /// Every input record: player (hero id or seat) -> tick -> input, with the buttons
    /// already in this kernel's bit order.
    pub fn inputs(&self) -> &HashMap<String, HashMap<u64, Packed>> {
        &self.inputs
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
        for (hero_id, slot, ability) in self.choices.get(&tick).into_iter().flatten() {
            if let Some(id) = heroes.get(hero_id) {
                crate::abilities::choose(world, *id, *slot, ability);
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
    world.heroes().map(|h| (world.pack.heroes[h.h().base_def].id.clone(), h.id)).collect()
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
    if !replay.unknown_buttons.is_empty() {
        println!("note: this replay presses buttons this kernel does not have ({}); those presses are left out", replay.unknown_buttons.join(", "));
    }
    // a seat replay carries its own teams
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
