//! Small 3D vector helpers. Vectors are `[x, y, z]`.
//!
//! Axes: x = right, y = up, z = forward. Yaw turns around y; yaw 0 faces +z
//! and positive yaw turns toward +x. Pitch is positive when looking up.
//!
//! `pymin`, `pymax` and `pymod` behave exactly as Python's `min`, `max` and
//! `%` do on floats, so results match the prototype to the last bit.
pub type V3 = [f64; 3];

pub const PI: f64 = std::f64::consts::PI;

#[inline]
pub fn pymax(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

#[inline]
pub fn pymin(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

/// Python's float `%`: the result takes the sign of the divisor.
#[inline]
pub fn pymod(x: f64, y: f64) -> f64 {
    let mut m = x % y;
    if m != 0.0 {
        if (y < 0.0) != (m < 0.0) {
            m += y;
        }
    } else {
        m = 0.0f64.copysign(y);
    }
    m
}

#[inline]
pub fn radians(deg: f64) -> f64 {
    deg * (PI / 180.0)
}

#[inline]
pub fn add(a: V3, b: V3) -> V3 {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

#[inline]
pub fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

#[inline]
pub fn scale(a: V3, s: f64) -> V3 {
    [a[0] * s, a[1] * s, a[2] * s]
}

#[inline]
pub fn length(a: V3) -> f64 {
    (a[0] * a[0] + a[1] * a[1] + a[2] * a[2]).sqrt()
}

#[inline]
pub fn dist(a: V3, b: V3) -> f64 {
    let (dx, dy, dz) = (a[0] - b[0], a[1] - b[1], a[2] - b[2]);
    (dx * dx + dy * dy + dz * dz).sqrt()
}

#[inline]
pub fn dist_xz(a: V3, b: V3) -> f64 {
    hypot(a[0] - b[0], a[2] - b[2])
}

#[inline]
pub fn norm(a: V3) -> V3 {
    let n = length(a);
    if n < 1e-9 {
        return [0.0, 0.0, 0.0];
    }
    [a[0] / n, a[1] / n, a[2] / n]
}

#[inline]
pub fn forward(yaw: f64, pitch: f64) -> V3 {
    let cp = pitch.cos();
    [yaw.sin() * cp, pitch.sin(), yaw.cos() * cp]
}

/// Turn an offset (x right, y up, z forward) into a world position.
#[inline]
pub fn local_to_world(pos: V3, yaw: f64, off: V3) -> V3 {
    let (s, c) = (yaw.sin(), yaw.cos());
    [pos[0] + off[0] * c + off[2] * s, pos[1] + off[1], pos[2] - off[0] * s + off[2] * c]
}

/// Yaw and pitch that look from point a toward point b.
#[inline]
pub fn yaw_pitch_to(a: V3, b: V3) -> (f64, f64) {
    let (dx, dy, dz) = (b[0] - a[0], b[1] - a[1], b[2] - a[2]);
    (dx.atan2(dz), dy.atan2(hypot(dx, dz)))
}

/// Smallest signed difference a - b, wrapped to [-pi, pi].
#[inline]
pub fn angle_diff(a: f64, b: f64) -> f64 {
    pymod(a - b + PI, 2.0 * PI) - PI
}

#[inline]
pub fn clamp(v: f64, lo: f64, hi: f64) -> f64 {
    if v < lo { lo } else if v > hi { hi } else { v }
}

/// Python's `math.hypot(a, b)`, step for step (CPython's `vector_norm`).
/// It is not always bit-identical to the C library's `hypot`, and positions
/// feed back into themselves every tick, so the kernel uses the same recipe.
pub fn hypot(a: f64, b: f64) -> f64 {
    let (a, b) = (a.abs(), b.abs());
    let max = if b > a { b } else { a };
    if max.is_infinite() {
        return max;
    }
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    if max == 0.0 {
        return max;
    }
    let max_e = frexp_exponent(max);
    if max_e < -1023 {
        return f64::MIN_POSITIVE * hypot(a / f64::MIN_POSITIVE, b / f64::MIN_POSITIVE);
    }
    let scale = ldexp1(-max_e);
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for v in [a, b] {
        let x = v * scale;
        let hi = x * x;
        let lo = x.mul_add(x, -hi);
        let s = csum + hi;
        let slo = (csum - s) + hi;
        csum = s;
        frac1 += lo;
        frac2 += slo;
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let hi = -h * h;
    let lo = (-h).mul_add(h, -hi);
    let s = csum + hi;
    let slo = (csum - s) + hi;
    csum = s;
    frac1 += lo;
    frac2 += slo;
    let x = csum - 1.0 + (frac1 + frac2);
    h += x / (2.0 * h);
    h / scale
}

/// The exponent `frexp` reports: x = m * 2^e with 0.5 <= m < 1.
fn frexp_exponent(x: f64) -> i32 {
    let bits = x.to_bits();
    let exp = ((bits >> 52) & 0x7FF) as i32;
    if exp == 0 {
        // subnormal: scale up first
        let y = x * (1u64 << 54) as f64;
        (((y.to_bits() >> 52) & 0x7FF) as i32) - 1022 - 54
    } else {
        exp - 1022
    }
}

/// 2^e as a float.
fn ldexp1(e: i32) -> f64 {
    if (-1022..=1023).contains(&e) {
        f64::from_bits(((e + 1023) as u64) << 52)
    } else {
        2.0f64.powi(e)
    }
}

extern "C" {
    fn pow(x: f64, y: f64) -> f64;
}

/// Python's `x ** 2` on a float: the C library's `pow`, not a multiplication.
pub fn squared(x: f64) -> f64 {
    unsafe { pow(x, std::hint::black_box(2.0)) }
}
