//! The Kernel API's wider half: everything about a match as plain Python
//! data, in the shapes the Python programs around the kernel were written
//! against (the prototype kernel's entity fields and `state` dictionaries),
//! and the scene tools that change a match by hand.
//!
//! Nothing here plays the game. It reads the Rust world and, for scenes,
//! writes single values into it.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

use heroshooter::defs::{Motion, Pack, ShapeDef, ShapeKind, Slot, ALL, ALLIES, BUTTONS, ENEMIES, SELF};
use heroshooter::vecm::V3;
use heroshooter::world::{Controller, Entity, Event, FlagState, HillStage, Kind, Phase, Pool, Status, World};

fn bad(msg: impl Into<String>) -> PyErr {
    PyValueError::new_err(msg.into())
}

fn v3(v: V3) -> (f64, f64, f64) {
    (v[0], v[1], v[2])
}

pub fn team_name(pack: &Pack, team: Option<u8>) -> Option<&str> {
    team.map(|t| pack.team_name(t))
}

fn button_names(mask: u16) -> Vec<&'static str> {
    BUTTONS.iter().filter(|s| mask & s.bit() != 0).map(|s| s.text()).collect()
}

fn sides(mask: u8) -> Vec<&'static str> {
    let mut out = Vec::new();
    for (bit, word) in [(ENEMIES, "enemies"), (ALLIES, "allies"), (SELF, "self"), (ALL, "all")] {
        if mask & bit != 0 {
            out.push(word);
        }
    }
    out
}

fn shape<'py>(py: Python<'py>, s: &ShapeDef) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("shape", match s.kind {
        ShapeKind::Sphere => "sphere",
        ShapeKind::Capsule => "capsule",
        ShapeKind::Box => "box",
    })?;
    if let Some(r) = s.radius {
        d.set_item("radius", r)?;
    }
    if let Some(h) = s.height {
        d.set_item("height", h)?;
    }
    if let Some(size) = s.size {
        d.set_item("size", v3(size))?;
    }
    if let Some(at) = s.at {
        d.set_item("at", v3(at))?;
    }
    if !s.tags.is_empty() {
        d.set_item("tags", s.tags.iter().map(|t| t.to_string()).collect::<Vec<_>>())?;
    }
    if !s.enabled {
        d.set_item("enabled", false)?;
    }
    Ok(d)
}

fn pool<'py>(py: Python<'py>, p: &Pool) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("value", p.value)?;
    d.set_item("max", p.max)?;
    d.set_item("start", p.start)?;
    d.set_item("regen", p.regen)?;
    d.set_item("regen_delay", p.regen_delay)?;
    d.set_item("since", p.since)?;
    Ok(d)
}

fn pools<'py>(py: Python<'py>, e: &Entity) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (n, p) in &e.res {
        d.set_item(&**n, pool(py, p)?)?;
    }
    Ok(d)
}

fn status<'py>(py: Python<'py>, s: &Status) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("time", s.time)?;
    d.set_item("strength", s.strength)?;
    d.set_item("tick", s.tick)?;
    d.set_item("source", s.source)?;
    d.set_item("ability", s.ability.as_deref())?;
    Ok(d)
}

fn path<'py>(py: Python<'py>, steps: &[(usize, bool, usize)]) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for (index, yes, resume) in steps {
        out.append((*index, if *yes { "do" } else { "else" }, *resume))?;
    }
    Ok(out)
}

/// What kind of thing an entity was made from: a hero file's id (with its form, "druid@bear"),
/// or (hero id, entity name) for something a hero deployed.
fn def_key<'py>(py: Python<'py>, pack: &Pack, e: &Entity) -> PyResult<Bound<'py, PyAny>> {
    if let Some(h) = &e.hero {
        return Ok(pack.heroes[h.def].id.as_str().into_pyobject(py)?.into_any());
    }
    if let Some(t) = &e.thing {
        let hdef = &pack.heroes[t.def.0];
        return Ok(PyTuple::new(py, [hdef.id.as_str(), &*hdef.entities[t.def.1].name])?.into_any());
    }
    Ok(py.None().into_bound(py))
}

fn thing_key<'py>(py: Python<'py>, pack: &Pack, def: &Option<(usize, usize)>) -> PyResult<Bound<'py, PyAny>> {
    match def {
        Some((h, t)) => Ok(PyTuple::new(py, [pack.heroes[*h].id.as_str(), &*pack.heroes[*h].entities[*t].name])?.into_any()),
        None => Ok(py.None().into_bound(py)),
    }
}

fn hero_state<'py>(py: Python<'py>, pack: &Pack, e: &Entity) -> PyResult<Bound<'py, PyDict>> {
    let h = e.h();
    let hdef = &pack.heroes[h.def];
    let st = PyDict::new(py);
    st.set_item("alive", h.alive)?;
    st.set_item("base_def", pack.heroes[h.base_def].id.as_str())?;
    st.set_item("res", pools(py, e)?)?;
    let statuses = PyDict::new(py);
    for (n, s) in &h.statuses {
        statuses.set_item(&**n, status(py, s)?)?;
    }
    st.set_item("statuses", statuses)?;
    let ab = PyDict::new(py);
    for (def, a) in hdef.abilities.iter().zip(&h.ab) {
        let d = PyDict::new(py);
        d.set_item("cd", a.cd)?;
        d.set_item("timer", a.timer)?;
        if a.charge != 0.0 {
            d.set_item("charge", a.charge)?;
        }
        ab.set_item(&*def.key, d)?;
    }
    st.set_item("ab", ab)?;
    let loadout = PyDict::new(py);
    for (slot, ai) in &h.loadout {
        loadout.set_item(slot.text(), &*hdef.abilities[*ai].key)?;
    }
    st.set_item("loadout", loadout)?;
    match &h.seq {
        Some(s) => {
            let d = PyDict::new(py);
            d.set_item("ability", &*hdef.abilities[s.ability].key)?;
            d.set_item("i", s.i)?;
            d.set_item("wait", s.wait)?;
            d.set_item("cond", s.cond.as_deref())?;
            d.set_item("air", s.air)?;
            d.set_item("timeout", s.timeout)?;
            d.set_item("path", path(py, &s.path)?)?;
            d.set_item("drawn", s.drawn)?;
            st.set_item("seq", d)?;
        }
        None => st.set_item("seq", py.None())?,
    }
    match &h.swing {
        Some(s) => {
            let d = PyDict::new(py);
            d.set_item("ability", &*hdef.abilities[s.ability].key)?;
            d.set_item("index", s.index)?;
            d.set_item("time", s.time)?;
            d.set_item("hit", s.hit.clone())?;
            d.set_item("path", path(py, &s.path)?)?;
            st.set_item("swing", d)?;
        }
        None => st.set_item("swing", py.None())?,
    }
    match &h.form {
        Some(f) => {
            let d = PyDict::new(py);
            d.set_item("name", &*f.name)?;
            d.set_item("root", pack.heroes[f.root].id.as_str())?;
            d.set_item("time", f.time)?;
            match &f.saved_health {
                Some(p) => d.set_item("saved_health", pool(py, p)?)?,
                None => d.set_item("saved_health", py.None())?,
            }
            d.set_item("saved_ab", py.None())?;
            st.set_item("form", d)?;
        }
        None => st.set_item("form", py.None())?,
    }
    let buffer = PyDict::new(py);
    for (slot, t) in &h.buffer {
        buffer.set_item(slot.text(), *t)?;
    }
    st.set_item("buffer", buffer)?;
    st.set_item("prev_buttons", button_names(h.prev_buttons))?;
    match &h.forced {
        Some(f) => {
            let d = PyDict::new(py);
            d.set_item("vel", v3(f.vel))?;
            d.set_item("time", f.time)?;
            st.set_item("forced", d)?;
        }
        None => st.set_item("forced", py.None())?,
    }
    st.set_item("launch", h.launch)?;
    st.set_item("turn_rate", h.turn_rate)?;
    st.set_item("bot", PyDict::new(py))?;
    // present only while they mean something, as in the prototype
    if let Some(id) = h.driven_by {
        st.set_item("driven_by", id)?;
    }
    if let Some(id) = h.driving {
        st.set_item("driving", id)?;
    }
    if let Some(t) = h.true_team {
        st.set_item("true_team", pack.team_name(t))?;
    }
    if let Some(n) = h.at_wall {
        st.set_item("at_wall", n)?;
    }
    if let Some(y) = h.stood_y {
        st.set_item("stood_y", y)?;
    }
    if let Some(ride) = &h.riding {
        st.set_item("riding", ride.carrier)?;
    }
    Ok(st)
}

fn thing_state<'py>(py: Python<'py>, e: &Entity) -> PyResult<Bound<'py, PyDict>> {
    let t = e.t();
    let st = PyDict::new(py);
    st.set_item("ability", t.ability.as_deref())?;
    st.set_item("age", t.age)?;
    st.set_item("hit", t.hit.clone())?;
    st.set_item("inside", t.inside.clone())?;
    st.set_item("timer", t.timer)?;
    st.set_item("tick_timer", t.tick_timer)?;
    if !e.res.is_empty() {
        st.set_item("res", pools(py, e)?)?;
    }
    if let Some(slot) = t.held_slot {
        st.set_item("held_slot", slot.text())?;
    }
    if let Some(a) = &t.absorbs_into {
        st.set_item("absorbs_into", &**a)?;
    }
    if let Some(s) = t.scale {
        st.set_item("scale", s)?;
    }
    if t.parry_window > 0.0 {
        st.set_item("parry_window", t.parry_window)?;
    }
    if t.veil {
        st.set_item("veil", true)?;
    }
    if t.wider != 0.0 {
        st.set_item("wider", t.wider)?;
    }
    st.set_item("seek", t.seek)?;
    st.set_item("strike", t.strike)?;
    st.set_item("path", t.path.clone())?;
    st.set_item("quarry", t.quarry)?;
    Ok(st)
}

/// One entity, whole: every field the prototype kernel kept on it, with its
/// gameplay state under "state".
pub fn entity<'py>(py: Python<'py>, world: &World, e: &Entity) -> PyResult<Bound<'py, PyDict>> {
    let pack = &world.pack;
    let d = PyDict::new(py);
    d.set_item("id", e.id)?;
    d.set_item("kind", match e.kind {
        Kind::Hero => "hero",
        Kind::Thing => "thing",
        Kind::Solid => "solid",
    })?;
    d.set_item("def_key", def_key(py, pack, e)?)?;
    d.set_item("name", &*e.name)?;
    d.set_item("owner", e.owner)?;
    d.set_item("team", team_name(pack, e.team))?;
    d.set_item("pos", v3(e.pos))?;
    d.set_item("yaw", e.yaw)?;
    d.set_item("pitch", e.pitch)?;
    d.set_item("attached_to", e.attached_to)?;
    d.set_item("offset", e.offset.map(v3))?;
    match &e.body {
        Some(b) => d.set_item("body", shape(py, b)?)?,
        None => d.set_item("body", py.None())?,
    }
    let shapes = PyDict::new(py);
    for (n, s) in &e.hit_shapes {
        shapes.set_item(&**n, shape(py, s)?)?;
    }
    d.set_item("hit_shapes", shapes)?;
    d.set_item("solid", e.solid)?;
    d.set_item("solid_to", e.solid_to.map(sides))?;
    match &e.sensor {
        Some(s) => d.set_item("sensor", shape(py, s)?)?,
        None => d.set_item("sensor", py.None())?,
    }
    d.set_item("hittable_by", e.hittable_by.map(sides))?;
    d.set_item("motion", match e.motion {
        Motion::Static => "static",
        Motion::Scripted => "scripted",
        Motion::Ballistic => "ballistic",
        Motion::Walker => "walker",
        Motion::Seeker => "seeker",
    })?;
    d.set_item("vel", v3(e.vel))?;
    d.set_item("gravity_scale", e.gravity_scale)?;
    d.set_item("drag", e.drag)?;
    d.set_item("bounce", e.bounce)?;
    d.set_item("on_contact", e.on_contact.as_deref())?;
    d.set_item("mass", e.mass)?;
    d.set_item("lifetime", e.lifetime)?;
    d.set_item("active", e.active)?;
    d.set_item("animation", e.animation.as_deref())?;
    d.set_item("animation_time", e.animation_time)?;
    if let Some(h) = &e.hero {
        d.set_item("controller", match h.controller {
            Controller::Bot => "bot",
            Controller::Human => "human",
        })?;
        let input = PyDict::new(py);
        input.set_item("move_x", h.input.move_x)?;
        input.set_item("move_z", h.input.move_z)?;
        input.set_item("yaw", h.input.yaw)?;
        input.set_item("pitch", h.input.pitch)?;
        input.set_item("buttons", button_names(h.input.buttons))?;
        d.set_item("input", input)?;
        d.set_item("eye_height", h.eye_height)?;
        d.set_item("grounded", h.grounded)?;
        d.set_item("state", hero_state(py, pack, e)?)?;
    } else if let Some(t) = &e.thing {
        // which sides are told about it at all (None: everyone)
        d.set_item("visible_to", pack.heroes[t.def.0].entities[t.def.1].visible_to.map(sides))?;
        d.set_item("state", thing_state(py, e)?)?;
    } else {
        d.set_item("state", PyDict::new(py))?;
    }
    Ok(d)
}

/// The match itself: phase, clock, scores and the game mode's own state.
pub fn match_state<'py>(py: Python<'py>, world: &World) -> PyResult<Bound<'py, PyDict>> {
    let (pack, m) = (&world.pack, &world.m);
    let d = PyDict::new(py);
    d.set_item("phase", phase_text(m.phase))?;
    d.set_item("countdown", m.countdown)?;
    d.set_item("time", m.time)?;
    let scores = PyDict::new(py);
    for (i, (team, _)) in pack.teams.iter().enumerate() {
        scores.set_item(team, m.scores[i])?;
    }
    d.set_item("scores", scores)?;
    d.set_item("winner", team_name(pack, m.winner))?;
    let respawns = PyDict::new(py);
    for (id, t) in &m.respawns {
        respawns.set_item(*id, *t)?;
    }
    d.set_item("respawns", respawns)?;
    let reveals = PyDict::new(py);
    for (team, t) in &m.reveals {
        reveals.set_item(pack.team_name(*team), *t)?;
    }
    d.set_item("reveals", reveals)?;
    let spawn_index = PyDict::new(py);
    for (i, (team, _)) in pack.teams.iter().enumerate() {
        spawn_index.set_item(team, m.spawn_index.get(i).copied().unwrap_or(0))?;
    }
    d.set_item("spawn_index", spawn_index)?;
    d.set_item("packs", m.packs.clone())?;
    if let Some(f) = &m.flag {
        let x = PyDict::new(py);
        x.set_item("state", match f.state {
            FlagState::Home => "home",
            FlagState::Carried => "carried",
            FlagState::Dropped => "dropped",
            FlagState::Away => "away",
        })?;
        x.set_item("pos", v3(f.pos))?;
        x.set_item("carrier", f.carrier)?;
        x.set_item("timer", f.timer)?;
        x.set_item("hold", f.hold)?;
        d.set_item("flag", x)?;
    }
    if let Some(h) = &m.hill {
        let x = PyDict::new(py);
        x.set_item("owner", team_name(pack, h.owner))?;
        x.set_item("claimer", team_name(pack, h.claimer))?;
        x.set_item("claim", h.claim)?;
        let meter = PyDict::new(py);
        for (i, (team, _)) in pack.teams.iter().enumerate() {
            meter.set_item(team, h.meter.get(i).copied().unwrap_or(0.0))?;
        }
        x.set_item("meter", meter)?;
        x.set_item("secure", h.secure)?;
        x.set_item("stage", match h.stage {
            HillStage::Normal => "normal",
            HillStage::Soft => "soft",
            HillStage::Firm => "firm",
        })?;
        x.set_item("penalty", h.penalty)?;
        x.set_item("open", h.open)?;
        d.set_item("hill", x)?;
    }
    Ok(d)
}

pub fn phase_text(p: Phase) -> &'static str {
    match p {
        Phase::Warmup => "warmup",
        Phase::Playing => "playing",
        Phase::Over => "over",
    }
}

/// An event as the prototype kernel emitted it: its name, the tick, and its fields.
pub fn event<'py>(py: Python<'py>, world: &World, ev: &Event) -> PyResult<Bound<'py, PyDict>> {
    let pack = &world.pack;
    let d = PyDict::new(py);
    d.set_item("name", ev.name())?;
    d.set_item("tick", world.tick)?;
    match ev {
        Event::AbilityUsed { hero, ability, slot } => {
            d.set_item("hero", *hero)?;
            d.set_item("ability", &**ability)?;
            d.set_item("slot", slot.text())?;
        }
        Event::EffectApplied { kind, source, instigator, target, ability, tags, shape, resource, status, amount, blocked, crit, defeated } => {
            d.set_item("type", kind.text())?;
            d.set_item("source", *source)?;
            d.set_item("instigator", *instigator)?;
            d.set_item("target", *target)?;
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
            d.set_item("target", *target)?;
            d.set_item("instigator", *instigator)?;
            d.set_item("ability", ability.as_deref())?;
        }
        Event::Respawned { hero, yaw } => {
            d.set_item("hero", *hero)?;
            d.set_item("yaw", *yaw)?;
        }
        Event::Landed { hero } | Event::Jumped { hero } => d.set_item("hero", *hero)?,
        Event::EntitySpawned { id, def, owner } => {
            d.set_item("id", *id)?;
            d.set_item("def_key", thing_key(py, pack, &Some(*def))?)?;
            d.set_item("owner", *owner)?;
        }
        Event::EntityRemoved { id, def, pos } => {
            d.set_item("id", *id)?;
            d.set_item("def_key", thing_key(py, pack, def)?)?;
            d.set_item("pos", v3(*pos))?;
        }
        Event::EntityDestroyed { id, by, def, pos } => {
            d.set_item("id", *id)?;
            d.set_item("by", *by)?;
            d.set_item("def_key", thing_key(py, pack, def)?)?;
            d.set_item("pos", v3(*pos))?;
        }
        Event::RoundStarted => {}
        Event::RoundOver { winner, scores } => {
            d.set_item("winner", team_name(pack, *winner))?;
            let s = PyDict::new(py);
            for (i, (team, _)) in pack.teams.iter().enumerate() {
                s.set_item(team, scores.get(i).copied().unwrap_or(0))?;
            }
            d.set_item("scores", s)?;
        }
        Event::Objective { text, team, sound, big } => {
            d.set_item("text", text)?;
            d.set_item("team", team_name(pack, *team))?;
            d.set_item("sound", *sound)?;
            d.set_item("big", *big)?;
        }
        Event::Ray { hero, team, start, end, radius, hit, helpful, ability } => {
            d.set_item("hero", *hero)?;
            d.set_item("team", team_name(pack, *team))?;
            d.set_item("start", v3(*start))?;
            d.set_item("end", v3(*end))?;
            d.set_item("radius", *radius)?;
            d.set_item("hit", *hit)?;
            d.set_item("helpful", *helpful)?;
            d.set_item("ability", ability.as_deref())?;
        }
        Event::Burst { hero, team, at, radius, helpful, ability } => {
            d.set_item("hero", *hero)?;
            d.set_item("team", team_name(pack, *team))?;
            d.set_item("at", v3(*at))?;
            d.set_item("radius", *radius)?;
            d.set_item("helpful", *helpful)?;
            d.set_item("ability", ability.as_deref())?;
        }
        Event::Cone { hero, team, start, end, angle, helpful, ability } => {
            d.set_item("hero", *hero)?;
            d.set_item("team", team_name(pack, *team))?;
            d.set_item("start", v3(*start))?;
            d.set_item("end", v3(*end))?;
            d.set_item("angle", *angle)?;
            d.set_item("helpful", *helpful)?;
            d.set_item("ability", ability.as_deref())?;
        }
        Event::Noise { id, pos, sound } => {
            d.set_item("id", *id)?;
            d.set_item("pos", v3(*pos))?;
            d.set_item("sound", &**sound)?;
        }
        Event::Parried { hero, attacker } => {
            d.set_item("hero", *hero)?;
            d.set_item("attacker", *attacker)?;
        }
        Event::MarkLost { hero, target, reason } => {
            d.set_item("hero", *hero)?;
            d.set_item("target", *target)?;
            d.set_item("reason", *reason)?;
        }
        Event::FormChanged { hero, form } | Event::FormBroken { hero, form } => {
            d.set_item("hero", *hero)?;
            d.set_item("form", &**form)?;
        }
        Event::Mounted { hero, carrier } | Event::Dismounted { hero, carrier } => {
            d.set_item("hero", *hero)?;
            d.set_item("carrier", *carrier)?;
        }
        Event::LoadoutChanged { hero, slot, ability } => {
            d.set_item("hero", *hero)?;
            d.set_item("slot", slot.text())?;
            d.set_item("ability", &**ability)?;
        }
    }
    Ok(d)
}

// ------------------------------------------------------------------ writing

fn num(v: &Bound<'_, PyAny>, what: &str) -> PyResult<f64> {
    let x: f64 = v.extract().map_err(|_| bad(format!("{what} must be a number")))?;
    if x.is_finite() {
        Ok(x)
    } else {
        Err(bad(format!("{what} must be a finite number")))
    }
}

fn vec3(v: &Bound<'_, PyAny>, what: &str) -> PyResult<V3> {
    match v.extract::<Vec<f64>>() {
        Ok(n) if n.len() == 3 && n.iter().all(|x| x.is_finite()) => Ok([n[0], n[1], n[2]]),
        _ => Err(bad(format!("{what} must be three numbers"))),
    }
}

pub fn buttons_mask(v: &Bound<'_, PyAny>) -> PyResult<u16> {
    if let Ok(mask) = v.extract::<i64>() {
        return u16::try_from(mask).map_err(|_| bad("a button mask must be between 0 and 65535"));
    }
    let names: Vec<String> = v.extract().map_err(|_| bad("buttons must be a list of button names, or a mask"))?;
    let mut mask = 0u16;
    for n in names {
        match Slot::parse(&n).filter(|s| BUTTONS.contains(s)) {
            Some(s) => mask |= s.bit(),
            None => return Err(bad(format!("unknown button {n:?}"))),
        }
    }
    Ok(mask)
}

fn team_index(pack: &Pack, v: &Bound<'_, PyAny>, what: &str) -> PyResult<Option<u8>> {
    if v.is_none() {
        return Ok(None);
    }
    let name: String = v.extract().map_err(|_| bad(format!("{what} must be a team's name or None")))?;
    pack.team_index(&name).map(Some).ok_or_else(|| bad(format!("{what}: there is no team {name:?}")))
}

fn status_from(v: &Bound<'_, PyAny>, name: &str) -> PyResult<Status> {
    let d = v.cast::<PyDict>().map_err(|_| bad(format!("status {name} must be a mapping with a `time`")))?;
    let field = |key: &str| -> PyResult<Option<Bound<'_, PyAny>>> { Ok(d.get_item(key)?.filter(|x| !x.is_none())) };
    let number = |key: &str, default: Option<f64>| -> PyResult<f64> {
        match (field(key)?, default) {
            (Some(x), _) => num(&x, &format!("status {name}: {key}")),
            (None, Some(x)) => Ok(x),
            (None, None) => Err(bad(format!("status {name}: needs a `{key}`"))),
        }
    };
    let source = match field("source")? {
        Some(x) => x.extract::<u32>().map_err(|_| bad(format!("status {name}: source must be an entity id")))?,
        None => 0,
    };
    let ability = match field("ability")? {
        Some(x) => Some(heroshooter::defs::name(&x.extract::<String>()?)),
        None => None,
    };
    Ok(Status { time: number("time", None)?, strength: number("strength", Some(1.0))?, tick: number("tick", Some(0.0))?, source, ability })
}

/// Is this change one a player or a recording makes (what a hero is asked to
/// do, and who is asking), rather than a change to the scene?
pub fn is_control(path: &[String]) -> bool {
    matches!(path.first().map(String::as_str), Some("input" | "controller"))
}

/// Set one value on an entity. `path` names it as the prototype's entity did:
/// ["pos"], ["input", "yaw"], ["state", "res", "health", "value"], ...
pub fn patch(world: &mut World, id: u32, path: &[String], value: &Bound<'_, PyAny>) -> PyResult<()> {
    let pack = world.pack.clone();
    let p: Vec<&str> = path.iter().map(String::as_str).collect();
    let here = || format!("entity {id}: {}", p.join("."));
    let Some(e) = world.ent_mut(id) else { return Err(bad(format!("there is no entity {id}"))) };
    match p.as_slice() {
        ["pos"] => e.pos = vec3(value, &here())?,
        ["vel"] => e.vel = vec3(value, &here())?,
        ["yaw"] => e.yaw = num(value, &here())?,
        ["pitch"] => e.pitch = num(value, &here())?,
        ["lifetime"] => e.lifetime = if value.is_none() { None } else { Some(num(value, &here())?) },
        ["team"] => e.team = team_index(&pack, value, &here())?,
        ["state", "res", name, field] => {
            let x = num(value, &here())?;
            let Some(pool) = e.pool_mut(name) else { return Err(bad(format!("{}: it has no resource {name:?}", here()))) };
            match *field {
                "value" => pool.value = x,
                "max" => pool.max = x,
                "regen" => pool.regen = x,
                "regen_delay" => pool.regen_delay = x,
                "since" => pool.since = x,
                "start" => pool.start = x,
                _ => return Err(bad(format!("{}: a resource has no {field:?}", here()))),
            }
        }
        _ if e.hero.is_some() => patch_hero(&pack, e, &p, value, &here())?,
        _ if e.thing.is_some() => patch_thing(e, &p, value, &here())?,
        _ => return Err(bad(format!("{}: this cannot be set", here()))),
    }
    Ok(())
}

fn patch_hero(pack: &Pack, e: &mut Entity, p: &[&str], value: &Bound<'_, PyAny>, here: &str) -> PyResult<()> {
    if let ["input"] = p {
        let d = value.cast::<PyDict>().map_err(|_| bad(format!("{here} must be a mapping")))?;
        for (k, v) in d.iter() {
            let key: String = k.extract()?;
            patch_hero(pack, e, &["input", key.as_str()], &v, here)?;
        }
        return Ok(());
    }
    let h = e.h_mut();
    let ability_index = |h: &heroshooter::world::HeroState, key: &str| -> PyResult<usize> {
        pack.heroes[h.def].abilities.iter().position(|a| &*a.key == key).ok_or_else(|| bad(format!("{here}: the hero has no ability {key:?}")))
    };
    match p {
        ["controller"] => {
            let who: Option<String> = value.extract().map_err(|_| bad(format!("{here} must be \"human\", \"bot\" or \"none\"")))?;
            h.controller = match who.as_deref() {
                Some("bot") => Controller::Bot,
                // "none": nobody plays it and no bot does either, which is a player pressing nothing
                Some("human" | "player" | "none") | None => Controller::Human,
                Some(other) => return Err(bad(format!("{here}: a hero is controlled by \"human\", \"bot\" or \"none\", not {other:?}"))),
            };
        }
        ["input", "move_x"] => h.input.move_x = num(value, here)?,
        ["input", "move_z"] => h.input.move_z = num(value, here)?,
        ["input", "yaw"] => h.input.yaw = num(value, here)?,
        ["input", "pitch"] => h.input.pitch = num(value, here)?,
        ["input", "buttons"] => h.input.buttons = buttons_mask(value)?,
        ["grounded"] => h.grounded = value.extract()?,
        ["eye_height"] => h.eye_height = num(value, here)?,
        ["state", "alive"] => h.alive = value.extract()?,
        ["state", "statuses"] => {
            let d = value.cast::<PyDict>().map_err(|_| bad(format!("{here} must be a mapping of statuses")))?;
            let mut list = Vec::new();
            for (k, v) in d.iter() {
                let key: String = k.extract()?;
                list.push((heroshooter::defs::name(&key), status_from(&v, &key)?));
            }
            h.statuses = list;
            h.statuses_gen += 1;
        }
        ["state", "statuses", name] => {
            h.statuses.retain(|(n, _)| &**n != *name);
            if !value.is_none() {
                h.statuses.push((heroshooter::defs::name(name), status_from(value, name)?));
            }
            h.statuses_gen += 1;
        }
        ["state", "statuses", name, field] => {
            let x = num(value, here)?;
            let Some((_, s)) = h.statuses.iter_mut().find(|(n, _)| &**n == *name) else { return Err(bad(format!("{here}: it does not have that status"))) };
            match *field {
                "time" => s.time = x,
                "strength" => s.strength = x,
                "tick" => s.tick = x,
                _ => return Err(bad(format!("{here}: a status has no {field:?} to set"))),
            }
            h.statuses_gen += 1;
        }
        ["state", "ab"] => {
            let d = value.cast::<PyDict>().map_err(|_| bad(format!("{here} must be a mapping of abilities")))?;
            for (k, v) in d.iter() {
                let i = ability_index(h, &k.extract::<String>()?)?;
                let v = v.cast::<PyDict>().map_err(|_| bad(format!("{here}: each ability is a mapping with cd and timer")))?;
                let get = |key: &str| -> PyResult<f64> { Ok(match v.get_item(key)? { Some(x) => num(&x, here)?, None => 0.0 }) };
                h.ab[i].cd = get("cd")?;
                h.ab[i].timer = get("timer")?;
                h.ab[i].charge = get("charge")?;
            }
        }
        ["state", "ab", key, field] => {
            let (i, x) = (ability_index(h, key)?, num(value, here)?);
            match *field {
                "cd" => h.ab[i].cd = x,
                "timer" => h.ab[i].timer = x,
                "charge" => h.ab[i].charge = x,
                _ => return Err(bad(format!("{here}: an ability has no {field:?} to set"))),
            }
        }
        ["state", "loadout", slot] => {
            let slot = Slot::parse(slot).ok_or_else(|| bad(format!("{here}: unknown slot")))?;
            let i = ability_index(h, &value.extract::<String>()?)?;
            h.loadout.retain(|(s, _)| *s != slot);
            h.loadout.push((slot, i));
        }
        ["state", "seq"] if value.is_none() => h.set_seq(None),
        ["state", "swing"] if value.is_none() => h.set_swing(None),
        ["state", "forced"] if value.is_none() => h.forced = None,
        ["state", "launch"] => h.launch = num(value, here)?,
        _ => return Err(bad(format!("{here}: this cannot be set"))),
    }
    Ok(())
}

fn patch_thing(e: &mut Entity, p: &[&str], value: &Bound<'_, PyAny>, here: &str) -> PyResult<()> {
    let t = e.t_mut();
    match p {
        ["state", "timer"] => t.timer = num(value, here)?,
        ["state", "tick_timer"] => t.tick_timer = num(value, here)?,
        ["state", "age"] => t.age = num(value, here)?,
        ["state", "parry_window"] => t.parry_window = num(value, here)?,
        _ => return Err(bad(format!("{here}: this cannot be set"))),
    }
    Ok(())
}

/// Set one value of the match: ["phase"], ["time"], ["scores", team], ["hill", "meter", team], ...
pub fn patch_match(world: &mut World, path: &[String], value: &Bound<'_, PyAny>) -> PyResult<()> {
    let pack = world.pack.clone();
    let p: Vec<&str> = path.iter().map(String::as_str).collect();
    let here = format!("match: {}", p.join("."));
    let team = |name: &str| pack.team_index(name).ok_or_else(|| bad(format!("{here}: there is no team {name:?}")));
    let m = &mut world.m;
    match p.as_slice() {
        ["phase"] => {
            m.phase = match value.extract::<String>()?.as_str() {
                "warmup" => Phase::Warmup,
                "playing" => Phase::Playing,
                "over" => Phase::Over,
                other => return Err(bad(format!("{here}: a match is in warmup, playing or over, not {other:?}"))),
            }
        }
        ["time"] => m.time = num(value, &here)?,
        ["countdown"] => m.countdown = num(value, &here)?,
        ["winner"] => m.winner = team_index(&pack, value, &here)?,
        ["scores", t] => m.scores[team(t)? as usize] = value.extract()?,
        ["respawns", id] => {
            let id: u32 = id.parse().map_err(|_| bad(format!("{here}: respawns are kept by entity id")))?;
            m.respawns.retain(|(h, _)| *h != id);
            if !value.is_none() {
                m.respawns.push((id, num(value, &here)?));
            }
        }
        ["reveals", t] => {
            let t = team(t)?;
            m.reveals.retain(|(x, _)| *x != t);
            if !value.is_none() {
                m.reveals.push((t, num(value, &here)?));
            }
        }
        ["flag", field] => {
            let Some(f) = m.flag.as_mut() else { return Err(bad(format!("{here}: this mode has no flag"))) };
            match *field {
                "state" => {
                    f.state = match value.extract::<String>()?.as_str() {
                        "home" => FlagState::Home,
                        "carried" => FlagState::Carried,
                        "dropped" => FlagState::Dropped,
                        "away" => FlagState::Away,
                        other => return Err(bad(format!("{here}: unknown flag state {other:?}"))),
                    }
                }
                "pos" => f.pos = vec3(value, &here)?,
                "carrier" => f.carrier = value.extract()?,
                "timer" => f.timer = num(value, &here)?,
                "hold" => f.hold = num(value, &here)?,
                _ => return Err(bad(format!("{here}: a flag has no {field:?}"))),
            }
        }
        ["hill", "meter", t] => {
            let (t, x) = (team(t)? as usize, num(value, &here)?);
            let Some(h) = m.hill.as_mut() else { return Err(bad(format!("{here}: this mode has no hill"))) };
            h.meter[t] = x;
        }
        ["hill", field] => {
            let Some(h) = m.hill.as_mut() else { return Err(bad(format!("{here}: this mode has no hill"))) };
            match *field {
                "owner" => h.owner = team_index(&pack, value, &here)?,
                "claimer" => h.claimer = team_index(&pack, value, &here)?,
                "claim" => h.claim = num(value, &here)?,
                "secure" => h.secure = num(value, &here)?,
                "penalty" => h.penalty = num(value, &here)?,
                "open" => h.open = value.extract()?,
                "stage" => {
                    h.stage = match value.extract::<String>()?.as_str() {
                        "normal" => HillStage::Normal,
                        "soft" => HillStage::Soft,
                        "firm" => HillStage::Firm,
                        other => return Err(bad(format!("{here}: unknown stage {other:?}"))),
                    }
                }
                _ => return Err(bad(format!("{here}: a hill has no {field:?}"))),
            }
        }
        _ => return Err(bad(format!("{here}: this cannot be set"))),
    }
    Ok(())
}
