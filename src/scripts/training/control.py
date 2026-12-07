"""Tell the training pod what to run, from your own computer. Nothing is
rebuilt and the pod is not logged in to: this writes small files to the
bucket, and the pod (src/scripts/training/entrypoint.py) acts on them within
a few seconds.

    python src/scripts/training/control.py status
    python src/scripts/training/control.py runs
    python src/scripts/training/control.py start koth-v4 --settings config/training/learn.yaml
    python src/scripts/training/control.py start koth-v4 --settings ... --code main
    python src/scripts/training/control.py settings koth-v4 -o edit-me.yaml
    python src/scripts/training/control.py start koth-v4 --settings edit-me.yaml     (an edit: it saves, restarts, carries on)
    python src/scripts/training/control.py restart                                   (same settings; picks up new code on its branch)
    python src/scripts/training/control.py sync
    python src/scripts/training/control.py stop          (the pod stays on, idle)
    python src/scripts/training/control.py off           (stop the run, then the pod)
    python src/scripts/training/control.py pod on        (turn a stopped pod back on)
    python src/scripts/training/control.py pod off       (stop it at once, without waiting for a save)
    python src/scripts/training/control.py pod show

--code is where the run's Python comes from: `image` (what was built into the
image, the default) or a branch, tag or commit of the repository, fetched
when the run starts. The Rust kernel always comes from the image; the pod
refuses a run whose code has a different kernel and says the image needs
rebuilding.

What it needs to know is read from the environment, or from infra/control.env
(lines of NAME=value; the file is not kept in git):

    SYNC_BUCKET              s3://bucket/folder, the same value the pod has
    SYNC_ENDPOINT            https://storage.googleapis.com for Google Cloud Storage
    AWS_ACCESS_KEY_ID        the bucket's keys
    AWS_SECRET_ACCESS_KEY
    RUNPOD_API_KEY           only for `pod`
    RUNPOD_POD_ID            only for `pod` (terraform output pod_id)

Needs: boto3 and pyyaml.
"""
import argparse
import getpass
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bucket as files                                   # noqa: E402  (bucket.py, beside this file)

PROJECT = Path(__file__).resolve().parents[3]


def load_env(path=None):
    """Read NAME=value lines into the environment, without replacing what is already set."""
    path = Path(path) if path else PROJECT / "infra" / "control.env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


def tracked(path):
    """Whether git keeps this file, or None if that cannot be told."""
    try:
        done = subprocess.run(["git", "ls-files", "--error-unmatch", str(path)], cwd=PROJECT, capture_output=True)
        return done.returncode == 0
    except OSError:
        return None


def read_settings(path, code):
    """A local settings file as the text to put in the bucket: build paths
    made relative to the project folder, and the run's folder left out (the
    pod decides that). Stops if a build is missing here, and warns about
    builds the pod will not have."""
    path = Path(path).resolve()
    if not path.exists():
        raise SystemExit(f"settings file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"{path} is not a YAML mapping")
    run = data.setdefault("run", {})
    run.pop("folder", None)
    builds = []
    for build in run.get("builds") or []:
        at = Path(build)
        local = at if at.is_absolute() else (path.parent / at).resolve()
        if not local.exists():
            local = PROJECT / at                         # already relative to the project, as the bucket's copy is
        if not local.exists():
            raise SystemExit(f"{path.name} names a build that is not here: {build}")
        try:
            inside = local.resolve().relative_to(PROJECT)
        except ValueError:
            print(f"warning: {build} is outside the project folder; the pod will only have it if it is at that exact path there")
            builds.append(local.as_posix())
            continue
        if code != "image" and tracked(inside) is False:
            print(f"warning: {inside.as_posix()} is not in the repository, so code fetched from it will not have that build. "
                  f"Commit it, or use --code image with an image that was built with it.")
        builds.append(inside.as_posix())
    if builds:
        run["builds"] = builds
    return yaml.safe_dump(data, sort_keys=False)


def from_pod(text, project="/game"):
    """Settings as a training script wrote them down on the pod, made fit to
    edit and start again: build paths relative to the project folder, and
    without the folder and worker count of the machine they ran on."""
    data = yaml.safe_load(text) or {}
    run = data.get("run", {})
    run.pop("folder", None)
    run.pop("workers", None)
    run["builds"] = [b[len(project) + 1:] if str(b).startswith(project + "/") else b for b in run.get("builds") or []]
    return yaml.safe_dump(data, sort_keys=False)


def show(status, desired):
    if desired is None:
        print("nothing has been asked of the pod yet; it does what its environment says")
    else:
        print(f"asked for: {desired.get('run')} {desired.get('state')}, code {desired.get('code', 'image')}"
              f" (by {desired.get('by', '?')}, {desired.get('at', '?')})")
    if status is None:
        print("the pod has not reported; it may be off, still starting, or on an image from before this script")
        return
    behind = desired is not None and status.get("stamp") != desired.get("stamp")
    commit = f" ({status['commit'][:12]})" if status.get("commit") else ""
    print(f"pod {status.get('pod') or '?'}: {status.get('run')} is {status.get('state')} since {status.get('since')}"
          + (" [has not acted on the latest request yet]" if behind else ""))
    print(f"  code {status.get('code')}{commit}, {status.get('workers')} workers, last copied to the bucket: {status.get('last_sync') or 'not yet'}")
    print(f"  reported {status.get('time')}")
    if status.get("note"):
        print(f"  note: {status['note']}")
    for line in (status.get("log") or [])[-12:]:
        print("    | " + line)


def wait_for(store, stamp, seconds):
    """Watch the pod take up a request. Returns its status once it has settled, or None if it never answered."""
    deadline, last = time.time() + seconds, None
    while time.time() < deadline:
        status = store.get_json(files.STATUS)
        if status is not None and status.get("stamp") == stamp:
            state = status.get("state")
            if state != last:
                print(f"  pod: {status.get('run')} {state}" + (f" ({status['note']})" if status.get("note") else ""))
                last = state
            if state in ("running", "stopped", "failed", "off", "finished"):
                return status
        time.sleep(3)
    return None


def write_desired(store, wait, **changes):
    desired = store.get_json(files.DESIRED) or {}
    desired.update(changes)
    desired.update(stamp=files.new_stamp(), by=f"{getpass.getuser()}@{socket.gethostname()}",
                   at=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()))
    store.put_json(files.DESIRED, desired)
    print(f"asked for: {desired.get('run')} {desired.get('state')}, code {desired.get('code', 'image')}")
    if wait:
        status = wait_for(store, desired["stamp"], wait)
        if status is None:
            print(f"the pod has not answered in {wait} seconds. Is it on? (control.py pod show)")
        elif status.get("state") == "failed":
            show(status, desired)
            raise SystemExit(1)


def runpod(method, action=""):
    key, pod = os.environ.get("RUNPOD_API_KEY"), os.environ.get("RUNPOD_POD_ID")
    if not key or not pod:
        raise SystemExit("set RUNPOD_API_KEY and RUNPOD_POD_ID (in the environment or infra/control.env)")
    request = urllib.request.Request(f"https://rest.runpod.io/v1/pods/{pod}{action}", method=method,
                                     data=b"" if method == "POST" else None,
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            body = reply.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip().startswith(("{", "[")) else {}
    except urllib.error.HTTPError as problem:
        raise SystemExit(f"RunPod said {problem.code}: {problem.read().decode('utf-8', 'replace')[:300]}")


def main():
    parser = argparse.ArgumentParser(description="Tell the training pod what to run.")
    parser.add_argument("--env", help="a file of NAME=value lines to read (default: infra/control.env)")
    parser.add_argument("--no-wait", action="store_true", help="do not wait to see the pod act")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="what was asked for and what the pod is doing")
    commands.add_parser("runs", help="the runs in the bucket")
    start = commands.add_parser("start", help="start a run, or restart it with new settings or code")
    start.add_argument("run")
    start.add_argument("--settings", help="a settings file on this computer; needed the first time a run is started")
    start.add_argument("--code", help="image, or a branch, tag or commit (default: what the run used last, else image)")
    start.add_argument("--script", help="the script to run, e.g. src/training/evolve.py (default: the pod's SCRIPT)")
    restart = commands.add_parser("restart", help="restart the current run as it is (new code on its branch is picked up)")
    restart.add_argument("--code")
    commands.add_parser("stop", help="stop the run; the pod stays on")
    commands.add_parser("off", help="stop the run, copy it to the bucket, then stop the pod")
    commands.add_parser("sync", help="copy the run to the bucket now")
    settings = commands.add_parser("settings", help="print a run's settings, or save them to a file to edit")
    settings.add_argument("run")
    settings.add_argument("-o", "--out")
    pod = commands.add_parser("pod", help="the pod itself, through RunPod")
    pod.add_argument("action", choices=["on", "off", "show"])
    args = parser.parse_args()
    load_env(args.env)

    if args.command == "pod":
        if args.action == "show":
            info = runpod("GET")
            print(json.dumps({k: info.get(k) for k in ("id", "name", "desiredStatus", "lastStatusChange", "costPerHr", "image")
                              if k in info} or info, indent=2))
        else:
            runpod("POST", "/start" if args.action == "on" else "/stop")
            print("asked RunPod to turn the pod " + args.action
                  + ("; it reads the bucket once it is up and does what was last asked" if args.action == "on" else ""))
        return

    store = files.Bucket()
    wait = 0 if args.no_wait else 240
    if args.command == "status":
        show(store.get_json(files.STATUS), store.get_json(files.DESIRED))
    elif args.command == "runs":
        with_settings = {name[:-5] for name in store.names(files.CONTROL + "/settings") if name.endswith(".yaml")}
        current = (store.get_json(files.DESIRED) or {}).get("run")
        for name in sorted(set(store.folders()) - {files.CONTROL} | with_settings):
            print(f"{'*' if name == current else ' '} {name}" + ("" if name in with_settings else "   (settings not in the bucket yet)"))
    elif args.command == "settings":
        text = store.get(files.settings_key(args.run))
        if text is None:
            text = store.get(f"{args.run}/settings.yaml")                   # what the pod was last given for it
        if text is None:
            text = store.get(f"{args.run}/settings_used.yaml")              # a run from before that: what the script wrote down
            if text is not None:
                text = from_pod(text)
        if text is None:
            raise SystemExit(f"the bucket has no settings for {args.run}")
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"saved to {args.out}; edit it, then: control.py start {args.run} --settings {args.out}")
        else:
            print(text)
    elif args.command == "start":
        desired = store.get_json(files.DESIRED) or {}
        same_run = desired.get("run") == args.run
        code = args.code or (desired.get("code") if same_run else None) or "image"
        if args.settings:
            store.put(files.settings_key(args.run), read_settings(args.settings, code))
            print(f"settings for {args.run} put in the bucket")
        elif store.get(files.settings_key(args.run)) is None and args.run not in store.folders():
            raise SystemExit(f"{args.run} is a new run: give it settings with --settings")
        changes = {"run": args.run, "state": "running", "code": code}
        if args.script or not same_run:
            changes["script"] = args.script
        write_desired(store, wait, **changes)
    elif args.command == "restart":
        desired = store.get_json(files.DESIRED)
        if not desired or not desired.get("run"):
            raise SystemExit("nothing has been started through the bucket yet: use start")
        write_desired(store, wait, state="running", **({"code": args.code} if args.code else {}))
    elif args.command in ("stop", "off"):
        if store.get_json(files.DESIRED) is None:
            status = store.get_json(files.STATUS) or {}
            if not status.get("run"):
                raise SystemExit("the pod has not reported which run it is on; start one first")
            write_desired(store, wait, run=status["run"], code=status.get("code") or "image",
                          state="stopped" if args.command == "stop" else "off")
        else:
            write_desired(store, wait, state="stopped" if args.command == "stop" else "off")
    elif args.command == "sync":
        desired = store.get_json(files.DESIRED)
        if desired is None:
            raise SystemExit("nothing has been started through the bucket yet, so there is nothing to ask; the pod copies on its own every few minutes")
        desired["sync"] = files.new_stamp()
        store.put_json(files.DESIRED, desired)
        print("asked the pod to copy the run to the bucket now")


if __name__ == "__main__":
    main()
