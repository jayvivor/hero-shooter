"""Tuning mode: change a pack's numbers while a match is running.

    python -m heroshooter godot --tune

A tuning match is a scene (a match that may be changed by hand, and is never
recorded). Two ways to change it while it runs:

  files    edit any hero, ruleset, map, build or sound file and save it. The
           game notices within half a second and carries on with the new
           numbers.
  sliders  the tuning panel in the Godot view (F1) has a slider for every
           number in those files. Sliders never touch your files: Export
           writes the changed files to a folder, laid out like the packs
           folder, so they can be copied over the originals or shared.

How it works: the match is played from a working copy of the pack's text
files (YAML and scripts; models and sounds stay where they are). A file you
save is copied in; a slider rewrites one number in the copy, leaving every
comment and every other character of the file alone. Then the pack is
loaded again and handed to the running match (see kernel-rs/src/tune.rs),
which only has to start over when heroes, abilities or the map are no
longer the same ones.
"""
import shutil
import tempfile
import time
from pathlib import Path

import yaml

from .packs import PackError, load_build, load_ruleset_cfg

TEXT = (".yaml", ".yml", ".py", ".txt", ".json")
NUMBER = ("tag:yaml.org,2002:int", "tag:yaml.org,2002:float")
SOUNDS = "packs/sounds/sounds.yaml"


# ------------------------------------------------------------ YAML numbers
def numbers(text):
    """Every plain number in a YAML text that sits under a named key:
    [(path, value, is_int, start, end)], where path is the keys (and list
    positions) down to it and start:end is where its digits are in the text.
    Numbers that are items of a list (a position, a colour) are left out."""
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return []
    out, seen = [], set()

    def walk(node, path, in_list):
        if id(node) in seen:            # an alias: the number lives where it was first written
            return
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    walk(value, path + (str(key.value),), False)
        elif isinstance(node, yaml.SequenceNode):
            for i, item in enumerate(node.value):
                walk(item, path + (i,), True)
        elif isinstance(node, yaml.ScalarNode) and node.tag in NUMBER and not in_list and node.style is None:
            try:
                value = float(yaml.safe_load(node.value))
            except (TypeError, ValueError, yaml.YAMLError):
                return
            if value == value and abs(value) != float("inf"):
                out.append((path, value, node.tag.endswith("int"), node.start_mark.index, node.end_mark.index))

    if root is not None:
        walk(root, (), False)
    return out


def write_number(value, is_int):
    if is_int and float(value).is_integer():
        return str(int(value))
    return repr(round(float(value), 4))


def set_number(text, path, value):
    """The same text with one number changed, or None if there is no number at that path."""
    for found, _, is_int, start, end in numbers(text):
        if found == path:
            return text[:start] + write_number(value, is_int) + text[end:]
    return None


def slider_range(value, is_int):
    """A sensible slider for a number: (min, max, step). The panel also lets a
    value be typed, and a typed value may go past the slider's ends."""
    if is_int:
        top = max(10.0, abs(value) * 3.0)
        return (0.0 if value >= 0 else -top, top if value >= 0 else 0.0, 1.0)
    if 0.0 <= value <= 1.0:
        return (0.0, 1.0, 0.01)
    top = abs(value) * 3.0
    step = 0.01 if top <= 6 else 0.05 if top <= 30 else 0.5 if top <= 300 else 5.0
    return (0.0 if value >= 0 else -top, top if value >= 0 else 0.0, step)


def path_text(path):
    return ".".join(str(p) for p in path)


def path_from(text):
    return tuple(int(p) if p.isdigit() else p for p in text.split(".")) if text else ()


# ------------------------------------------------------------------ tuner
class Tuner:
    """A build being tuned: its files, the working copy the match is played
    from, and the changes the sliders have made."""

    def __init__(self, build_path, log=print):
        self.log = log
        self.build_path = Path(build_path).resolve()
        build = yaml.safe_load(self.build_path.read_text(encoding="utf-8")) or {}
        self.root = (self.build_path.parent / build.get("packs", "../packs")).resolve()
        self.work = Path(tempfile.mkdtemp(prefix="heroshooter-tune-"))
        self.work_build = self.work / "builds" / self.build_path.name
        self.work_root = self.work / "packs"
        self.disk = {}                  # key -> the file's text as it is on disk
        self.stamp = {}                 # key -> (modified, size) of the text in `disk`
        self.waiting = {}               # key -> a newer stamp, seen once: taken when it is seen twice
        self.changes = {}               # (key, path) -> the value a slider gave it
        self.exports = 0
        self._listed = 0.0
        self._paths = {}
        self._list()
        for key in self._paths:
            self._take(key)
        self._last_ok = None

    # ---------------------------------------------------------- the files
    def _list(self):
        """Every text file of the pack, by its key: "build" for the build file,
        "packs/heroes/bolt.yaml" and so on for the rest."""
        paths = {"build": self.build_path}
        for path in self.root.rglob("*"):
            if path.suffix.lower() in TEXT and path.is_file():
                rel = path.relative_to(self.root)
                if rel.parts and rel.parts[0] == "sounds" and len(rel.parts) > 2:
                    continue            # inside the folders of sound files: nothing to tune
                paths["packs/" + rel.as_posix()] = path
        self._paths = paths
        self._listed = time.monotonic()

    def _stamp(self, key):
        try:
            st = self._paths[key].stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _work_path(self, key):
        return self.work_build if key == "build" else self.work / key

    def _take(self, key):
        """Read a file from disk and put it, with the sliders' changes to it, in the working copy."""
        stamp = self._stamp(key)
        try:
            text = self._paths[key].read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        self.disk[key] = text
        self.stamp[key] = stamp
        self._write(key)

    def _write(self, key):
        text = self.disk[key]
        if key == "build":              # the working copy keeps its packs beside its builds folder
            text = self._packs_beside(text)
        for (k, path), value in list(self.changes.items()):
            if k == key:
                changed = set_number(text, path, value)
                if changed is None:     # the number is no longer in the file: the slider's change goes too
                    del self.changes[(k, path)]
                else:
                    text = changed
        out = self._work_path(key)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")

    @staticmethod
    def _packs_beside(text):
        try:
            root = yaml.compose(text)
        except yaml.YAMLError:
            return text
        if isinstance(root, yaml.MappingNode):
            for key, value in root.value:
                if isinstance(key, yaml.ScalarNode) and key.value == "packs" and isinstance(value, yaml.ScalarNode):
                    return text[:value.start_mark.index] + "../packs" + text[value.end_mark.index:]
        return text

    def poll(self):
        """Which files have been saved since the last look: a set of keys, already
        copied into the working copy. A file is taken once it has stopped
        changing (the same on two looks running), so a half-written save is
        never read."""
        if time.monotonic() - self._listed > 2.0:
            before = set(self._paths)
            self._list()
            for key in before - set(self._paths):       # a file was deleted
                self.disk.pop(key, None)
                self.stamp.pop(key, None)
                try:
                    self._work_path(key).unlink()
                except OSError:
                    pass
        changed = set()
        for key in self._paths:
            stamp = self._stamp(key)
            if stamp is None or stamp == self.stamp.get(key):
                self.waiting.pop(key, None)
                continue
            if self.waiting.get(key) != stamp:
                self.waiting[key] = stamp
                continue
            del self.waiting[key]
            self._take(key)
            changed.add(key)
        return changed

    # ---------------------------------------------------------- the pack
    def load(self):
        """The pack as the working copy has it. Models and sounds are still
        found in the real packs folder. Raises PackError when a file is wrong."""
        pack = load_build(self.work_build)
        pack.root = self.root
        pack.tuned_from = self.build_path
        self._last_ok = pack
        return pack

    @property
    def sound_root(self):
        """Where the sound list is read from: the working copy's packs folder."""
        return self.work_root

    # --------------------------------------------------------- the sliders
    def tunables(self, pack, you=None):
        """Every number a slider can change, in groups, for the tuning panel:
        [{"name", "rows": [{"id", "label", "value", "was", "min", "max", "step"}]}].
        `you`: the hero this view plays, whose group is put first."""
        groups = []

        def group(name, key, skip=()):
            if key not in self.disk:
                return
            rows = []
            for path, value, is_int, _, _ in numbers(self.disk[key]):
                if path and path[0] in skip:
                    continue
                now = self.changes.get((key, path), value)
                low, high, step = slider_range(value, is_int)
                rows.append({"id": f"{key}|{path_text(path)}", "label": path_text(path), "value": now, "was": value,
                             "min": min(low, now), "max": max(high, now), "step": step, "int": is_int})
            if rows:
                groups.append({"name": name, "rows": rows})

        heroes = [(hid, hdef) for hid, hdef in pack.heroes.items() if not hdef.get("form")]
        heroes.sort(key=lambda kv: (kv[0] != you, str(kv[1].get("name", kv[0]))))
        mine = [kv for kv in heroes if kv[0] == you]
        for hid, hdef in mine:
            group(f"My hero: {hdef.get('name', hid)}", f"packs/heroes/{hid}.yaml")
        _, family = load_ruleset_cfg(self.work_root, pack.build.get("ruleset", "standard"))
        for rid in family:
            group(f"Everyone: ruleset {rid}", f"packs/rulesets/{rid}/ruleset.yaml")
        group("Sounds", SOUNDS)
        for hid, hdef in heroes:
            if (hid, hdef) not in mine:
                group(f"Hero: {hdef.get('name', hid)}", f"packs/heroes/{hid}.yaml")
        group("This build", "build")
        return groups

    def set(self, ident, value):
        """A slider moved. Returns the key of the file it changed, or None if there is no such number."""
        key, _, where = str(ident).partition("|")
        path = path_from(where)
        if key not in self.disk:
            return None
        was = next((v for p, v, *_ in numbers(self.disk[key]) if p == path), None)
        if was is None:
            return None
        value = float(value)
        if value != value or abs(value) == float("inf"):
            return None
        if value == was:
            self.changes.pop((key, path), None)
        else:
            self.changes[(key, path)] = value
        self._write(key)
        return key

    def reset(self, ident=None):
        """Put one number, or every number, back to what its file says. Returns the keys changed."""
        if ident is None:
            keys = {key for key, _ in self.changes}
            self.changes.clear()
        else:
            key, _, where = str(ident).partition("|")
            keys = {key} if self.changes.pop((key, path_from(where)), None) is not None else set()
        for key in keys:
            if key in self.disk:
                self._write(key)
        return keys

    def changed(self):
        """What the sliders have changed: [(key, path, was, now)], in file order."""
        out = []
        for key in sorted({key for key, _ in self.changes}):
            for path, value, *_ in numbers(self.disk.get(key, "")):
                if (key, path) in self.changes:
                    out.append((key, path_text(path), value, self.changes[(key, path)]))
        return out

    # ------------------------------------------------------------- export
    def export(self, folder=None):
        """Write every file the sliders changed, as it is now, into a folder laid
        out like the real one (packs/heroes/bolt.yaml ...), with a changes.txt
        listing each number's old and new value. Returns (folder, the list),
        or (None, []) when the sliders have changed nothing."""
        changed = self.changed()
        if not changed:
            return None, []
        if folder is None:
            self.exports += 1
            folder = self.build_path.parent.parent / "tuned" / time.strftime("%Y-%m-%d_%H%M%S")
            if folder.exists():
                folder = folder.with_name(f"{folder.name}_{self.exports}")
        folder = Path(folder)
        lines = []
        for key in sorted({key for key, *_ in changed}):
            rel = Path("builds") / self.build_path.name if key == "build" else Path(key)
            out = folder / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            text = self.disk[key]
            for k, path, _, now in changed:
                if k == key:
                    text = set_number(text, path_from(path), now) or text
            out.write_text(text, encoding="utf-8")
            lines.append(rel.as_posix())
            for k, path, was, now in changed:
                if k == key:
                    lines.append(f"    {path}: {write_number(was, True)} -> {write_number(now, True)}")
        (folder / "changes.txt").write_text(
            f"Tuned from the build {self.build_path.name}, {time.strftime('%Y-%m-%d %H:%M')}.\n"
            "Each file here is the whole file with these numbers changed; copy it over the original to keep them.\n\n"
            + "\n".join(lines) + "\n", encoding="utf-8")
        return folder, lines

    def close(self):
        shutil.rmtree(self.work, ignore_errors=True)


__all__ = ["Tuner", "numbers", "set_number", "PackError"]
