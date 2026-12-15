//! Loading content: a build file names a ruleset, a map and the heroes on
//! each team, and can carry tweaks that rebalance heroes without editing them.
//!
//! - `config/builds/default.yaml`: the build
//! - `config/packs/heroes/<hero>.yaml`: one file per hero
//! - `config/packs/rulesets/<id>/ruleset.yaml`: the ruleset's numbers
//! - `config/packs/maps/<id>.yaml`: a box map, or a grid map built from a kit
//!
//! This reads the same files the Python loader reads and produces the same
//! solids, spawns and hero definitions. The friendly, exhaustive hero file
//! checker stays in Python (`python -m heroshooter check`); this loader stops
//! at the first problem it cannot load.
use serde_yaml::Value;
use std::path::{Path, PathBuf};

use crate::defs::*;
use crate::pyrand::PyRandom;
use crate::vecm::radians;

#[derive(Debug)]
pub struct PackError(pub Vec<String>);

impl std::fmt::Display for PackError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.0.join("\n"))
    }
}

impl std::error::Error for PackError {}

fn one(msg: String) -> PackError {
    PackError(vec![msg])
}

pub fn load_yaml(path: &Path) -> Result<Value, PackError> {
    let text = std::fs::read_to_string(path).map_err(|_| one(format!("file not found: {}", path.display())))?;
    serde_yaml::from_str(&text).map_err(|e| one(format!("{}: not valid YAML: {e}", path.display())))
}

// ------------------------------------------------------------------ tweaks

fn deep_merge(base: &mut Value, over: &Value) {
    let (Value::Mapping(b), Value::Mapping(o)) = (base, over) else { return };
    for (key, value) in o {
        let both_maps = value.is_mapping() && b.get(key).map(|x| x.is_mapping()).unwrap_or(false);
        if both_maps {
            deep_merge(b.get_mut(key).unwrap(), value);
        } else {
            b.insert(key.clone(), value.clone());
        }
    }
}

/// Set a value by a dotted path; numbers index into lists.
/// e.g. abilities.long_shot.do.0.ray.on_hit.0.damage.amount
fn set_path(data: &mut Value, dotted: &str, value: &Value) -> Result<(), ()> {
    let parts: Vec<&str> = dotted.split('.').collect();
    let mut node = data;
    for part in &parts[..parts.len() - 1] {
        node = match node {
            Value::Sequence(s) => s.get_mut(part.parse::<usize>().map_err(|_| ())?).ok_or(())?,
            Value::Mapping(m) => m.get_mut(*part).ok_or(())?,
            _ => return Err(()),
        };
    }
    let last = parts[parts.len() - 1];
    match node {
        Value::Sequence(s) => {
            let i = last.parse::<usize>().map_err(|_| ())?;
            *s.get_mut(i).ok_or(())? = value.clone();
        }
        Value::Mapping(m) => {
            m.insert(Value::String(last.to_string()), value.clone());
        }
        _ => return Err(()),
    }
    Ok(())
}

/// The build's balance layer. Plain keys are merged in; keys containing a
/// dot are treated as a path to one value.
fn apply_tweaks(hdef: &mut Value, tweaks: &Value, label: &str) -> Result<(), PackError> {
    let Value::Mapping(t) = tweaks else { return Ok(()) };
    let mut plain = serde_yaml::Mapping::new();
    for (k, v) in t {
        if !key_text(k).contains('.') {
            plain.insert(k.clone(), v.clone());
        }
    }
    deep_merge(hdef, &Value::Mapping(plain));
    for (k, v) in t {
        let key = key_text(k);
        if key.contains('.') && set_path(hdef, &key, v).is_err() {
            return Err(one(format!("{label}: tweak path {key:?} does not exist")));
        }
    }
    Ok(())
}

// --------------------------------------------------------------------- maps

/// An offset turned by a yaw, the same way the kernel turns local offsets.
fn turn(yaw_deg: f64, x: f64, z: f64) -> (f64, f64) {
    let a = radians(yaw_deg);
    let (s, c) = (a.sin(), a.cos());
    (x * c + z * s, -x * s + z * c)
}

/// Turn a map drawn as a grid of squares (schema map/2) into what a box map
/// gives the kernel: solids, spawns and bounds.
fn grid_map(path: &Path, data: &Value) -> Result<MapDef, PackError> {
    let kit_id = get(data, "kit").map(|k| k.as_str().map(String::from).unwrap_or_else(|| key_text(k))).unwrap_or_else(|| "None".into());
    let kit_dir = path.parent().unwrap().join("kits").join(&kit_id);
    let kit = load_yaml(&kit_dir.join("kit.yaml"))?;
    let null = Value::Null;
    let pieces = get(&kit, "pieces").unwrap_or(&null);
    let cell = get_num(&kit, "cell").unwrap_or(4.0);
    let file = path.file_name().unwrap().to_string_lossy().to_string();

    let layout = get_str(data, "layout").unwrap_or("");
    let mut rows: Vec<Vec<char>> = layout.trim_end_matches('\n').split('\n').map(|r| r.trim_end().chars().collect()).collect();
    if rows.is_empty() || !rows.iter().any(|r| !r.is_empty()) {
        return Err(one(format!("{}: `layout` is empty", path.display())));
    }
    let width = rows.iter().map(|r| r.len()).max().unwrap();
    for r in rows.iter_mut() {
        r.resize(width, ' ');
    }
    let height = rows.len();
    let legend = get(data, "legend").unwrap_or(&null);
    let legend_of = |ch: char| -> Option<&Value> {
        match legend {
            Value::Mapping(m) => m.iter().find(|(k, _)| key_text(k) == ch.to_string()).map(|(_, v)| v),
            _ => None,
        }
    };
    let mut problems = Vec::new();
    for (iz, row) in rows.iter().enumerate() {
        for (ix, ch) in row.iter().enumerate() {
            if *ch != ' ' && *ch != '#' && legend_of(*ch).is_none() {
                problems.push(format!("{file}: layout row {}, column {}: {ch:?} is not in the legend", iz + 1, ix + 1));
            }
        }
    }
    let symmetric = get_str(data, "symmetry") == Some("half-turn");
    if !problems.is_empty() {
        return Err(PackError(problems));
    }

    let is_floor = |ix: i64, iz: i64| -> bool {
        ix >= 0 && (ix as usize) < width && iz >= 0 && (iz as usize) < height && {
            let ch = rows[iz as usize][ix as usize];
            ch != ' ' && ch != '#'
        }
    };
    let centre = |ix: i64, iz: i64| -> (f64, f64) {
        ((ix as f64 - (width as f64 - 1.0) / 2.0) * cell, ((height as f64 - 1.0) / 2.0 - iz as f64) * cell)
    };

    let mut solids: Vec<MapSolid> = Vec::new();
    let mut spawns: Vec<(String, Vec<Spawn>)> = Vec::new();
    let mut zones: Vec<(Value, Option<(f64, f64)>)> = Vec::new();       // a zone, and the square it was drawn on
    let mut placed = 0usize;

    let walls = get(data, "walls").unwrap_or(&null);
    // `walls.barrier`: an unseen wall this many metres tall along every edge of the floor, so nothing
    // leaps over the walls or stands on top of them. Left out or 0: the walls are as tall as they look.
    let barrier = get_num(walls, "barrier").unwrap_or(0.0);

    // `seal`: how wide a stretch of barrier to stand where this piece goes (0 for none)
    let mut place = |piece_name: &str, x: f64, y: f64, z: f64, yaw: f64, seal: f64, where_: &str, problems: &mut Vec<String>| {
        let Some(piece) = get(pieces, piece_name) else {
            problems.push(format!("{file}: {where_}: the kit has no piece named {piece_name:?}"));
            return;
        };
        placed += 1;
        if let Some(Value::Sequence(boxes)) = get(piece, "solids") {
            for b in boxes {
                let [bx, by, bz] = get_vec3(b, "at").unwrap_or([0.0, 0.0, 0.0]);
                let (dx, dz) = turn(yaw, bx, bz);
                let size = get_vec3(b, "size").expect("a kit solid needs a size");
                solids.push(MapSolid { at: [x + dx, y + by, z + dz], size, yaw, name: piece_name.to_string() });
            }
        }
        if seal > 0.0 && barrier > 0.0 {
            solids.push(MapSolid { at: [x, 0.0, z], size: [seal, barrier, if seal > 1.5 { 1.0 } else { seal }], yaw, name: "barrier".to_string() });
        }
    };

    let seed = get(walls, "seed").map(scalar_text).unwrap_or_else(|| "1".into());
    let wall_names: Vec<String> = match get(walls, "pieces") {
        Some(Value::Sequence(s)) if !s.is_empty() => s.iter().map(scalar_text).collect(),
        _ => vec!["wall".into()],
    };
    let torch_every = get_num(walls, "torch_every").map(|x| x as i64).unwrap_or(0);
    let torch_height = get_num(walls, "torch_height").unwrap_or(2.3);
    let banners = get(walls, "banners").unwrap_or(&null);
    // neighbour offset (columns, rows), where the wall sits, and the yaw that turns its front to the floor
    let sides: [((i64, i64), (f64, f64), f64); 4] = [
        ((0, -1), (0.0, cell / 2.0), 180.0),
        ((0, 1), (0.0, -cell / 2.0), 0.0),
        ((1, 0), (cell / 2.0, 0.0), -90.0),
        ((-1, 0), (-cell / 2.0, 0.0), 90.0),
    ];
    let opposite = [1usize, 0, 3, 2];
    for iz in 0..height {
        for ix in 0..width {
            if !is_floor(ix as i64, iz as i64) {
                continue;
            }
            let ch = rows[iz][ix];
            let spec = legend_of(ch).unwrap_or(&null);
            let (cx, cz) = centre(ix as i64, iz as i64);
            let floor = if has(spec, "floor") { get(spec, "floor") } else { None };
            let floor_name = if has(spec, "floor") { floor.filter(|f| truthy(Some(f))).map(scalar_text) } else { Some("floor".to_string()) };
            if let Some(f) = floor_name {
                place(&f, cx, 0.0, cz, 0.0, 0.0, &format!("legend {ch:?}"), &mut problems);
            }
            let far_half = symmetric && (iz, ix) > (height - 1 - iz, width - 1 - ix);
            if let Some(Value::Sequence(items)) = get(spec, "place") {
                for item in items {
                    let [mut ax, ay, mut az] = get_vec3(item, "at").unwrap_or([0.0, 0.0, 0.0]);
                    let mut yaw = get_num(item, "yaw").unwrap_or(0.0);
                    if far_half {
                        ax = -ax;
                        az = -az;
                        yaw += 180.0;
                    }
                    let piece = get(item, "piece").map(scalar_text).unwrap_or_default();
                    place(&piece, cx + ax, ay, cz + az, yaw, 0.0, &format!("legend {ch:?}"), &mut problems);
                }
            }
            if let Some(z) = get(spec, "zone").filter(|z| truthy(Some(z))) {
                zones.push((z.clone(), Some((cx, cz))));
            }
            let spawn = get(spec, "spawn").filter(|s| truthy(Some(s)));
            let spawn_team = spawn.and_then(|s| get(s, "team")).map(scalar_text);
            if let Some(sp) = spawn {
                let team = spawn_team.clone().unwrap_or_default();
                for dz in [-cell / 4.0, cell / 4.0] {
                    let entry = Spawn { at: [cx, 0.0, cz + dz], yaw: get_num(sp, "yaw").unwrap_or(0.0) };
                    match spawns.iter_mut().find(|(t, _)| *t == team) {
                        Some((_, list)) => list.push(entry),
                        None => spawns.push((team.clone(), vec![entry])),
                    }
                }
            }
            for (k, ((dx_i, dz_i), (ox, oz), yaw)) in sides.iter().enumerate() {
                if is_floor(ix as i64 + dx_i, iz as i64 + dz_i) {
                    continue;
                }
                let (wx, wz) = (cx + ox, cz + oz);
                // a wall and its twin on the far side of the map get the same dice, so both teams see the same map
                let twin = std::cmp::min((ix, iz, k), (width - 1 - ix, height - 1 - iz, opposite[k]));
                let mut rng = PyRandom::from_str(&format!("{seed}:({}, {}, {})", twin.0, twin.1, twin.2));
                let pick = wall_names[rng.choice_index(wall_names.len())].clone();
                place(&pick, wx, 0.0, wz, *yaw, cell, "walls.pieces", &mut problems);
                let banner = spawn_team.as_deref().and_then(|t| get(banners, t)).map(scalar_text);
                if let Some(b) = banner {
                    place(&b, wx, 0.0, wz, *yaw, 0.0, "walls.banners", &mut problems);
                } else if torch_every != 0 && rng.random() < 1.0 / torch_every as f64 && has(pieces, "torch") {
                    let (fx, fz) = turn(*yaw, 0.0, 0.5);
                    place("torch", wx + fx, torch_height, wz + fz, *yaw, 0.0, "torch", &mut problems);
                }
            }
        }
    }
    if let Some(corner) = get(walls, "corner").filter(|c| truthy(Some(c))).map(scalar_text) {
        for vz in 0..=height as i64 {
            for vx in 0..=width as i64 {
                let around = [is_floor(vx - 1, vz - 1), is_floor(vx, vz - 1), is_floor(vx - 1, vz), is_floor(vx, vz)];
                let n = around.iter().filter(|a| **a).count();
                let diagonal = n == 2 && around[0] == around[3];
                if n == 1 || n == 3 || diagonal {
                    place(
                        &corner,
                        (vx as f64 - width as f64 / 2.0) * cell,
                        0.0,
                        (height as f64 / 2.0 - vz as f64) * cell,
                        0.0,
                        1.5,
                        "walls.corner",
                        &mut problems,
                    );
                }
            }
        }
    }
    if !problems.is_empty() {
        return Err(PackError(problems));
    }
    Ok(MapDef {
        id: get_str(data, "id").unwrap_or("").to_string(),
        name: get_str(data, "name").unwrap_or("").to_string(),
        solids,
        spawns,
        min: (-(width as f64) * cell / 2.0, -(height as f64) * cell / 2.0),
        max: (width as f64 * cell / 2.0, height as f64 * cell / 2.0),
        pieces: placed,
        zones: {
            if let Some(Value::Sequence(more)) = get(data, "zones") {
                zones.extend(more.iter().map(|z| (z.clone(), None)));
            }
            parse_zones(path, &zones)?
        },
        squares: Some(Squares {
            cell,
            width,
            height,
            floor: (0..height as i64).map(|iz| (0..width as i64).map(|ix| is_floor(ix, iz)).collect()).collect(),
        }),
        outside_defeats: get_str(data, "outside") == Some("defeat"),
    })
}

/// How Python's `str()` would show a YAML scalar (used for names and seeds).
fn scalar_text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => key_text(other),
    }
}

/// Named areas for game modes. A zone drawn on a grid map sits on its square;
/// one listed in the file says where it is with `at`.
fn parse_zones(path: &Path, zones: &[(Value, Option<(f64, f64)>)]) -> Result<Vec<Zone>, PackError> {
    let mut out = Vec::new();
    for (i, (z, square)) in zones.iter().enumerate() {
        let at = match square {
            Some(at) => Some(*at),
            None => match get(z, "at") {
                Some(Value::Sequence(s)) if !s.is_empty() => num(&s[0]).zip(num(&s[s.len() - 1])),
                _ => None,
            },
        };
        let (Some(at), Some(name)) = (at, get(z, "name").map(scalar_text)) else {
            return Err(one(format!("{}: zones[{i}] needs a `name` and `at`", path.file_name().unwrap().to_string_lossy())));
        };
        out.push(Zone { name, at, radius: get_num(z, "radius").unwrap_or(4.0), team: get(z, "team").map(scalar_text) });
    }
    Ok(out)
}

/// A ruleset's settings. `extends: other` starts from another ruleset's
/// settings and changes only what this one names. Returns the settings and
/// the ids of this ruleset and everything it extends.
pub fn load_ruleset_cfg(root: &Path, rid: &str) -> Result<(Value, Vec<String>), PackError> {
    let mut family: Vec<String> = Vec::new();
    let mut layers: Vec<Value> = Vec::new();
    let mut next = Some(rid.to_string());
    while let Some(id) = next {
        if family.contains(&id) {
            return Err(one(format!("ruleset {id:?} extends itself")));
        }
        let cfg = load_yaml(&root.join("rulesets").join(&id).join("ruleset.yaml"))?;
        next = get(&cfg, "extends").map(scalar_text);
        family.push(id);
        layers.push(cfg);
    }
    let mut merged = Value::Mapping(serde_yaml::Mapping::new());
    for cfg in layers.iter().rev() {
        deep_merge(&mut merged, cfg);
    }
    if let Value::Mapping(m) = &mut merged {
        m.remove("extends");
    }
    Ok((merged, family))
}

/// Problems with playing this ruleset on this map.
fn check_map(rules: &Rules, map: &MapDef, teams: &[String]) -> Vec<String> {
    let needs: &[(&str, bool)] = match rules.scoring {
        Scoring::Capture => &[("flag", false), ("goal", true)],
        Scoring::Hill => &[("hill", false)],
        _ => &[],
    };
    let mut problems = Vec::new();
    for (name, per_team) in needs {
        let wanted: Vec<Option<&String>> = if *per_team { teams.iter().map(Some).collect() } else { vec![None] };
        for team in wanted {
            if !map.zones.iter().any(|z| z.name == *name && (team.is_none() || z.team.as_ref() == team)) {
                let who = team.map(|t| format!(" for team {t:?}")).unwrap_or_default();
                problems.push(format!("map {:?} has no zone named {name:?}{who}, which the {:?} ruleset needs", map.id, rules.id));
            }
        }
    }
    problems
}

pub fn load_map(path: &Path) -> Result<MapDef, PackError> {
    let data = load_yaml(path)?;
    if data.is_mapping() && has(&data, "layout") {
        return grid_map(path, &data);
    }
    if !data.is_mapping() || !has(&data, "solids") || !has(&data, "spawns") {
        return Err(one(format!("{}: a map needs `solids` and `spawns`", path.display())));
    }
    let mut solids = Vec::new();
    if let Some(Value::Sequence(list)) = get(&data, "solids") {
        for (i, s) in list.iter().enumerate() {
            let (Some(at), Some(size)) = (get_vec3(s, "at"), get_vec3(s, "size")) else {
                return Err(one(format!("{}: solids[{i}] needs `at` and `size` as [x, y, z]", path.display())));
            };
            let yaw = get_num(s, "yaw").unwrap_or(0.0);
            let name = get_str(s, "name").unwrap_or("").to_string();
            solids.push(MapSolid { at, size, yaw, name: name.clone() });
            if truthy(get(s, "mirror")) {
                // a second copy, turned half a circle around the centre
                solids.push(MapSolid { at: [-at[0], at[1], -at[2]], size, yaw: yaw + 180.0, name });
            }
        }
    }
    let mut spawns = Vec::new();
    for (team, spots) in entries(get(&data, "spawns")) {
        let mut list = Vec::new();
        if let Value::Sequence(seq) = spots {
            for spot in seq {
                list.push(Spawn {
                    at: get_vec3(spot, "at").ok_or_else(|| one(format!("{}: a spawn needs `at`", path.display())))?,
                    yaw: get_num(spot, "yaw").unwrap_or(0.0),
                });
            }
        }
        spawns.push((team, list));
    }
    let pair = |v: Option<&Value>| -> Option<(f64, f64)> {
        let s = v?.as_sequence()?;
        Some((num(s.first()?)?, num(s.get(1)?)?))
    };
    let b = get(&data, "bounds");
    let (min, max) = match (b.and_then(|b| pair(get(b, "min"))), b.and_then(|b| pair(get(b, "max")))) {
        (Some(lo), Some(hi)) => (lo, hi),
        _ => {
            let xs = solids.iter().map(|s| s.at[0]);
            let zs = solids.iter().map(|s| s.at[2]);
            (
                (xs.clone().fold(f64::INFINITY, f64::min), zs.clone().fold(f64::INFINITY, f64::min)),
                (xs.fold(f64::NEG_INFINITY, f64::max), zs.fold(f64::NEG_INFINITY, f64::max)),
            )
        }
    };
    Ok(MapDef {
        id: get_str(&data, "id").unwrap_or("").to_string(),
        name: get_str(&data, "name").unwrap_or("").to_string(),
        solids,
        spawns,
        min,
        max,
        pieces: 0,
        zones: {
            let listed: Vec<(Value, Option<(f64, f64)>)> = match get(&data, "zones") {
                Some(Value::Sequence(z)) => z.iter().map(|z| (z.clone(), None)).collect(),
                _ => Vec::new(),
            };
            parse_zones(path, &listed)?
        },
        squares: None,
        outside_defeats: get_str(&data, "outside") == Some("defeat"),
    })
}

// ------------------------------------------------------------------ loading

/// Choices a caller can make when loading a build.
#[derive(Clone, Debug, Default)]
pub struct LoadOptions {
    /// Use these teams (name, hero ids) instead of the ones the build file lists.
    pub teams: Option<Vec<(String, Vec<String>)>>,
    /// Also load every hero file in `config/packs/heroes`, so that `Pack::with_teams`
    /// can put any of them on a team later without reading files again.
    pub all_heroes: bool,
}

pub fn load_build(build_path: &Path) -> Result<Pack, PackError> {
    load_build_with(build_path, &LoadOptions::default())
}

pub fn load_build_with(build_path: &Path, options: &LoadOptions) -> Result<Pack, PackError> {
    let build_path: PathBuf = std::fs::canonicalize(build_path).map_err(|_| one(format!("file not found: {}", build_path.display())))?;
    let build = load_yaml(&build_path)?;
    if !build.is_mapping() {
        return Err(one(format!("{}: empty build file", build_path.display())));
    }
    let packs_rel = get_str(&build, "packs").unwrap_or("../packs");
    let root = build_path.parent().unwrap().join(packs_rel);
    let root = std::fs::canonicalize(&root).unwrap_or(root);
    let mut problems: Vec<String> = Vec::new();
    let mut notices: Vec<String> = Vec::new();
    let build_file = build_path.file_name().unwrap().to_string_lossy().to_string();

    // ruleset: numbers in YAML; the behaviour class is built in (see defs::Scoring)
    let rid = get_str(&build, "ruleset").unwrap_or("standard").to_string();
    let (cfg, family) = load_ruleset_cfg(&root, &rid)?;
    let mut rules = Rules::parse(&rid, &cfg).map_err(one)?;
    rules.family = family;

    // heroes
    let ids_of = |ids: &Value| -> Vec<String> {
        match ids {
            Value::Sequence(s) => s.iter().map(scalar_text).collect(),
            _ => Vec::new(),
        }
    };
    let team_entries: Vec<(String, Vec<String>)> = match &options.teams {
        Some(teams) => teams.clone(),
        None => entries(get(&build, "teams")).into_iter().map(|(t, ids)| (t, ids_of(ids))).collect(),
    };
    if team_entries.len() < 2 {
        problems.push(format!("{build_file}: a build needs at least two teams"));
    }
    let null = Value::Null;
    let tweaks = get(&build, "tweaks").unwrap_or(&null);
    let mut heroes: Vec<HeroDef> = Vec::new();
    let mut teams: Vec<(String, Vec<usize>)> = Vec::new();
    let mut failed: Vec<String> = Vec::new();
    // each team's heroes, then (if asked) every other hero file, on no team
    let mut groups: Vec<(Option<&String>, Vec<String>)> = team_entries.iter().map(|(t, ids)| (Some(t), ids.clone())).collect();
    if options.all_heroes {
        let mut rest: Vec<String> = std::fs::read_dir(root.join("heroes"))
            .map_err(|e| one(format!("cannot list {}: {e}", root.join("heroes").display())))?
            .filter_map(|f| f.ok())
            .filter_map(|f| f.file_name().to_str().and_then(|n| n.strip_suffix(".yaml")).map(String::from))
            .filter(|n| !n.starts_with('_'))
            .collect();
        rest.sort();
        // Only the heroes made for this ruleset: those whose `tuned_for.ruleset` is the nearest
        // ruleset in this one's family that any hero file names (a hero that names none always
        // counts). So a pack can hold several rosters, each for its own ruleset, side by side.
        let tuned: Vec<Option<String>> = rest
            .iter()
            .map(|hid| {
                let file = load_yaml(&root.join("heroes").join(format!("{hid}.yaml"))).ok()?;
                get(&file, "tuned_for").and_then(|t| get_str(t, "ruleset")).map(String::from)
            })
            .collect();
        if let Some(home) = rules.family.iter().find(|f| tuned.iter().any(|t| t.as_deref() == Some(f.as_str()))) {
            let mut keep = tuned.iter().map(|t| t.is_none() || t.as_deref() == Some(home.as_str()));
            rest.retain(|_| keep.next().unwrap());
        }
        groups.push((None, rest));
    }
    for (team, ids) in groups {
        let mut members = Vec::new();
        for hid in ids {
            if let Some(i) = heroes.iter().position(|h| h.id == hid) {
                members.push(i);
                continue;
            }
            if failed.contains(&hid) {
                continue;
            }
            let path = root.join("heroes").join(format!("{hid}.yaml"));
            let file = format!("{hid}.yaml");
            let mut hdef = match load_yaml(&path) {
                Ok(v) => v,
                Err(e) => {
                    problems.extend(e.0);
                    failed.push(hid);
                    continue;
                }
            };
            if let Some(t) = get(tweaks, &hid) {
                if let Err(e) = apply_tweaks(&mut hdef, t, &format!("tweaks.{hid}")) {
                    problems.extend(e.0);
                }
            }
            match HeroDef::parse(&file, &hdef) {
                Ok(h) => {
                    if h.id != hid {
                        problems.push(format!("{file}: id {:?} does not match the file name", h.id));
                    }
                    for (rname, _) in &h.resources {
                        let custom = get(&hdef, "resources").and_then(|r| get(r, rname)).map(|r| truthy(get(r, "custom"))).unwrap_or(false);
                        if rules.resource(rname).is_none() && !custom {
                            problems.push(format!(
                                "{file}: resources.{rname}: not a ruleset resource; add `custom: true` if it is a hero-only pool"
                            ));
                        }
                    }
                    let tuned = get(&hdef, "tuned_for").and_then(|t| get_str(t, "ruleset"));
                    if let Some(t) = tuned {
                        if !rules.family.iter().any(|f| f == t) {
                            notices.push(format!("{hid} was tuned for ruleset {t:?}, not {rid:?}"));
                        }
                    }
                    members.push(heroes.len());
                    heroes.push(h);
                }
                Err(e) => {
                    problems.extend(e);
                    failed.push(hid);
                }
            }
        }
        if let Some(team) = team {
            teams.push((team.clone(), members));
        }
    }
    // Every form of a hero is a definition of its own, after all the heroes (so a hero's index
    // is what it was before forms existed). `root` points a form back at its hero.
    for i in 0..heroes.len() {
        heroes[i].root = i;
        for mut form in std::mem::take(&mut heroes[i].forms) {
            form.root = i;
            let fname = form.form.clone().expect("a form's definition has the form's name");
            let at = heroes.len();
            heroes[i].form_ids.push((fname, at));
            heroes.push(form);
        }
    }
    for (hid, _) in entries(Some(tweaks)) {
        if !heroes.iter().any(|h| h.id == hid) {
            notices.push(format!("tweaks for {hid:?} ignored: that hero is not in this build"));
        }
    }

    // map
    let map_id = get_str(&build, "map").unwrap_or("arena");
    let map = match load_map(&root.join("maps").join(format!("{map_id}.yaml"))) {
        Ok(m) => {
            for (team, _) in &team_entries {
                if !m.spawns.iter().any(|(t, _)| t == team) {
                    problems.push(format!("map has no spawns for team {team:?}"));
                }
            }
            let names: Vec<String> = team_entries.iter().map(|(t, _)| t.clone()).collect();
            problems.extend(check_map(&rules, &m, &names));
            m
        }
        Err(e) => {
            problems.extend(e.0);
            MapDef::default()
        }
    };

    if !problems.is_empty() {
        return Err(PackError(problems));
    }
    let any_ends_on = heroes.iter().any(|h| h.entities.iter().any(|e| e.ends_on_act || e.ends_on_hurt));
    Ok(Pack {
        root,
        build_path,
        build_name: get_str(&build, "name").unwrap_or("").to_string(),
        heroes,
        teams,
        map,
        rules,
        player: get_str(&build, "player").map(String::from),
        notices,
        any_ends_on,
    })
}
