"""A minimal glTF 2.0 reader: just enough for rigged, animated characters.

Reads .glb and .gltf files into numpy arrays: meshes, one skin, the node
tree and the animations. Used by the bake step, which turns a model into the
small file the debug view draws from. Needs numpy.
"""
import base64
import json
import struct
from pathlib import Path

import numpy as np

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16,
             5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def trs_matrix(t, r, s):
    """4x4 matrices from translations [..., 3], quaternions [..., 4] (x, y, z, w)
    and scales [..., 3]."""
    x, y, z, w = r[..., 0], r[..., 1], r[..., 2], r[..., 3]
    m = np.zeros(r.shape[:-1] + (4, 4), dtype=np.float64)
    m[..., 0, 0] = (1 - 2 * (y * y + z * z)) * s[..., 0]
    m[..., 0, 1] = (2 * (x * y - z * w)) * s[..., 1]
    m[..., 0, 2] = (2 * (x * z + y * w)) * s[..., 2]
    m[..., 1, 0] = (2 * (x * y + z * w)) * s[..., 0]
    m[..., 1, 1] = (1 - 2 * (x * x + z * z)) * s[..., 1]
    m[..., 1, 2] = (2 * (y * z - x * w)) * s[..., 2]
    m[..., 2, 0] = (2 * (x * z - y * w)) * s[..., 0]
    m[..., 2, 1] = (2 * (y * z + x * w)) * s[..., 1]
    m[..., 2, 2] = (1 - 2 * (x * x + y * y)) * s[..., 2]
    m[..., 0, 3] = t[..., 0]
    m[..., 1, 3] = t[..., 1]
    m[..., 2, 3] = t[..., 2]
    m[..., 3, 3] = 1.0
    return m


class Gltf:
    def __init__(self, path):
        self.path = Path(path)
        raw = self.path.read_bytes()
        self.buffers = []
        if raw[:4] == b"glTF":
            length = struct.unpack_from("<I", raw, 8)[0]
            off = 12
            glb_bin = None
            while off < length:
                clen, ctype = struct.unpack_from("<II", raw, off)
                off += 8
                if ctype == 0x4E4F534A:
                    self.json = json.loads(raw[off:off + clen])
                elif ctype == 0x004E4942:
                    glb_bin = raw[off:off + clen]
                off += clen
            for b in self.json.get("buffers", []):
                self.buffers.append(self._uri(b["uri"]) if "uri" in b else glb_bin)
        else:
            self.json = json.loads(raw)
            for b in self.json.get("buffers", []):
                self.buffers.append(self._uri(b["uri"]))
        g = self.json
        self.nodes = g.get("nodes", [])
        self.names = [n.get("name", f"node{i}") for i, n in enumerate(self.nodes)]
        self.parent = [-1] * len(self.nodes)
        for i, n in enumerate(self.nodes):
            for c in n.get("children", []):
                self.parent[c] = i
        self.order = []                      # parents before children
        stack = [i for i in range(len(self.nodes)) if self.parent[i] < 0]
        while stack:
            i = stack.pop()
            self.order.append(i)
            stack.extend(self.nodes[i].get("children", []))
        self.rest_local = np.stack([self._local(n) for n in self.nodes]) if self.nodes else np.zeros((0, 4, 4))
        self.rest_global = self.globals(self.rest_local[None])[0]
        skins = g.get("skins", [])
        if skins:
            self.joints = list(skins[0]["joints"])
            self.ibm = self.accessor(skins[0]["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1).astype(np.float64)
        else:
            self.joints, self.ibm = [], np.zeros((0, 4, 4))

    # ------------------------------------------------------------- raw data
    def _uri(self, uri):
        if uri.startswith("data:"):
            return base64.b64decode(uri.split(",", 1)[1])
        return (self.path.parent / uri).read_bytes()

    def accessor(self, index):
        a = self.json["accessors"][index]
        view = self.json["bufferViews"][a["bufferView"]]
        dtype = np.dtype(COMPONENT[a["componentType"]])
        width = WIDTH[a["type"]]
        start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = view.get("byteStride", 0)
        buf = self.buffers[view["buffer"]]
        count = a["count"]
        if stride and stride != dtype.itemsize * width:
            rows = [np.frombuffer(buf, dtype, width, start + i * stride) for i in range(count)]
            out = np.stack(rows)
        else:
            out = np.frombuffer(buf, dtype, count * width, start).reshape(count, width)
        if a.get("normalized") and dtype.kind in "ui":
            out = out.astype(np.float32) / np.iinfo(dtype).max
        return out[:, 0] if width == 1 else out

    def image_bytes(self, index):
        img = self.json["images"][index]
        if "uri" in img:
            return self._uri(img["uri"])
        view = self.json["bufferViews"][img["bufferView"]]
        start = view.get("byteOffset", 0)
        return self.buffers[view["buffer"]][start:start + view["byteLength"]]

    # ------------------------------------------------------------ transforms
    @staticmethod
    def _local(node):
        if "matrix" in node:
            return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
        t = np.array(node.get("translation", (0, 0, 0)), dtype=np.float64)
        r = np.array(node.get("rotation", (0, 0, 0, 1)), dtype=np.float64)
        s = np.array(node.get("scale", (1, 1, 1)), dtype=np.float64)
        return trs_matrix(t, r, s)

    def globals(self, local):
        """Global matrices [T, N, 4, 4] from local matrices [T, N, 4, 4]."""
        out = np.empty_like(local)
        for i in self.order:
            p = self.parent[i]
            out[:, i] = local[:, i] if p < 0 else out[:, p] @ local[:, i]
        return out

    # ---------------------------------------------------------------- meshes
    def meshes(self):
        """One dict per mesh node: name, node, skinned, positions, uvs, joints,
        weights, faces, image (index of its texture, or None)."""
        g = self.json
        out = []
        for ni, node in enumerate(self.nodes):
            if "mesh" not in node:
                continue
            for prim in g["meshes"][node["mesh"]]["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                attrs = prim["attributes"]
                pos = self.accessor(attrs["POSITION"]).astype(np.float64)
                if "indices" in prim:
                    faces = self.accessor(prim["indices"]).astype(np.int64).reshape(-1, 3)
                else:
                    faces = np.arange(len(pos)).reshape(-1, 3)
                uv = self.accessor(attrs["TEXCOORD_0"]).astype(np.float64) if "TEXCOORD_0" in attrs else None
                skinned = "skin" in node and "JOINTS_0" in attrs
                image = None
                color = (200, 200, 200)
                if "material" in prim:
                    pbr = g["materials"][prim["material"]].get("pbrMetallicRoughness", {})
                    if "baseColorTexture" in pbr:
                        image = g["textures"][pbr["baseColorTexture"]["index"]].get("source")
                    if "baseColorFactor" in pbr:
                        color = tuple(int(255 * c) for c in pbr["baseColorFactor"][:3])
                out.append({
                    "name": self.names[ni], "node": ni, "skinned": skinned, "positions": pos,
                    "uvs": uv, "faces": faces, "image": image, "color": color,
                    "joints": self.accessor(attrs["JOINTS_0"]).astype(np.int64) if skinned else None,
                    "weights": self.accessor(attrs["WEIGHTS_0"]).astype(np.float64) if skinned else None,
                })
        return out

    def nearest_joint(self, node):
        """Index (into the skin's joint list) of the closest joint at or above a node."""
        lookup = {n: i for i, n in enumerate(self.joints)}
        while node >= 0:
            if node in lookup:
                return lookup[node]
            node = self.parent[node]
        return 0

    # ------------------------------------------------------------ animations
    def animation_names(self):
        return [a.get("name", f"anim{i}") for i, a in enumerate(self.json.get("animations", []))]

    def sample(self, name, fps=20.0):
        """Global node matrices for a clip, sampled at a fixed rate.
        Returns (matrices [T, N, 4, 4], duration in seconds)."""
        anims = self.json.get("animations", [])
        anim = next(a for i, a in enumerate(anims) if a.get("name", f"anim{i}") == name)
        samplers = anim["samplers"]
        duration = 0.0
        tracks = {}
        for ch in anim["channels"]:
            target = ch["target"]
            if "node" not in target or target["path"] not in ("translation", "rotation", "scale"):
                continue
            s = samplers[ch["sampler"]]
            times = self.accessor(s["input"]).astype(np.float64)
            values = self.accessor(s["output"]).astype(np.float64)
            if s.get("interpolation") == "CUBICSPLINE":
                values = values.reshape(len(times), 3, -1)[:, 1]
            duration = max(duration, float(times[-1]))
            tracks[(target["node"], target["path"])] = (times, values, s.get("interpolation", "LINEAR"))
        frames = max(2, int(round(duration * fps)) + 1)
        at = np.linspace(0.0, duration, frames)
        n = len(self.nodes)
        local = np.broadcast_to(self.rest_local, (frames, n, 4, 4)).copy()
        animated = {node for node, _ in tracks}
        for node in animated:
            nd = self.nodes[node]
            parts = {}
            for path, default in (("translation", (0, 0, 0)), ("rotation", (0, 0, 0, 1)), ("scale", (1, 1, 1))):
                if (node, path) in tracks:
                    times, values, mode = tracks[(node, path)]
                    if path == "rotation":      # keep neighbouring quaternions on the same side
                        values = values.copy()
                        for i in range(1, len(values)):
                            if np.dot(values[i], values[i - 1]) < 0:
                                values[i] = -values[i]
                    if mode == "STEP":
                        idx = np.clip(np.searchsorted(times, at, side="right") - 1, 0, len(times) - 1)
                        v = values[idx]
                    else:
                        v = np.stack([np.interp(at, times, values[:, k]) for k in range(values.shape[1])], axis=1)
                    if path == "rotation":
                        v = v / np.linalg.norm(v, axis=1, keepdims=True)
                    parts[path] = v
                else:
                    parts[path] = np.broadcast_to(np.array(nd.get(path, default), dtype=np.float64),
                                                  (frames, len(default)))
            local[:, node] = trs_matrix(parts["translation"], parts["rotation"], parts["scale"])
        return self.globals(local), duration
