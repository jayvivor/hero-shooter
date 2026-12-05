"""Drawing baked character models in the debug view. Needs numpy.

A baked model (see bake.py) holds three levels of detail and the animation
clips a hero uses, already turned into bone matrices. Each frame the view
picks a clip and a time, bends the mesh with numpy, and hands pygame a list
of flat-coloured triangles, far ones first.
"""
import math

import numpy as np

from .render3d import LIGHT, NEAR

LIGHT_V = np.array(LIGHT, dtype=np.float32)
LOD_NEAR = 6.0        # metres: full detail inside this distance
LOD_FAR = 16.0        # metres: lowest detail beyond this distance


class BakedModel:
    def __init__(self, path):
        d = np.load(path)
        self.lods = []
        i = 0
        while f"v{i}" in d:
            self.lods.append((d[f"v{i}"], d[f"j{i}"].astype(np.intp), d[f"w{i}"],
                              d[f"f{i}"].astype(np.intp), d[f"c{i}"].astype(np.float32)))
            i += 1
        names = [str(n) for n in d["clip_names"]]
        self.clips = {name: (d[f"clip{k}"], float(d[f"dur{k}"])) for k, name in enumerate(names)}
        self.joints = [str(n) for n in d["joint_names"]]
        self.height, self.top, self.head_y, self.head_r = (float(x) for x in d["meta"])
        self.rest = np.tile(np.eye(4, dtype=np.float32)[:3], (len(self.joints), 1, 1))

    def pose(self, clip, t, loop=True):
        """Bone matrices [J, 3, 4] for a clip at time t."""
        entry = self.clips.get(clip)
        if entry is None:
            return self.rest
        frames, duration = entry
        if duration <= 0:
            return frames[0]
        t = t % duration if loop else min(max(t, 0.0), duration)
        return frames[int(round(t / duration * (len(frames) - 1)))]

    def duration(self, clip):
        entry = self.clips.get(clip)
        return entry[1] if entry else 0.0


def pick_lod(model, distance):
    if distance < LOD_NEAR:
        return 0
    return 1 if distance < LOD_FAR else min(2, len(model.lods) - 1)


def add_model(renderer, model, skin, pos, yaw, scale, lod):
    """Queue a posed model for drawing. Returns the triangle count drawn."""
    cam = renderer.cam
    centre = (pos[0], pos[1] + model.height * scale * 0.5, pos[2])
    cx, cy, cz = cam.to_cam(centre)
    reach = model.top * scale
    if cz < -reach or abs(cx) > cam.tx * max(cz, 0.0) + reach * 2 or abs(cy) > cam.ty * max(cz, 0.0) + reach * 2:
        return 0                                    # nowhere near the screen
    v, j, w, f, base = model.lods[lod]
    blended = np.einsum("vk,vkij->vij", w, skin[j])
    p = np.einsum("vij,vj->vi", blended[:, :, :3], v) + blended[:, :, 3]
    s, c = math.sin(yaw), math.cos(yaw)
    world = np.empty_like(p)
    world[:, 0] = pos[0] + (p[:, 0] * c + p[:, 2] * s) * scale
    world[:, 1] = pos[1] + p[:, 1] * scale
    world[:, 2] = pos[2] + (p[:, 2] * c - p[:, 0] * s) * scale
    eye = np.array(cam.pos, dtype=np.float32)
    a = world[f[:, 0]]
    n = np.cross(world[f[:, 1]] - a, world[f[:, 2]] - a)
    d = world - eye
    depth = d @ np.array(cam.fwd, dtype=np.float32)
    front = depth > NEAR
    visible = (np.einsum("ij,ij->i", n, eye - a) > 0) & front[f[:, 0]] & front[f[:, 1]] & front[f[:, 2]]
    idx = np.nonzero(visible)[0]
    if len(idx) == 0:
        return 0
    order = idx[np.argsort(-depth[f[idx]].sum(axis=1))]
    inv = cam.f / np.maximum(depth, NEAR)
    scr = np.empty((len(world), 2), dtype=np.float32)
    scr[:, 0] = cam.w / 2 + (d @ np.array(cam.r, dtype=np.float32)) * inv
    scr[:, 1] = cam.h / 2 - (d @ np.array(cam.u, dtype=np.float32)) * inv
    nn = n[order]
    nn /= np.linalg.norm(nn, axis=1, keepdims=True) + 1e-12
    shade = 0.42 + 0.58 * (0.5 + 0.5 * (nn @ LIGHT_V))
    colors = (base[order] * shade[:, None]).astype(np.uint8)
    renderer.items.append((renderer._depth(centre), 4, scr[f[order]].tolist(), colors.tolist(), None))
    return len(order)
