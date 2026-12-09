"""The small files a pod and the computer that controls it pass each other
through the bucket: what should be running, what is running, and each run's
settings.

    <bucket>/_control/desired.json            what should be running (written by control.py)
    <bucket>/_control/status.json             what is running (written by the pod)
    <bucket>/_control/settings/<run>.yaml     the settings of a run
    <bucket>/_control/builds/<run>/*.yaml     the builds of a run (what it plays: content, ruleset, maps, teams)

`<bucket>` is SYNC_BUCKET, the same place the runs themselves are copied to
(s3://my-bucket/runs). A bucket can also be a plain folder, for trying things
out on one computer with nothing rented.

Needs boto3 for a real bucket. Works with anything that speaks S3, including
Google Cloud Storage with HMAC keys (SYNC_ENDPOINT=https://storage.googleapis.com).
"""
import json
import os
import time
from pathlib import Path

CONTROL = "_control"
# Every file is written with this. A bucket that anyone can read is otherwise cached by the store for
# up to an hour, so a pod could go on reading orders that had since been replaced.
FRESH = "no-store"
DESIRED = CONTROL + "/desired.json"
STATUS = CONTROL + "/status.json"
STATES = ("running", "stopped", "off")      # off: stop the run, then stop the pod


def settings_key(run):
    return f"{CONTROL}/settings/{run}.yaml"


def builds_folder(run):
    """Where a run's builds are kept in the bucket: one file each."""
    return f"{CONTROL}/builds/{run}"


class Bucket:
    """Read and write small text files under one bucket folder."""

    def __init__(self, where=None, endpoint=None, anonymous=None):
        where = where if where is not None else os.environ.get("SYNC_BUCKET", "")
        if anonymous is None:                           # a public bucket can be read with no keys at all
            anonymous = os.environ.get("SYNC_ANONYMOUS", "").lower() in ("1", "true", "yes")
        if not where:
            raise SystemExit("no bucket: set SYNC_BUCKET (s3://bucket/folder, or a folder on this computer)")
        self.where = where.rstrip("/")
        self.local = None if where.startswith("s3://") else Path(where)
        if self.local is None:
            import boto3
            from botocore import UNSIGNED
            from botocore.config import Config
            name, _, prefix = self.where[len("s3://"):].partition("/")
            self.name, self.prefix = name, prefix.strip("/")
            # Stores other than Amazon's reject the newer checksums; "auto" is the region they expect.
            options = {"request_checksum_calculation": "when_required", "response_checksum_validation": "when_required"}
            if anonymous:
                options["signature_version"] = UNSIGNED
            self.client = boto3.client("s3", endpoint_url=endpoint or os.environ.get("SYNC_ENDPOINT") or None,
                                       region_name=os.environ.get("AWS_DEFAULT_REGION", "auto"), config=Config(**options))

    def full(self, key):
        return f"{self.prefix}/{key}" if self.prefix else key

    def get(self, key):
        """The text of a file, or None if it is not there."""
        if self.local is not None:
            path = self.local / key
            return path.read_text(encoding="utf-8") if path.is_file() else None
        try:
            return self.client.get_object(Bucket=self.name, Key=self.full(key))["Body"].read().decode("utf-8")
        except self.client.exceptions.NoSuchKey:
            return None
        except Exception as problem:                    # some stores answer a missing file with a plain 404
            if getattr(problem, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                return None
            raise

    def get_bytes(self, key):
        """A file as it is, or None if it is not there."""
        if self.local is not None:
            path = self.local / key
            return path.read_bytes() if path.is_file() else None
        try:
            return self.client.get_object(Bucket=self.name, Key=self.full(key))["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None
        except Exception as problem:
            if getattr(problem, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                return None
            raise

    def put(self, key, text):
        if self.local is not None:
            path = self.local / key
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".writing")
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, path)
            return
        self.client.put_object(Bucket=self.name, Key=self.full(key), Body=text.encode("utf-8"), CacheControl=FRESH)

    def put_bytes(self, key, raw):
        if self.local is not None:
            path = self.local / key
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".writing")
            temp.write_bytes(raw)
            os.replace(temp, path)
            return
        self.client.put_object(Bucket=self.name, Key=self.full(key), Body=raw, CacheControl=FRESH)

    def delete(self, key):
        """Remove a file. Nothing happens if it is not there."""
        if self.local is not None:
            (self.local / key).unlink(missing_ok=True)
            return
        self.client.delete_object(Bucket=self.name, Key=self.full(key))

    def names(self, folder):
        """The files directly inside a folder of the bucket, without the folder's name."""
        if self.local is not None:
            path = self.local / folder
            return sorted(p.name for p in path.iterdir() if p.is_file()) if path.is_dir() else []
        start, found = self.full(folder).rstrip("/") + "/", []
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.name, Prefix=start, Delimiter="/"):
            found += [item["Key"][len(start):] for item in page.get("Contents", [])]
        return sorted(name for name in found if name)

    def folders(self, folder=""):
        """The folders directly inside a folder of the bucket."""
        if self.local is not None:
            path = self.local / folder
            return sorted(p.name for p in path.iterdir() if p.is_dir()) if path.is_dir() else []
        start = (self.full(folder).rstrip("/") + "/") if self.full(folder) else ""
        found = []
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.name, Prefix=start, Delimiter="/"):
            found += [item["Prefix"][len(start):].rstrip("/") for item in page.get("CommonPrefixes", [])]
        return sorted(found)

    def get_json(self, key):
        text = self.get(key)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None

    def put_json(self, key, data):
        self.put(key, json.dumps(data, indent=2))


def new_stamp():
    """A number that is different every time the desired state is written, so the pod can tell it changed."""
    return time.time_ns()
