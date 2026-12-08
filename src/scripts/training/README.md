# Running training on a rented pod

Four layers, each changed in its own way:

| Layer | What it is | Where it lives | How it changes |
|---|---|---|---|
| Image | PyTorch, the Rust kernel, the senses helper, the Python code. Nothing to play on. | `train.Dockerfile`, `docker-bake.hcl` | `docker buildx bake train --push`, then a new tag for Terraform. Only when the Rust or the Python packages change. |
| Content | The packs: heroes, maps, rulesets. | the content bucket | `control.py content push`. Not frozen, but hashed: a run writes down the hash it started on and warns when it has changed. |
| Run | A build (what it plays: content, ruleset, maps, teams) and settings (how it trains). | the runs bucket | `control.py start RUN --settings FILE --build FILE`, any time, even part-way through. Every start is written down in the run's `history/`. |
| Management | The pod and its storage; this folder's scripts; the manager. | `infra/terraform`, here, `src/manager` | `terraform apply`, or just edit. |

## Day to day

Put the bucket's details in `infra/control.env` once (it is not kept in git):

    SYNC_BUCKET=s3://my-bucket/runs
    SYNC_ENDPOINT=https://storage.googleapis.com
    AWS_ACCESS_KEY_ID=...
    AWS_SECRET_ACCESS_KEY=...
    RUNPOD_API_KEY=...
    RUNPOD_POD_ID=...            (terraform output pod_id)
    CONTENT_BUCKET=s3://my-content

and `pip install boto3 pyyaml`. Then:

    control.py status                                        what was asked for, what the pod is doing, its last lines
    control.py runs                                          the runs in the bucket
    control.py content push                                  send config/packs to the content bucket
    control.py content status                                is the bucket's content what is on this computer?
    control.py start dm-v3 --settings config/training/learn_dm.yaml --build config/training/builds/dm.yaml
    control.py start dm-v3 --build edited.yaml               change what the run plays: it saves, restarts, carries on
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

A run's builds are its own (`_control/builds/<run>/` in the bucket). A build
names its content (`packs: main`) and may list several maps; the pod fetches
the content from the content bucket when the run starts, and the training
script makes one plain build per map (`builds_used/` in the run's folder).
Only the files the rules read are fetched, not models or sounds.

Content can change between starts. `content.json` in the run's folder has
the hash the run is on and every hash it has been on, with the update each
began at; a start on changed content is said in the log and in the status.
The manager uses the same file to warn when a replay was recorded on content
other than what your computer has.

A run with no builds of its own plays the builds its settings list, as paths
relative to the project folder; those have to be in the code the run uses.

Code fetched from the repository is the Python only. If its Rust differs
from what the image was built with, the pod refuses the run and says to
rebuild the image.

So that a mistake costs little: a run that fails in its first ten minutes
leaves the pod on, so the settings can be put right; a run that ends later
stops the pod (`STOP_WHEN_DONE`); and a pod with nothing running for an hour
stops itself (`IDLE_MINUTES`).

`bucket.py` holds the layout of the control files. `startup.sh` and
`shutdown.sh` are for a Google Cloud machine and are not used on RunPod.
