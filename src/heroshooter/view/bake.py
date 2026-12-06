"""Bake a hero's glTF model into the small file the debug view draws from.

The debug view draws on the CPU, so it cannot push a 6,000-triangle character
around directly. Baking does the heavy work once:
  - keeps the body plus the optional parts and held props the hero file names
  - samples each face's colour from the texture (flat colours, no textures)
  - cuts the mesh down to three levels of detail
  - samples the animation clips the hero uses into ready-made bone matrices
The glTF file stays the source of truth; the baked file is a cache for this
view only. Run `python -m heroshooter bake` after changing a model block.

Needs numpy and pygame. Mesh reduction needs `pip install fast-simplification`;
without it the full mesh is kept at every level, which is slow.
"""
import colorsys
import io
from pathlib import Path

import numpy as np

from .gltf import Gltf

LODS = (1400, 600, 240)        # target triangle counts
FPS = 20.0
MIRROR = np.diag([-1.0, 1.0, 1.0, 1.0])     # glTF is right-handed; the kernel is left-handed


def _texture(g, index, cache):
    if index not in cache:
        import pygame
        surface = pygame.image.load(io.BytesIO(g.image_bytes(index)), "texture.png")
        cache[index] = pygame.surfarray.array3d(surface)      # [width, height, 3]
    return cache[index]


def _face_colors(g, mesh, cache):
    faces = mesh["faces"]
    if mesh["image"] is None or mesh["uvs"] is None:
        return np.tile(np.array(mesh["color"], dtype=np.uint8), (len(faces), 1))
    tex = _texture(g, mesh["image"], cache)
    uv = mesh["uvs"][faces].mean(axis=1) % 1.0
    px = np.clip((uv[:, 0] * tex.shape[0]).astype(int), 0, tex.shape[0] - 1)
    py = np.clip((uv[:, 1] * tex.shape[1]).astype(int), 0, tex.shape[1] - 1)
    return tex[px, py].astype(np.uint8)


def _apply(m, pts):
    return pts @ m[:3, :3].T + m[:3, 3]


def _tint(colors, rules):
    """Recolour by hue. Each rule: {hue: 220, to: 0, width: 40} turns colours
    whose hue is within `width` degrees of `hue` to the hue `to`. Optional
    `saturation` and `value` multiply those channels."""
    if not rules:
        return colors
    out = colors.copy()
    unique, inverse = np.unique(colors, axis=0, return_inverse=True)
    mapped = unique.copy()
    for i, (r, g, b) in enumerate(unique):
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        for rule in rules:
            if s < rule.get("min_saturation", 0.18):
                continue
            diff = abs((h * 360.0 - rule["hue"] + 180.0) % 360.0 - 180.0)
            if diff <= rule.get("width", 40):
                nh = ((rule["to"] + (h * 360.0 - rule["hue"])) % 360.0) / 360.0
                ns = min(1.0, s * rule.get("saturation", 1.0))
                nv = min(1.0, v * rule.get("value", 1.0))
                mapped[i] = [int(c * 255) for c in colorsys.hsv_to_rgb(nh, ns, nv)]
                break
    out[:] = mapped[inverse.reshape(-1)]
    return out


def _nearest(points, targets, chunk=512):
    """Index of the nearest target for each point."""
    out = np.empty(len(points), dtype=np.int64)
    for i in range(0, len(points), chunk):
        d = ((points[i:i + chunk, None, :] - targets[None, :, :]) ** 2).sum(axis=2)
        out[i:i + chunk] = d.argmin(axis=1)
    return out


def _simplify(verts, faces, target):
    if len(faces) <= target:
        return None
    try:
        import fast_simplification
    except ImportError:
        return None
    pts, tris = fast_simplification.simplify(
        verts.astype(np.float32), faces.astype(np.int32),
        target_reduction=1.0 - target / len(faces), agg=6)
    return pts.astype(np.float64), tris.astype(np.int64)


def gather(hero_dir, model):
    """Collect the triangles a hero's model block asks for, in bind pose.
    Returns (gltf, verts, joints, weights, faces, colors)."""
    g = Gltf(Path(hero_dir) / model["file"])
    parts = set(model.get("parts") or ())
    cache = {}
    names = [g.names[j] for j in g.joints]
    V, J, W, F, C = [], [], [], [], []
    offset = 0

    def add(verts, joints, weights, faces, colors):
        nonlocal offset
        V.append(verts)
        J.append(joints)
        W.append(weights)
        F.append(faces + offset)
        C.append(colors)
        offset += len(verts)

    found = set()
    for mesh in g.meshes():
        n = len(mesh["positions"])
        if mesh["skinned"]:
            w = mesh["weights"]
            add(mesh["positions"], mesh["joints"], w / w.sum(axis=1, keepdims=True),
                mesh["faces"], _face_colors(g, mesh, cache))
        elif mesh["name"] in parts:
            found.add(mesh["name"])
            j = g.nearest_joint(mesh["node"])
            # a rigid part rides on one joint: express it in that joint's bind space
            m = np.linalg.inv(g.ibm[j]) @ np.linalg.inv(g.rest_global[g.joints[j]]) @ g.rest_global[mesh["node"]]
            joints = np.zeros((n, 4), dtype=np.int64)
            joints[:, 0] = j
            weights = np.zeros((n, 4))
            weights[:, 0] = 1.0
            add(_apply(m, mesh["positions"]), joints, weights, mesh["faces"], _face_colors(g, mesh, cache))
    missing = parts - found
    if missing:
        raise ValueError(f"{model['file']} has no part named {sorted(missing)}; "
                         f"rigid parts are {sorted(m['name'] for m in g.meshes() if not m['skinned'])}")

    for prop in model.get("attach") or ():          # a separate model held at a joint
        if prop["to"] not in names:
            raise ValueError(f"{model['file']} has no joint named {prop['to']!r}")
        j = names.index(prop["to"])
        pg = Gltf(Path(hero_dir) / prop["file"])
        pcache = {}
        local = np.eye(4)
        local[:3, 3] = prop.get("offset", (0.0, 0.0, 0.0))
        base = np.linalg.inv(g.ibm[j]) @ local
        for mesh in pg.meshes():
            n = len(mesh["positions"])
            joints = np.zeros((n, 4), dtype=np.int64)
            joints[:, 0] = j
            weights = np.zeros((n, 4))
            weights[:, 0] = 1.0
            add(_apply(base @ pg.rest_global[mesh["node"]], mesh["positions"]), joints, weights,
                mesh["faces"], _face_colors(pg, mesh, pcache))

    verts = np.concatenate(V)
    joints = np.concatenate(J)
    weights = np.concatenate(W)
    faces = np.concatenate(F)
    colors = _tint(np.concatenate(C), model.get("tint"))
    return g, verts, joints, weights, faces, colors


def bake(hero_dir, hero_id, hdef, out_path, lods=LODS, log=print):
    """Bake one hero. Returns a short summary dict."""
    model = hdef["model"]
    g, verts, joints, weights, faces, colors = gather(hero_dir, model)
    names = [g.names[j] for j in g.joints]

    # weld vertices that share a position, so the reducer sees one closed surface
    key = np.round(verts, 4)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    wv, wj, ww = verts[first], joints[first], weights[first]
    wf = inverse[faces]
    keep = (wf[:, 0] != wf[:, 1]) & (wf[:, 1] != wf[:, 2]) & (wf[:, 0] != wf[:, 2])
    wf, wc = wf[keep], colors[keep]
    centroids = wv[wf].mean(axis=1)

    data = {}
    counts = []
    for i, target in enumerate(lods):
        reduced = _simplify(wv, wf, target)
        if reduced is None:
            lv, lf, lj, lw, lc = wv, wf, wj, ww, wc
        else:
            lv, lf = reduced
            near = _nearest(lv, wv)                       # bone weights from the nearest original vertex
            lj, lw = wj[near], ww[near]
            lc = wc[_nearest(lv[lf].mean(axis=1), centroids)]   # colour from the nearest original face
        mirrored = lv * np.array([-1.0, 1.0, 1.0])
        data[f"v{i}"] = mirrored.astype(np.float32)
        data[f"j{i}"] = lj.astype(np.uint8)
        data[f"w{i}"] = lw.astype(np.float32)
        data[f"f{i}"] = lf[:, [0, 2, 1]].astype(np.int32)     # mirroring flips the winding
        data[f"c{i}"] = lc.astype(np.uint8)
        counts.append(len(lf))

    wanted = set((model.get("animations") or {}).values())
    for ab in hdef.get("abilities", {}).values():
        if ab.get("animation"):
            wanted.add(ab["animation"])
    available = set(g.animation_names())
    unknown = sorted(wanted - available)
    clip_names = sorted(wanted & available)
    for k, name in enumerate(clip_names):
        mats, duration = g.sample(name, FPS)
        skin = mats[:, g.joints] @ g.ibm[None]              # [T, J, 4, 4]
        skin = MIRROR @ skin @ MIRROR
        data[f"clip{k}"] = skin[:, :, :3, :].astype(np.float32)
        data[f"dur{k}"] = np.float32(duration)

    skinned_top = float(verts[:, 1].max())
    body_top = float(max(m["positions"][:, 1].max() for m in g.meshes() if m["skinned"]))
    head = names.index("head") if "head" in names else 0
    skinned = [m for m in g.meshes() if m["skinned"]]
    on_head = np.concatenate([m["positions"][(m["joints"][:, 0] == head) & (m["weights"][:, 0] > 0.9)]
                              for m in skinned]) if skinned else np.zeros((0, 3))
    if len(on_head):
        lo, hi = on_head.min(axis=0), on_head.max(axis=0)
        head_centre = (lo + hi) / 2
        head_radius = float((hi - lo)[[0, 2]].max() / 2)
    else:
        head_centre, head_radius = np.array([0.0, body_top * 0.8, 0.0]), body_top * 0.2
    data["clip_names"] = np.array(clip_names)
    data["joint_names"] = np.array(names)
    data["meta"] = np.array([body_top, skinned_top, head_centre[1], head_radius], dtype=np.float32)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_path, **data)
    summary = {"hero": hero_id, "triangles": counts, "clips": len(clip_names), "unknown_clips": unknown,
               "height": body_top, "head_y": float(head_centre[1]), "head_r": head_radius,
               "kb": Path(out_path).stat().st_size // 1024}
    log(f"  {hero_id:14} triangles {counts}  clips {len(clip_names)}  {summary['kb']} KB"
        + (f"  UNKNOWN CLIPS {unknown}" if unknown else ""))
    return summary


def bake_all(pack_root, only=None, log=print):
    import yaml
    hero_dir = Path(pack_root) / "heroes"
    out_dir = hero_dir / "models" / "baked"
    results = []
    for path in sorted(hero_dir.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        hdef = yaml.safe_load(path.read_text(encoding="utf-8"))
        model = (hdef or {}).get("model") or {}
        if only and hdef.get("id") not in only:
            continue
        if not model.get("file") or not (hero_dir / model["file"]).exists():
            continue
        results.append(bake(hero_dir, hdef["id"], hdef, out_dir / f"{hdef['id']}.npz", log=log))
    return results
