"""The training manager: a small web app, on your own computer, for the runs
on the rented pod.

    pip install flask boto3 pyyaml
    python src/manager/app.py            then open http://127.0.0.1:5000

Three pages:

    Runs        what the pod is doing; start, stop, edit and copy runs; turn
                the pod on and off. It does exactly what
                src/scripts/training/control.py does, with buttons.
    Dashboard   charts of a run's tables, read from the bucket. What is drawn
                is listed in src/manager/dashboard.yaml: add, remove or change
                a panel there and reload the page.
    Replays     a run's saved matches, played back from above. The match is
                played again here from the recorded inputs, with the game's
                own Python code, so nothing extra has to be installed.

It reads the same infra/control.env as control.py (the bucket and its keys,
and RunPod's key and pod for the pod buttons). It listens on this computer
only. Files it fetches are kept in data/manager, which git ignores.
"""
import csv
import io
import json
import math
import os
import re
import sys
import time
from pathlib import Path

import yaml
from flask import Flask, abort, jsonify, render_template, request

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT / "src" / "scripts" / "training"))
sys.path.insert(0, str(PROJECT / "src"))
sys.path.insert(0, str(PROJECT / "src" / "training"))
import bucket as files                                   # noqa: E402
import builds as run_builds                              # noqa: E402  (src/training/builds.py)
import content                                           # noqa: E402
import control                                           # noqa: E402

CACHE = PROJECT / "data" / "manager"
TABLES = ("progress", "players", "modes")
app = Flask(__name__, template_folder=str(HERE / "templates"), static_folder=str(HERE / "static"))
app.json.sort_keys = False                              # keep tables' columns in their own order
app.config["TEMPLATES_AUTO_RELOAD"] = True
STORE = {}


def store():
    if "bucket" not in STORE:
        control.load_env()
        try:
            STORE["bucket"] = files.Bucket()
        except SystemExit as problem:
            abort(503, description=str(problem))
    return STORE["bucket"]


def run_name(name):
    if not name or any(c in name for c in "/\\") or name.startswith((".", "_")):
        abort(400, description=f"{name!r} cannot be a run's name")
    return name


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(502)
@app.errorhandler(503)
def problem_as_json(error):
    return jsonify(error=getattr(error, "description", str(error))), error.code


# ----------------------------------------------------------------------- pages

@app.get("/")
def runs_page():
    return render_template("runs.html", page="runs")


@app.get("/dashboard")
def dashboard_page():
    return render_template("dashboard.html", page="dashboard")


@app.get("/replays")
def replays_page():
    return render_template("replays.html", page="replays")


# ------------------------------------------------------------------------ runs

def ask(**changes):
    """Write what is wanted to the bucket, as control.py does. Returns it."""
    desired = store().get_json(files.DESIRED) or {}
    desired.update(changes)
    desired.update(stamp=files.new_stamp(), by="manager", at=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()))
    store().put_json(files.DESIRED, desired)
    return desired


def settings_of(run):
    """A run's settings as text, and where they came from; (None, None) if the bucket has none."""
    text = store().get(files.settings_key(run))
    if text is not None:
        return text, "the bucket"
    text = store().get(f"{run}/settings.yaml")
    if text is not None:
        return text, "what the pod was last given"
    text = store().get(f"{run}/settings_used.yaml")
    if text is not None:
        return control.from_pod(text), "what the run last used"
    return None, None


@app.get("/api/status")
def api_status():
    return jsonify(status=store().get_json(files.STATUS), desired=store().get_json(files.DESIRED))


@app.get("/api/runs")
def api_runs():
    with_settings = {name[:-5] for name in store().names(files.CONTROL + "/settings") if name.endswith(".yaml")}
    names = sorted(set(store().folders()) - {files.CONTROL} | with_settings)
    return jsonify(runs=names, current=(store().get_json(files.DESIRED) or {}).get("run"))


@app.get("/api/settings/<run>")
def api_settings(run):
    text, origin = settings_of(run_name(run))
    if text is None:
        abort(404, description=f"the bucket has no settings for {run}")
    return jsonify(run=run, text=text, origin=origin)


@app.get("/api/local-settings")
def api_local_settings():
    """Settings files on this computer that a new run could start from."""
    found = sorted(p.relative_to(PROJECT).as_posix() for p in (PROJECT / "config").rglob("training/*.yaml"))
    return jsonify(files=found)


@app.get("/api/local-settings/<path:name>")
def api_local_settings_file(name):
    path = (PROJECT / name).resolve()
    if PROJECT not in path.parents or not path.is_file():
        abort(404, description=f"{name} is not a file in the project")
    try:
        return jsonify(text=control.read_settings(path, request.args.get("code", "image")))
    except SystemExit as problem:
        abort(400, description=str(problem))


@app.post("/api/start")
def api_start():
    body = request.get_json(force=True) or {}
    run = run_name(str(body.get("run") or "").strip())
    text = body.get("settings")
    if text is not None:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as problem:
            abort(400, description=f"the settings are not valid YAML: {problem}")
        if not isinstance(data, dict):
            abort(400, description="the settings are not a YAML mapping")
        missing = [b for b in (data.get("run") or {}).get("builds") or []
                   if not (Path(b) if Path(b).is_absolute() else PROJECT / b).exists()]
        store().put(files.settings_key(run), text)
    elif settings_of(run)[0] is None:
        abort(400, description=f"{run} is a new run: give it settings")
    else:
        missing = []
    changes = {"run": run, "state": "running", "code": (body.get("code") or "image").strip() or "image"}
    if body.get("script"):
        changes["script"] = body["script"]
    desired = ask(**changes)
    note = ("these builds are not on this computer, so check their paths: " + ", ".join(missing[:4])) if missing else ""
    return jsonify(desired=desired, note=note)


@app.post("/api/<action>")
def api_action(action):
    if action == "sync":
        desired = store().get_json(files.DESIRED)
        if desired is None:
            abort(400, description="nothing has been started from here yet; the pod copies on its own every few minutes")
        desired["sync"] = files.new_stamp()
        store().put_json(files.DESIRED, desired)
        return jsonify(desired=desired)
    if action not in ("stop", "off", "restart"):
        abort(404, description=f"there is no action called {action}")
    desired = store().get_json(files.DESIRED)
    if desired is None:                                 # the pod is on what its environment said; name that run
        status = store().get_json(files.STATUS) or {}
        if not status.get("run"):
            abort(400, description="the pod has not reported which run it is on; start one first")
        return jsonify(desired=ask(run=status["run"], code=status.get("code") or "image",
                                   state={"stop": "stopped", "off": "off", "restart": "running"}[action]))
    return jsonify(desired=ask(state={"stop": "stopped", "off": "off", "restart": "running"}[action]))


@app.route("/api/pod/<action>", methods=["GET", "POST"])
def api_pod(action):
    control.load_env()
    try:
        if action == "show" and request.method == "GET":
            info = control.runpod("GET")
            return jsonify({k: info.get(k) for k in ("id", "name", "desiredStatus", "lastStatusChange", "costPerHr", "image", "machine")})
        if action in ("on", "off") and request.method == "POST":
            control.runpod("POST", "/start" if action == "on" else "/stop")
            return jsonify(asked=action)
    except SystemExit as problem:
        abort(502, description=str(problem))
    abort(404, description=f"there is no pod action called {action}")


# ------------------------------------------------------------------- dashboard

def number(text):
    try:
        value = float(text)
        return int(value) if value.is_integer() and "." not in text and "e" not in text.lower() else value
    except ValueError:
        return text


@app.get("/api/dashboard")
def api_dashboard():
    """What the dashboard draws: src/manager/dashboard.yaml, read afresh every time."""
    return jsonify(yaml.safe_load((HERE / "dashboard.yaml").read_text(encoding="utf-8")) or {})


@app.get("/api/tables/<run>/<name>")
def api_table(run, name):
    """One of a run's tables as columns: {column: [values...]}."""
    if name not in TABLES:
        abort(404, description=f"there is no table called {name}")
    text = store().get(f"{run_name(run)}/{name}.csv")
    if text is None:
        abort(404, description=f"{run} has no {name}.csv in the bucket yet")
    rows = list(csv.reader(io.StringIO(text)))
    header, body = rows[0], [row for row in rows[1:] if len(row) == len(rows[0])]
    return jsonify(columns={column: [number(row[i]) for row in body] for i, column in enumerate(header)}, rows=len(body))


# --------------------------------------------------------------------- replays

@app.get("/api/replays/<run>")
def api_replays(run):
    names = [n for n in store().names(f"{run_name(run)}/replays") if n.endswith(".rep")]
    return jsonify(replays=sorted(names, reverse=True), count=len(names))


PACKS = PROJECT / "config" / "packs"                     # the content this computer has


def own_builds(run):
    """A run's own builds, made into plain ones that point at this computer's
    packs. They are fetched from the run's folder in the bucket."""
    kept = CACHE / run / "builds"
    kept.mkdir(parents=True, exist_ok=True)
    for name in store().names(f"{run}/builds"):
        if name.endswith((".yaml", ".yml")):
            (kept / name).write_text(store().get(f"{run}/builds/{name}") or "", encoding="utf-8")
    try:
        return [Path(p) for p in run_builds.expand_all(sorted(kept.glob("*.y*ml")), CACHE / run / "builds_used", packs=PACKS)]
    except SystemExit:
        return []


def content_note(run, name):
    """A warning if a replay was recorded on content that is not what this
    computer has now, or None. A run writes down its content's hash each time
    it starts; replays are named by the update they were saved at."""
    record = store().get_json(f"{run}/content.json")
    found = re.search(r"(\d{3,})", name)
    if not record or not PACKS.is_dir():
        return None
    update, here, notes = (int(found.group(1)) if found else None), content.local_hash(PACKS), []
    for label, entry in record.items():
        history = entry.get("history") or []
        then = [h for h in history if update is None or h.get("update", 0) < update] or history[:1]
        recorded = then[-1]["hash"] if then else entry.get("hash")
        if recorded and recorded != here:
            notes.append(f"It was recorded on the content {label} at {recorded}; config/packs on this computer is {here}, "
                         f"so it may not play back as it happened.")
    return " ".join(notes) or None


def find_build(header, run=None):
    """The build file on this computer that a replay was played with."""
    from heroshooter.replay import fingerprint
    from heroshooter.packs import load_build
    name, candidates = header.get("build"), []
    if run is not None:
        candidates += [path for path in own_builds(run) if path.name == name]
    for path in sorted((PROJECT / "config").rglob(str(name))):
        if "builds" in path.parts:
            candidates.append(path)
    for path in candidates:
        try:
            if fingerprint(load_build(path)) == header.get("fingerprint"):
                return path, True
        except Exception:
            continue
    return (candidates[0], False) if candidates else (None, False)


def zone_of(pack, name):
    """A named zone of the map as (x, z, radius), or None."""
    zones = pack.map.get("zones") if isinstance(pack.map, dict) else getattr(pack.map, "zones", None)
    for zone in zones or []:
        get = zone.get if isinstance(zone, dict) else lambda key, zone=zone: getattr(zone, key, None)
        if get("name") == name:
            at = get("at")
            return [float(at[0]), float(at[1]), float(get("radius"))]
    return None


def make_track(path, every=6, run=None):
    """Play a replay again and write down where everything was, `every` ticks apart."""
    from heroshooter.packs import create_world
    from heroshooter.replay import Replay
    replay = Replay(path)
    header = replay.header
    build, exact = find_build(header, run)
    if build is None:
        raise FileNotFoundError(f"the build this replay was played with ({header.get('build')}) is not under config/ on this computer")
    pack = replay.load_pack(build)
    world, _ = create_world(pack, seed=header["seed"])
    heroes = replay.heroes(world)
    seats = sorted(heroes, key=lambda seat: (seat.split(":")[0], int(seat.split(":")[1])) if ":" in seat else (seat, 0))
    teams = list(header.get("teams") or {})
    solids = [[round(s.cx, 2), round(s.cz, 2), round(s.hx, 2), round(s.hz, 2), round(math.atan2(s.s, s.c), 4),
               round(s.y0, 2), round(s.y1, 2)] for s in world.solids]
    frames, drifted = [], None

    def sample():
        match = world.state["match"]
        hill = match.get("hill") or {}
        people = []
        for seat in seats:
            h = heroes[seat]
            health = h.state["res"].get("health", {})
            people += [round(h.pos[0], 2), round(h.pos[2], 2), round(h.yaw, 2), 1 if h.state.get("alive") else 0,
                       round(health.get("value", 0.0) / health["max"], 2) if health.get("max") else 0]
        things = [[t.name, round(t.pos[0], 1), round(t.pos[2], 1), teams.index(t.team) if t.team in teams else -1] for t in world.things()]
        frames.append({"t": round(match.get("time", world.tick / 60.0), 1), "h": people, "o": things,
                       "p": [math.ceil(wait) for wait in match.get("packs") or ()],
                       "s": [match["scores"].get(team, 0) for team in teams],
                       "hill": [teams.index(hill["owner"]) if hill.get("owner") in teams else -1,
                                teams.index(hill["claimer"]) if hill.get("claimer") in teams else -1,
                                hill.get("stage", "")] if hill else None})

    sample()
    while world.tick < replay.ticks:
        replay.feed(world, heroes)
        world.step()
        if replay.check(world) is False and drifted is None:
            drifted = world.tick
        if world.tick % every == 0:
            sample()
    return {
        "note": header.get("note"), "map": header.get("map"), "winner": header.get("winner"), "scores": header.get("scores"),
        "teams": teams, "follow": header.get("follow"), "seconds": round(replay.seconds, 1), "every": every,
        "tick_rate": header.get("tick_rate", 60), "exact_build": exact, "drifted": drifted,
        "seats": [{"seat": seat, "team": teams.index(heroes[seat].team) if heroes[seat].team in teams else 0,
                   "hero": heroes[seat].def_key} for seat in seats],
        "solids": solids, "hill": zone_of(pack, "hill"), "frames": frames,
        # health packs, in the order of each frame's `p` (seconds until that pack is back; 0: it is there)
        "packs": [[float(z["at"][0]), float(z["at"][1]), float(z["radius"])] for z in pack.map.get("zones") or () if z["name"] == "health"],
    }


@app.get("/api/replay/<run>/<name>")
def api_replay(run, name):
    run = run_name(run)
    if "/" in name or "\\" in name or not name.endswith(".rep"):
        abort(400, description=f"{name} is not a replay's name")
    folder = CACHE / run / "replays"
    folder.mkdir(parents=True, exist_ok=True)
    # played back on this computer's content, so a change to it means playing the replay again
    here = content.local_hash(PACKS) if PACKS.is_dir() else "none"
    local, track = folder / name, folder / f"{name}.{here}.track.json"
    if track.exists():
        return app.response_class(track.read_text(encoding="utf-8"), mimetype="application/json")
    if not local.exists():
        raw = store().get_bytes(f"{run}/replays/{name}")
        if raw is None:
            abort(404, description=f"{name} is not in the bucket")
        local.write_bytes(raw)
    try:
        data = make_track(local, run=run)
        data["content_note"] = content_note(run, name)
    except FileNotFoundError as problem:
        abort(404, description=str(problem))
    except Exception as problem:
        abort(502, description=f"could not play {name} back: {problem}")
    text = json.dumps(data, separators=(",", ":"))
    track.write_text(text, encoding="utf-8")
    return app.response_class(text, mimetype="application/json")


if __name__ == "__main__":
    control.load_env()
    app.run(host="127.0.0.1", port=int(os.environ.get("MANAGER_PORT", "5000")), debug=False)
