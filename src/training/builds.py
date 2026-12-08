"""A run's builds, turned into the plain builds the kernels read.

A kernel's build names one packs folder and one map. A run's build may also
say:

    packs: main            the name of content from the content bucket, not a folder.
                           It is looked for in the CONTENT_ROOT folder (where a pod
                           keeps what it fetched: /workspace/content/main).
    packs_hash: 3f9a1c2b7e04   optional: the content's hash when this build was written.
                               Starting a run on different content then warns you.
    maps: [dm_pit, dm_yard]    several maps instead of `map:`. Each match is played on
                               one of them, in equal shares.

expand() writes one plain build per map, with the packs as a folder, and
returns their paths. A build that is already plain is returned as it is.
"""
import os
from pathlib import Path

import yaml


def packs_folder(build_path, value, content_root=None):
    """Where a build's `packs:` is on this computer: (the folder, the content's name or None)."""
    beside = (Path(build_path).parent / str(value)).resolve()
    if beside.is_dir():
        return beside, None
    root = content_root if content_root is not None else os.environ.get("CONTENT_ROOT", "")
    if root and (Path(root) / str(value)).is_dir():
        return (Path(root) / str(value)).resolve(), str(value)
    raise SystemExit(f"{build_path}: packs: {value} is not a folder beside the build"
                     + (f", and there is no content called {value} in {root}" if root
                        else ", and CONTENT_ROOT is not set, so it cannot be looked up as the name of content. "
                             "To play content that is on this computer, write its folder: packs: ../../packs"))


def read(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"{path} is not a YAML mapping")
    return data


def content_names(path):
    """The names of content a build asks for (none, if its packs are a folder beside it)."""
    value = read(path).get("packs")
    if value is None or (Path(path).parent / str(value)).is_dir():
        return []
    return [str(value)]


def expand(path, into, content_root=None, packs=None):
    """The plain builds for one build file, written under `into` when it needs
    rewriting. `packs` forces the packs folder (the manager plays replays back
    on the content this computer has)."""
    path = Path(path)
    data = read(path)
    plain = "maps" not in data and "packs_hash" not in data
    if plain and packs is None and (path.parent / str(data.get("packs"))).is_dir():
        return [str(path)]
    folder = Path(packs).resolve() if packs is not None else packs_folder(path, data.get("packs"), content_root)[0]
    maps = data.get("maps") if data.get("maps") is not None else [data.get("map")]
    if not isinstance(maps, list) or not maps or any(not isinstance(m, str) for m in maps):
        raise SystemExit(f"{path}: maps must be a list of map names")
    base = {k: v for k, v in data.items() if k not in ("maps", "map", "packs", "packs_hash")}
    out = Path(into) / path.stem
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name in maps:
        text = yaml.safe_dump({**base, "packs": folder.as_posix(), "map": name}, sort_keys=False)
        target = out / f"{name}.yaml"
        if not target.exists() or target.read_text(encoding="utf-8") != text:      # several workers may get here at once
            temp = target.with_name(f"{target.name}.{os.getpid()}.writing")
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, target)
        written.append(str(target))
    return written


def expand_all(paths, into, content_root=None, packs=None):
    return [plain for path in paths for plain in expand(path, into, content_root, packs)]
