"""A small software 3D renderer for the debug view.

It draws flat-shaded boxes and prisms with pygame polygons, sorted back to
front. It is deliberately plain: the real presentation layer comes later.
What it shows is the kernel's own shapes (bodies, hit shapes, zones), which is
what you want to see while a framework is being built.
"""
import math

import pygame

NEAR = 0.08
SKY = (146, 178, 214)
GROUND = (84, 92, 88)
GRID = (100, 108, 104)
LIGHT = (0.3287, 0.7983, 0.5032)      # unit vector toward the light
MAX_FACE = 5.0                        # static faces are cut into pieces this big, so sorting holds up
HEX = [(math.cos(i * math.pi / 3 + math.pi / 6), math.sin(i * math.pi / 3 + math.pi / 6)) for i in range(6)]
SQUARE = [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)]


def shade(color, normal, ambient=0.42):
    # half-Lambert: faces turned away from the light still differ from each other
    d = normal[0] * LIGHT[0] + normal[1] * LIGHT[1] + normal[2] * LIGHT[2]
    k = ambient + (1.0 - ambient) * (0.5 + 0.5 * d)
    return (int(color[0] * k), int(color[1] * k), int(color[2] * k))


def box_corners(cx, y0, cz, hx, h, hz, s, c):
    out = []
    for y in (y0, y0 + h):
        for lx, lz in ((-hx, -hz), (hx, -hz), (hx, hz), (-hx, hz)):
            out.append((cx + lx * c + lz * s, y, cz - lx * s + lz * c))
    return out


def box_faces(corners, s, c, with_bottom=False):
    """[(points, normal), ...] for a box given its 8 corners."""
    p = corners
    faces = [((p[4], p[5], p[6], p[7]), (0.0, 1.0, 0.0))]
    if with_bottom:
        faces.append(((p[0], p[3], p[2], p[1]), (0.0, -1.0, 0.0)))
    normals = ((-s, 0.0, -c), (c, 0.0, -s), (s, 0.0, c), (-c, 0.0, s))
    for k in range(4):
        j = (k + 1) % 4
        faces.append(((p[k], p[j], p[j + 4], p[k + 4]), normals[k]))
    return faces


def split_quad(pts, max_size):
    """Cut a quad into a grid of smaller quads."""
    p0, p1, _, p3 = pts
    nu = max(1, int(math.ceil(math.dist(p0, p1) / max_size)))
    nv = max(1, int(math.ceil(math.dist(p0, p3) / max_size)))
    if nu == 1 and nv == 1:
        return [pts]

    def at(u, v):
        return tuple(p0[i] + (p1[i] - p0[i]) * u + (p3[i] - p0[i]) * v for i in range(3))

    out = []
    for iu in range(nu):
        for iv in range(nv):
            u0, u1, v0, v1 = iu / nu, (iu + 1) / nu, iv / nv, (iv + 1) / nv
            out.append((at(u0, v0), at(u1, v0), at(u1, v1), at(u0, v1)))
    return out


class Camera:
    def __init__(self, width, height, fov=90.0):
        self.w, self.h = width, height
        self.pos = (0.0, 2.0, 0.0)
        self.yaw = 0.0
        self.pitch = 0.0
        self.f = (width / 2) / math.tan(math.radians(fov) / 2)
        self.tx = (width / 2) / self.f * 1.01
        self.ty = (height / 2) / self.f * 1.01
        self.update()

    def update(self):
        sy, cy = math.sin(self.yaw), math.cos(self.yaw)
        sp, cp = math.sin(self.pitch), math.cos(self.pitch)
        self.r = (cy, 0.0, -sy)
        self.u = (-sy * sp, cp, -cy * sp)
        self.fwd = (sy * cp, sp, cy * cp)

    def to_cam(self, p):
        dx, dy, dz = p[0] - self.pos[0], p[1] - self.pos[1], p[2] - self.pos[2]
        r, u, f = self.r, self.u, self.fwd
        return (dx * r[0] + dz * r[2], dx * u[0] + dy * u[1] + dz * u[2], dx * f[0] + dy * f[1] + dz * f[2])

    def project(self, p):
        """World point to (screen x, screen y, depth), or None if behind the camera."""
        x, y, z = self.to_cam(p)
        if z < NEAR:
            return None
        return (self.w / 2 + self.f * x / z, self.h / 2 - self.f * y / z, z)

    def screen_ray(self, sx, sy):
        """World direction through a pixel."""
        x = (sx - self.w / 2) / self.f
        y = -(sy - self.h / 2) / self.f
        r, u, f = self.r, self.u, self.fwd
        d = (r[0] * x + u[0] * y + f[0], u[1] * y + f[1], r[2] * x + u[2] * y + f[2])
        n = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
        return (d[0] / n, d[1] / n, d[2] / n)


def _plane_dist(p, bit, tx, ty):
    if bit == 1:
        return p[2] - NEAR
    if bit == 2:
        return p[0] + tx * p[2]
    if bit == 4:
        return tx * p[2] - p[0]
    if bit == 8:
        return p[1] + ty * p[2]
    return ty * p[2] - p[1]


def _clip_poly(pts, bits, tx, ty):
    for bit in (1, 2, 4, 8, 16):
        if not bits & bit:
            continue
        out = []
        prev = pts[-1]
        dprev = _plane_dist(prev, bit, tx, ty)
        for cur in pts:
            dcur = _plane_dist(cur, bit, tx, ty)
            if (dcur >= 0) != (dprev >= 0):
                t = dprev / (dprev - dcur)
                out.append((prev[0] + (cur[0] - prev[0]) * t, prev[1] + (cur[1] - prev[1]) * t,
                            prev[2] + (cur[2] - prev[2]) * t))
            if dcur >= 0:
                out.append(cur)
            prev, dprev = cur, dcur
        pts = out
        if len(pts) < 3:
            return None
    return pts


class Renderer:
    def __init__(self, world, width, height):
        self.cam = Camera(width, height)
        self.items = []
        self.surface = None
        bounds = world.pack.map["bounds"]
        (x0, z0), (x1, z1) = bounds["min"], bounds["max"]
        self.bounds = (x0, z0, x1, z1)
        self.static = []
        for e in world.entities.values():
            if e.kind != "solid":
                continue
            w, h, d = e.body["size"]
            s, c = math.sin(e.yaw), math.cos(e.yaw)
            corners = box_corners(e.pos[0], e.pos[1], e.pos[2], w / 2, h, d / 2, s, c)
            base = tuple(e.color) if e.color else (128, 132, 142)
            for pts, normal in box_faces(corners, s, c, with_bottom=e.pos[1] > 0.01):
                col = shade(base, normal)
                for quad in split_quad(pts, MAX_FACE):
                    cx = sum(p[0] for p in quad) / 4
                    cy = sum(p[1] for p in quad) / 4
                    cz = sum(p[2] for p in quad) / 4
                    self.static.append((cx, cy, cz, normal[0], normal[1], normal[2], quad, col))
        # the floor, cut into tiles so nearby tiles survive clipping cleanly
        self.floor = split_quad(((x0 - 2, 0.0, z0 - 2), (x1 + 2, 0.0, z0 - 2),
                                 (x1 + 2, 0.0, z1 + 2), (x0 - 2, 0.0, z1 + 2)), 12.0)
        self.grid = []
        step = 4.0
        x = math.ceil(x0 / step) * step
        while x <= x1:
            self.grid.append(((x, 0.01, z0), (x, 0.01, z1)))
            x += step
        z = math.ceil(z0 / step) * step
        while z <= z1:
            self.grid.append(((x0, 0.01, z), (x1, 0.01, z)))
            z += step

    # ---------------------------------------------------------- projection
    def _poly(self, pts):
        cam = self.cam
        px, py, pz = cam.pos
        r, u, f = cam.r, cam.u, cam.fwd
        tx, ty = cam.tx, cam.ty
        cpts = []
        any_out, all_out = 0, 31
        for x, y, z in pts:
            dx, dy, dz = x - px, y - py, z - pz
            cx = dx * r[0] + dz * r[2]
            cy = dx * u[0] + dy * u[1] + dz * u[2]
            cz = dx * f[0] + dy * f[1] + dz * f[2]
            code = 0
            if cz < NEAR:
                code = 1
            if cx < -tx * cz:
                code |= 2
            if cx > tx * cz:
                code |= 4
            if cy < -ty * cz:
                code |= 8
            if cy > ty * cz:
                code |= 16
            any_out |= code
            all_out &= code
            cpts.append((cx, cy, cz))
        if all_out:
            return None
        if any_out:
            cpts = _clip_poly(cpts, any_out, tx, ty)
            if cpts is None:
                return None
        k, hw, hh = cam.f, cam.w / 2, cam.h / 2
        return [(hw + k * x / z, hh - k * y / z) for x, y, z in cpts]

    def _segment(self, a, b):
        cam = self.cam
        ca, cb = cam.to_cam(a), cam.to_cam(b)
        t0, t1 = 0.0, 1.0
        for bit in (1, 2, 4, 8, 16):
            da = _plane_dist(ca, bit, cam.tx, cam.ty)
            db = _plane_dist(cb, bit, cam.tx, cam.ty)
            if da < 0 and db < 0:
                return None
            if da < 0:
                t0 = max(t0, da / (da - db))
            elif db < 0:
                t1 = min(t1, da / (da - db))
        if t0 >= t1:
            return None
        k, hw, hh = cam.f, cam.w / 2, cam.h / 2
        out = []
        for t in (t0, t1):
            x = ca[0] + (cb[0] - ca[0]) * t
            y = ca[1] + (cb[1] - ca[1]) * t
            z = max(ca[2] + (cb[2] - ca[2]) * t, NEAR)
            out.append((hw + k * x / z, hh - k * y / z))
        return out

    def _depth(self, p):
        c = self.cam.pos
        return (p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2 + (p[2] - c[2]) ** 2

    # ------------------------------------------------------- adding things
    def begin(self, surface):
        self.surface = surface
        self.items = []
        self.cam.update()

    def poly(self, pts, color, depth_at=None, outline=None):
        sp = self._poly(pts)
        if sp:
            if depth_at is None:
                n = len(pts)
                depth_at = (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n, sum(p[2] for p in pts) / n)
            self.items.append((self._depth(depth_at), 0, sp, color, outline))

    def line(self, a, b, color, width=2, depth_at=None):
        seg = self._segment(a, b)
        if seg:
            mid = depth_at or ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
            self.items.append((self._depth(mid), 1, seg, color, width))

    def loop(self, pts, color, width=2):
        n = len(pts)
        for i in range(n):
            self.line(pts[i], pts[(i + 1) % n], color, width)

    def ring(self, centre, radius, color, width=2, segments=28):
        pts = [(centre[0] + math.cos(i * 2 * math.pi / segments) * radius, centre[1],
                centre[2] + math.sin(i * 2 * math.pi / segments) * radius) for i in range(segments)]
        self.loop(pts, color, width)

    def disc(self, centre, radius, color):
        """A ball drawn as a circle facing the camera."""
        p = self.cam.project(centre)
        if p:
            self.items.append((self._depth(centre), 2, (p[0], p[1]), color, max(2.0, self.cam.f * radius / p[2])))

    def label(self, pos, draw):
        """`draw(surface, x, y, depth)` is called in depth order, so walls cover it."""
        p = self.cam.project(pos)
        if p and -200 < p[0] < self.cam.w + 200 and -100 < p[1] < self.cam.h + 100:
            self.items.append((self._depth(pos), 3, p, draw, None))

    def box(self, cx, y0, cz, hx, h, hz, yaw, color, outline=None):
        s, c = math.sin(yaw), math.cos(yaw)
        corners = box_corners(cx, y0, cz, hx, h, hz, s, c)
        cam = self.cam.pos
        for pts, normal in box_faces(corners, s, c, with_bottom=True):
            mx = (pts[0][0] + pts[2][0]) / 2
            my = (pts[0][1] + pts[2][1]) / 2
            mz = (pts[0][2] + pts[2][2]) / 2
            if normal[0] * (cam[0] - mx) + normal[1] * (cam[1] - my) + normal[2] * (cam[2] - mz) <= 0:
                continue
            self.poly(pts, shade(color, normal), (mx, my, mz), outline)

    def box_outline(self, cx, y0, cz, hx, h, hz, yaw, color, width=2, hatch=False):
        s, c = math.sin(yaw), math.cos(yaw)
        p = box_corners(cx, y0, cz, hx, h, hz, s, c)
        self.loop(p[:4], color, width)
        self.loop(p[4:], color, width)
        for k in range(4):
            self.line(p[k], p[k + 4], color, width)
        if hatch:                       # a cross on the two big faces, so a panel reads as a surface
            self.line(p[0], p[5], color, 1)
            self.line(p[1], p[4], color, 1)

    def prism(self, x, y0, z, radius, height, yaw, color, sides=HEX, outline=None):
        s, c = math.sin(yaw), math.cos(yaw)
        ring = [(x + (px * c + pz * s) * radius, z + (-px * s + pz * c) * radius) for px, pz in sides]
        y1 = y0 + height
        cam = self.cam.pos
        centre = (x, y0 + height / 2, z)
        n = len(ring)
        for i in range(n):
            ax, az = ring[i]
            bx, bz = ring[(i + 1) % n]
            nx, nz = (ax + bx) / 2 - x, (az + bz) / 2 - z
            if nx * (cam[0] - ax) + nz * (cam[2] - az) <= 0:
                continue
            ln = math.hypot(nx, nz) or 1.0
            self.poly(((ax, y0, az), (bx, y0, bz), (bx, y1, bz), (ax, y1, az)),
                      shade(color, (nx / ln, 0.0, nz / ln)), centre, outline)
        if cam[1] > y1:
            self.poly([(px, y1, pz) for px, pz in ring], shade(color, (0.0, 1.0, 0.0)),
                      (x, y1, z), outline)

    # ------------------------------------------------------------ drawing
    def draw_world(self):
        """Sky, floor, grid and the static solids."""
        surface = self.surface
        surface.fill(SKY)
        for quad in self.floor:
            sp = self._poly(quad)
            if sp:
                pygame.draw.polygon(surface, GROUND, sp)
        for a, b in self.grid:
            seg = self._segment(a, b)
            if seg:
                pygame.draw.line(surface, GRID, seg[0], seg[1], 1)
        cx, cy, cz = self.cam.pos
        items = self.items
        for fx, fy, fz, nx, ny, nz, quad, col in self.static:
            dx, dy, dz = cx - fx, cy - fy, cz - fz
            if nx * dx + ny * dy + nz * dz <= 0:
                continue
            sp = self._poly(quad)
            if sp:
                items.append((dx * dx + dy * dy + dz * dz, 0, sp, col, None))

    def flush(self):
        surface = self.surface
        self.items.sort(key=lambda it: -it[0])
        for depth, kind, shape, color, extra in self.items:
            if kind == 0:
                pygame.draw.polygon(surface, color, shape)
                if extra:
                    pygame.draw.polygon(surface, extra, shape, 1)
            elif kind == 1:
                pygame.draw.line(surface, color, shape[0], shape[1], extra)
            elif kind == 2:
                pygame.draw.circle(surface, color, (int(shape[0]), int(shape[1])), int(extra))
            elif kind == 4:                     # a baked model: triangles already sorted far to near
                polygon = pygame.draw.polygon
                for tri, col in zip(shape, color):
                    polygon(surface, col, tri)
            else:
                color(surface, shape[0], shape[1], shape[2])
        self.items = []
