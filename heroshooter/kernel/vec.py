"""Small 3D vector helpers. Vectors are plain tuples (x, y, z).

Axes: x = right, y = up, z = forward. Yaw turns around y; yaw 0 faces +z and
positive yaw turns toward +x. Pitch is positive when looking up.
"""
import math


def add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def length(a):
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def dist(a, b):
    dx, dy, dz = a[0] - b[0], a[1] - b[1], a[2] - b[2]
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def dist_xz(a, b):
    return math.hypot(a[0] - b[0], a[2] - b[2])


def norm(a):
    n = length(a)
    if n < 1e-9:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def forward(yaw, pitch=0.0):
    cp = math.cos(pitch)
    return (math.sin(yaw) * cp, math.sin(pitch), math.cos(yaw) * cp)


def right(yaw):
    return (math.cos(yaw), 0.0, -math.sin(yaw))


def local_to_world(pos, yaw, off):
    """Turn an offset (x right, y up, z forward) into a world position."""
    s, c = math.sin(yaw), math.cos(yaw)
    return (pos[0] + off[0] * c + off[2] * s,
            pos[1] + off[1],
            pos[2] - off[0] * s + off[2] * c)


def yaw_pitch_to(a, b):
    """Yaw and pitch that look from point a toward point b."""
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    return math.atan2(dx, dz), math.atan2(dy, math.hypot(dx, dz))


def angle_diff(a, b):
    """Smallest signed difference a - b, wrapped to [-pi, pi]."""
    d = (a - b + math.pi) % (2 * math.pi) - math.pi
    return d


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v
