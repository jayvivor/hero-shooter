"""Start a training script inside the container, and look after the run.

    1. The settings file is used as it is, except that run.folder is pointed
       at RUN_FOLDER (on storage that outlives the container) and, if
       run.workers is 0, it is set from the processors this container may
       actually use. A container can see every processor of the machine it
       is on while being allowed only a few of them.
    2. If a bucket is named, the run so far is fetched from it first, then
       copied back to it every few minutes and once more at the end.
    3. If PUBLIC_KEY is set (RunPod does this), an SSH server is started so
       the run can be watched and copied off.
    4. When the script ends on RunPod, the pod is stopped so it stops costing
       money.

Environment:
    SCRIPT          the script to run               (training/learn.py)
    SETTINGS        its YAML settings file          (training/config/learn.yaml)
    RUN_FOLDER      where the run is kept           (/runs/deep)
    WORKERS         worker processes, overriding everything else
    SYNC_BUCKET     s3://bucket/folder to keep a copy of the run in; unset = no copy
    SYNC_ENDPOINT   the bucket's address, for anything that is not Amazon
                    (Google Cloud Storage: https://storage.googleapis.com)
    AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY   the bucket's keys
    SYNC_MINUTES    minutes between copies          (10)
    STOP_WHEN_DONE  on RunPod, stop the pod when the script ends   (true)

Anything after the image name on the docker command line is passed on to the
script, for example --plan.
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import yaml


def usable_processors():
    """How many processors this container is allowed to use."""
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


def adjust_settings(settings, folder):
    """Write the adjusted copy of the settings beside the original and return its path."""
    data = yaml.safe_load(settings.read_text(encoding="utf-8")) or {}
    run = data.setdefault("run", {})
    run["folder"] = folder
    if os.environ.get("WORKERS", "").isdigit():
        run["workers"] = int(os.environ["WORKERS"])
    elif not run.get("workers"):
        run["workers"] = max(1, usable_processors() - 1)
    adjusted = settings.with_name("cloud." + settings.name)
    adjusted.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    print(f"run folder {folder}, {run['workers']} workers ({usable_processors()} processors usable)", flush=True)
    return adjusted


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
    print("SSH server started", flush=True)


def copy_run(folder, bucket, restore=False):
    """Copy the run to the bucket, or fetch it from there. Never raises: a failed copy must not stop training."""
    if not bucket:
        return
    target = bucket.rstrip("/") + "/" + Path(folder).name
    command = ["aws", "s3", "sync", "--only-show-errors"]
    if os.environ.get("SYNC_ENDPOINT"):
        command += ["--endpoint-url", os.environ["SYNC_ENDPOINT"]]
    if restore:
        command += [target, folder]
    else:
        command += ["--exclude", "*.saving.*", folder, target]         # a save still being written is skipped
    env = dict(os.environ)
    env.setdefault("AWS_DEFAULT_REGION", "auto")
    env.setdefault("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")    # stores other than Amazon's reject the newer checksums
    env.setdefault("AWS_RESPONSE_CHECKSUM_VALIDATION", "when_required")
    try:
        done = subprocess.run(command, env=env, check=False)
        if done.returncode != 0:
            print(f"copying the run {'from' if restore else 'to'} {target} failed (status {done.returncode})", flush=True)
    except OSError as problem:
        print(f"could not run the copy: {problem}", flush=True)


def stop_pod():
    """Ask RunPod to stop this pod. Returns whether the request was accepted."""
    pod, key = os.environ.get("RUNPOD_POD_ID"), os.environ.get("RUNPOD_API_KEY")
    if not pod or not key:
        return False
    try:
        request = urllib.request.Request(f"https://rest.runpod.io/v1/pods/{pod}/stop", method="POST", data=b"",
                                         headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as reply:
            print("asked RunPod to stop this pod: " + json.dumps(reply.status), flush=True)
        return True
    except Exception as problem:                        # whatever went wrong, the caller falls back to waiting
        print(f"could not stop the pod through RunPod's API: {problem}", flush=True)
        return False


def main():
    script = Path(os.environ.get("SCRIPT", "training/learn.py"))
    settings = Path(os.environ.get("SETTINGS", "training/config/learn.yaml"))
    folder = os.environ.get("RUN_FOLDER", "/runs/deep")
    bucket = os.environ.get("SYNC_BUCKET", "")
    minutes = float(os.environ.get("SYNC_MINUTES", "10") or 10)
    for needed in (script, settings):
        if not needed.exists():
            raise SystemExit(f"{needed} is not in the image. Files under training/config, packs and builds are not in the "
                             f"git repository; they have to be in place when the image is built.")
    start_ssh()
    Path(folder).mkdir(parents=True, exist_ok=True)
    copy_run(folder, bucket, restore=True)
    adjusted = adjust_settings(settings, folder)

    child = subprocess.Popen([sys.executable, str(script), str(adjusted)] + sys.argv[1:])
    stopping = []

    def pass_on(number, frame):
        # Being told to stop: tell the script the way Ctrl+C would, so it saves first.
        stopping.append(number)
        child.send_signal(signal.SIGINT)

    signal.signal(signal.SIGTERM, pass_on)
    signal.signal(signal.SIGINT, pass_on)
    next_copy = time.time() + minutes * 60
    while child.poll() is None:
        time.sleep(5)
        if bucket and time.time() >= next_copy and not stopping:
            copy_run(folder, bucket)
            next_copy = time.time() + minutes * 60
    print(f"{script} ended with status {child.returncode}", flush=True)
    copy_run(folder, bucket)

    on_runpod = bool(os.environ.get("RUNPOD_POD_ID"))
    if on_runpod and not stopping:
        # RunPod starts a container again when it exits, which would run the
        # script in a loop. Stop the pod; failing that, wait here doing nothing.
        if os.environ.get("STOP_WHEN_DONE", "true").lower() == "true":
            stop_pod()
        print("waiting; the pod can be stopped or removed now", flush=True)
        while True:
            time.sleep(3600)
    sys.exit(child.returncode)


if __name__ == "__main__":
    main()
