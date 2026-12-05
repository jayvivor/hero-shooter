"""A coarse walkability grid and A* over it, for bots.

Built once from the map's solids. Anything taller than a step blocks its
cells, so bots stay on the ground floor; platforms are for humans.
"""
import heapq
import math

from ..kernel.physics import _gap2

SQRT2 = math.sqrt(2.0)


class NavGrid:
    def __init__(self, world, cell=1.0, agent_radius=0.5, step_height=0.4):
        bounds = world.pack.map["bounds"]
        self.x0, self.z0 = bounds["min"]
        x1, z1 = bounds["max"]
        self.cell = cell
        self.w = max(1, int(math.ceil((x1 - self.x0) / cell)))
        self.h = max(1, int(math.ceil((z1 - self.z0) / cell)))
        self.blocked = [bytearray(self.w) for _ in range(self.h)]
        reach = agent_radius + cell * 0.35
        static = {e.id for e in world.entities.values() if e.kind == "solid"}
        for s in world.solids:
            if s.eid not in static or s.y1 <= step_height or s.y0 >= 1.8:
                continue
            pad = s.br + reach + cell
            ix0, iz0 = self.cell_of(s.cx - pad, s.cz - pad)
            ix1, iz1 = self.cell_of(s.cx + pad, s.cz + pad)
            for iz in range(iz0, iz1 + 1):
                for ix in range(ix0, ix1 + 1):
                    x, z = self.centre(ix, iz)
                    if _gap2(s, x, z) < reach * reach:
                        self.blocked[iz][ix] = 1

    def cell_of(self, x, z):
        ix = int((x - self.x0) / self.cell)
        iz = int((z - self.z0) / self.cell)
        return (min(max(ix, 0), self.w - 1), min(max(iz, 0), self.h - 1))

    def centre(self, ix, iz):
        return (self.x0 + (ix + 0.5) * self.cell, self.z0 + (iz + 0.5) * self.cell)

    def free(self, ix, iz):
        return 0 <= ix < self.w and 0 <= iz < self.h and not self.blocked[iz][ix]

    def nearest_free(self, ix, iz):
        if self.free(ix, iz):
            return (ix, iz)
        for ring in range(1, 6):
            best = None
            for dz in range(-ring, ring + 1):
                for dx in range(-ring, ring + 1):
                    if max(abs(dx), abs(dz)) == ring and self.free(ix + dx, iz + dz):
                        d = dx * dx + dz * dz
                        if best is None or d < best[0]:
                            best = (d, ix + dx, iz + dz)
            if best:
                return (best[1], best[2])
        return None

    def clear_line(self, a, b):
        """True if a straight walk from a to b (x, z pairs) crosses only free cells."""
        dx, dz = b[0] - a[0], b[1] - a[1]
        n = max(1, int(math.hypot(dx, dz) / (self.cell * 0.5)))
        for i in range(n + 1):
            t = i / n
            if not self.free(*self.cell_of(a[0] + dx * t, a[1] + dz * t)):
                return False
        return True

    def path(self, start, goal, limit=3000):
        """Waypoints (x, z) from start to goal, or [] if there is no way."""
        s = self.nearest_free(*self.cell_of(*start))
        g = self.nearest_free(*self.cell_of(*goal))
        if s is None or g is None:
            return []
        if s == g:
            return [goal]
        open_heap = [(0.0, 0, s)]
        came = {s: None}
        cost = {s: 0.0}
        counter = 0
        while open_heap and limit > 0:
            limit -= 1
            _, _, cur = heapq.heappop(open_heap)
            if cur == g:
                break
            cx, cz = cur
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                nx, nz = cx + dx, cz + dz
                if not self.free(nx, nz):
                    continue
                if dx and dz and not (self.free(cx + dx, cz) and self.free(cx, cz + dz)):
                    continue                 # no cutting corners
                new = cost[cur] + (SQRT2 if dx and dz else 1.0)
                node = (nx, nz)
                if node not in cost or new < cost[node]:
                    cost[node] = new
                    came[node] = cur
                    ax, az = abs(g[0] - nx), abs(g[1] - nz)
                    counter += 1
                    heapq.heappush(open_heap, (new + max(ax, az) + (SQRT2 - 1) * min(ax, az), counter, node))
        if g not in came:
            return []
        cells = []
        node = g
        while node is not None:
            cells.append(node)
            node = came[node]
        cells.reverse()
        points = [self.centre(ix, iz) for ix, iz in cells[1:]]
        points[-1] = (goal[0], goal[1]) if self.free(*self.cell_of(*goal)) else points[-1]
        return points
