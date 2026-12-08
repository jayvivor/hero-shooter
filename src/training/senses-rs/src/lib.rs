//! hssenses: the wall checks the training senses make, many at once.
//!
//! This sits beside the kernel, not in it: it reads the same build with the
//! kernel's own loader, rebuilds the same solids from what `hskernel` reports
//! (the map's walls, plus any solid deployables from `Match.things()`), and
//! answers with the kernel's own ray code, so every answer is the one
//! `Match.sees`, `Match.raycast` and `Match.lidar` would give.

use std::path::PathBuf;
use std::sync::Arc;

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

use heroshooter::defs::{Pack, ShapeDef};
use heroshooter::loader::load_build;
use heroshooter::physics::{Grid, Solid};
use heroshooter::vecm::{self, V3};
use heroshooter::world::{Entity, Kind, World};

fn value_error(msg: impl Into<String>) -> PyErr {
    PyValueError::new_err(msg.into())
}

fn numpy<'py>(py: Python<'py>, data: &[u8], dtype: &str, shape: (usize, usize)) -> PyResult<Bound<'py, PyAny>> {
    let np = py.import("numpy").map_err(|_| PyRuntimeError::new_err("hssenses needs numpy"))?;
    np.call_method1("frombuffer", (PyBytes::new(py, data), dtype))?.call_method1("reshape", (shape,))?.call_method0("copy")
}

fn f64_bytes(values: &[f64]) -> Vec<u8> {
    let mut out = Vec::with_capacity(values.len() * 8);
    for v in values {
        out.extend_from_slice(&v.to_ne_bytes());
    }
    out
}

fn solid_from(id: u32, pos: V3, yaw: f64, body: &ShapeDef, solid_to: Option<u8>) -> Option<Solid> {
    body.size?;
    let mut e = Entity::new(id, Kind::Solid);
    e.pos = pos;
    e.yaw = yaw;
    e.body = Some(body.clone());
    e.solid = true;
    e.solid_to = solid_to;
    Some(Solid::new(&e))
}

// -------------------------------------------------------------------- Scene

/// What one build file holds that the senses need: the map's walls and every
/// hero's size and deployables. Make one per build, once.
#[pyclass(frozen)]
struct Scene {
    pack: Arc<Pack>,
    /// A world holding only the map's walls, shared by every decision with no solid deployable out.
    walls: Arc<World>,
}

#[pymethods]
impl Scene {
    #[new]
    fn new(build: PathBuf) -> PyResult<Scene> {
        let pack = Arc::new(load_build(&build).map_err(|e| value_error(format!("Content problems:\n  {}", e.0.join("\n  "))))?);
        let mut world = World::new(pack.clone(), 0);
        world.solids = pack
            .map
            .solids
            .iter()
            .enumerate()
            .filter_map(|(k, s)| solid_from(k as u32 + 1, s.at, vecm::radians(s.yaw), &ShapeDef::boxed(s.size), None))
            .collect();
        world.grid = Grid::new(&world.solids);
        Ok(Scene { pack, walls: Arc::new(world) })
    }

    /// For each hero in the build, in order, the names of the deployables it can make.
    #[getter]
    fn entities(&self) -> Vec<Vec<String>> {
        self.pack.heroes.iter().map(|h| h.entities.iter().map(|e| e.name.to_string()).collect()).collect()
    }

    /// The walls at this moment of a match. `things` is `Match.things()`;
    /// `heroes` gives each seat's hero number in the build (the "hero"
    /// column of `Match.observe()`), so a deployable's owner says which
    /// definition it came from.
    fn view(&self, things: Vec<Bound<'_, PyDict>>, heroes: Vec<usize>) -> PyResult<View> {
        let mut extra = Vec::new();
        for t in &things {
            let solid: bool = t.get_item("solid")?.map(|v| v.extract()).transpose()?.unwrap_or(false);
            if !solid {
                continue;
            }
            let name: String = t.get_item("name")?.ok_or_else(|| value_error("a thing needs a name"))?.extract()?;
            let pos: (f64, f64, f64) = t.get_item("pos")?.ok_or_else(|| value_error("a thing needs a pos"))?.extract()?;
            let yaw: f64 = t.get_item("yaw")?.ok_or_else(|| value_error("a thing needs a yaw"))?.extract()?;
            let owner: Option<usize> = t.get_item("owner")?.map(|v| v.extract()).transpose()?.flatten();
            let from_owner = owner.and_then(|o| heroes.get(o)).and_then(|&h| self.pack.heroes.get(h));
            let def = from_owner
                .and_then(|h| h.entities.iter().find(|e| &*e.name == name))
                .or_else(|| self.pack.heroes.iter().flat_map(|h| h.entities.iter()).find(|e| &*e.name == name));
            let made = def.and_then(|d| d.body_shape.as_ref().map(|b| (b, d.solid_to)));
            if let Some(s) = made.and_then(|(b, to)| solid_from(u32::MAX - extra.len() as u32, [pos.0, pos.1, pos.2], yaw, b, to)) {
                extra.push(s);
            }
        }
        let world = if extra.is_empty() {
            self.walls.clone()
        } else {
            let mut w = World::new(self.pack.clone(), 0);
            w.solids = self.walls.solids.iter().cloned().chain(extra).collect();
            w.grid = Grid::new(&w.solids);
            Arc::new(w)
        };
        Ok(View { pack: self.pack.clone(), world, heroes })
    }
}

// --------------------------------------------------------------------- View

/// The walls at one moment, and which hero sits in each seat.
#[pyclass(frozen)]
struct View {
    pack: Arc<Pack>,
    world: Arc<World>,
    heroes: Vec<usize>,
}

impl View {
    fn hero(&self, seat: usize) -> PyResult<&heroshooter::defs::HeroDef> {
        self.heroes.get(seat).and_then(|&h| self.pack.heroes.get(h)).ok_or_else(|| value_error(format!("no hero in seat {seat}")))
    }

    fn check(&self, pos: &[(f64, f64, f64)]) -> PyResult<()> {
        if pos.len() != self.heroes.len() {
            return Err(value_error(format!("pos has {} rows, but there are {} seats", pos.len(), self.heroes.len())));
        }
        Ok(())
    }
}

#[pymethods]
impl View {
    /// `Match.visibility` from the heroes' positions: [a, b] is 1 if nothing
    /// solid lies between a's eyes and b's chest. Only pairs marked in
    /// `candidates` (n by n) are tested; the rest are 0, but a seat always sees itself.
    #[pyo3(signature = (pos, candidates=None))]
    fn visibility<'py>(&self, py: Python<'py>, pos: Vec<(f64, f64, f64)>, candidates: Option<&Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyAny>> {
        self.check(&pos)?;
        let n = pos.len();
        let wanted: Option<Vec<bool>> = match candidates {
            None => None,
            Some(c) => {
                let flat: Vec<bool> = c.call_method0("__array__")?.call_method1("astype", ("bool",))?.call_method0("ravel")?
                    .call_method0("tolist")?.extract()?;
                if flat.len() != n * n {
                    return Err(value_error(format!("candidates must be {n} by {n}")));
                }
                Some(flat)
            }
        };
        let mut eyes = Vec::with_capacity(n);
        let mut chests = Vec::with_capacity(n);
        for (k, p) in pos.iter().enumerate() {
            let h = self.hero(k)?;
            eyes.push([p.0, p.1 + h.eye_height, p.2]);
            chests.push([p.0, p.1 + h.height * 0.6, p.2]);
        }
        let mut out = vec![0u8; n * n];
        for a in 0..n {
            for b in 0..n {
                if a == b {
                    out[a * n + b] = 1;
                } else if wanted.as_ref().is_none_or(|w| w[a * n + b]) {
                    out[a * n + b] = self.world.los(eyes[a], chests[b]) as u8;
                }
            }
        }
        numpy(py, &out, "uint8", (n, n))
    }

    /// `Match.raycast` for many rays: 1 where a wall or floor lies along
    /// the ray within its distance. Directions need not be unit length.
    fn blocked<'py>(&self, py: Python<'py>, origins: Vec<(f64, f64, f64)>, directions: Vec<(f64, f64, f64)>, distances: Vec<f64>)
                    -> PyResult<Bound<'py, PyAny>> {
        if origins.len() != directions.len() || origins.len() != distances.len() {
            return Err(value_error("origins, directions and distances must have the same length"));
        }
        let mut out = vec![0u8; origins.len()];
        for (k, ((o, d), far)) in origins.iter().zip(&directions).zip(&distances).enumerate() {
            let d = vecm::norm([d.0, d.1, d.2]);
            if d == [0.0, 0.0, 0.0] {
                return Err(value_error("a direction must not be zero"));
            }
            out[k] = self.world.raycast_solids([o.0, o.1, o.2], d, *far).is_some() as u8;
        }
        let k = out.len();
        numpy(py, &out, "uint8", (1, k))?.call_method1("reshape", (k,))
    }

    /// `Match.lidar` for every seat, keeping only some directions: the
    /// `rays` directions spread around each hero from its yaw, of which only
    /// those numbered in `columns` are cast. Each direction is cast once per
    /// entry of `pitches` (radians; 0 is level, below zero looks down, so a
    /// ray meets the floor, a step or the top of a block). One row per seat;
    /// the columns run pitch by pitch, each holding one entry per `columns`:
    /// the distance to the first wall or floor, or max_distance.
    #[pyo3(signature = (pos, yaw, rays, columns, max_distance=30.0, pitches=None))]
    #[allow(clippy::too_many_arguments)]
    fn lidar<'py>(&self, py: Python<'py>, pos: Vec<(f64, f64, f64)>, yaw: Vec<f64>, rays: usize, columns: Vec<usize>, max_distance: f64,
                  pitches: Option<Vec<f64>>) -> PyResult<Bound<'py, PyAny>> {
        self.check(&pos)?;
        if yaw.len() != pos.len() {
            return Err(value_error("pos and yaw must have the same length"));
        }
        if rays == 0 || columns.iter().any(|&k| k >= rays) {
            return Err(value_error("every column must be below rays"));
        }
        let pitches = pitches.unwrap_or_else(|| vec![0.0]);
        let width = pitches.len() * columns.len();
        let mut out = Vec::with_capacity(pos.len() * width);
        for (k, (p, y)) in pos.iter().zip(&yaw).enumerate() {
            let eye = [p.0, p.1 + self.hero(k)?.eye_height, p.2];
            for &pitch in &pitches {
                for &c in &columns {
                    let d = vecm::forward(y + 2.0 * std::f64::consts::PI * c as f64 / rays as f64, pitch);
                    out.push(self.world.raycast_solids(eye, d, max_distance).map(|(t, _)| t).unwrap_or(max_distance));
                }
            }
        }
        numpy(py, &f64_bytes(&out), "float64", (pos.len(), width))
    }
}

#[pymodule]
fn hssenses(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Scene>()?;
    m.add_class::<View>()?;
    Ok(())
}
