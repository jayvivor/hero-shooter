//! A coarse walkability grid and A* over it, for bots.
//!
//! Built once from the map's solids. Anything taller than a step blocks its
//! cells, so bots stay on the ground floor; platforms are for humans.
use std::collections::{BinaryHeap, HashMap};

use crate::physics::gap2;
use crate::vecm::hypot;
use crate::world::{Kind, World};

#[derive(Clone, Debug)]
pub struct NavGrid {
    x0: f64,
    z0: f64,
    cell: f64,
    w: i64,
    h: i64,
    blocked: Vec<u8>,
}

/// An entry in the open list: lowest estimate first, then the earliest pushed.
#[derive(PartialEq)]
struct Open(f64, u64, (i64, i64));

impl Eq for Open {}

impl PartialOrd for Open {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Open {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        // BinaryHeap is a max-heap, so the order is reversed
        other.0.partial_cmp(&self.0).unwrap_or(std::cmp::Ordering::Equal).then(other.1.cmp(&self.1))
    }
}

impl NavGrid {
    pub fn new(world: &World) -> NavGrid {
        let (cell, agent_radius, step_height) = (1.0, 0.5, 0.4);
        let (x0, z0) = world.pack.map.min;
        let (x1, z1) = world.pack.map.max;
        let w = 1.max(((x1 - x0) / cell).ceil() as i64);
        let h = 1.max(((z1 - z0) / cell).ceil() as i64);
        let mut grid = NavGrid { x0, z0, cell, w, h, blocked: vec![0; (w * h) as usize] };
        let reach = agent_radius + cell * 0.35;
        for s in &world.solids {
            let is_static = world.ent(s.eid).is_some_and(|e| e.kind == Kind::Solid);
            if !is_static || s.y1 <= step_height || s.y0 >= 1.8 {
                continue;
            }
            let pad = s.br + reach + cell;
            let (ix0, iz0) = grid.cell_of(s.cx - pad, s.cz - pad);
            let (ix1, iz1) = grid.cell_of(s.cx + pad, s.cz + pad);
            for iz in iz0..=iz1 {
                for ix in ix0..=ix1 {
                    let (x, z) = grid.centre(ix, iz);
                    if gap2(s, x, z) < reach * reach {
                        grid.blocked[(iz * w + ix) as usize] = 1;
                    }
                }
            }
        }
        grid
    }

    pub fn cell_of(&self, x: f64, z: f64) -> (i64, i64) {
        let ix = ((x - self.x0) / self.cell) as i64;
        let iz = ((z - self.z0) / self.cell) as i64;
        (ix.max(0).min(self.w - 1), iz.max(0).min(self.h - 1))
    }

    pub fn centre(&self, ix: i64, iz: i64) -> (f64, f64) {
        (self.x0 + (ix as f64 + 0.5) * self.cell, self.z0 + (iz as f64 + 0.5) * self.cell)
    }

    pub fn free(&self, ix: i64, iz: i64) -> bool {
        ix >= 0 && ix < self.w && iz >= 0 && iz < self.h && self.blocked[(iz * self.w + ix) as usize] == 0
    }

    fn nearest_free(&self, ix: i64, iz: i64) -> Option<(i64, i64)> {
        if self.free(ix, iz) {
            return Some((ix, iz));
        }
        for ring in 1..6i64 {
            let mut best: Option<(i64, i64, i64)> = None;
            for dz in -ring..=ring {
                for dx in -ring..=ring {
                    if dx.abs().max(dz.abs()) == ring && self.free(ix + dx, iz + dz) {
                        let d = dx * dx + dz * dz;
                        if best.is_none_or(|b| d < b.0) {
                            best = Some((d, ix + dx, iz + dz));
                        }
                    }
                }
            }
            if let Some(b) = best {
                return Some((b.1, b.2));
            }
        }
        None
    }

    /// True if a straight walk from a to b (x, z pairs) crosses only free cells.
    pub fn clear_line(&self, a: (f64, f64), b: (f64, f64)) -> bool {
        let (dx, dz) = (b.0 - a.0, b.1 - a.1);
        let n = 1.max((hypot(dx, dz) / (self.cell * 0.5)) as i64);
        for i in 0..=n {
            let t = i as f64 / n as f64;
            let (ix, iz) = self.cell_of(a.0 + dx * t, a.1 + dz * t);
            if !self.free(ix, iz) {
                return false;
            }
        }
        true
    }

    /// Waypoints (x, z) from start to goal, or nothing if there is no way.
    pub fn path(&self, start: (f64, f64), goal: (f64, f64)) -> Vec<(f64, f64)> {
        let sqrt2 = 2.0f64.sqrt();
        let (sx, sz) = self.cell_of(start.0, start.1);
        let (gx, gz) = self.cell_of(goal.0, goal.1);
        let (Some(s), Some(g)) = (self.nearest_free(sx, sz), self.nearest_free(gx, gz)) else { return Vec::new() };
        if s == g {
            return vec![goal];
        }
        let mut open = BinaryHeap::new();
        open.push(Open(0.0, 0, s));
        let mut came: HashMap<(i64, i64), Option<(i64, i64)>> = HashMap::new();
        came.insert(s, None);
        let mut cost: HashMap<(i64, i64), f64> = HashMap::new();
        cost.insert(s, 0.0);
        let mut counter = 0u64;
        let mut limit = 3000;
        while limit > 0 {
            let Some(Open(_, _, cur)) = open.pop() else { break };
            limit -= 1;
            if cur == g {
                break;
            }
            let (cx, cz) = cur;
            for (dx, dz) in [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)] {
                let (nx, nz) = (cx + dx, cz + dz);
                if !self.free(nx, nz) {
                    continue;
                }
                if dx != 0 && dz != 0 && !(self.free(cx + dx, cz) && self.free(cx, cz + dz)) {
                    continue; // no cutting corners
                }
                let new = cost[&cur] + if dx != 0 && dz != 0 { sqrt2 } else { 1.0 };
                let node = (nx, nz);
                if cost.get(&node).is_none_or(|c| new < *c) {
                    cost.insert(node, new);
                    came.insert(node, Some(cur));
                    let (ax, az) = ((g.0 - nx).abs(), (g.1 - nz).abs());
                    counter += 1;
                    open.push(Open(new + ax.max(az) as f64 + (sqrt2 - 1.0) * ax.min(az) as f64, counter, node));
                }
            }
        }
        if !came.contains_key(&g) {
            return Vec::new();
        }
        let mut cells = Vec::new();
        let mut node = Some(g);
        while let Some(n) = node {
            cells.push(n);
            node = came[&n];
        }
        cells.reverse();
        let mut points: Vec<(f64, f64)> = cells[1..].iter().map(|(ix, iz)| self.centre(*ix, *iz)).collect();
        if self.free(gx, gz) {
            let last = points.len() - 1;
            points[last] = goal;
        }
        points
    }
}
