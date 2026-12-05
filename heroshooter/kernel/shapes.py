"""World-space shapes and the tests between them.

The kernel knows three solid shapes plus the ray:
  ('sphere',  cx, cy, cz, r)
  ('capsule', cx, y0, y1, cz, r)       upright; y0..y1 is the inner segment
  ('box',     cx, cy, cz, hx, hy, hz, sin_yaw, cos_yaw)   upright, yaw only
Shapes are plain tuples so they are cheap to build every tick.
"""
import math

from .vec import local_to_world


def make(defn, pos, yaw, at=None, based=False):
    """Build a world-space shape from its definition.

    at     offset of the shape's centre from pos, in the entity's local frame
    based  True if the shape stands on pos (pos is the centre of its base)
    """
    kind = defn["shape"]
    if at is not None:
        cx, cy, cz = local_to_world(pos, yaw, at)
    else:
        cx, cy, cz = pos
    if kind == "sphere":
        return ("sphere", cx, cy, cz, defn["radius"])
    if kind == "capsule":
        r, h = defn["radius"], defn["height"]
        if based:
            cy += h / 2
        half = max(h / 2 - r, 0.0)
        return ("capsule", cx, cy - half, cy + half, cz, r)
    if kind == "box":
        w, h, d = defn["size"]
        if based:
            cy += h / 2
        return ("box", cx, cy, cz, w / 2, h / 2, d / 2, math.sin(yaw), math.cos(yaw))
    raise ValueError(f"unknown shape {kind!r}")


def centre(shape):
    kind = shape[0]
    if kind == "capsule":
        return (shape[1], (shape[2] + shape[3]) / 2, shape[4])
    return (shape[1], shape[2], shape[3])


# ------------------------------------------------------------------ ray tests

def _ray_sphere(ox, oy, oz, dx, dy, dz, cx, cy, cz, r):
    lx, ly, lz = ox - cx, oy - cy, oz - cz
    b = lx * dx + ly * dy + lz * dz
    c = lx * lx + ly * ly + lz * lz - r * r
    if c > 0 and b > 0:
        return None
    disc = b * b - c
    if disc < 0:
        return None
    t = -b - math.sqrt(disc)
    return t if t > 0 else 0.0


def ray(o, d, shape, inflate=0.0):
    """Distance along the ray (origin o, unit direction d) to the shape, or None.

    inflate grows the shape, which is how a thick ray is tested.
    """
    ox, oy, oz = o
    dx, dy, dz = d
    kind = shape[0]
    if kind == "sphere":
        return _ray_sphere(ox, oy, oz, dx, dy, dz, shape[1], shape[2], shape[3], shape[4] + inflate)
    if kind == "capsule":
        _, cx, y0, y1, cz, r = shape
        r += inflate
        best = None
        lx, lz = ox - cx, oz - cz
        a = dx * dx + dz * dz
        c = lx * lx + lz * lz - r * r
        if a > 1e-12:
            b = lx * dx + lz * dz
            disc = b * b - a * c
            if disc >= 0:
                t = (-b - math.sqrt(disc)) / a
                if t < 0 and c <= 0:
                    t = 0.0
                if t >= 0 and y0 <= oy + t * dy <= y1:
                    best = t
        elif c <= 0 and y0 <= oy <= y1:
            best = 0.0
        for y in (y0, y1):
            t = _ray_sphere(ox, oy, oz, dx, dy, dz, cx, y, cz, r)
            if t is not None and (best is None or t < best):
                best = t
        return best
    if kind == "box":
        hit = ray_box(o, d, shape, inflate)
        return hit[0] if hit else None
    raise ValueError(kind)


def ray_box(o, d, shape, inflate=0.0):
    """Ray against a box. Returns (distance, world normal) or None."""
    _, cx, cy, cz, hx, hy, hz, s, c = shape
    hx += inflate
    hy += inflate
    hz += inflate
    ddx, ddz = o[0] - cx, o[2] - cz
    lo = (ddx * c - ddz * s, o[1] - cy, ddx * s + ddz * c)
    ld = (d[0] * c - d[2] * s, d[1], d[0] * s + d[2] * c)
    tmin, tmax = -1e30, 1e30
    axis, sign = 1, 1.0
    for i, h in enumerate((hx, hy, hz)):
        if abs(ld[i]) < 1e-12:
            if abs(lo[i]) > h:
                return None
            continue
        t1 = (-h - lo[i]) / ld[i]
        t2 = (h - lo[i]) / ld[i]
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
            axis = i
            sign = -1.0 if ld[i] > 0 else 1.0
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None
    if tmax < 0:
        return None
    if tmin < 0:
        return (0.0, (0.0, 1.0, 0.0))
    if axis == 0:
        normal = (sign * c, 0.0, -sign * s)
    elif axis == 1:
        normal = (0.0, sign, 0.0)
    else:
        normal = (sign * s, 0.0, sign * c)
    return (tmin, normal)


# -------------------------------------------------------------- overlap tests

def _sphere_box(sx, sy, sz, r, box):
    _, cx, cy, cz, hx, hy, hz, s, c = box
    ddx, ddz = sx - cx, sz - cz
    lx = ddx * c - ddz * s
    ly = sy - cy
    lz = ddx * s + ddz * c
    ex = max(abs(lx) - hx, 0.0)
    ey = max(abs(ly) - hy, 0.0)
    ez = max(abs(lz) - hz, 0.0)
    return ex * ex + ey * ey + ez * ez <= r * r


def _capsule_box(cap, box):
    _, px, y0, y1, pz, r = cap
    _, cx, cy, cz, hx, hy, hz, s, c = box
    ddx, ddz = px - cx, pz - cz
    lx = ddx * c - ddz * s
    lz = ddx * s + ddz * c
    ex = max(abs(lx) - hx, 0.0)
    ez = max(abs(lz) - hz, 0.0)
    ey = max((cy - hy) - y1, y0 - (cy + hy), 0.0)
    return ex * ex + ey * ey + ez * ez <= r * r


def _box_box(a, b):
    _, ax, ay, az, ahx, ahy, ahz, asn, acs = a
    _, bx, by, bz, bhx, bhy, bhz, bsn, bcs = b
    if abs(ay - by) > ahy + bhy:
        return False
    dx, dz = bx - ax, bz - az
    axes = ((acs, -asn), (asn, acs), (bcs, -bsn), (bsn, bcs))
    for lx, lz in axes:
        ra = ahx * abs(acs * lx - asn * lz) + ahz * abs(asn * lx + acs * lz)
        rb = bhx * abs(bcs * lx - bsn * lz) + bhz * abs(bsn * lx + bcs * lz)
        if abs(dx * lx + dz * lz) > ra + rb:
            return False
    return True


def overlap(a, b):
    """True if two world-space shapes touch."""
    ka, kb = a[0], b[0]
    if ka == "sphere":
        if kb == "sphere":
            dx, dy, dz = a[1] - b[1], a[2] - b[2], a[3] - b[3]
            rr = a[4] + b[4]
            return dx * dx + dy * dy + dz * dz <= rr * rr
        if kb == "capsule":
            _, cx, y0, y1, cz, r = b
            yc = y0 if a[2] < y0 else y1 if a[2] > y1 else a[2]
            dx, dy, dz = a[1] - cx, a[2] - yc, a[3] - cz
            rr = a[4] + r
            return dx * dx + dy * dy + dz * dz <= rr * rr
        return _sphere_box(a[1], a[2], a[3], a[4], b)
    if ka == "capsule":
        if kb == "sphere":
            return overlap(b, a)
        if kb == "capsule":
            dx, dz = a[1] - b[1], a[4] - b[4]
            dy = max(a[2] - b[3], b[2] - a[3], 0.0)
            rr = a[5] + b[5]
            return dx * dx + dy * dy + dz * dz <= rr * rr
        return _capsule_box(a, b)
    # ka == "box"
    if kb == "sphere":
        return _sphere_box(b[1], b[2], b[3], b[4], a)
    if kb == "capsule":
        return _capsule_box(b, a)
    return _box_box(a, b)
