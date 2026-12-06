"""Movement against solids.

Version 1 scope: upright bodies moving against upright boxes (any yaw) and the
ground plane at y = 0. No tumbling objects, no mesh collision, no moving
platforms.
"""
import math

STEP = 0.25   # longest horizontal move resolved in one go, in metres


class Solid:
    """A solid entity's box, precomputed for fast collision tests."""

    __slots__ = ("eid", "team", "solid_to", "cx", "cy", "cz", "hx", "hy", "hz",
                 "s", "c", "y0", "y1", "br", "bound", "shape")

    def __init__(self, e):
        w, h, d = e.body["size"]
        self.eid = e.id
        self.team = e.team
        self.solid_to = e.solid_to
        self.cx, self.cz = e.pos[0], e.pos[2]
        self.y0, self.y1 = e.pos[1], e.pos[1] + h
        self.cy = e.pos[1] + h / 2
        self.hx, self.hy, self.hz = w / 2, h / 2, d / 2
        self.s, self.c = math.sin(e.yaw), math.cos(e.yaw)
        self.br = math.hypot(self.hx, self.hz)
        self.bound = math.sqrt(self.hx ** 2 + self.hy ** 2 + self.hz ** 2)
        self.shape = ("box", self.cx, self.cy, self.cz, self.hx, self.hy, self.hz, self.s, self.c)


def _applies(solid, team):
    """Does a team-filtered solid block a body of this team?"""
    if team is None or solid.team is None:
        return True
    side = "allies" if team == solid.team else "enemies"
    return side in solid.solid_to


def _gap2(s, x, z):
    """Squared horizontal distance from point (x, z) to a solid's footprint."""
    ddx, ddz = x - s.cx, z - s.cz
    lx = ddx * s.c - ddz * s.s
    lz = ddx * s.s + ddz * s.c
    ex = max(abs(lx) - s.hx, 0.0)
    ez = max(abs(lz) - s.hz, 0.0)
    return ex * ex + ez * ez


def collide_move(world, e, dx, dy, dz, r, h, step_height):
    """Move an upright body (radius r, height h, feet at e.pos) and resolve
    collisions with solids. Returns (grounded, wall_normal, hit_ceiling)."""
    x, y, z = e.pos
    solids = world.solids
    team = e.team
    n = max(1, int(math.hypot(dx, dz) / STEP) + 1, int(abs(dy) / 0.4) + 1)
    sx, sy, sz = dx / n, dy / n, dz / n
    grounded = False
    wall = None
    ceiling = False
    can_step = e.grounded
    r2 = r * r
    for _ in range(n):
        # ---- sideways: move, then push out of anything we now overlap
        x += sx
        z += sz
        for _attempt in range(4):
            pushed = False
            for s in solids:
                if s.y1 <= y + 1e-3 or s.y0 >= y + h - 1e-3:
                    continue
                ddx, ddz = x - s.cx, z - s.cz
                reach = s.br + r
                if ddx > reach or ddx < -reach or ddz > reach or ddz < -reach:
                    continue
                if s.solid_to is not None and not _applies(s, team):
                    continue
                lx = ddx * s.c - ddz * s.s
                lz = ddx * s.s + ddz * s.c
                qx = -s.hx if lx < -s.hx else s.hx if lx > s.hx else lx
                qz = -s.hz if lz < -s.hz else s.hz if lz > s.hz else lz
                ex, ez = lx - qx, lz - qz
                d2 = ex * ex + ez * ez
                if d2 >= r2:
                    continue
                if (can_step or grounded) and s.y1 - y <= step_height:
                    y = s.y1                      # low enough to step onto
                    grounded = True
                    continue
                if d2 > 1e-12:
                    dist = math.sqrt(d2)
                    nx, nz, pen = ex / dist, ez / dist, r - dist
                else:                             # centre is inside the footprint
                    px, pz = s.hx - abs(lx), s.hz - abs(lz)
                    if px < pz:
                        nx, nz, pen = (1.0 if lx >= 0 else -1.0), 0.0, px + r
                    else:
                        nx, nz, pen = 0.0, (1.0 if lz >= 0 else -1.0), pz + r
                lx += nx * (pen + 1e-4)
                lz += nz * (pen + 1e-4)
                x = s.cx + lx * s.c + lz * s.s
                z = s.cz - lx * s.s + lz * s.c
                wall = (nx * s.c + nz * s.s, 0.0, -nx * s.s + nz * s.c)
                pushed = True
            if not pushed:
                break
        # ---- up and down
        old_y = y
        y += sy
        if sy <= 0:
            support = 0.0 if y <= 0.0 else None
            for s in solids:
                top = s.y1
                if top > old_y + 1e-3 or top < y:
                    continue
                if s.solid_to is not None and not _applies(s, team):
                    continue
                if _gap2(s, x, z) < r2 and (support is None or top > support):
                    support = top
            if support is not None:
                y = support
                grounded = True
        else:
            for s in solids:
                bottom = s.y0
                if bottom < old_y + h - 1e-3 or bottom > y + h:
                    continue
                if s.solid_to is not None and not _applies(s, team):
                    continue
                if _gap2(s, x, z) < r2:
                    y = bottom - h
                    ceiling = True
    e.pos = (x, y, z)
    return grounded, wall, ceiling


def integrate_ballistic(world, e, dt):
    """Apply gravity and drag to a ballistic entity. Returns this tick's move."""
    vx, vy, vz = e.vel
    vy -= world.gravity * e.gravity_scale * dt
    if e.drag:
        k = max(0.0, 1.0 - e.drag * dt)
        vx, vy, vz = vx * k, vy * k, vz * k
    e.vel = (vx, vy, vz)
    return (vx * dt, vy * dt, vz * dt)


def reflect(vel, normal, bounce):
    """Velocity after bouncing off a surface."""
    vn = vel[0] * normal[0] + vel[1] * normal[1] + vel[2] * normal[2]
    tx, ty, tz = vel[0] - normal[0] * vn, vel[1] - normal[1] * vn, vel[2] - normal[2] * vn
    k = -vn * bounce
    return (tx * 0.85 + normal[0] * k, ty * 0.85 + normal[1] * k, tz * 0.85 + normal[2] * k)
