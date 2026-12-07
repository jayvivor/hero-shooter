# The training manager

A small web app for the runs on the rented pod. It runs on your own computer
and listens there only.

    pip install flask boto3 pyyaml
    python src/manager/app.py
    open http://127.0.0.1:5000

It reads `infra/control.env`, the same file `src/scripts/training/control.py`
uses (see `src/scripts/training/README.md`). With a public bucket and
`SYNC_ANONYMOUS=true` in that file it can read with no keys at all; the
buttons that change things need the keys.

| Page | What it does |
|---|---|
| Runs | What the pod reports, with its last lines. Start a run, edit one that is going, stop, copy to the bucket, turn the pod on or off. The same as `control.py`, with buttons. |
| Dashboard | Charts of a run's tables, read from the bucket. |
| Replays | A run's saved matches, drawn from above. |

## Changing the dashboard

Everything it draws is listed in `dashboard.yaml`: the numbers across the top
and each panel of charts. Add, remove or reorder entries and reload the page;
the file explains each setting. A panel that splits by a column (one small
chart per player, or per map) keeps every chart on the same scale, and
pointing at one marks the same update on all of them.

## Replays

A replay file holds only what every player pressed. To draw it, the manager
plays the match again with the game's own Python code (`src/heroshooter`) and
the build under `config/` that the replay names, so the first opening of a
replay takes a few seconds. The result is kept in `data/manager`, which git
ignores, and opens at once after that. If the build on this computer is not
the one the replay was recorded with, the page says so.

## Where things are

    app.py                 the pages and what they ask for (/api/...)
    dashboard.yaml         what the dashboard draws
    templates/*.html       the pages
    static/css/manager.css their look, light and dark
    static/js/common.js    shared: requests, the message bar, the pod's chip
    static/js/runs.js      the Runs page
    static/js/dashboard.js the charts
    static/js/replay.js    the replay viewer
