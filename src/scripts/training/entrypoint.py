"""Look after training inside the container: start the run it is asked for,
restart it when its settings or code change, stop it, and keep the bucket's
copy up to date.

What should be running is read from the bucket every few seconds
(`_control/desired.json`, written by control.py on your own computer; see
bucket.py for the files). So a run is started, edited or stopped without
rebuilding the image, restarting the pod or logging in to it:

    which run     any name; it is kept in RUNS_ROOT/<name> and in the bucket
    its settings  `_control/settings/<name>.yaml` in the bucket. Paths in it
                  are relative to the project folder.
    its code      the code built into the image, or any branch, tag or commit
                  of the repository, fetched when the run starts. The Rust
                  kernel is the one in the image either way: if the fetched
                  code has a different kernel, the run is refused and the
                  image has to be rebuilt (docker buildx bake).
    its state     running, stopped (the pod stays on, idle), or off (the pod
                  is stopped too).

A change of settings or code stops the script the way Ctrl+C would, so it
saves, then starts it again; it carries on from the save. What the pod is
doing is written back to `_control/status.json`.

With no bucket, or before anything has been written to it, the pod does what
the environment says: SCRIPT with SETTINGS, kept in RUN_FOLDER.

Environment:
    SCRIPT          the script to run                (src/training/learn.py)
    SETTINGS        settings to start from when the bucket has none for the run
                                                     (config/training/learn.yaml)
    RUN_FOLDER      the first run's folder           (/runs/deep). Other runs
                    are kept beside it, or in RUNS_ROOT if that is set.
    WORKERS         worker processes, overriding everything else
    SYNC_BUCKET     s3://bucket/folder to keep runs in and take orders from
    SYNC_ENDPOINT   the bucket's address, for anything that is not Amazon
                    (Google Cloud Storage: https://storage.googleapis.com)
    AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY   the bucket's keys
    SYNC_MINUTES    minutes between copies of the run to the bucket   (10)
    POLL_SECONDS    seconds between looks at the bucket for orders    (15)
    STOP_SECONDS    how long a script is given to save when stopped   (300)
    IDLE_MINUTES    stop the pod after this long with nothing running (60; 0 = never)
    STOP_WHEN_DONE  on RunPod, stop the pod when a run ends by itself (true)
    CODE_REPO       where code is fetched from       (https://github.com/jayvivor/hero-shooter.git)
    CODE_ROOT       where fetched code is kept       (/workspace/code)

Anything after the image name on the docker command line is passed on to the
script, for example --plan.
"""
import collections
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bucket as files                                   # noqa: E402  (bucket.py, beside this file)
import kernel_hash                                       # noqa: E402

ROOT = Path.cwd()                                        # the project as built into the image (/game)


class Refused(Exception):
    """A run that cannot be started as asked. The message is shown in the status."""


def say(text):
    print(text, flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def usable_processors():
    """How many processors this container is allowed to use. A container can
    see every processor of the machine it is on while being allowed only a few."""
    counts = [os.cpu_count() or 1]
    if hasattr(os, "sched_getaffinity"):
        counts.append(len(os.sched_getaffinity(0)))
    if os.environ.get("RUNPOD_CPU_COUNT", "").isdigit():
        counts.append(int(os.environ["RUNPOD_CPU_COUNT"]))
    try:                                                # the limit Docker sets, newer and older layouts
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            counts.append(int(int(quota) / int(period)))
    except (OSError, ValueError):
        try:
            quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
            period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
            if quota > 0:
                counts.append(int(quota / period))
        except (OSError, ValueError):
            pass
    return max(1, min(counts))


def start_ssh():
    """RunPod's convention: PUBLIC_KEY holds the account's SSH keys."""
    keys = os.environ.get("PUBLIC_KEY", "").strip()
    if not keys:
        return
    home = Path("/root/.ssh")
    home.mkdir(mode=0o700, exist_ok=True)
    (home / "authorized_keys").write_text(keys + "\n")
    (home / "authorized_keys").chmod(0o600)
    Path("/run/sshd").mkdir(parents=True, exist_ok=True)
    subprocess.run(["ssh-keygen", "-A"], check=False)
    subprocess.run(["/usr/sbin/sshd"], check=False)
    say("SSH server started")


def copy_run(folder, where, restore=False):
    """Copy a run to the bucket, or fetch it from there. Never raises: a
    failed copy must not stop training. Returns whether it worked."""
    if not where:
        return False
    target = where.rstrip("/") + "/" + Path(folder).name
    if not where.startswith("s3://"):                   # a plain folder standing in for a bucket
        try:
            source, to = (target, str(folder)) if restore else (str(folder), target)
            if Path(source).is_dir():
                shutil.copytree(source, to, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.saving.*"))
            return True
        except OSError as problem:
            say(f"copying the run {'from' if restore else 'to'} {target} failed: {problem}")
            return False
    command = ["aws", "s3", "sync", "--only-show-errors"]
    if os.environ.get("SYNC_ENDPOINT"):
        command += ["--endpoint-url", os.environ["SYNC_ENDPOINT"]]
    if restore:
        command += [target, str(folder)]
    else:
        command += ["--exclude", "*.saving.*", str(folder), target]    # a save still being written is skipped
    env = dict(os.environ)
    env.setdefault("AWS_DEFAULT_REGION", "auto")
    env.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")    # stores other than Amazon's reject the newer checksums
    env.setdefault("AWS_RESPONSE_CHECKSUM_VALIDATION", "when_required")
    try:
        done = subprocess.run(command, env=env, check=False)
        if done.returncode != 0:
            say(f"copying the run {'from' if restore else 'to'} {target} failed (status {done.returncode})")
        return done.returncode == 0
    except OSError as problem:
        say(f"could not run the copy: {problem}")
        return False


def stop_pod():
    """Ask RunPod to stop this pod. Returns whether the request was accepted."""
    pod, key = os.environ.get("RUNPOD_POD_ID"), os.environ.get("RUNPOD_API_KEY")
    if not pod or not key:
        return False
    try:
        request = urllib.request.Request(f"https://rest.runpod.io/v1/pods/{pod}/stop", method="POST", data=b"",
                                         headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as reply:
            say("asked RunPod to stop this pod: " + json.dumps(reply.status))
        return True
    except Exception as problem:                        # whatever went wrong, the caller falls back to waiting
        say(f"could not stop the pod through RunPod's API: {problem}")
        return False


# ----------------------------------------------------------------------- code

def git(*args, cwd=None):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode != 0:
        raise Refused(f"git {' '.join(args[:2])} failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout.strip()


def fetch_code(ref):
    """The project at a branch, tag or commit of the repository, in a folder
    of its own. Returns (the folder, the commit). Fetched again every time, so
    a branch name means its newest commit."""
    repo = os.environ.get("CODE_REPO", "https://github.com/jayvivor/hero-shooter.git")
    base = Path(os.environ.get("CODE_ROOT", "/workspace/code"))
    store = base / "_fetch"
    if not (store / "HEAD").exists():
        store.mkdir(parents=True, exist_ok=True)
        git("init", "--bare", "-q", str(store))
    git("fetch", "-q", "--depth", "1", repo, ref, cwd=store)
    commit = git("rev-parse", "FETCH_HEAD", cwd=store)
    folder = base / commit[:12]
    if not (folder / ".fetched").exists():
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        packed = subprocess.Popen(["git", "archive", commit], cwd=store, stdout=subprocess.PIPE)
        unpacked = subprocess.run(["tar", "-x", "-C", str(folder)], stdin=packed.stdout)
        packed.stdout.close()
        if packed.wait() != 0 or unpacked.returncode != 0:
            shutil.rmtree(folder, ignore_errors=True)
            raise Refused(f"could not unpack {ref} ({commit[:12]}) of {repo}")
        (folder / ".fetched").write_text(commit + "\n")
    built = (ROOT / ".kernel_hash").read_text().strip() if (ROOT / ".kernel_hash").exists() else None
    if built is not None and kernel_hash.of(folder) != built:
        raise Refused(f"the Rust kernel in {ref} ({commit[:12]}) is not the one built into this image. "
                      f"Rebuild and push the image (docker buildx bake train --push), start the pod on it, then start the run again.")
    return folder, commit


def code_for(wanted):
    """(the project folder to run from, where it came from, its commit if known)."""
    if not wanted or wanted == "image":
        commit = (ROOT / ".image_commit").read_text().strip() if (ROOT / ".image_commit").exists() else None
        return ROOT, "image", commit or None
    folder, commit = fetch_code(wanted)
    return folder, wanted, commit


# ------------------------------------------------------------------- settings

def from_project(data, beside, root):
    """Rewrite the build paths of a settings file that sat in `beside`, so
    they are relative to the project folder `root` (where the copy that is
    run is put)."""
    run = data.setdefault("run", {})
    builds = []
    for build in run.get("builds") or []:
        path = Path(build)
        if not path.is_absolute():
            path = (Path(beside) / path).resolve()
        try:                                            # inside the project: say so relative to it
            path = path.relative_to(Path(root).resolve())
        except ValueError:
            pass
        builds.append(path.as_posix())
    if builds:
        run["builds"] = builds
    return data


def settings_for(run, folder, root, store):
    """The settings a run starts with, as text, and where they came from. In
    order: the bucket's settings for this run; the settings the run was last
    started with; the SETTINGS file of the image."""
    if store is not None:
        text = store.get(files.settings_key(run))
        if text is not None:
            return text, "the bucket"
    kept = Path(folder) / "settings.yaml"
    if kept.exists():
        return kept.read_text(encoding="utf-8"), "the run's own copy"
    used = Path(folder) / "settings_used.yaml"          # a run from before settings were kept: what the script wrote down
    if used.exists():
        data = from_project(yaml.safe_load(used.read_text(encoding="utf-8")) or {}, ROOT, ROOT)
        data.get("run", {}).pop("workers", None)        # it recorded the count for the machine it was on
        return yaml.safe_dump(data, sort_keys=False), "what the run last used"
    seed = Path(os.environ.get("SETTINGS", "config/training/learn.yaml"))
    seed = seed if seed.is_absolute() else ROOT / seed
    if not seed.exists():
        raise Refused(f"there are no settings for {run}: none in the bucket, none kept with the run, and {seed} is not in the image")
    data = from_project(yaml.safe_load(seed.read_text(encoding="utf-8")) or {}, seed.parent, ROOT)
    return yaml.safe_dump(data, sort_keys=False), f"{seed.name} in the image"


def prepare_settings(text, run, folder, root):
    """Check the settings, point them at the run's folder and this machine's
    processors, and write the copy the script is given. Returns its path."""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as problem:
        raise Refused(f"the settings for {run} are not valid YAML: {problem}")
    if not isinstance(data, dict):
        raise Refused(f"the settings for {run} are not a YAML mapping")
    section = data.setdefault("run", {})
    missing = [b for b in section.get("builds") or [] if not (Path(b) if Path(b).is_absolute() else Path(root) / b).exists()]
    if missing:
        raise Refused("these builds are not in the code this run uses: " + ", ".join(missing[:5])
                      + ". Paths are relative to the project folder; a file that is not in the repository is only there with code: image.")
    section["folder"] = str(folder)
    if os.environ.get("WORKERS", "").isdigit():
        section["workers"] = int(os.environ["WORKERS"])
    elif not section.get("workers"):
        section["workers"] = max(1, usable_processors() - 1)
    (Path(folder) / "settings.yaml").write_text(text, encoding="utf-8")       # kept with the run, as it was given
    adjusted = Path(root) / f".run.{run}.yaml"
    adjusted.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return adjusted, section["workers"]


# ----------------------------------------------------------------- supervisor

class Supervisor:
    def __init__(self):
        env = os.environ
        self.where = env.get("SYNC_BUCKET", "")
        self.store = None
        if self.where:
            try:
                self.store = files.Bucket(self.where)
            except Exception as problem:
                say(f"the bucket cannot be used for orders ({problem}); doing what the environment says")
        first = Path(env.get("RUN_FOLDER", "/runs/deep"))
        self.runs = Path(env.get("RUNS_ROOT", "") or first.parent)
        self.first_run = first.name
        self.script = env.get("SCRIPT", "src/training/learn.py")
        self.sync_seconds = float(env.get("SYNC_MINUTES", "10") or 10) * 60
        self.poll = float(env.get("POLL_SECONDS", "15") or 15)
        self.grace = float(env.get("STOP_SECONDS", "300") or 300)
        self.idle_limit = float(env.get("IDLE_MINUTES", "60") or 0) * 60
        self.on_runpod = bool(env.get("RUNPOD_POD_ID"))
        self.stop_when_done = env.get("STOP_WHEN_DONE", "true").lower() == "true"
        self.child, self.folder, self.started = None, None, 0.0
        self.handled, self.synced_at_request = None, None
        self.tail = collections.deque(maxlen=40)
        self.status = {"pod": env.get("RUNPOD_POD_ID"), "run": None, "state": "starting", "note": "", "since": now(),
                       "code": None, "commit": None, "settings": None, "workers": None, "last_sync": None, "exit": None}
        self.status_sent, self.status_at = None, 0.0
        self.next_sync = time.time() + self.sync_seconds
        self.idle_since = time.time()
        self.leaving = []

    # ---- what is wanted

    def wanted(self):
        """The desired state: from the bucket, or what the environment says if nothing has been written there."""
        order = None
        if self.store is not None:
            try:
                order = self.store.get_json(files.DESIRED)
            except Exception as problem:
                say(f"could not read orders from the bucket: {problem}")
                return None                             # keep doing what we were doing
        if not isinstance(order, dict) or order.get("state") not in files.STATES:
            order = {"run": self.first_run, "state": "running", "code": "image", "stamp": 0}
        return order

    # ---- telling the bucket

    def report(self, force=False, **changes):
        self.status.update(changes)
        if "state" in changes or "run" in changes:
            self.status["since"] = now()
        if self.store is None:
            return
        body = dict(self.status, log=list(self.tail))
        key = json.dumps(body, sort_keys=True)
        if not force and key == self.status_sent and time.time() - self.status_at < 60:
            return
        try:
            self.store.put_json(files.STATUS, dict(body, time=now(), stamp=self.handled))
            self.status_sent, self.status_at = key, time.time()
        except Exception as problem:
            say(f"could not write the status to the bucket: {problem}")

    def sync(self):
        if self.folder is not None and self.where:
            if copy_run(self.folder, self.where):
                self.status["last_sync"] = now()
        self.next_sync = time.time() + self.sync_seconds

    # ---- the script

    def watch(self, pipe, log):
        """Pass on what the script prints, keep it in the run's log, and remember the last lines for the status."""
        with open(log, "a", encoding="utf-8", errors="replace") as kept:
            for line in iter(pipe.readline, ""):
                sys.stdout.write(line)
                sys.stdout.flush()
                kept.write(line)
                kept.flush()
                self.tail.append(line.rstrip("\n")[:300])
        pipe.close()

    def start(self, order):
        run = str(order.get("run") or "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", run):
            raise Refused(f"{run!r} cannot be a run's name: use letters, digits, dots, dashes and underscores")
        folder = self.runs / run
        fresh = not folder.exists() or not any(folder.iterdir())
        folder.mkdir(parents=True, exist_ok=True)
        self.report(run=run, state="starting", note="getting the run, its code and its settings", exit=None)
        if fresh:
            copy_run(folder, self.where, restore=True)             # carry on a run that is only in the bucket
        root, source, commit = code_for(order.get("code"))
        script = Path(root) / (order.get("script") or self.script)
        if not script.exists():
            raise Refused(f"{script.relative_to(root)} is not in the code this run uses")
        text, origin = settings_for(run, folder, root, self.store)
        adjusted, workers = prepare_settings(text, run, folder, root)
        say(f"==== {now()}: starting {run} with code {source}" + (f" ({commit[:12]})" if commit else "")
            + f", settings from {origin}, {workers} workers ({usable_processors()} processors usable)")
        self.tail.clear()
        self.child = subprocess.Popen([sys.executable, str(script), str(adjusted)] + sys.argv[1:], cwd=str(root),
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1)
        threading.Thread(target=self.watch, args=(self.child.stdout, folder / "train.log"), daemon=True).start()
        self.folder, self.started = folder, time.time()
        self.next_sync = time.time() + self.sync_seconds
        self.report(force=True, state="running", note="", code=source, commit=commit, workers=workers,
                    settings=hashlib.sha256(text.encode("utf-8")).hexdigest()[:12])

    def stop(self, why):
        """Stop the script the way Ctrl+C would, so it saves; then copy the run to the bucket."""
        if self.child is not None and self.child.poll() is None:
            say(f"==== {now()}: stopping {self.status['run']} ({why})")
            self.report(state="stopping", note=why)
            self.child.send_signal(signal.SIGINT)
            try:
                self.child.wait(timeout=self.grace)
            except subprocess.TimeoutExpired:
                say(f"it did not stop within {self.grace:.0f} seconds; ending it")
                self.child.terminate()
                try:
                    self.child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait()
        had_one = self.child is not None
        self.child = None
        if had_one:
            self.sync()
        self.idle_since = time.time()

    def pod_off(self, why):
        self.report(force=True, state="off", note=why)
        if self.on_runpod and stop_pod():
            return
        say("waiting; the pod can be stopped or removed now")

    # ---- one look at everything

    def step(self):
        order = self.wanted()
        if order is not None:
            if order.get("stamp") != self.handled:
                self.handled, self.synced_at_request = order.get("stamp"), order.get("sync")
                state = order["state"]
                try:
                    if state == "running":
                        self.stop("it is being started again with what is in the bucket now")
                        self.start(order)
                    elif state == "stopped":
                        self.stop("asked to stop")
                        self.report(force=True, state="stopped", note="the pod is on, with nothing running")
                    else:
                        self.stop("asked to turn the pod off")
                        self.pod_off("asked to turn the pod off")
                except Refused as problem:
                    say(f"==== {now()}: cannot start: {problem}")
                    self.child = None
                    self.idle_since = time.time()
                    self.report(force=True, state="failed", note=str(problem), exit=1)
            elif order.get("sync") != self.synced_at_request:
                self.synced_at_request = order.get("sync")
                if order.get("sync") is not None and self.child is not None:
                    say(f"==== {now()}: copying the run to the bucket, as asked")
                    self.sync()
                    self.report(force=True)
        if self.child is not None and self.child.poll() is not None:        # it ended by itself
            status, ran = self.child.returncode, time.time() - self.started
            say(f"==== {now()}: {self.status['run']} ended with status {status}")
            self.child = None
            self.sync()
            self.idle_since = time.time()
            finished = status == 0
            self.report(force=True, state="finished" if finished else "failed", exit=status,
                        note="" if finished else "the script stopped with an error; its last lines are in the log below")
            # A run that fails in its first minutes is usually a slip in its settings:
            # stay on so it can be put right, rather than turn the pod off and on again.
            if self.stop_when_done and (finished or ran > 600):
                self.pod_off("the run ended")
        if self.child is not None:
            self.idle_since = time.time()
            if time.time() >= self.next_sync:
                self.sync()
        elif self.idle_limit and time.time() - self.idle_since > self.idle_limit and self.status["state"] != "off":
            self.pod_off(f"nothing has been running for {self.idle_limit / 60:.0f} minutes")
        self.report()

    def run(self):
        def leave(number, frame):
            self.leaving.append(number)
        signal.signal(signal.SIGTERM, leave)
        signal.signal(signal.SIGINT, leave)
        say(f"runs are kept in {self.runs}; orders are "
            + (f"read from {self.where}/{files.DESIRED} every {self.poll:.0f} seconds" if self.store is not None
               else "taken from the environment only (no bucket)"))
        while not self.leaving:
            self.step()
            if self.store is None and self.child is None:       # nothing can change what is wanted
                break
            waited = 0.0
            while waited < self.poll and not self.leaving and (self.child is None or self.child.poll() is None):
                time.sleep(0.5)
                waited += 0.5
        if self.leaving:
            self.stop("the pod is being stopped")
            self.report(force=True, state="off", note="the pod was stopped")
        code = self.status.get("exit")
        if self.on_runpod and not self.leaving:
            # RunPod starts a container again when it exits, which would run the
            # script in a loop. Wait here doing nothing instead.
            while True:
                time.sleep(3600)
        sys.exit(code if isinstance(code, int) else 0)


def main():
    start_ssh()
    Supervisor().run()


if __name__ == "__main__":
    main()
