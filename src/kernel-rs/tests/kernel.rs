//! Tests that need no Python: the kernel against itself.
//! (tools/parity.py is the test against the Python prototype.)
use std::path::PathBuf;
use std::sync::Arc;

use heroshooter::create_world;
use heroshooter::defs::Pack;
use heroshooter::loader::load_build;
use heroshooter::trace::trace_tick;
use heroshooter::world::{Phase, World};

fn pack(build: &str) -> Arc<Pack> {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("config").join("builds").join(build);
    Arc::new(load_build(&path).expect("the build should load"))
}

fn state(world: &World) -> String {
    let mut out = Vec::new();
    trace_tick(world, &mut out).unwrap();
    String::from_utf8(out).unwrap()
}

fn play(world: &mut World, ticks: u64) -> Vec<String> {
    (0..ticks)
        .map(|_| {
            world.step();
            state(world)
        })
        .collect()
}

#[test]
fn both_builds_load() {
    for build in ["default.yaml", "original.yaml"] {
        let p = pack(build);
        assert_eq!(p.teams.len(), 2);
        assert_eq!(p.heroes.len(), 12);
        assert!(!p.map.solids.is_empty());
    }
}

#[test]
fn the_undercroft_is_the_map_python_builds() {
    // The Python loader gives 338 solids and 444 things to draw for this map:
    // 366 kit pieces, plus 78 plain rock boxes that only a view needs. Of the
    // solids, 132 are the unseen barrier that stands on the boundary walls.
    // (To check after changing the map:
    //   python -c "from heroshooter.packs import load_build; print(len(load_build('../config/builds/default.yaml').map['solids']))")
    let p = pack("default.yaml");
    assert_eq!(p.map.solids.len(), 338);
    assert_eq!(p.map.pieces, 366);
}

#[test]
fn same_seed_same_round() {
    let p = pack("default.yaml");
    let (mut a, _) = create_world(p.clone(), 5, None).unwrap();
    let (mut b, _) = create_world(p.clone(), 5, None).unwrap();
    assert_eq!(play(&mut a, 1500), play(&mut b, 1500));
    let (mut c, _) = create_world(p, 6, None).unwrap();
    play(&mut c, 1500);
    assert_ne!(state(&a), state(&c), "a different seed should give a different round");
}

#[test]
fn snapshot_and_restore_mid_round() {
    let p = pack("default.yaml");
    let (mut world, _) = create_world(p, 3, None).unwrap();
    play(&mut world, 2000); // well into the fight: projectiles in the air, abilities mid-cast
    let snap = world.snapshot();
    let first = play(&mut world, 900);
    world.restore(&snap);
    let second = play(&mut world, 900);
    assert_eq!(first, second, "the world should play the same again after a restore");
}

#[test]
fn a_round_of_bots_finishes() {
    let p = pack("default.yaml");
    let (mut world, _) = create_world(p.clone(), 1, None).unwrap();
    while world.m.phase != Phase::Over && world.time < 310.0 {
        world.step();
    }
    assert_eq!(world.m.phase, Phase::Over);
    // the same result `python -m heroshooter sim --seed 1` prints
    assert_eq!(world.tick, 6751);
    assert_eq!(world.m.winner.map(|t| p.team_name(t)), Some("blue"));
    assert_eq!(world.m.scores, vec![30, 21]);
}

#[test]
fn the_other_game_modes_play_as_python_plays_them() {
    // the results `python -m heroshooter sim --build config/builds/<mode>.yaml --seed 1` prints.
    // They are for the sample content as it is: change a ruleset's numbers or a map and they change too.
    for (build, ticks_played, scores) in [("ctf.yaml", 10268, vec![3, 0]), ("koth.yaml", 7057, vec![100, 0])] {
        let p = pack(build);
        let (mut world, _) = create_world(p.clone(), 1, None).unwrap();
        while world.m.phase != Phase::Over && world.time < 500.0 {
            world.step();
        }
        assert_eq!(world.m.phase, Phase::Over, "{build}");
        assert_eq!(world.tick, ticks_played, "{build}");
        assert_eq!(world.m.winner.map(|t| p.team_name(t)), Some("blue"), "{build}");
        assert_eq!(world.m.scores, scores, "{build}");
    }
}

#[test]
fn a_mode_needs_its_zones() {
    let ctf = pack("ctf.yaml");
    assert_eq!(ctf.map.zones.iter().filter(|z| z.name == "goal").count(), 2);
    assert!(ctf.map.zones.iter().any(|z| z.name == "flag"));
    assert!(pack("koth.yaml").map.zones.iter().any(|z| z.name == "hill"));
}

#[test]
fn a_player_can_take_a_hero() {
    let p = pack("default.yaml");
    let (world, player) = create_world(p.clone(), 1, Some("bolt")).unwrap();
    let hero = &world.entities[&player.expect("bolt is in the build")];
    assert_eq!(&*hero.name, "Bolt");
    assert!(create_world(p, 1, Some("nobody")).is_err());
}

/// A small repeatable source of numbers between 0 and 1.
fn roll(seed: &mut u64) -> f64 {
    *seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
    (*seed >> 11) as f64 / (1u64 << 53) as f64
}

#[test]
fn the_wall_index_answers_as_the_whole_list_does() {
    for build in ["default.yaml", "original.yaml", "ctf.yaml", "koth.yaml"] {
        let (mut world, _) = create_world(pack(build), 7, None).unwrap();
        let mut seed = 99u64;
        let mut hits = 0;
        // twice: on the bare map, then mid-round with heroes' own solids about
        for round in 0..2 {
            let (lo, hi) = world.solids.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), s| {
                (lo.min(s.cx - s.br).min(s.cz - s.br), hi.max(s.cx + s.br).max(s.cz + s.br))
            });
            let span = hi - lo + 20.0;
            for k in 0..40000 {
                let o = [lo - 10.0 + span * roll(&mut seed), -1.0 + 9.0 * roll(&mut seed), lo - 10.0 + span * roll(&mut seed)];
                let yaw = 6.283185307179586 * roll(&mut seed);
                // every so often straight along an axis, straight down or straight up
                let pitch = match k % 10 {
                    0 => -1.5707963267948966,
                    1 => 1.5707963267948966,
                    2 => 0.0,
                    _ => -1.5 + 3.0 * roll(&mut seed),
                };
                let yaw = if k % 7 == 0 { (yaw / 1.5707963267948966).floor() * 1.5707963267948966 } else { yaw };
                let d = heroshooter::vecm::forward(yaw, pitch);
                let reach = [0.5, 5.0, 30.0, 500.0][k % 4] * (0.2 + roll(&mut seed));
                let (fast, slow) = (world.raycast_solids(o, d, reach), world.raycast_every_solid(o, d, reach));
                assert_eq!(fast.map(|(t, n)| (t.to_bits(), n.map(f64::to_bits))), slow.map(|(t, n)| (t.to_bits(), n.map(f64::to_bits))), "{build} round {round} ray {k}");
                hits += fast.is_some() as u32;
                assert_eq!(world.ground_below(o).to_bits(), world.ground_below_every_solid(o).to_bits(), "{build} round {round} point {k}");
            }
            play(&mut world, 1500);
        }
        assert!(hits > 10000, "{build}: only {hits} rays hit anything");
    }
}