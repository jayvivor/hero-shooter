//! `hskernel`: the hero shooter's Rust kernel, as a Python module.
//!
//! Python decides what each hero does; the match itself runs in Rust.
//!
//! ```python
//! import hskernel as hs
//!
//! pack = hs.load("config/builds/default.yaml", all_heroes=True)
//! pack = pack.with_teams({"blue": ["bolt", "vesper", "brute"], "red": ["shiv", "marrow", "ram"]})
//! match = hs.Match(pack, seed=7, players="all")     # every hero takes its input from Python
//! while not match.over:
//!     obs = match.observe()                         # numpy array, one row per hero
//!     for i in range(len(match.heroes)):
//!         match.set_input(i, move_z=1.0, buttons=["primary"])
//!     match.step()
//! print(match.winner, match.scores)
//! ```
use std::path::PathBuf;
use std::sync::Arc;

mod api;

use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

use heroshooter::defs::{Pack as KPack, Slot, Trigger, BUTTONS};
use heroshooter::loader::{load_build_with, LoadOptions};
use heroshooter::stats::Stats;
use heroshooter::vecm::V3;
use heroshooter::world::{Controller, Entity, Event, Kind, Phase, Snapshot as KSnapshot, World};

const COOLDOWN_SLOTS: [Slot; 6] = [Slot::Primary, Slot::Secondary, Slot::Ability1, Slot::Ability2, Slot::Ultimate, Slot::Reload];
const FIXED_COLUMNS: [&str; 15] =
    ["team", "hero", "alive", "x", "y", "z", "vx", "vy", "vz", "yaw", "pitch", "grounded", "busy", "respawn_in", "player"];

fn value_error(msg: impl Into<String>) -> PyErr {
    PyValueError::new_err(msg.into())
}

/// Teams as Python gives them: a dict (in order) or a list of (name, hero ids) pairs.
fn teams_from(obj: &Bound<'_, PyAny>) -> PyResult<Vec<(String, Vec<String>)>> {
    if let Ok(dict) = obj.cast::<PyDict>() {
        let mut out = Vec::new();
        for (k, v) in dict.iter() {
            out.push((k.extract::<String>()?, v.extract::<Vec<String>>()?));
        }
        return Ok(out);
    }
    obj.extract::<Vec<(String, Vec<String>)>>()
        .map_err(|_| value_error("teams must be a dict of team name -> list of hero ids, e.g. {'blue': ['bolt'], 'red': ['shiv']}"))
}

/// A button mask from an int or from names like ["primary", "jump"].
fn buttons_from(obj: &Bound<'_, PyAny>) -> PyResult<u16> {
    if let Ok(mask) = obj.extract::<i64>() {
        if !(0..65536).contains(&mask) {
            return Err(value_error("a button mask must be between 0 and 65535"));
        }
        return Ok(mask as u16);
    }
    let names = obj.extract::<Vec<String>>().map_err(|_| value_error("buttons must be a mask (int) or a list of button names"))?;
    let mut mask = 0u16;
    for n in names {
        match Slot::parse(&n).filter(|s| BUTTONS.contains(s)) {
            Some(slot) => mask |= slot.bit(),
            None => {
                let known: Vec<&str> = BUTTONS.iter().map(|s| s.text()).collect();
                return Err(value_error(format!("unknown button {n:?} (buttons are: {})", known.join(", "))));
            }
        }
    }
    Ok(mask)
}

fn columns_of(pack: &KPack) -> Vec<String> {
    let mut cols: Vec<String> = FIXED_COLUMNS.iter().map(|c| c.to_string()).collect();
    for (name, _) in &pack.rules.resources {
        cols.push(name.clone());
        cols.push(format!("{name}_max"));
    }
    for slot in COOLDOWN_SLOTS {
        cols.push(format!("cd_{}", slot.text()));
    }
    for (name, _) in &pack.rules.statuses {
        cols.push(format!("status_{name}"));
    }
    cols
}

// --------------------------------------------------------------------- Pack

/// Everything static a build provides: heroes, teams, the map and the ruleset.
#[pyclass(frozen)]
struct Pack {
    inner: Arc<KPack>,
}

#[pymethods]
impl Pack {
    /// The build file this was loaded from.
    #[getter]
    fn build(&self) -> String {
        self.inner.build_path.display().to_string()
    }

    #[getter]
    fn name(&self) -> String {
        self.inner.build_name.clone()
    }

    #[getter]
    fn ruleset(&self) -> String {
        self.inner.rules.id.clone()
    }

    #[getter]
    fn map(&self) -> String {
        self.inner.map.id.clone()
    }

    #[getter]
    fn tick_rate(&self) -> i64 {
        self.inner.rules.tick_rate
    }

    /// The game mode, as the ruleset names it: "team_deathmatch",
    /// "capture_the_flag" or "king_of_the_hill".
    #[getter]
    fn mode(&self) -> String {
        self.inner.rules.mode.clone()
    }

    /// The numbers the game mode runs by (capture time, hill time limits and so on).
    #[getter]
    fn mode_settings<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let r = &self.inner.rules;
        let d = PyDict::new(py);
        d.set_item("score_to_win", r.score_to_win)?;
        d.set_item("round_time", r.round_time)?;
        d.set_item("respawn_time", r.respawn_time)?;
        d.set_item("safe_linger", r.safe_linger)?;
        d.set_item("health_pack_amount", r.health_pack_amount)?;
        d.set_item("health_pack_time", r.health_pack_time)?;
        match r.scoring {
            heroshooter::defs::Scoring::Capture => {
                d.set_item("capture_time", r.capture_time)?;
                d.set_item("flag_downtime", r.flag_downtime)?;
                d.set_item("flag_return_time", r.flag_return_time)?;
                d.set_item("pickup_radius", r.pickup_radius)?;
            }
            heroshooter::defs::Scoring::Hill => {
                d.set_item("fill_time", r.fill_time)?;
                d.set_item("transfer_time", r.transfer_time)?;
                d.set_item("soft_limit", r.soft_limit)?;
                d.set_item("unlock_time", r.unlock_time)?;
                d.set_item("firm_limit", r.firm_limit)?;
                d.set_item("hard_limit", r.hard_limit)?;
                d.set_item("overtime_penalty", r.overtime_penalty)?;
            }
            _ => {}
        }
        Ok(d)
    }

    /// The map's named areas (a hill, a flag spot, goals): name, at (x, z), radius, team.
    #[getter]
    fn zones<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for z in &self.inner.map.zones {
            let d = PyDict::new(py);
            d.set_item("name", &z.name)?;
            d.set_item("at", z.at)?;
            d.set_item("radius", z.radius)?;
            d.set_item("team", z.team.as_deref())?;
            out.append(d)?;
        }
        Ok(out)
    }

    /// Seconds a round lasts at most, or None if the ruleset sets no limit.
    #[getter]
    fn round_time(&self) -> Option<f64> {
        self.inner.rules.round_time
    }

    #[getter]
    fn score_to_win(&self) -> i64 {
        self.inner.rules.score_to_win
    }

    /// Things the loader noticed that are not errors.
    #[getter]
    fn notices(&self) -> Vec<String> {
        self.inner.notices.clone()
    }

    /// Team name -> hero ids, in the order they will be created.
    #[getter]
    fn teams<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (team, members) in &self.inner.teams {
            let ids: Vec<&str> = members.iter().map(|i| self.inner.heroes[*i].id.as_str()).collect();
            d.set_item(team, ids)?;
        }
        Ok(d)
    }

    /// Team names the map has spawn points for.
    #[getter]
    fn map_teams(&self) -> Vec<String> {
        self.inner.map.spawns.iter().map(|(t, _)| t.clone()).collect()
    }

    /// Every hero loaded, whether or not it is on a team: id, name, role, abilities.
    /// A hero's position in this list is the `hero` column of `Match.observe()`.
    /// (A hero's forms are not heroes of their own here; `forms` names them.)
    #[getter]
    fn heroes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for h in self.inner.heroes.iter().filter(|h| h.form.is_none()) {
            let d = PyDict::new(py);
            let forms: Vec<&str> = h.form_ids.iter().map(|(name, _)| &**name).collect();
            d.set_item("forms", forms)?;
            d.set_item("id", &h.id)?;
            d.set_item("name", &h.name)?;
            d.set_item("role", &h.role)?;
            d.set_item("walk_speed", h.movement.walk_speed)?;
            let pools = PyDict::new(py);
            for (n, r) in &h.resources {
                pools.set_item(&**n, r.max)?;
            }
            d.set_item("resources", pools)?;
            let abilities = PyList::empty(py);
            for ab in &h.abilities {
                let a = PyDict::new(py);
                a.set_item("key", &*ab.key)?;
                a.set_item("name", &ab.name)?;
                a.set_item("slot", ab.slot.text())?;
                a.set_item(
                    "trigger",
                    match &ab.trigger {
                        Trigger::Press => "press",
                        Trigger::Hold => "hold",
                        Trigger::Release => "release",
                        Trigger::Every(_) => "every",
                        Trigger::Event { .. } => "event",
                        Trigger::Never => "never",
                    },
                )?;
                a.set_item("cooldown", ab.cooldown)?;
                a.set_item("option", ab.option)?;
                let cost = PyDict::new(py);
                for (n, amount) in &ab.cost {
                    cost.set_item(&**n, *amount)?;
                }
                a.set_item("cost", cost)?;
                abilities.append(a)?;
            }
            d.set_item("abilities", abilities)?;
            out.append(d)?;
        }
        Ok(out)
    }

    /// Roles and the hero ids in each, e.g. {"tank": [...], "healer": [...], "dps": [...]}.
    #[getter]
    fn roles<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for h in self.inner.heroes.iter().filter(|h| h.form.is_none()) {
            match d.get_item(&h.role)? {
                Some(list) => list.cast::<PyList>()?.append(&h.id)?,
                None => d.set_item(&h.role, vec![h.id.as_str()])?,
            }
        }
        Ok(d)
    }

    /// The names of the columns of `Match.observe()`, in order.
    #[getter]
    fn hero_columns(&self) -> Vec<String> {
        columns_of(&self.inner)
    }

    /// The same content with different teams, e.g. after a draft. Every hero
    /// named must already be loaded (use `load(..., all_heroes=True)`). The
    /// same hero may be on both teams.
    fn with_teams(&self, teams: &Bound<'_, PyAny>) -> PyResult<Pack> {
        let teams = teams_from(teams)?;
        Ok(Pack { inner: Arc::new(self.inner.with_teams(&teams).map_err(value_error)?) })
    }

    fn __repr__(&self) -> String {
        let teams: Vec<String> = self.inner.teams.iter().map(|(t, m)| format!("{t}: {}", m.len())).collect();
        let heroes = self.inner.heroes.iter().filter(|h| h.form.is_none()).count();
        format!("<hskernel.Pack {} map={} heroes={} teams=({})>", self.inner.build_name, self.inner.map.id, heroes, teams.join(", "))
    }
}

/// Load a build file.
///
/// teams: use these teams instead of the build's own.
/// all_heroes: also load every hero in config/packs/heroes, so `Pack.with_teams`
/// can field any of them later without reading files again.
#[pyfunction]
#[pyo3(signature = (build, teams=None, all_heroes=false))]
fn load(build: PathBuf, teams: Option<&Bound<'_, PyAny>>, all_heroes: bool) -> PyResult<Pack> {
    let options = LoadOptions { teams: teams.map(teams_from).transpose()?, all_heroes };
    let pack = load_build_with(&build, &options).map_err(|e| value_error(format!("Content problems:\n  {}", e.0.join("\n  "))))?;
    Ok(Pack { inner: Arc::new(pack) })
}

// ----------------------------------------------------------------- Snapshot

/// A copy of one moment of a match. Give it back to `Match.restore`.
#[pyclass(frozen)]
struct Snapshot {
    world: KSnapshot,
    stats: Option<Stats>,
    tick: u64,
    heroes: usize,
}

#[pymethods]
impl Snapshot {
    #[getter]
    fn tick(&self) -> u64 {
        self.tick
    }

    fn __repr__(&self) -> String {
        format!("<hskernel.Snapshot tick={}>", self.tick)
    }
}

// -------------------------------------------------------------------- Match

/// One match. Heroes are numbered 0..n-1 in the order `heroes` lists them;
/// every method that takes a hero takes that number.
#[pyclass]
struct Match {
    world: World,
    pack: Arc<KPack>,
    /// Entity id of each hero, by hero number.
    ids: Vec<u32>,
    columns: usize,
    events: bool,
    /// A scene: a match that may be changed by hand (and so cannot be recorded).
    scene: bool,
}

impl Match {
    fn need_scene(&self, what: &str) -> PyResult<()> {
        if self.scene {
            Ok(())
        } else {
            Err(PyRuntimeError::new_err(format!(
                "{what} changes a match by hand, which only a scene allows: create the match with scene=True, or continue from Match.export_scene()"
            )))
        }
    }

    fn hero_def_of(&self, id: u32) -> PyResult<&heroshooter::defs::HeroDef> {
        match self.world.ent(id) {
            Some(e) if e.hero.is_some() => Ok(&self.pack.heroes[self.pack.heroes[e.h().base_def].root]),
            Some(_) => Err(value_error(format!("entity {id} is not a hero"))),
            None => Err(value_error(format!("there is no entity {id}"))),
        }
    }

    fn id(&self, hero: usize) -> PyResult<u32> {
        self.ids.get(hero).copied().ok_or_else(|| PyIndexError::new_err(format!("hero {hero} does not exist; this match has heroes 0 to {}", self.ids.len() - 1)))
    }

    fn number_of(&self, entity: u32) -> Option<usize> {
        self.ids.iter().position(|id| *id == entity)
    }

    fn chest(e: &Entity) -> V3 {
        let h = e.body.as_ref().and_then(|b| b.height).unwrap_or(1.8);
        [e.pos[0], e.pos[1] + h * 0.6, e.pos[2]]
    }

    fn row(&self, e: &Entity, out: &mut Vec<f64>) {
        let h = e.h();
        let hdef = &self.pack.heroes[h.def];
        let respawn = self.world.m.respawns.iter().find(|r| r.0 == e.id).map(|r| r.1).unwrap_or(0.0);
        out.extend_from_slice(&[
            e.team.unwrap_or(0) as f64,
            h.base_def as f64,
            h.alive as u8 as f64,
            e.pos[0],
            e.pos[1],
            e.pos[2],
            e.vel[0],
            e.vel[1],
            e.vel[2],
            e.yaw,
            e.pitch,
            h.grounded as u8 as f64,
            h.seq.is_some() as u8 as f64,
            respawn,
            (h.controller == Controller::Human) as u8 as f64,
        ]);
        for (name, _) in &self.pack.rules.resources {
            match e.pool(name) {
                Some(p) => out.extend_from_slice(&[p.value, p.max]),
                None => out.extend_from_slice(&[0.0, 0.0]),
            }
        }
        for slot in COOLDOWN_SLOTS {
            let cd = hdef.abilities.iter().zip(&h.ab).enumerate()
                .filter(|(i, (ab, _))| ab.slot == slot && heroshooter::abilities::in_use(h, hdef, *i))
                .map(|(_, (_, a))| a.cd).fold(0.0, f64::max);
            out.push(cd);
        }
        for (name, _) in &self.pack.rules.statuses {
            out.push(h.statuses.iter().find(|(n, _)| &**n == name.as_str()).map(|(_, s)| s.time).unwrap_or(0.0));
        }
    }

    fn rows(&self) -> Vec<f64> {
        let mut out = Vec::with_capacity(self.ids.len() * self.columns);
        for id in &self.ids {
            self.row(&self.world.entities[id], &mut out);
        }
        out
    }

    fn team_name(&self, team: Option<u8>) -> Option<&str> {
        team.map(|t| self.pack.team_name(t))
    }

    fn result<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("winner", self.team_name(self.world.m.winner))?;
        d.set_item("over", self.world.m.phase == Phase::Over)?;
        d.set_item("scores", self.scores(py)?)?;
        d.set_item("ticks", self.world.tick)?;
        d.set_item("seconds", self.world.m.time)?;
        d.set_item("stats", self.stats(py)?)?;
        Ok(d)
    }

    fn put_id(&self, d: &Bound<'_, PyDict>, key: &str, entity: u32) -> PyResult<()> {
        d.set_item(key, self.number_of(entity))?;
        d.set_item(format!("{key}_entity"), entity)
    }

    fn event_dict<'py>(&self, py: Python<'py>, ev: &Event) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("event", ev.name())?;
        let thing = |def: &Option<(usize, usize)>| def.map(|(h, t)| self.pack.heroes[h].entities[t].name.to_string());
        match ev {
            Event::AbilityUsed { hero, ability, slot } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("ability", &**ability)?;
                d.set_item("slot", slot.text())?;
            }
            Event::EffectApplied { kind, source, instigator, target, ability, tags, shape, resource, status, amount, blocked, crit, defeated } => {
                d.set_item("type", kind.text())?;
                self.put_id(&d, "source", *source)?;
                self.put_id(&d, "instigator", *instigator)?;
                self.put_id(&d, "target", *target)?;
                d.set_item("ability", ability.as_deref())?;
                d.set_item("tags", tags.iter().map(|t| t.to_string()).collect::<Vec<_>>())?;
                d.set_item("shape", shape.as_deref())?;
                d.set_item("resource", resource.as_deref())?;
                d.set_item("status", status.as_deref())?;
                d.set_item("amount", *amount)?;
                d.set_item("blocked", *blocked)?;
                d.set_item("crit", *crit)?;
                d.set_item("defeated", *defeated)?;
            }
            Event::Defeated { target, instigator, ability } => {
                self.put_id(&d, "target", *target)?;
                self.put_id(&d, "instigator", *instigator)?;
                d.set_item("ability", ability.as_deref())?;
            }
            Event::Respawned { hero, yaw } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("yaw", *yaw)?;
            }
            Event::Landed { hero } | Event::Jumped { hero } => self.put_id(&d, "hero", *hero)?,
            Event::EntitySpawned { id, def, owner } => {
                d.set_item("entity", *id)?;
                d.set_item("name", thing(&Some(*def)))?;
                self.put_id(&d, "owner", *owner)?;
            }
            Event::EntityRemoved { id, def, pos } => {
                d.set_item("entity", *id)?;
                d.set_item("name", thing(def))?;
                d.set_item("pos", (pos[0], pos[1], pos[2]))?;
            }
            Event::EntityDestroyed { id, by, def, pos } => {
                d.set_item("entity", *id)?;
                d.set_item("name", thing(def))?;
                self.put_id(&d, "by", *by)?;
                d.set_item("pos", (pos[0], pos[1], pos[2]))?;
            }
            Event::RoundStarted => {}
            Event::Objective { text, team, sound, big } => {
                d.set_item("text", text)?;
                d.set_item("team", self.team_name(*team))?;
                d.set_item("sound", *sound)?;
                d.set_item("big", *big)?;
            }
            Event::RoundOver { winner, .. } => {
                d.set_item("winner", self.team_name(*winner))?;
                d.set_item("scores", self.scores(py)?)?;
            }
            Event::Ray { hero, team, start, end, radius, hit, helpful, ability } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("team", self.team_name(*team))?;
                d.set_item("start", (start[0], start[1], start[2]))?;
                d.set_item("end", (end[0], end[1], end[2]))?;
                d.set_item("radius", *radius)?;
                d.set_item("hit", *hit)?;
                d.set_item("helpful", *helpful)?;
                d.set_item("ability", ability.as_deref())?;
            }
            Event::Burst { hero, team, at, radius, helpful, ability } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("team", self.team_name(*team))?;
                d.set_item("at", (at[0], at[1], at[2]))?;
                d.set_item("radius", *radius)?;
                d.set_item("helpful", *helpful)?;
                d.set_item("ability", ability.as_deref())?;
            }
            Event::Cone { hero, team, start, end, angle, helpful, ability } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("team", self.team_name(*team))?;
                d.set_item("start", (start[0], start[1], start[2]))?;
                d.set_item("end", (end[0], end[1], end[2]))?;
                d.set_item("angle", *angle)?;
                d.set_item("helpful", *helpful)?;
                d.set_item("ability", ability.as_deref())?;
            }
            Event::Noise { id, pos, sound } => {
                d.set_item("id", *id)?;
                d.set_item("pos", (pos[0], pos[1], pos[2]))?;
                d.set_item("sound", &**sound)?;
            }
            Event::Parried { hero, attacker } => {
                self.put_id(&d, "hero", *hero)?;
                self.put_id(&d, "attacker", *attacker)?;
            }
            Event::MarkLost { hero, target, reason } => {
                self.put_id(&d, "hero", *hero)?;
                self.put_id(&d, "target", *target)?;
                d.set_item("reason", *reason)?;
            }
            Event::FormChanged { hero, form } | Event::FormBroken { hero, form } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("form", &**form)?;
            }
            Event::Mounted { hero, carrier } | Event::Dismounted { hero, carrier } => {
                self.put_id(&d, "hero", *hero)?;
                self.put_id(&d, "carrier", *carrier)?;
            }
            Event::LoadoutChanged { hero, slot, ability } => {
                self.put_id(&d, "hero", *hero)?;
                d.set_item("slot", slot.text())?;
                d.set_item("ability", &**ability)?;
            }
        }
        Ok(d)
    }
}

fn numpy<'py>(py: Python<'py>, data: &[u8], dtype: &str, shape: (usize, usize)) -> PyResult<Bound<'py, PyAny>> {
    let np = py.import("numpy").map_err(|_| PyRuntimeError::new_err("this needs numpy (pip install numpy); state_bytes() works without it"))?;
    np.call_method1("frombuffer", (PyBytes::new(py, data), dtype))?.call_method1("reshape", (shape,))?.call_method0("copy")
}

fn f64_bytes(values: &[f64]) -> Vec<u8> {
    let mut out = Vec::with_capacity(values.len() * 8);
    for v in values {
        out.extend_from_slice(&v.to_ne_bytes());
    }
    out
}

fn finite(name: &str, x: f64) -> PyResult<f64> {
    if x.is_finite() {
        Ok(x)
    } else {
        Err(value_error(format!("{name} must be a finite number, got {x}")))
    }
}

#[pymethods]
impl Match {
    /// Start a match.
    ///
    /// players: which heroes take their input from Python instead of a bot:
    /// "all", or a list of hero numbers. Everyone else is a bot.
    /// events: keep the events of each step for `events()`.
    /// scene: make it a scene, a match the scene tools may change by hand.
    /// Pass True, or a moment exported from another match with
    /// `export_scene()` to carry on from there.
    #[new]
    #[pyo3(signature = (pack, seed=1, players=None, events=false, scene=None))]
    fn new(pack: &Pack, seed: i64, players: Option<&Bound<'_, PyAny>>, events: bool, scene: Option<&Bound<'_, PyAny>>) -> PyResult<Match> {
        let (mut world, _) = heroshooter::create_world(pack.inner.clone(), seed, None).map_err(|e| value_error(e.to_string()))?;
        world.stats = Some(Stats::new(&world));
        world.keep_frame_events = events;
        let ids = world.hero_ids();
        let columns = columns_of(&pack.inner).len();
        let mut m = Match { world, pack: pack.inner.clone(), ids, columns, events, scene: false };
        if let Some(s) = scene {
            if let Ok(from) = s.cast::<Snapshot>() {
                let from = from.get();
                if from.heroes != m.ids.len() {
                    return Err(value_error("this scene was exported from a match with different teams"));
                }
                m.world.restore(&from.world);
                m.world.stats = from.stats.clone();
                m.world.frame_events.clear();
                m.ids = m.world.hero_ids();
                m.scene = true;
            } else {
                m.scene = s.extract::<bool>().map_err(|_| value_error("scene must be True, False or an exported scene"))?;
            }
        }
        if let Some(p) = players {
            let chosen: Vec<usize> = match p.extract::<String>() {
                Ok(s) if s == "all" => (0..m.ids.len()).collect(),
                Ok(s) => return Err(value_error(format!("players must be \"all\" or a list of hero numbers, got {s:?}"))),
                Err(_) => p.extract::<Vec<usize>>().map_err(|_| value_error("players must be \"all\" or a list of hero numbers"))?,
            };
            for i in chosen {
                m.set_controller(i, "player")?;
            }
        }
        Ok(m)
    }

    // ------------------------------------------------------------- who
    /// The heroes in this match, in order: number, id, name, role, team.
    #[getter]
    fn heroes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for (i, id) in self.ids.iter().enumerate() {
            let e = &self.world.entities[id];
            let hdef = &self.pack.heroes[e.h().base_def];
            let d = PyDict::new(py);
            d.set_item("number", i)?;
            d.set_item("entity", *id)?;
            d.set_item("hero", &hdef.id)?;
            d.set_item("name", &hdef.name)?;
            d.set_item("role", &hdef.role)?;
            d.set_item("team", self.team_name(e.team))?;
            d.set_item("team_index", e.team)?;
            out.append(d)?;
        }
        Ok(out)
    }

    #[getter]
    fn teams(&self) -> Vec<String> {
        self.pack.teams.iter().map(|(t, _)| t.clone()).collect()
    }

    fn __len__(&self) -> usize {
        self.ids.len()
    }

    // ----------------------------------------------------------- clock
    #[getter]
    fn tick(&self) -> u64 {
        self.world.tick
    }

    /// Seconds of play so far (the warm-up does not count).
    #[getter]
    fn time(&self) -> f64 {
        self.world.m.time
    }

    /// Seconds one tick lasts.
    #[getter]
    fn dt(&self) -> f64 {
        self.world.dt
    }

    /// "warmup", "playing" or "over".
    #[getter]
    fn phase(&self) -> &'static str {
        match self.world.m.phase {
            Phase::Warmup => "warmup",
            Phase::Playing => "playing",
            Phase::Over => "over",
        }
    }

    #[getter]
    fn over(&self) -> bool {
        self.world.m.phase == Phase::Over
    }

    /// The winning team's name once the match is over; None for a draw or while it is running.
    #[getter]
    fn winner(&self) -> Option<&str> {
        self.team_name(self.world.m.winner)
    }

    /// One number per zone named "health" (in the order of `Pack.zones`):
    /// seconds until that health pack is back, 0 while it is there.
    #[getter]
    fn packs(&self) -> Vec<f64> {
        self.world.m.packs.clone()
    }

    /// Team name -> score.
    #[getter]
    fn scores<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (i, (team, _)) in self.pack.teams.iter().enumerate() {
            d.set_item(team, self.world.m.scores[i])?;
        }
        Ok(d)
    }

    // --------------------------------------------------------- playing
    /// Play `ticks` ticks (one by default). Stops early if the match ends.
    /// Returns True once the match is over. Other Python threads can run
    /// while this does.
    #[pyo3(signature = (ticks=1))]
    fn step(&mut self, py: Python<'_>, ticks: u64) -> bool {
        let world = &mut self.world;
        py.detach(|| {
            for _ in 0..ticks {
                if world.m.phase == Phase::Over {
                    break;
                }
                world.step();
            }
        });
        self.world.m.phase == Phase::Over
    }

    /// Play until the match is over, or until the world clock passes
    /// `seconds` (by default the round's time limit plus ten seconds).
    /// Returns the result: winner, scores, ticks, seconds, stats.
    #[pyo3(signature = (seconds=None))]
    fn run<'py>(&mut self, py: Python<'py>, seconds: Option<f64>) -> PyResult<Bound<'py, PyDict>> {
        let limit = seconds.unwrap_or(self.pack.rules.round_time.unwrap_or(300.0) + 10.0);
        let world = &mut self.world;
        py.detach(|| {
            while world.m.phase != Phase::Over && world.time < limit {
                world.step();
            }
        });
        self.result(py)
    }

    /// Hand a hero to Python ("player") or back to a bot ("bot"). A hero
    /// handed to Python starts with nothing pressed.
    fn set_controller(&mut self, hero: usize, who: &str) -> PyResult<()> {
        let human = match who {
            "player" | "human" => true,
            "bot" => false,
            other => return Err(value_error(format!("a hero is controlled by \"player\" or \"bot\", not {other:?}"))),
        };
        let id = self.id(hero)?;
        heroshooter::replay::take_control(self.world.ent_mut(id).unwrap(), human);
        Ok(())
    }

    /// What a hero is asked to do from now until told otherwise.
    ///
    /// move_x: -1 (left) to 1 (right). move_z: -1 (back) to 1 (forward).
    /// yaw, pitch: where to look, in radians; None leaves it as it is.
    /// buttons: the buttons held down: a list of names from `BUTTONS`, or a mask.
    #[pyo3(signature = (hero, move_x=0.0, move_z=0.0, yaw=None, pitch=None, buttons=None))]
    fn set_input(&mut self, hero: usize, move_x: f64, move_z: f64, yaw: Option<f64>, pitch: Option<f64>, buttons: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
        let id = self.id(hero)?;
        let mask = buttons.map(buttons_from).transpose()?.unwrap_or(0);
        let h = self.world.ent_mut(id).unwrap().h_mut();
        if h.controller != Controller::Human {
            return Err(value_error(format!(
                "hero {hero} is played by a bot, which would overwrite this input; start the match with players=[{hero}] or call set_controller({hero}, \"player\")"
            )));
        }
        h.input.move_x = finite("move_x", move_x)?;
        h.input.move_z = finite("move_z", move_z)?;
        if let Some(y) = yaw {
            h.input.yaw = finite("yaw", y)?;
        }
        if let Some(p) = pitch {
            h.input.pitch = finite("pitch", p)?;
        }
        h.input.buttons = mask;
        Ok(())
    }

    /// Input for many heroes at once: one row per hero, in order, of
    /// (move_x, move_z, yaw, pitch, button mask). Takes a numpy array or
    /// nested lists. Rows for heroes played by bots are ignored.
    fn set_inputs(&mut self, py: Python<'_>, rows: &Bound<'_, PyAny>) -> PyResult<()> {
        let np = py.import("numpy").map_err(|_| PyRuntimeError::new_err("set_inputs needs numpy; set_input works without it"))?;
        let kwargs = PyDict::new(py);
        kwargs.set_item("dtype", "float64")?;
        let arr = np.call_method("ascontiguousarray", (rows,), Some(&kwargs))?;
        let shape: Vec<usize> = arr.getattr("shape")?.extract()?;
        if shape != [self.ids.len(), 5] {
            return Err(value_error(format!("set_inputs needs {} rows of 5 numbers (move_x, move_z, yaw, pitch, buttons); got shape {shape:?}", self.ids.len())));
        }
        let raw: Vec<u8> = arr.call_method0("tobytes")?.extract()?;
        let values: Vec<f64> = raw.chunks_exact(8).map(|c| f64::from_ne_bytes(c.try_into().unwrap())).collect();
        if let Some(bad) = values.iter().position(|v| !v.is_finite()) {
            return Err(value_error(format!("row {}, column {}: inputs must be finite numbers", bad / 5, bad % 5)));
        }
        for (i, id) in self.ids.iter().enumerate() {
            let r = &values[i * 5..i * 5 + 5];
            if !(0.0..65536.0).contains(&r[4]) || r[4].fract() != 0.0 {
                return Err(value_error(format!("row {i}: the button mask must be a whole number from 0 to 65535, got {}", r[4])));
            }
            let h = self.world.ent_mut(*id).unwrap().h_mut();
            if h.controller != Controller::Human {
                continue;
            }
            h.input.move_x = r[0];
            h.input.move_z = r[1];
            h.input.yaw = r[2];
            h.input.pitch = r[3];
            h.input.buttons = r[4] as u16;
        }
        Ok(())
    }

    /// Where a hero has several abilities that are options for one slot (a
    /// wizard's spells): use this one. Allowed when the hero file's `loadout`
    /// rule says so; returns whether it changed.
    fn choose(&mut self, hero: usize, slot: &str, ability: &str) -> PyResult<bool> {
        let id = self.id(hero)?;
        let slot = Slot::parse(slot).ok_or_else(|| value_error(format!("unknown slot {slot:?}")))?;
        Ok(heroshooter::abilities::choose(&mut self.world, id, slot, ability))
    }

    // --------------------------------------------------------- reading
    /// Every hero as numbers: a numpy array with one row per hero and one
    /// column per name in `Pack.hero_columns`. Cooldowns, respawn and status
    /// columns are seconds left.
    fn observe<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        numpy(py, &f64_bytes(&self.rows()), "float64", (self.ids.len(), self.columns))
    }

    /// The same numbers as `observe()`, as raw float64 bytes, row after row.
    fn state_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &f64_bytes(&self.rows()))
    }

    /// Everything about one hero, by name: pools, statuses, cooldowns, input.
    fn hero<'py>(&self, py: Python<'py>, hero: usize) -> PyResult<Bound<'py, PyDict>> {
        let e = &self.world.entities[&self.id(hero)?];
        let h = e.h();
        let hdef = &self.pack.heroes[h.def];
        let d = PyDict::new(py);
        d.set_item("number", hero)?;
        d.set_item("entity", e.id)?;
        d.set_item("hero", &self.pack.heroes[h.base_def].id)?;
        d.set_item("form", hdef.form.as_deref())?;
        d.set_item("name", &hdef.name)?;
        d.set_item("role", &hdef.role)?;
        d.set_item("team", self.team_name(e.team))?;
        d.set_item("controller", if h.controller == Controller::Human { "player" } else { "bot" })?;
        d.set_item("alive", h.alive)?;
        d.set_item("pos", (e.pos[0], e.pos[1], e.pos[2]))?;
        d.set_item("vel", (e.vel[0], e.vel[1], e.vel[2]))?;
        d.set_item("yaw", e.yaw)?;
        d.set_item("pitch", e.pitch)?;
        d.set_item("grounded", h.grounded)?;
        d.set_item("respawn_in", self.world.m.respawns.iter().find(|r| r.0 == e.id).map(|r| r.1))?;
        let pools = PyDict::new(py);
        for (n, p) in &e.res {
            pools.set_item(&**n, (p.value, p.max))?;
        }
        d.set_item("resources", pools)?;
        let statuses = PyDict::new(py);
        for (n, s) in &h.statuses {
            let sd = PyDict::new(py);
            sd.set_item("time", s.time)?;
            sd.set_item("strength", s.strength)?;
            statuses.set_item(&**n, sd)?;
        }
        d.set_item("statuses", statuses)?;
        let cds = PyDict::new(py);
        let using = PyList::empty(py);
        for (i, (ab, a)) in hdef.abilities.iter().zip(&h.ab).enumerate() {
            cds.set_item(&*ab.key, a.cd)?;
            if heroshooter::abilities::in_use(h, hdef, i) {
                using.append(&*ab.key)?;
            }
        }
        d.set_item("cooldowns", cds)?;
        d.set_item("abilities", using)?;
        d.set_item("casting", h.seq.as_ref().map(|s| hdef.abilities[s.ability].key.to_string()))?;
        let inp = PyDict::new(py);
        inp.set_item("move_x", h.input.move_x)?;
        inp.set_item("move_z", h.input.move_z)?;
        inp.set_item("yaw", h.input.yaw)?;
        inp.set_item("pitch", h.input.pitch)?;
        inp.set_item("buttons", BUTTONS.iter().filter(|s| h.input.has(**s)).map(|s| s.text()).collect::<Vec<_>>())?;
        d.set_item("input", inp)?;
        Ok(d)
    }

    /// Everything heroes have put into the world: projectiles, zones,
    /// barriers, walls. One dict each.
    fn things<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for e in self.world.entities.values().filter(|e| e.kind == Kind::Thing) {
            let d = PyDict::new(py);
            d.set_item("entity", e.id)?;
            d.set_item("name", &*e.name)?;
            d.set_item("owner", e.owner.and_then(|o| self.number_of(o)))?;
            d.set_item("team", self.team_name(e.team))?;
            d.set_item("pos", (e.pos[0], e.pos[1], e.pos[2]))?;
            d.set_item("vel", (e.vel[0], e.vel[1], e.vel[2]))?;
            d.set_item("yaw", e.yaw)?;
            d.set_item("lifetime", e.lifetime)?;
            d.set_item("solid", e.solid)?;
            d.set_item("age", e.t().age)?;
            out.append(d)?;
        }
        Ok(out)
    }

    /// True if nothing solid lies between hero a's eyes and hero b's chest.
    fn sees(&self, a: usize, b: usize) -> PyResult<bool> {
        let (ea, eb) = (&self.world.entities[&self.id(a)?], &self.world.entities[&self.id(b)?]);
        Ok(a == b || self.world.los(ea.eye(), Self::chest(eb)))
    }

    /// `sees` for every pair: a numpy array where [a, b] is 1 if a can see b.
    fn visibility<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let n = self.ids.len();
        let mut out = vec![0u8; n * n];
        for (a, ida) in self.ids.iter().enumerate() {
            let eye = self.world.entities[ida].eye();
            for (b, idb) in self.ids.iter().enumerate() {
                out[a * n + b] = (a == b || self.world.los(eye, Self::chest(&self.world.entities[idb]))) as u8;
            }
        }
        numpy(py, &out, "uint8", (n, n))
    }

    /// True if nothing solid lies between two points.
    fn los(&self, a: (f64, f64, f64), b: (f64, f64, f64)) -> bool {
        self.world.los([a.0, a.1, a.2], [b.0, b.1, b.2])
    }

    /// The walking route between two ground points, as (x, z) corners to head
    /// for in turn, ending at the goal. Empty if there is no route.
    fn path(&mut self, start: (f64, f64), goal: (f64, f64)) -> Vec<(f64, f64)> {
        let grid = heroshooter::bots::nav(&mut self.world);
        if grid.clear_line(start, goal) {
            vec![goal]
        } else {
            grid.path(start, goal)
        }
    }

    /// True if a hero can walk in a straight line between two ground points.
    fn clear_line(&mut self, a: (f64, f64), b: (f64, f64)) -> bool {
        heroshooter::bots::nav(&mut self.world).clear_line(a, b)
    }

    /// True if a hero can stand at this ground point.
    fn walkable(&mut self, x: f64, z: f64) -> bool {
        let grid = heroshooter::bots::nav(&mut self.world);
        let (ix, iz) = grid.cell_of(x, z);
        grid.free(ix, iz)
    }

    /// Where the game mode would send this hero (entity id): (x, z, how near
    /// is near enough), or None when the mode has no objective for it.
    fn mode_goal(&mut self, id: u32) -> PyResult<Option<(f64, f64, f64)>> {
        if !self.world.ent(id).is_some_and(|e| e.hero.is_some()) {
            return Err(value_error(format!("entity {id} is not a hero")));
        }
        let mut grid = Some(heroshooter::bots::nav(&mut self.world));
        Ok(heroshooter::ruleset::bot_goal(&self.world, &self.world.entities[&id], &mut grid))
    }

    /// Distance from a point along a direction to the first wall or floor,
    /// or None if there is nothing within max_distance. Heroes do not count.
    #[pyo3(signature = (origin, direction, max_distance=100.0))]
    fn raycast(&self, origin: (f64, f64, f64), direction: (f64, f64, f64), max_distance: f64) -> PyResult<Option<f64>> {
        let d = heroshooter::vecm::norm([direction.0, direction.1, direction.2]);
        if d == [0.0, 0.0, 0.0] {
            return Err(value_error("direction must not be zero"));
        }
        Ok(self.world.raycast_solids([origin.0, origin.1, origin.2], d, max_distance).map(|(t, _)| t))
    }

    /// Distances to the nearest wall in `rays` directions spread evenly
    /// around a hero, starting with where it faces and turning toward its
    /// right. A direction with no wall within max_distance gives max_distance.
    #[pyo3(signature = (hero, rays=16, max_distance=30.0))]
    fn lidar(&self, hero: usize, rays: usize, max_distance: f64) -> PyResult<Vec<f64>> {
        let e = &self.world.entities[&self.id(hero)?];
        let eye = e.eye();
        Ok((0..rays)
            .map(|k| {
                let yaw = e.yaw + 2.0 * std::f64::consts::PI * k as f64 / rays as f64;
                let d = heroshooter::vecm::forward(yaw, 0.0);
                self.world.raycast_solids(eye, d, max_distance).map(|(t, _)| t).unwrap_or(max_distance)
            })
            .collect())
    }

    /// Where the game mode's objective stands. Always has "mode"; in capture
    /// the flag it has "flag" (state, pos, the carrier's hero number, timer,
    /// hold); in king of the hill it has "hill" (owner, claimer, claim, each
    /// team's meter, secure, stage, penalty). Timers are in seconds.
    fn objective<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("mode", &self.pack.rules.mode)?;
        if let Some(flag) = &self.world.m.flag {
            let f = PyDict::new(py);
            f.set_item("state", flag.state.text())?;
            f.set_item("pos", (flag.pos[0], flag.pos[1], flag.pos[2]))?;
            f.set_item("carrier", flag.carrier.and_then(|c| self.number_of(c)))?;
            f.set_item("timer", flag.timer)?;
            f.set_item("hold", flag.hold)?;
            d.set_item("flag", f)?;
        }
        if let Some(hill) = &self.world.m.hill {
            let h = PyDict::new(py);
            h.set_item("owner", self.team_name(hill.owner))?;
            h.set_item("claimer", self.team_name(hill.claimer))?;
            h.set_item("claim", hill.claim)?;
            let meter = PyDict::new(py);
            for (i, (team, _)) in self.pack.teams.iter().enumerate() {
                meter.set_item(team, hill.meter[i])?;
            }
            h.set_item("meter", meter)?;
            h.set_item("secure", hill.secure)?;
            h.set_item("stage", hill.stage.text())?;
            h.set_item("penalty", hill.penalty)?;
            let opens_in = if hill.open { 0.0 } else { (self.pack.rules.unlock_time - self.world.m.time).max(0.0) };
            h.set_item("opens_in", opens_in)?;
            d.set_item("hill", h)?;
        }
        Ok(d)
    }

    /// What happened since the last call, as dicts (defeats, effects,
    /// abilities used, things appearing and ending). The match must have
    /// been started with events=True.
    fn events<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        if !self.events {
            return Err(PyRuntimeError::new_err("this match does not keep events; start it with Match(pack, events=True)"));
        }
        let out = PyList::empty(py);
        for ev in self.world.drain_frame_events() {
            out.append(self.event_dict(py, &ev)?)?;
        }
        Ok(out)
    }

    /// Per-hero totals so far: eliminations, deaths, damage, healing, ability uses.
    fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        if let Some(stats) = &self.world.stats {
            for row in &stats.per {
                let d = PyDict::new(py);
                d.set_item("number", self.number_of(row.id))?;
                d.set_item("name", &row.name)?;
                d.set_item("team", &row.team)?;
                d.set_item("elims", row.elims)?;
                d.set_item("deaths", row.deaths)?;
                d.set_item("damage", row.damage)?;
                d.set_item("healing", row.healing)?;
                let used = PyDict::new(py);
                for (n, count) in &row.used {
                    used.set_item(&**n, *count)?;
                }
                d.set_item("used", used)?;
                out.append(d)?;
            }
        }
        Ok(out)
    }

    // ------------------------------------------------ copies of a moment
    /// A copy of this moment, to return to with `restore`.
    fn snapshot(&self) -> Snapshot {
        Snapshot { world: self.world.snapshot(), stats: self.world.stats.clone(), tick: self.world.tick, heroes: self.ids.len() }
    }

    // ------------------------------------------------------------ scenes
    /// Is this match a scene (one the scene tools may change)?
    #[getter]
    fn is_scene(&self) -> bool {
        self.scene
    }

    /// Carry on this scene with another loading of the same build: the tuning
    /// tool's way of changing numbers (speeds, damage, cooldowns, pool sizes)
    /// without starting again. Only numbers may differ; if heroes, abilities,
    /// deployables, resources or the map are not the same ones this raises
    /// ValueError saying which, and the caller starts a new match instead.
    fn retune(&mut self, pack: &Pack) -> PyResult<()> {
        self.need_scene("retune")?;
        heroshooter::tune::retune(&mut self.world, pack.inner.clone()).map_err(PyValueError::new_err)?;
        self.pack = pack.inner.clone();
        Ok(())
    }

    /// This moment, to start a scene from: `Match(pack, scene=match.export_scene())`.
    /// Any match can be exported at any tick, a replay being played back included.
    fn export_scene(&self) -> Snapshot {
        self.snapshot()
    }

    // ------------------------------------------- the whole match as data
    /// One entity, whole, by entity id: every field, with its gameplay
    /// state under "state". None if there is no such entity.
    fn entity<'py>(&self, py: Python<'py>, id: u32) -> PyResult<Option<Bound<'py, PyDict>>> {
        self.world.ent(id).map(|e| api::entity(py, &self.world, e)).transpose()
    }

    /// Every hero and deployable, whole (see `entity`), in id order.
    /// solids=True gives the map's solid boxes instead, which never change.
    #[pyo3(signature = (solids=false))]
    fn entities<'py>(&self, py: Python<'py>, solids: bool) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for e in self.world.entities.values() {
            if (e.kind == Kind::Solid) == solids {
                out.append(api::entity(py, &self.world, e)?)?;
            }
        }
        Ok(out)
    }

    /// The match itself: phase, clock, scores, respawns, and the game mode's own state.
    fn match_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        api::match_state(py, &self.world)
    }

    /// Everything that happened since the last call, each as its name, tick and
    /// fields, with entities by id. (`events()` is the same list as training reads it.)
    fn raw_events<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        for ev in self.world.drain_frame_events() {
            out.append(api::event(py, &self.world, &ev)?)?;
        }
        Ok(out)
    }

    /// The number a replay stores to check that a match is going the same way.
    fn checksum(&self) -> u32 {
        heroshooter::replay::checksum(&self.world)
    }

    /// Play one tick, whether or not the round is over.
    fn advance(&mut self) {
        self.world.step();
    }

    /// Entity ids of heroes hidden from this team inside another team's veil.
    fn hidden_from(&self, team: Option<&str>) -> PyResult<Vec<u32>> {
        let t = match team {
            Some(name) => Some(self.pack.team_index(name).ok_or_else(|| value_error(format!("there is no team {name:?}")))?),
            None => None,
        };
        Ok(heroshooter::ruleset::hidden_from(&self.world, t))
    }

    // ------------------------------------------ control, by entity id
    /// Set one value on an entity, named by its path: ("input", "yaw"),
    /// ("controller",), ("pos",), ("state", "res", "health", "value"), ...
    /// What a hero is asked to do and who controls it can always be set.
    /// Everything else changes the match by hand and needs a scene.
    fn patch(&mut self, id: u32, path: Vec<String>, value: &Bound<'_, PyAny>) -> PyResult<()> {
        if !api::is_control(&path) {
            self.need_scene(&format!("setting {}", path.join(".")))?;
        }
        api::patch(&mut self.world, id, &path, value)
    }

    /// Set one value of the match: ("phase",), ("time",), ("scores", team), ... Needs a scene.
    fn patch_match(&mut self, path: Vec<String>, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.need_scene(&format!("setting the match's {}", path.join(".")))?;
        api::patch_match(&mut self.world, &path, value)
    }

    /// Hand a hero to a player ("human") or back to a bot, as a replay does:
    /// a player starts with nothing pressed.
    fn take_control(&mut self, id: u32, who: &str) -> PyResult<()> {
        let e = self.world.ent_mut(id).filter(|e| e.hero.is_some()).ok_or_else(|| value_error(format!("entity {id} is not a hero")))?;
        heroshooter::replay::take_control(e, who == "human" || who == "player");
        Ok(())
    }

    /// Give a hero one record of replay input: (move x, move z, yaw, pitch, buttons).
    fn apply_packed(&mut self, id: u32, packed: (i8, i8, i32, i32, u16)) -> PyResult<()> {
        let e = self.world.ent_mut(id).filter(|e| e.hero.is_some()).ok_or_else(|| value_error(format!("entity {id} is not a hero")))?;
        heroshooter::replay::apply_packed(e, packed);
        Ok(())
    }

    /// `choose`, for a hero named by entity id.
    fn choose_for(&mut self, id: u32, slot: &str, ability: &str) -> PyResult<bool> {
        let slot = Slot::parse(slot).ok_or_else(|| value_error(format!("unknown slot {slot:?}")))?;
        if !self.world.ent(id).is_some_and(|e| e.hero.is_some()) {
            return Err(value_error(format!("entity {id} is not a hero")));
        }
        Ok(heroshooter::abilities::choose(&mut self.world, id, slot, ability))
    }

    // --------------------------------------------------- scene tools
    /// Apply effects by hand, written as a hero file writes them (as YAML or
    /// JSON text), from `source` (a hero's entity id) to `target`. Needs a scene.
    #[pyo3(signature = (source, target, effects, ability=None))]
    fn apply_effects(&mut self, source: u32, target: u32, effects: &str, ability: Option<&str>) -> PyResult<()> {
        self.need_scene("applying effects")?;
        let list = heroshooter::defs::effects_from_text(effects, self.hero_def_of(source)?).map_err(value_error)?;
        if self.world.ent(target).is_none() {
            return Err(value_error(format!("there is no entity {target}")));
        }
        let ctx = heroshooter::abilities::make_ctx(source, &heroshooter::defs::name(ability.unwrap_or("")), None);
        heroshooter::effects::apply_effects(&mut self.world, &ctx, &list, Some(target), None, 1.0, None, false);
        Ok(())
    }

    /// Deploy one of a hero's deployables by hand: `spec` is a `deploy` step's
    /// body as text, e.g. '{"entity": "turret", "at": "self"}'. Returns the new
    /// entity's id, or None if nothing was made. Needs a scene.
    #[pyo3(signature = (owner, spec, ability=None))]
    fn deploy(&mut self, owner: u32, spec: &str, ability: Option<&str>) -> PyResult<Option<u32>> {
        self.need_scene("deploying")?;
        let body = heroshooter::defs::deploy_from_text(spec, self.hero_def_of(owner)?).map_err(value_error)?;
        let ctx = heroshooter::abilities::make_ctx(owner, &heroshooter::defs::name(ability.unwrap_or("")), None);
        Ok(heroshooter::things::deploy(&mut self.world, &ctx, &body, None))
    }

    /// Defeat a hero by hand, as if `by` (an entity id, or 0 for nobody) had done it. Needs a scene.
    #[pyo3(signature = (target, by=0, ability=None))]
    fn defeat(&mut self, target: u32, by: u32, ability: Option<&str>) -> PyResult<()> {
        self.need_scene("defeating a hero")?;
        if !self.world.ent(target).is_some_and(|e| e.hero.is_some()) {
            return Err(value_error(format!("entity {target} is not a hero")));
        }
        heroshooter::ruleset::declare_defeat(&mut self.world, target, by, ability.map(heroshooter::defs::name));
        Ok(())
    }

    /// End the round by hand: `winner` is a team's name, or None for a draw. Needs a scene.
    #[pyo3(signature = (winner=None))]
    fn end_round(&mut self, winner: Option<&str>) -> PyResult<()> {
        self.need_scene("ending the round")?;
        let t = match winner {
            Some(name) => Some(self.pack.team_index(name).ok_or_else(|| value_error(format!("there is no team {name:?}")))?),
            None => None,
        };
        heroshooter::ruleset::end_round(&mut self.world, t);
        Ok(())
    }

    /// Run the game mode's own rules for `dt` seconds, and nothing else. Needs a scene.
    fn tick_mode(&mut self, dt: f64) -> PyResult<()> {
        self.need_scene("running the game mode")?;
        heroshooter::ruleset::tick_mode(&mut self.world, dt);
        Ok(())
    }

    /// Ask the ruleset whether the round should end now, and end it if so. Needs a scene.
    fn check_round_end(&mut self) -> PyResult<()> {
        self.need_scene("checking for the end of the round")?;
        heroshooter::ruleset::check_round_end(&mut self.world);
        Ok(())
    }

    /// Send the events waiting in the queue to whatever listens for them (the
    /// ruleset, passives), as the end of a tick does. Needs a scene.
    fn settle(&mut self) -> PyResult<()> {
        self.need_scene("settling events")?;
        self.world.dispatch();
        Ok(())
    }

    /// Go back to a snapshot taken from this match (or from a clone of it).
    fn restore(&mut self, snapshot: &Snapshot) {
        self.world.restore(&snapshot.world);
        self.world.stats = snapshot.stats.clone();
        self.world.frame_events.clear();
    }

    /// A second, independent match that continues from this moment.
    fn clone(&self) -> Match {
        Match { world: self.world.clone(), pack: self.pack.clone(), ids: self.ids.clone(), columns: self.columns, events: self.events, scene: self.scene }
    }

    /// The full state as text, every number as its exact bits (the lines
    /// `src/kernel-rs/tools/parity.py` compares against the Python kernel).
    fn trace(&self) -> String {
        let mut out = Vec::new();
        heroshooter::trace::trace_tick(&self.world, &mut out).expect("writing to memory cannot fail");
        String::from_utf8(out).expect("the trace is plain text")
    }

    fn __repr__(&self) -> String {
        let scores: Vec<String> = self.pack.teams.iter().enumerate().map(|(i, (t, _))| format!("{t} {}", self.world.m.scores[i])).collect();
        format!("<hskernel.Match tick={} {} {}>", self.world.tick, self.phase(), scores.join(", "))
    }
}

/// Play one whole match of bots and return the result: winner, scores,
/// ticks, seconds, stats. Other Python threads can run while this does.
#[pyfunction]
#[pyo3(signature = (pack, seed=1, seconds=None))]
fn play<'py>(py: Python<'py>, pack: &Pack, seed: i64, seconds: Option<f64>) -> PyResult<Bound<'py, PyDict>> {
    let mut m = Match::new(pack, seed, None, false, None)?;
    m.run(py, seconds)
}

/// Read a replay file (any version). Returns its header as JSON text and its
/// records as data: `inputs` {player: {tick: (move x, move z, yaw, pitch,
/// buttons)}} with the buttons already in this kernel's bit order, `buttons`
/// (what each bit meant in the file), `unknown_buttons` (pressed in the file,
/// unknown here, and left out) and `size` in bytes.
#[pyfunction]
fn replay_read<'py>(py: Python<'py>, path: PathBuf) -> PyResult<Bound<'py, PyDict>> {
    let r = heroshooter::replay::Replay::read(&path).map_err(value_error)?;
    let d = PyDict::new(py);
    d.set_item("header", r.header())?;
    let inputs = PyDict::new(py);
    for (player, stream) in r.inputs() {
        let rows = PyDict::new(py);
        let mut ticks: Vec<&u64> = stream.keys().collect();
        ticks.sort();
        for tick in ticks {
            rows.set_item(*tick, stream[tick])?;
        }
        inputs.set_item(player, rows)?;
    }
    d.set_item("inputs", inputs)?;
    d.set_item("buttons", r.buttons.clone())?;
    d.set_item("unknown_buttons", r.unknown_buttons.clone())?;
    d.set_item("size", r.size)?;
    Ok(d)
}

/// Write a replay file. `header` is its header as one line of JSON, which
/// must list `players`; `inputs` is {player: {tick: (move x, move z, yaw,
/// pitch, buttons)}}. The records are written in the order of `players`.
#[pyfunction]
fn replay_write(path: PathBuf, header: &str, players: Vec<String>, inputs: &Bound<'_, PyDict>) -> PyResult<()> {
    let mut streams = Vec::new();
    for p in &players {
        let rows: Vec<(u64, heroshooter::replay::Packed)> = match inputs.get_item(p)? {
            Some(rows) => rows.cast::<PyDict>().map_err(|_| value_error(format!("inputs[{p:?}] must be a mapping of tick to input")))?.extract::<std::collections::HashMap<u64, heroshooter::replay::Packed>>()?.into_iter().collect(),
            None => Vec::new(),
        };
        streams.push(rows);
    }
    heroshooter::replay::write_file(&path, header, &streams).map_err(value_error)
}

/// The mask for a list of button names, for `Match.set_inputs`.
#[pyfunction]
fn button_mask(buttons: &Bound<'_, PyAny>) -> PyResult<u16> {
    buttons_from(buttons)
}

#[pymodule]
fn hskernel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Pack>()?;
    m.add_class::<Match>()?;
    m.add_class::<Snapshot>()?;
    m.add_function(wrap_pyfunction!(load, m)?)?;
    m.add_function(wrap_pyfunction!(play, m)?)?;
    m.add_function(wrap_pyfunction!(button_mask, m)?)?;
    m.add_function(wrap_pyfunction!(replay_read, m)?)?;
    m.add_function(wrap_pyfunction!(replay_write, m)?)?;
    // changes whenever the kernel's source does: part of a replay's fingerprint
    m.add("KERNEL", heroshooter::SOURCE)?;
    m.add("BUTTONS", BUTTONS.iter().map(|s| s.text()).collect::<Vec<_>>())?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
