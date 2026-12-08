"""Game content kept in a bucket of its own: the packs (heroes, maps, rulesets,
kits, sounds) that a build points at.

    <content bucket>/<name>/manifest.json     every file's fingerprint, and one for the whole
    <content bucket>/<name>/files/...         the packs folder itself

`<content bucket>` is CONTENT_BUCKET (s3://my-content, or a folder on this
computer). A name is one set of content; `main` unless you keep several.

Content is not frozen. Push a change and the next run to start plays with
it. What makes that safe to live with is the hash: one short fingerprint of
every file the game's rules read (the .yaml and .py files; models and sounds
only matter to a view, so changing one does not change the hash). A run
writes down the hash it started with, and anything that depends on the
content being the same as before (carrying a run on, playing a replay back)
can compare and say so when it is not.

    python src/scripts/training/control.py content push         (see control.py)
"""
import hashlib
import json
import os
import time
from pathlib import Path

RULES = (".yaml", ".yml", ".py")        # what the kernels read; everything else is for views


def survey(folder):
    """{path inside the folder: sha256} for every file of a packs folder."""
    folder, found = Path(folder), {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            found[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def hash_of(files):
    """The content's hash: 12 characters that change when any file the rules read changes."""
    lines = "".join(f"{name} {sha}\n" for name, sha in sorted(files.items()) if name.endswith(RULES))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()[:12]


def local_hash(folder):
    """The hash of a packs folder on this computer, reading only the files it is made from."""
    folder, found = Path(folder), {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix in RULES and "__pycache__" not in path.parts:
            found[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hash_of(found)


def store(where=None):
    """The content bucket, or None if there is none."""
    import bucket as files
    where = where if where is not None else os.environ.get("CONTENT_BUCKET", "")
    return files.Bucket(where) if where else None


def manifest(bucket, name):
    return bucket.get_json(f"{name}/manifest.json")


def changed(old, new):
    """The files that differ between two {path: sha}, as short lines for people."""
    lines = [f"changed  {n}" for n in sorted(new) if n in old and old[n] != new[n]]
    lines += [f"new      {n}" for n in sorted(new) if n not in old]
    lines += [f"removed  {n}" for n in sorted(old) if n not in new]
    return lines


def push(bucket, name, folder, say=print):
    """Make the bucket's copy of `name` the same as a packs folder. Only files
    that differ are sent. Returns (the new hash, the old hash or None)."""
    folder = Path(folder)
    if not (folder / "heroes").is_dir() or not (folder / "maps").is_dir():
        raise SystemExit(f"{folder} does not look like a packs folder (no heroes/ and maps/ in it)")
    files = survey(folder)
    before = manifest(bucket, name) or {}
    old = before.get("files") or {}
    send = [n for n in sorted(files) if old.get(n) != files[n]]
    for k, n in enumerate(send):
        bucket.put_bytes(f"{name}/files/{n}", (folder / n).read_bytes())
        if (k + 1) % 25 == 0:
            say(f"  {k + 1} of {len(send)} files sent")
    for n in sorted(set(old) - set(files)):
        bucket.delete(f"{name}/files/{n}")
    new_hash = hash_of(files)
    bucket.put_json(f"{name}/manifest.json", {"name": name, "hash": new_hash, "pushed": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                             "files": files})
    return new_hash, before.get("hash")


def pull(bucket, name, into, rules_only=True):
    """Make a folder on this computer the same as the bucket's copy of `name`,
    fetching only what differs. With rules_only, models and sounds are left
    out: a pod that trains never opens them. Returns the content's hash."""
    listed = manifest(bucket, name)
    if not listed or not listed.get("files"):
        raise LookupError(f"there is no content called {name} in {bucket.where}: push it first (control.py content push --name {name})")
    into = Path(into)
    into.mkdir(parents=True, exist_ok=True)
    wanted = {n: sha for n, sha in listed["files"].items() if not rules_only or n.endswith(RULES)}
    have = survey(into)
    for n, sha in wanted.items():
        if have.get(n) != sha:
            raw = bucket.get_bytes(f"{name}/files/{n}")
            if raw is None or hashlib.sha256(raw).hexdigest() != sha:
                raise LookupError(f"{name}/files/{n} in {bucket.where} is missing or is not the file its manifest lists; push the content again")
            path = into / n
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
    for n in set(have) - set(wanted):                   # a file that was taken out of the content
        if not rules_only or n.endswith(RULES):
            (into / n).unlink(missing_ok=True)
    return hash_of(listed["files"])
