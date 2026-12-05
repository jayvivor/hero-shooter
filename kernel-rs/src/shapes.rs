//! World-space shapes and the tests between them.
//!
//! The kernel knows three solid shapes plus the ray: a sphere, an upright
//! capsule and an upright box that can be turned around the vertical axis.
use crate::defs::{ShapeDef, ShapeKind};
use crate::vecm::{local_to_world, pymax, V3};

#[derive(Clone, Copy, Debug)]
pub enum Shape {
    Sphere { cx: f64, cy: f64, cz: f64, r: f64 },
    /// Upright; y0..y1 is the inner segment.
    Capsule { cx: f64, y0: f64, y1: f64, cz: f64, r: f64 },
    /// Upright, yaw only. `s` and `c` are the sine and cosine of the yaw.
    Box { cx: f64, cy: f64, cz: f64, hx: f64, hy: f64, hz: f64, s: f64, c: f64 },
}

/// Build a world-space shape from its definition.
///
/// `at` is the offset of the shape's centre from `pos`, in the entity's local
/// frame. `based` is true if the shape stands on `pos`.
pub fn make(defn: &ShapeDef, pos: V3, yaw: f64, at: Option<V3>, based: bool) -> Shape {
    let [cx, mut cy, cz] = match at {
        Some(off) => local_to_world(pos, yaw, off),
        None => pos,
    };
    match defn.kind {
        ShapeKind::Sphere => Shape::Sphere { cx, cy, cz, r: defn.radius.expect("sphere needs a radius") },
        ShapeKind::Capsule => {
            let r = defn.radius.expect("capsule needs a radius");
            let h = defn.height.expect("capsule needs a height");
            if based {
                cy += h / 2.0;
            }
            let half = pymax(h / 2.0 - r, 0.0);
            Shape::Capsule { cx, y0: cy - half, y1: cy + half, cz, r }
        }
        ShapeKind::Box => {
            let [w, h, d] = defn.size.expect("box needs a size");
            if based {
                cy += h / 2.0;
            }
            Shape::Box { cx, cy, cz, hx: w / 2.0, hy: h / 2.0, hz: d / 2.0, s: yaw.sin(), c: yaw.cos() }
        }
    }
}

pub fn centre(shape: &Shape) -> V3 {
    match *shape {
        Shape::Capsule { cx, y0, y1, cz, .. } => [cx, (y0 + y1) / 2.0, cz],
        Shape::Sphere { cx, cy, cz, .. } => [cx, cy, cz],
        Shape::Box { cx, cy, cz, .. } => [cx, cy, cz],
    }
}

// ------------------------------------------------------------------ ray tests

#[allow(clippy::too_many_arguments)]
fn ray_sphere(ox: f64, oy: f64, oz: f64, dx: f64, dy: f64, dz: f64, cx: f64, cy: f64, cz: f64, r: f64) -> Option<f64> {
    let (lx, ly, lz) = (ox - cx, oy - cy, oz - cz);
    let b = lx * dx + ly * dy + lz * dz;
    let c = lx * lx + ly * ly + lz * lz - r * r;
    if c > 0.0 && b > 0.0 {
        return None;
    }
    let disc = b * b - c;
    if disc < 0.0 {
        return None;
    }
    let t = -b - disc.sqrt();
    Some(if t > 0.0 { t } else { 0.0 })
}

/// Distance along the ray (origin o, unit direction d) to the shape, or None.
/// `inflate` grows the shape, which is how a thick ray is tested.
pub fn ray(o: V3, d: V3, shape: &Shape, inflate: f64) -> Option<f64> {
    let [ox, oy, oz] = o;
    let [dx, dy, dz] = d;
    match *shape {
        Shape::Sphere { cx, cy, cz, r } => ray_sphere(ox, oy, oz, dx, dy, dz, cx, cy, cz, r + inflate),
        Shape::Capsule { cx, y0, y1, cz, r } => {
            let r = r + inflate;
            let mut best: Option<f64> = None;
            let (lx, lz) = (ox - cx, oz - cz);
            let a = dx * dx + dz * dz;
            let c = lx * lx + lz * lz - r * r;
            if a > 1e-12 {
                let b = lx * dx + lz * dz;
                let disc = b * b - a * c;
                if disc >= 0.0 {
                    let mut t = (-b - disc.sqrt()) / a;
                    if t < 0.0 && c <= 0.0 {
                        t = 0.0;
                    }
                    let y = oy + t * dy;
                    if t >= 0.0 && y0 <= y && y <= y1 {
                        best = Some(t);
                    }
                }
            } else if c <= 0.0 && y0 <= oy && oy <= y1 {
                best = Some(0.0);
            }
            for y in [y0, y1] {
                if let Some(t) = ray_sphere(ox, oy, oz, dx, dy, dz, cx, y, cz, r) {
                    if best.is_none_or(|b| t < b) {
                        best = Some(t);
                    }
                }
            }
            best
        }
        Shape::Box { .. } => ray_box(o, d, shape, inflate).map(|h| h.0),
    }
}

/// Ray against a box. Returns (distance, world normal) or None.
pub fn ray_box(o: V3, d: V3, shape: &Shape, inflate: f64) -> Option<(f64, V3)> {
    let Shape::Box { cx, cy, cz, hx, hy, hz, s, c } = *shape else {
        panic!("ray_box needs a box");
    };
    let (hx, hy, hz) = (hx + inflate, hy + inflate, hz + inflate);
    let (ddx, ddz) = (o[0] - cx, o[2] - cz);
    let lo = [ddx * c - ddz * s, o[1] - cy, ddx * s + ddz * c];
    let ld = [d[0] * c - d[2] * s, d[1], d[0] * s + d[2] * c];
    let (mut tmin, mut tmax) = (-1e30, 1e30);
    let (mut axis, mut sign) = (1usize, 1.0);
    for (i, h) in [hx, hy, hz].into_iter().enumerate() {
        if ld[i].abs() < 1e-12 {
            if lo[i].abs() > h {
                return None;
            }
            continue;
        }
        let mut t1 = (-h - lo[i]) / ld[i];
        let mut t2 = (h - lo[i]) / ld[i];
        if t1 > t2 {
            std::mem::swap(&mut t1, &mut t2);
        }
        if t1 > tmin {
            tmin = t1;
            axis = i;
            sign = if ld[i] > 0.0 { -1.0 } else { 1.0 };
        }
        if t2 < tmax {
            tmax = t2;
        }
        if tmin > tmax {
            return None;
        }
    }
    if tmax < 0.0 {
        return None;
    }
    if tmin < 0.0 {
        return Some((0.0, [0.0, 1.0, 0.0]));
    }
    let normal = match axis {
        0 => [sign * c, 0.0, -sign * s],
        1 => [0.0, sign, 0.0],
        _ => [sign * s, 0.0, sign * c],
    };
    Some((tmin, normal))
}

// -------------------------------------------------------------- overlap tests

#[allow(clippy::too_many_arguments)]
fn sphere_box(sx: f64, sy: f64, sz: f64, r: f64, b: &Shape) -> bool {
    let Shape::Box { cx, cy, cz, hx, hy, hz, s, c } = *b else { unreachable!() };
    let (ddx, ddz) = (sx - cx, sz - cz);
    let lx = ddx * c - ddz * s;
    let ly = sy - cy;
    let lz = ddx * s + ddz * c;
    let ex = pymax(lx.abs() - hx, 0.0);
    let ey = pymax(ly.abs() - hy, 0.0);
    let ez = pymax(lz.abs() - hz, 0.0);
    ex * ex + ey * ey + ez * ez <= r * r
}

fn capsule_box(cap: &Shape, b: &Shape) -> bool {
    let Shape::Capsule { cx: px, y0, y1, cz: pz, r } = *cap else { unreachable!() };
    let Shape::Box { cx, cy, cz, hx, hy, hz, s, c } = *b else { unreachable!() };
    let (ddx, ddz) = (px - cx, pz - cz);
    let lx = ddx * c - ddz * s;
    let lz = ddx * s + ddz * c;
    let ex = pymax(lx.abs() - hx, 0.0);
    let ez = pymax(lz.abs() - hz, 0.0);
    let ey = pymax(pymax((cy - hy) - y1, y0 - (cy + hy)), 0.0);
    ex * ex + ey * ey + ez * ez <= r * r
}

fn box_box(a: &Shape, b: &Shape) -> bool {
    let Shape::Box { cx: ax, cy: ay, cz: az, hx: ahx, hy: ahy, hz: ahz, s: asn, c: acs } = *a else { unreachable!() };
    let Shape::Box { cx: bx, cy: by, cz: bz, hx: bhx, hy: bhy, hz: bhz, s: bsn, c: bcs } = *b else { unreachable!() };
    if (ay - by).abs() > ahy + bhy {
        return false;
    }
    let (dx, dz) = (bx - ax, bz - az);
    for (lx, lz) in [(acs, -asn), (asn, acs), (bcs, -bsn), (bsn, bcs)] {
        let ra = ahx * (acs * lx - asn * lz).abs() + ahz * (asn * lx + acs * lz).abs();
        let rb = bhx * (bcs * lx - bsn * lz).abs() + bhz * (bsn * lx + bcs * lz).abs();
        if (dx * lx + dz * lz).abs() > ra + rb {
            return false;
        }
    }
    true
}

/// True if two world-space shapes touch.
pub fn overlap(a: &Shape, b: &Shape) -> bool {
    match (*a, *b) {
        (Shape::Sphere { cx: ax, cy: ay, cz: az, r: ar }, Shape::Sphere { cx: bx, cy: by, cz: bz, r: br }) => {
            let (dx, dy, dz) = (ax - bx, ay - by, az - bz);
            let rr = ar + br;
            dx * dx + dy * dy + dz * dz <= rr * rr
        }
        (Shape::Sphere { cx: ax, cy: ay, cz: az, r: ar }, Shape::Capsule { cx, y0, y1, cz, r }) => {
            let yc = if ay < y0 { y0 } else if ay > y1 { y1 } else { ay };
            let (dx, dy, dz) = (ax - cx, ay - yc, az - cz);
            let rr = ar + r;
            dx * dx + dy * dy + dz * dz <= rr * rr
        }
        (Shape::Sphere { cx, cy, cz, r }, Shape::Box { .. }) => sphere_box(cx, cy, cz, r, b),
        (Shape::Capsule { .. }, Shape::Sphere { .. }) => overlap(b, a),
        (Shape::Capsule { cx: ax, y0: ay0, y1: ay1, cz: az, r: ar }, Shape::Capsule { cx: bx, y0: by0, y1: by1, cz: bz, r: br }) => {
            let (dx, dz) = (ax - bx, az - bz);
            let dy = pymax(pymax(ay0 - by1, by0 - ay1), 0.0);
            let rr = ar + br;
            dx * dx + dy * dy + dz * dz <= rr * rr
        }
        (Shape::Capsule { .. }, Shape::Box { .. }) => capsule_box(a, b),
        (Shape::Box { .. }, Shape::Sphere { cx, cy, cz, r }) => sphere_box(cx, cy, cz, r, a),
        (Shape::Box { .. }, Shape::Capsule { .. }) => capsule_box(b, a),
        (Shape::Box { .. }, Shape::Box { .. }) => box_box(a, b),
    }
}
