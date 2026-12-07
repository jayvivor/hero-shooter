# Running training on a rented pod

Three things, each changed in its own way:

| What | Where it lives | How it changes |
|---|---|---|
| The pod and its storage | `infra/terraform` | `terraform apply` |
| The image: PyTorch, the Rust kernel, the senses helper | `train.Dockerfile`, `docker-bake.hcl` | `docker buildx bake train --push`, then a new tag for Terraform. Only when the Rust or the Python packages change. |
| Which run, its settings, its Python code | the bucket | `python src/scripts/training/control.py ...` from your own computer. Seconds, with nothing rebuilt. |

## Day to day

Put the bucket's details in `infra/control.env` once (it is not kept in git):

    SYNC_BUCKET=s3://my-bucket/runs
    SYNC_ENDPOINT=https://storage.googleapis.com
    AWS_ACCESS_KEY_ID=...
    AWS_SECRET_ACCESS_KEY=...
    RUNPOD_API_KEY=...
    RUNPOD_POD_ID=...            (terraform output pod_id)

and `pip install boto3 pyyaml`. Then:

    control.py status                                        what was asked for, what the pod is doing, its last lines
    control.py runs                                          the runs in the bucket
    control.py start koth-v4 --settings config/training/learn.yaml
    control.py settings koth-v4 -o edit.yaml                 fetch a run's settings to edit
    control.py start koth-v4 --settings edit.yaml            apply the edit: the run saves, restarts, carries on
    control.py start koth-v4 --code main                     run the repository's code instead of the image's
    control.py restart                                       same settings; picks up new commits on its branch
    control.py sync                                          copy the run to the bucket now
    control.py stop                                          stop the run; the pod stays on
    control.py off                                           stop the run, copy it, stop the pod
    control.py pod on                                        turn a stopped pod back on; it resumes what was last asked

## What the pod does

`entrypoint.py` reads `_control/desired.json` in the bucket every 15 seconds
and makes it so. Changing a run's settings or code stops the script the way
Ctrl+C would, so it saves first, and starts it again; it carries on from the
save. It writes what it is doing, with the script's last lines, to
`_control/status.json`, and everything the script prints to `train.log` in
the run's folder.

Settings paths are relative to the project folder (`control.py` rewrites a
local file's paths when it uploads it). A build that is not in the repository
is only on the pod with `--code image`, and only if the image was built with
it.

Code fetched from the repository is the Python only. If its Rust differs
from what the image was built with, the pod refuses the run and says to
rebuild the image.

So that a mistake costs little: a run that fails in its first ten minutes
leaves the pod on, so the settings can be put right; a run that ends later
stops the pod (`STOP_WHEN_DONE`); and a pod with nothing running for an hour
stops itself (`IDLE_MINUTES`).

`bucket.py` holds the layout of the control files. `startup.sh` and
`shutdown.sh` are for a Google Cloud machine and are not used on RunPod.
