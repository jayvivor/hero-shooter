//! The full state of a world as text, one tick at a time.
//!
//! Every number is printed as its exact bit pattern, so two kernels (or one
//! kernel before and after a restore) can be compared without rounding.
use std::io::Write;

use crate::world::{Kind, Phase, World};

pub fn bits(x: f64) -> String {
    format!("{:016x}", x.to_bits())
}

pub fn v3(v: [f64; 3]) -> String {
    format!("{} {} {}", bits(v[0]), bits(v[1]), bits(v[2]))
}

/// One line per tick, then one per hero and per deployable: every number that
/// matters, as exact bit patterns. tools/parity.py prints the same from Python.
pub fn trace_tick(world: &World, out: &mut impl Write) -> std::io::Result<()> {
    let phase = match world.m.phase {
        Phase::Warmup => "warmup",
        Phase::Playing => "playing",
        Phase::Over => "over",
    };
    let mut scores: Vec<(String, i64)> = world.pack.teams.iter().enumerate().map(|(i, (t, _))| (t.clone(), world.m.scores[i])).collect();
    scores.sort();
    let scores: Vec<String> = scores.iter().map(|(t, s)| format!("{t}={s}")).collect();
    writeln!(out, "T {} next={} {} {} time={}", world.tick, world.next_id, phase, scores.join(","), bits(world.m.time))?;
    if let Some(flag) = &world.m.flag {
        writeln!(
            out,
            "O flag {} p={} carrier={} timer={} hold={}",
            flag.state.text(),
            v3(flag.pos),
            flag.carrier.map(|c| c.to_string()).unwrap_or_else(|| "-".into()),
            bits(flag.timer),
            bits(flag.hold)
        )?;
    }
    if let Some(hill) = &world.m.hill {
        let team = |t: Option<u8>| t.map(|t| world.pack.team_name(t).to_string()).unwrap_or_else(|| "-".into());
        let mut meters: Vec<(String, f64)> = world.pack.teams.iter().enumerate().map(|(i, (t, _))| (t.clone(), hill.meter[i])).collect();
        meters.sort_by(|a, b| a.0.cmp(&b.0));
        let meters: Vec<String> = meters.iter().map(|(t, m)| format!("{t}={}", bits(*m))).collect();
        writeln!(
            out,
            "O hill owner={} claimer={} claim={} meter={} secure={} stage={} penalty={}",
            team(hill.owner),
            team(hill.claimer),
            bits(hill.claim),
            meters.join(","),
            bits(hill.secure),
            hill.stage.text(),
            bits(hill.penalty)
        )?;
    }
    if !world.m.packs.is_empty() {
        let packs: Vec<String> = world.m.packs.iter().map(|t| bits(*t)).collect();
        writeln!(out, "O packs {}", packs.join(","))?;
    }
    for e in world.entities.values() {
        match e.kind {
            Kind::Hero => {
                let h = e.h();
                let pools: Vec<String> = e.res.iter().map(|(n, p)| format!("{n}={}", bits(p.value))).collect();
                let statuses: Vec<String> = h.statuses.iter().map(|(n, s)| format!("{n}:{}:{}", bits(s.time), bits(s.strength))).collect();
                let seq = match &h.seq {
                    Some(s) => format!("{}:{}:{}", world.hero_def(e).abilities[s.ability].key, s.i, bits(s.wait)),
                    None => "-".to_string(),
                };
                let cds: Vec<String> = h.ab.iter().map(|a| bits(a.cd)).collect();
                let form = match &h.form {
                    Some(f) => format!("{}:{}", f.name, f.time.map(bits).unwrap_or_else(|| "-".into())),
                    None => "-".to_string(),
                };
                writeln!(
                    out,
                    "H {} def={} team={} form={} drv={} p={} v={} yaw={} pitch={} g={} alive={} in={} {} {} {} b={} pools={} st={} seq={} cd={} think={} aim={}",
                    e.id,
                    world.hero_def(e).id,
                    e.team.map(|t| world.pack.team_name(t)).unwrap_or("-"),
                    form,
                    h.driven_by.map(|d| d.to_string()).unwrap_or_else(|| "-".into()),
                    v3(e.pos),
                    v3(e.vel),
                    bits(e.yaw),
                    bits(e.pitch),
                    h.grounded as u8,
                    h.alive as u8,
                    bits(h.input.yaw),
                    bits(h.input.pitch),
                    bits(h.input.move_x),
                    bits(h.input.move_z),
                    h.input.buttons,
                    pools.join(","),
                    statuses.join(","),
                    seq,
                    cds.join(","),
                    bits(h.bot.think),
                    h.bot.aim.map(|a| a.to_string()).unwrap_or_else(|| "-".into()),
                )?;
            }
            Kind::Thing => {
                let pools: Vec<String> = e.res.iter().map(|(n, p)| format!("{n}={}", bits(p.value))).collect();
                writeln!(
                    out,
                    "E {} {} owner={} p={} v={} yaw={} life={} pools={}",
                    e.id,
                    e.name,
                    e.owner.unwrap_or(0),
                    v3(e.pos),
                    v3(e.vel),
                    bits(e.yaw),
                    e.lifetime.map(bits).unwrap_or_else(|| "-".into()),
                    pools.join(","),
                )?;
            }
            Kind::Solid => {}
        }
    }
    Ok(())
}

