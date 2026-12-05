//! Movement against solids.
//!
//! Version 1 scope: upright bodies moving against upright boxes (any yaw) and
//! the ground plane at y = 0. No tumbling objects, no mesh collision, no
//! moving platforms.
use crate::defs::{ALLIES, ENEMIES};
use crate::shapes::Shape;
use crate::vecm::{hypot, pymax, squared, V3};
use crate::world::{Entity, World};

/// Longest horizontal move resolved in one go, in metres.
const STEP: f64 = 0.25;

/// A solid entity's box, precomputed for fast collision tests.
#[derive(Clone, Debug)]
pub struct Solid {
    pub eid: u32,
    pub team: Option<u8>,
    pub solid_to: Option<u8>,
    pub cx: f64,
    pub cy: f64,
    pub cz: f64,
    pub hx: f64,
    pub hy: f64,
    pub hz: f64,
    pub s: f64,
    pub c: f64,
    pub y0: f64,
    pub y1: f64,
    pub br: f64,
    pub bound: f64,
    pub shape: Shape,
}

impl Solid {
    pub fn new(e: &Entity) -> Solid {
        let [w, h, d] = e.body.as_ref().and_then(|b| b.size).expect("a solid entity needs a box body");
        let (cx, cz) = (e.pos[0], e.pos[2]);
        let (y0, y1) = (e.pos[1], e.pos[1] + h);
        let cy = e.pos[1] + h / 2.0;
        let (hx, hy, hz) = (w / 2.0, h / 2.0, d / 2.0);
        let (s, c) = (e.yaw.sin(), e.yaw.cos());
        Solid {
            eid: e.id,
            team: e.team,
            solid_to: e.solid_to,
            cx,
            cy,
            cz,
            hx,
            hy,
            hz,
            s,
            c,
            y0,
            y1,
            br: hypot(hx, hz),
            bound: (squared(hx) + squared(hy) + squared(hz)).sqrt(),
            shape: Shape::Box { cx, cy, cz, hx, hy, hz, s, c },
        }
    }
}

/// Width of one cell of the wall index, in metres.
const CELL: f64 = 4.0;
/// Slack added around every box and every question put to the index, so that
/// rounding can never leave out a wall that the full list would have tested.
const PAD: f64 = 0.01;

/// A set of positions in the solids list. Reading it back always goes in list
/// order, which keeps every answer identical to testing the whole list.
#[derive(Clone, Debug, Default)]
pub struct Picks {
    words: Vec<u64>,
}

impl Picks {
    /// The first picked position at or after `from`.
    pub fn next(&self, from: usize) -> Option<usize> {
        let mut w = from / 64;
        if w >= self.words.len() {
            return None;
        }
        let mut word = self.words[w] & (!0u64 << (from % 64));
        loop {
            if word != 0 {
                return Some(w * 64 + word.trailing_zeros() as usize);
            }
            w += 1;
            if w >= self.words.len() {
                return None;
            }
            word = self.words[w];
        }
    }

    pub fn iter(&self) -> impl Iterator<Item = usize> + '_ {
        let mut from = 0;
        std::iter::from_fn(move || {
            let k = self.next(from)?;
            from = k + 1;
            Some(k)
        })
    }
}

/// The map cut into square cells, each listing the solids that touch it.
/// Built whenever the solids list is, and only ever used to skip solids that
/// are nowhere near the question being asked.
#[derive(Clone, Debug, Default)]
pub struct Grid {
    min_x: f64,
    min_z: f64,
    cell: f64,
    nx: i64,
    nz: i64,
    count: usize,
    starts: Vec<u32>,
    items: Vec<u32>,
}

impl Grid {
    pub fn new(solids: &[Solid]) -> Grid {
        let mut g = Grid { cell: CELL, count: solids.len(), ..Grid::default() };
        // footprint of every solid: (x0, x1, z0, z1)
        let boxes: Vec<[f64; 4]> = solids
            .iter()
            .map(|s| {
                let ax = s.c.abs() * s.hx + s.s.abs() * s.hz + PAD;
                let az = s.s.abs() * s.hx + s.c.abs() * s.hz + PAD;
                [s.cx - ax, s.cx + ax, s.cz - az, s.cz + az]
            })
            .collect();
        if boxes.is_empty() || boxes.iter().flatten().any(|v| !v.is_finite()) {
            // nothing to index (or nothing that can be): every question falls back to the whole list
            g.nx = -1;
            return g;
        }
        g.min_x = boxes.iter().map(|b| b[0]).fold(f64::INFINITY, f64::min);
        g.min_z = boxes.iter().map(|b| b[2]).fold(f64::INFINITY, f64::min);
        let max_x = boxes.iter().map(|b| b[1]).fold(f64::NEG_INFINITY, f64::max);
        let max_z = boxes.iter().map(|b| b[3]).fold(f64::NEG_INFINITY, f64::max);
        loop {
            g.nx = ((max_x - g.min_x) / g.cell).floor() as i64 + 1;
            g.nz = ((max_z - g.min_z) / g.cell).floor() as i64 + 1;
            if g.nx.saturating_mul(g.nz) <= 65536 {
                break;
            }
            g.cell *= 2.0;
        }
        let cells = (g.nx * g.nz) as usize;
        let spans: Vec<[i64; 4]> = boxes.iter().map(|b| [g.col(b[0]), g.col(b[1]), g.row(b[2]), g.row(b[3])]).collect();
        let mut counts = vec![0u32; cells + 1];
        for sp in &spans {
            for iz in sp[2]..=sp[3] {
                for ix in sp[0]..=sp[1] {
                    counts[(iz * g.nx + ix) as usize + 1] += 1;
                }
            }
        }
        for k in 0..cells {
            counts[k + 1] += counts[k];
        }
        let mut fill = counts.clone();
        let mut items = vec![0u32; counts[cells] as usize];
        for (i, sp) in spans.iter().enumerate() {
            for iz in sp[2]..=sp[3] {
                for ix in sp[0]..=sp[1] {
                    let k = (iz * g.nx + ix) as usize;
                    items[fill[k] as usize] = i as u32;
                    fill[k] += 1;
                }
            }
        }
        g.starts = counts;
        g.items = items;
        g
    }

    /// Column of cells holding x, clamped to the grid.
    fn col(&self, x: f64) -> i64 {
        (((x - self.min_x) / self.cell).floor() as i64).clamp(0, self.nx - 1)
    }

    /// Row of cells holding z, clamped to the grid.
    fn row(&self, z: f64) -> i64 {
        (((z - self.min_z) / self.cell).floor() as i64).clamp(0, self.nz - 1)
    }

    fn clear(&self, picks: &mut Picks) {
        picks.words.clear();
        picks.words.resize(self.count.div_ceil(64), 0);
    }

    /// Pick every solid (used when a question cannot be narrowed down).
    fn pick_all(&self, picks: &mut Picks) {
        for k in 0..self.count {
            picks.words[k / 64] |= 1 << (k % 64);
        }
    }

    /// Pick the solids in every cell touching the rectangle x0..x1, z0..z1.
    fn pick_rect(&self, picks: &mut Picks, x0: f64, x1: f64, z0: f64, z1: f64) {
        let (max_x, max_z) = (self.min_x + self.nx as f64 * self.cell, self.min_z + self.nz as f64 * self.cell);
        if x1 + PAD < self.min_x || x0 - PAD > max_x || z1 + PAD < self.min_z || z0 - PAD > max_z {
            return; // wholly outside the map
        }
        for iz in self.row(z0 - PAD)..=self.row(z1 + PAD) {
            for ix in self.col(x0 - PAD)..=self.col(x1 + PAD) {
                let k = (iz * self.nx + ix) as usize;
                for &i in &self.items[self.starts[k] as usize..self.starts[k + 1] as usize] {
                    picks.words[i as usize / 64] |= 1 << (i % 64);
                }
            }
        }
    }

    /// The solids that could touch a circle of radius r around (x, z).
    pub fn near(&self, picks: &mut Picks, x: f64, z: f64, r: f64) {
        self.clear(picks);
        if self.nx < 0 || !(x.is_finite() && z.is_finite() && r.is_finite()) {
            self.pick_all(picks);
            return;
        }
        self.pick_rect(picks, x - r, x + r, z - r, z + r);
    }

    /// False when there is nothing to index; questions then go to the whole list.
    pub fn usable(&self) -> bool {
        self.nx > 0
    }

    /// Visit the cells under a ray, nearest first. The ray starts at (ox, oz),
    /// heads along (dx, dz) and is `reach` long. `visit` is handed the solids
    /// of one cell and returns the nearest hit so far; the walk stops as soon
    /// as the next cells lie wholly beyond that.
    pub fn walk(&self, ox: f64, oz: f64, dx: f64, dz: f64, reach: f64, mut visit: impl FnMut(&[u32]) -> f64) {
        let along_x = dx.abs() >= dz.abs();
        // "main" is the side the ray covers more ground on; "side" is the other
        let (om, os, dm, ds, min_m, min_s, n_m, n_s) =
            if along_x { (ox, oz, dx, dz, self.min_x, self.min_z, self.nx, self.nz) } else { (oz, ox, dz, dx, self.min_z, self.min_x, self.nz, self.nx) };
        let cell_of = |v: f64, min: f64| ((v - min) / self.cell).floor();
        let mut look = |main: i64, s0: f64, s1: f64, visit: &mut dyn FnMut(&[u32]) -> f64| -> Option<f64> {
            let (lo, hi) = (cell_of(s0.min(s1) - PAD, min_s), cell_of(s0.max(s1) + PAD, min_s));
            if hi < 0.0 || lo >= n_s as f64 {
                return None;
            }
            let mut best = None;
            for side in (lo.max(0.0) as i64)..=(hi.min((n_s - 1) as f64) as i64) {
                let k = if along_x { side * self.nx + main } else { main * self.nx + side } as usize;
                best = Some(visit(&self.items[self.starts[k] as usize..self.starts[k + 1] as usize]));
            }
            best
        };
        if dm.abs() < 1e-9 {
            // straight up or down: only the cells around the starting point
            let (lo, hi) = (cell_of(om - PAD, min_m), cell_of(om + PAD, min_m));
            if hi < 0.0 || lo >= n_m as f64 {
                return;
            }
            for main in (lo.max(0.0) as i64)..=(hi.min((n_m - 1) as f64) as i64) {
                look(main, os, os, &mut visit);
            }
            return;
        }
        let forward = dm > 0.0;
        let (first, last) = (cell_of(om - if forward { PAD } else { -PAD }, min_m), cell_of(om + dm * reach + if forward { PAD } else { -PAD }, min_m));
        let top = (n_m - 1) as f64;
        if (forward && (first > top || last < 0.0)) || (!forward && (first < 0.0 || last > top)) {
            return; // the ray never crosses the map
        }
        let (first, last) = (first.clamp(0.0, top) as i64, last.clamp(0.0, top) as i64);
        let mut best = reach;
        let mut main = first;
        loop {
            let (near, far) = (min_m + (main + !forward as i64) as f64 * self.cell, min_m + (main + forward as i64) as f64 * self.cell);
            let enter = ((near - om) / dm).max(0.0);
            if enter > best + 1e-6 {
                return; // everything from here on is farther than what was already hit
            }
            let leave = ((far - om) / dm).min(reach);
            if let Some(b) = look(main, os + enter * ds, os + leave * ds, &mut visit) {
                best = b;
            }
            if main == last {
                return;
            }
            main += if forward { 1 } else { -1 };
        }
    }
}

/// Does a team-filtered solid block a body of this team?
fn applies(solid: &Solid, team: Option<u8>) -> bool {
    let (Some(team), Some(solid_team)) = (team, solid.team) else { return true };
    let side = if team == solid_team { ALLIES } else { ENEMIES };
    solid.solid_to.unwrap_or(0) & side != 0
}

/// Squared horizontal distance from point (x, z) to a solid's footprint.
pub fn gap2(s: &Solid, x: f64, z: f64) -> f64 {
    let (ddx, ddz) = (x - s.cx, z - s.cz);
    let lx = ddx * s.c - ddz * s.s;
    let lz = ddx * s.s + ddz * s.c;
    let ex = pymax(lx.abs() - s.hx, 0.0);
    let ez = pymax(lz.abs() - s.hz, 0.0);
    ex * ex + ez * ez
}

/// Move an upright body (radius r, height h, feet at the entity's position)
/// and resolve collisions with solids. Returns (grounded, wall normal, hit ceiling).
#[allow(clippy::too_many_arguments)]
pub fn collide_move(world: &mut World, id: u32, dx: f64, dy: f64, dz: f64, r: f64, h: f64, step_height: f64) -> (bool, Option<V3>, bool) {
    let (pos, team, can_step) = {
        let e = &world.entities[&id];
        (e.pos, e.team, e.grounded())
    };
    let [mut x, mut y, mut z] = pos;
    let solids = &world.solids;
    let grid = &world.grid;
    let mut near = Picks::default();
    let n = 1.max((hypot(dx, dz) / STEP) as i64 + 1).max((dy.abs() / 0.4) as i64 + 1);
    let nf = n as f64;
    let (sx, sy, sz) = (dx / nf, dy / nf, dz / nf);
    let mut grounded = false;
    let mut wall: Option<V3> = None;
    let mut ceiling = false;
    let r2 = r * r;
    for _ in 0..n {
        // ---- sideways: move, then push out of anything we now overlap
        x += sx;
        z += sz;
        for _attempt in 0..4 {
            let mut pushed = false;
            // Only the solids near the body are tested, in list order. The
            // picks are taken again after every push, because a push moves it.
            grid.near(&mut near, x, z, r);
            let mut from = 0;
            while let Some(k) = near.next(from) {
                from = k + 1;
                let s = &solids[k];
                if s.y1 <= y + 1e-3 || s.y0 >= y + h - 1e-3 {
                    continue;
                }
                let (ddx, ddz) = (x - s.cx, z - s.cz);
                let reach = s.br + r;
                if ddx > reach || ddx < -reach || ddz > reach || ddz < -reach {
                    continue;
                }
                if s.solid_to.is_some() && !applies(s, team) {
                    continue;
                }
                let mut lx = ddx * s.c - ddz * s.s;
                let mut lz = ddx * s.s + ddz * s.c;
                let qx = if lx < -s.hx { -s.hx } else if lx > s.hx { s.hx } else { lx };
                let qz = if lz < -s.hz { -s.hz } else if lz > s.hz { s.hz } else { lz };
                let (ex, ez) = (lx - qx, lz - qz);
                let d2 = ex * ex + ez * ez;
                if d2 >= r2 {
                    continue;
                }
                if (can_step || grounded) && s.y1 - y <= step_height {
                    y = s.y1; // low enough to step onto
                    grounded = true;
                    continue;
                }
                let (nx, nz, pen);
                if d2 > 1e-12 {
                    let dist = d2.sqrt();
                    nx = ex / dist;
                    nz = ez / dist;
                    pen = r - dist;
                } else {
                    // centre is inside the footprint
                    let (px, pz) = (s.hx - lx.abs(), s.hz - lz.abs());
                    if px < pz {
                        nx = if lx >= 0.0 { 1.0 } else { -1.0 };
                        nz = 0.0;
                        pen = px + r;
                    } else {
                        nx = 0.0;
                        nz = if lz >= 0.0 { 1.0 } else { -1.0 };
                        pen = pz + r;
                    }
                }
                lx += nx * (pen + 1e-4);
                lz += nz * (pen + 1e-4);
                x = s.cx + lx * s.c + lz * s.s;
                z = s.cz - lx * s.s + lz * s.c;
                wall = Some([nx * s.c + nz * s.s, 0.0, -nx * s.s + nz * s.c]);
                pushed = true;
                grid.near(&mut near, x, z, r);
            }
            if !pushed {
                break;
            }
        }
        // ---- up and down
        let old_y = y;
        y += sy;
        grid.near(&mut near, x, z, r);
        if sy <= 0.0 {
            let mut support: Option<f64> = if y <= 0.0 { Some(0.0) } else { None };
            for s in near.iter().map(|k| &solids[k]) {
                let top = s.y1;
                if top > old_y + 1e-3 || top < y {
                    continue;
                }
                if s.solid_to.is_some() && !applies(s, team) {
                    continue;
                }
                if gap2(s, x, z) < r2 && support.is_none_or(|sup| top > sup) {
                    support = Some(top);
                }
            }
            if let Some(sup) = support {
                y = sup;
                grounded = true;
            }
        } else {
            for s in near.iter().map(|k| &solids[k]) {
                let bottom = s.y0;
                if bottom < old_y + h - 1e-3 || bottom > y + h {
                    continue;
                }
                if s.solid_to.is_some() && !applies(s, team) {
                    continue;
                }
                if gap2(s, x, z) < r2 {
                    y = bottom - h;
                    ceiling = true;
                }
            }
        }
    }
    world.entities.get_mut(&id).unwrap().pos = [x, y, z];
    (grounded, wall, ceiling)
}

/// Apply gravity and drag to a ballistic entity. Returns this tick's move.
pub fn integrate_ballistic(gravity: f64, e: &mut Entity, dt: f64) -> V3 {
    let [mut vx, mut vy, mut vz] = e.vel;
    vy -= gravity * e.gravity_scale * dt;
    if e.drag != 0.0 {
        let k = pymax(0.0, 1.0 - e.drag * dt);
        vx *= k;
        vy *= k;
        vz *= k;
    }
    e.vel = [vx, vy, vz];
    [vx * dt, vy * dt, vz * dt]
}

/// Velocity after bouncing off a surface.
pub fn reflect(vel: V3, normal: V3, bounce: f64) -> V3 {
    let vn = vel[0] * normal[0] + vel[1] * normal[1] + vel[2] * normal[2];
    let (tx, ty, tz) = (vel[0] - normal[0] * vn, vel[1] - normal[1] * vn, vel[2] - normal[2] * vn);
    let k = -vn * bounce;
    [tx * 0.85 + normal[0] * k, ty * 0.85 + normal[1] * k, tz * 0.85 + normal[2] * k]
}