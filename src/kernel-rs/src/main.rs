//! Command line for the Rust kernel.
//!
//!     heroshooter-kernel sim   [--build FILE] [--seed N] [--seconds S] [-v]
//!     heroshooter-kernel trace [--build FILE] [--seed N] [--ticks N]
//!     heroshooter-kernel bench [--build FILE] [--rounds N]
//!     heroshooter-kernel map   [--build FILE]
//!     heroshooter-kernel replay FILE.rep [--build FILE]
//!
//! `sim` plays a round of bots with no view and prints the same report as
//! `python -m heroshooter sim`. `trace` prints the full state of every hero
//! and deployable after every tick, for comparing against the Python kernel
//! (see tools/parity.py).
use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Instant;

use heroshooter::defs::{Pack, Slot};
use heroshooter::loader::load_build;
use heroshooter::stats::Stats;
use heroshooter::trace::{bits, trace_tick, v3};
use heroshooter::world::{Phase, World};
use heroshooter::{create_world, replay};

struct Args {
    build: PathBuf,
    seed: i64,
    seconds: Option<f64>,
    ticks: Option<u64>,
    rounds: u64,
    verbose: bool,
    force: bool,
    replay: Option<PathBuf>,
    rest: Vec<String>,
}

fn parse_args(argv: &[String]) -> Result<Args, String> {
    let exe = std::env::current_exe().ok();
    // default build: config/builds/default.yaml in the project folder, looked for from the
    // project folder, from src, from src/kernel-rs, and from where this program sits
    let mut candidates: Vec<PathBuf> = ["", "../", "../../"].iter().map(|up| PathBuf::from(format!("{up}config/builds/default.yaml"))).collect();
    if let Some(dir) = exe.as_ref().and_then(|e| e.parent()) {
        candidates.push(dir.join("../../../../config/builds/default.yaml"));
    }
    let build = candidates.into_iter().find(|p| p.exists()).unwrap_or_else(|| PathBuf::from("config/builds/default.yaml"));
    let mut a = Args { build, seed: 1, seconds: None, ticks: None, rounds: 8, verbose: false, force: false, replay: None, rest: Vec::new() };
    let mut i = 0;
    let value = |i: &mut usize| -> Result<String, String> {
        *i += 1;
        argv.get(*i).cloned().ok_or_else(|| format!("{} needs a value", argv[*i - 1]))
    };
    while i < argv.len() {
        match argv[i].as_str() {
            "--build" => a.build = PathBuf::from(value(&mut i)?),
            "--seed" => a.seed = value(&mut i)?.parse().map_err(|_| "--seed needs a whole number")?,
            "--seconds" => a.seconds = Some(value(&mut i)?.parse().map_err(|_| "--seconds needs a number")?),
            "--ticks" => a.ticks = Some(value(&mut i)?.parse().map_err(|_| "--ticks needs a whole number")?),
            "--rounds" => a.rounds = value(&mut i)?.parse().map_err(|_| "--rounds needs a whole number")?,
            "-v" | "--verbose" => a.verbose = true,
            "--force" => a.force = true,
            "--replay" => a.replay = Some(PathBuf::from(value(&mut i)?)),
            other => a.rest.push(other.to_string()),
        }
        i += 1;
    }
    Ok(a)
}

fn load(args: &Args) -> Result<Arc<Pack>, String> {
    let pack = load_build(&args.build).map_err(|e| format!("Content problems:\n  {}", e.0.join("\n  ")))?;
    for note in &pack.notices {
        eprintln!("note: {note}");
    }
    Ok(Arc::new(pack))
}

fn scores_text(world: &World) -> String {
    // the same order and look as Python's dict of scores (teams sorted by name)
    let mut teams: Vec<(String, i64)> = world.pack.teams.iter().enumerate().map(|(i, (t, _))| (t.clone(), world.m.scores[i])).collect();
    teams.sort();
    let parts: Vec<String> = teams.iter().map(|(t, s)| format!("'{t}': {s}")).collect();
    format!("{{{}}}", parts.join(", "))
}

fn cmd_sim(args: &Args) -> Result<i32, String> {
    let pack = load(args)?;
    let (mut world, _) = create_world(pack.clone(), args.seed, None).map_err(|e| e.to_string())?;
    world.stats = Some(Stats::new(&world));
    let limit = args.seconds.unwrap_or(pack.rules.round_time.unwrap_or(300.0) + 10.0);
    let t0 = Instant::now();
    while world.m.phase != Phase::Over && world.time < limit {
        world.step();
    }
    let wall = t0.elapsed().as_secs_f64();
    let winner = match world.m.winner {
        Some(t) => pack.team_name(t).to_string(),
        None => (if world.m.phase == Phase::Over { "draw" } else { "(stopped early)" }).to_string(),
    };
    println!("Round: {:.0}s played. Winner: {winner}. Scores: {}", world.m.time, scores_text(&world));
    let stats = world.stats.as_ref().unwrap();
    println!("{}", stats.table());
    if args.verbose {
        println!("\nAbility uses:");
        for row in &stats.per {
            let hero = world.heroes().find(|h| *h.name == *row.name).unwrap();
            let hdef = world.hero_def(hero);
            let uses: Vec<String> = hdef
                .abilities
                .iter()
                .filter(|ab| ab.slot != Slot::Passive)
                .map(|ab| format!("{}={}", ab.key, row.used.iter().find(|(n, _)| *n == ab.key).map(|u| u.1).unwrap_or(0)))
                .collect();
            println!("  {:16} {}", row.name, uses.join(", "));
        }
        let blocked: Vec<String> = stats.blocked.iter().map(|(k, n)| format!("'{}': {n}", k.text())).collect();
        println!("\nBlocked effects by type: {{{}}}", blocked.join(", "));
    }
    println!(
        "\n{} ticks in {:.1}s ({:.4} ms per tick, budget {:.1} ms)",
        world.tick,
        wall,
        wall / world.tick.max(1) as f64 * 1000.0,
        world.dt * 1000.0
    );
    Ok(0)
}

fn cmd_trace(args: &Args) -> Result<i32, String> {
    let pack = load(args)?;
    if let Some(file) = &args.replay {
        // a recorded match: the players' input comes from the file
        let rep = replay::Replay::read(file)?;
        let pack = match &rep.teams {
            Some(teams) => {
                let options = heroshooter::loader::LoadOptions { teams: Some(teams.clone()), all_heroes: false };
                Arc::new(heroshooter::loader::load_build_with(&args.build, &options).map_err(|e| e.to_string())?)
            }
            None => pack,
        };
        let stdout = std::io::stdout();
        let mut out = std::io::BufWriter::new(stdout.lock());
        replay::run_headless(&rep, pack, |w| trace_tick(w, &mut out).expect("could not write the trace"))?;
        out.flush().map_err(|e| e.to_string())?;
        return Ok(0);
    }
    let (mut world, _) = create_world(pack.clone(), args.seed, None).map_err(|e| e.to_string())?;
    let limit = args.seconds.unwrap_or(pack.rules.round_time.unwrap_or(300.0) + 10.0);
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    let io = |e: std::io::Error| e.to_string();
    trace_tick(&world, &mut out).map_err(io)?;
    while world.m.phase != Phase::Over && world.time < limit {
        if args.ticks.is_some_and(|t| world.tick >= t) {
            break;
        }
        world.step();
        trace_tick(&world, &mut out).map_err(io)?;
    }
    out.flush().map_err(io)?;
    Ok(0)
}

fn cmd_map(args: &Args) -> Result<i32, String> {
    let pack = load(args)?;
    for s in &pack.map.solids {
        println!("S {} at={} size={} yaw={}", s.name, v3(s.at), v3(s.size), bits(s.yaw));
    }
    for (team, spots) in &pack.map.spawns {
        for sp in spots {
            println!("P {team} at={} yaw={}", v3(sp.at), bits(sp.yaw));
        }
    }
    for z in &pack.map.zones {
        println!("Z {} team={} at={} {} radius={}", z.name, z.team.as_deref().unwrap_or("-"), bits(z.at.0), bits(z.at.1), bits(z.radius));
    }
    println!("B {} {} {} {}", bits(pack.map.min.0), bits(pack.map.min.1), bits(pack.map.max.0), bits(pack.map.max.1));
    Ok(0)
}

fn cmd_bench(args: &Args) -> Result<i32, String> {
    let pack = load(args)?;
    let limit = pack.rules.round_time.unwrap_or(300.0) + 10.0;
    let (mut ticks, t0) = (0u64, Instant::now());
    for round in 0..args.rounds {
        let (mut world, _) = create_world(pack.clone(), args.seed + round as i64, None).map_err(|e| e.to_string())?;
        while world.m.phase != Phase::Over && world.time < limit {
            world.step();
        }
        ticks += world.tick;
    }
    let wall = t0.elapsed().as_secs_f64();
    println!(
        "{} rounds, {ticks} ticks in {wall:.2}s: {:.1} microseconds per tick, {:.3}s per round, {:.0}x real time",
        args.rounds,
        wall / ticks.max(1) as f64 * 1e6,
        wall / args.rounds.max(1) as f64,
        ticks as f64 / 60.0 / wall
    );
    Ok(0)
}

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let Some(cmd) = argv.first().cloned() else {
        eprintln!("usage: heroshooter-kernel sim|trace|bench|map|replay [--build FILE] [--seed N] ...");
        std::process::exit(2);
    };
    let result = parse_args(&argv[1..]).and_then(|args| match cmd.as_str() {
        "sim" => cmd_sim(&args),
        "trace" => cmd_trace(&args),
        "bench" => cmd_bench(&args),
        "map" => cmd_map(&args),
        "replay" => replay::cmd_replay(&args.build, &args.rest, args.force),
        other => Err(format!("unknown command {other:?}")),
    });
    match result {
        Ok(code) => std::process::exit(code),
        Err(msg) => {
            eprintln!("{msg}");
            std::process::exit(1);
        }
    }
}
