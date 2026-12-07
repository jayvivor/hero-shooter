"""Play two sets of learn.py networks against each other, or one set against
the game's own bots, and report who won. Nothing here learns: it only
measures, so it can compare any two saved points of one run, or two runs
(for example a large network and a smaller one).

    a, b       each is a run folder (its latest save, state.pt), a state.pt,
               or a kept copy from a run's frozen folder. b can instead be
               `bots`: the game's built-in bots play the other side.
    lineups    each lineup is a random draft and a random match seed, played
               twice: once with a on blue and b on red, once the other way
               round. Luck in the draft, the seed and the sides then evens out.
    modes      the lineups are dealt out to the settings file's builds in
               equal numbers, as in training.

Run it from anywhere:

    python src/training/evaluate.py config/training/learn.yaml --a data/training/learn/runs/koth \\
        --b data/training/learn/runs/koth/frozen/update_001000.pt --lineups 100
    python src/training/evaluate.py config/training/learn.yaml --a data/training/learn/runs/koth --b bots

The settings file gives the game: builds, senses and draft. Each set of
networks keeps its own size, from its own run's settings_used.yaml, so two
runs with different network sizes can be compared as long as they sense the
same things.

Needs: torch, and learn.py and evolve.py beside this file.
"""
import argparse
import csv
import math
import multiprocessing
import sys
import time
from pathlib import Path

import numpy as np
import yaml

import learn

WORKER = {}


def find_checkpoint(path):
    """The saved networks a path points at, and the run folder they belong to."""
    path = Path(path).resolve()
    if path.is_dir():
        run, file = path, path / "state.pt"
    elif path.parent.name == "frozen":
        run, file = path.parent.parent, path
    else:
        run, file = path.parent, path
    if not file.exists():
        raise SystemExit(f"no saved networks at {file}")
    if not (run / "settings_used.yaml").exists():
        raise SystemExit(f"{run} has no settings_used.yaml, so the size of its networks is unknown")
    return run, file


def load_networks(path, senses, actions, labels):
    """One network per player of the settings file, from a saved run, on the processor."""
    import torch
    run, file = find_checkpoint(path)
    used = learn.Settings.model_validate(yaml.safe_load((run / "settings_used.yaml").read_text(encoding="utf-8")))
    state = torch.load(file, map_location="cpu", weights_only=False)
    saved = list(state["labels"])
    missing = [label for label in labels if label not in saved]
    if missing:
        raise SystemExit(f"{file} has no player for {', '.join(missing[:5])}: it is from a run with different players")
    nets = []
    rest = np.zeros((len(labels), learn.MOVES))         # each player's resting amounts; none in a save from before them
    for k, label in enumerate(labels):
        net = learn.make_player(senses, actions, used, torch.device("cpu"))
        weights = state["players"][saved.index(label)]
        if state.get("rest") is not None:
            rest[k] = np.asarray(state["rest"], dtype=np.float64)[saved.index(label)]
        if tuple(weights["read.weight"].shape)[1] != senses:
            raise SystemExit(f"{file} senses {tuple(weights['read.weight'].shape)[1]} numbers, but the settings file gives "
                             f"{senses}: the two do not sense the same things")
        net.load_state_dict(weights)
        net.eval()
        nets.append(net)
    return nets, state.get("update"), rest


def worker_setup(settings_path, a, b):
    import torch
    torch.set_num_threads(1)
    learn.torch = torch                                 # learn.py loads torch only in its own main process
    cfg = learn.load_settings(settings_path)
    game = learn.describe_game(cfg)
    game["cfg"] = cfg
    game["replay_builds"] = None
    spec = game["spec"]
    loaded = [load_networks(a, spec["senses"], spec["actions"], game["labels"])]
    loaded.append(None if b == "bots" else load_networks(b, spec["senses"], spec["actions"], game["labels"]))
    sides = [None if side is None else side[0] for side in loaded]
    rests = [None if side is None else side[2] for side in loaded]
    WORKER.update(game=game, sides=sides, rests=rests, torch=torch)


def play(task):
    """One match. task: (lineup, whether a plays red this time, mode). The
    lineup number fixes the draft and the match seed, so both halves of a
    lineup are the same match with the sides swapped."""
    lineup, a_is_red, mode_index, seed = task
    game, torch = WORKER["game"], WORKER["torch"]
    rng = np.random.default_rng([seed, 7, lineup])
    agents = [int(x) for x in rng.permutation(game["agent_count"])[:game["lobby"]]]
    state = learn.start_match(game, ((seed + 1) * 1_000_000 + lineup, agents, mode_index, None))   # never a training match's number
    match = state["match"]
    team_size = game["team_size"]
    side_of_seat = [0] * team_size + [1] * team_size                 # 0 blue, 1 red
    who = [(1 - s) if a_is_red else s for s in side_of_seat]         # 0: set a, 1: set b, per seat
    nets = WORKER["sides"]
    for seat, w in enumerate(who):
        if nets[w] is None:
            match.set_controller(seat, "bot")
    memory = [None] * len(agents)
    actions = np.zeros((len(agents), game["spec"]["actions"]), dtype=np.float32)
    rest = np.zeros((len(agents), learn.MOVES))         # each seat's resting amounts, from the save its network came from
    for seat, agent in enumerate(agents):
        if nets[who[seat]] is not None:
            rest[seat] = WORKER["rests"][who[seat]][agent]
    with torch.no_grad():
        while True:
            senses = torch.from_numpy(learn.sense_match(game, state))
            for seat, agent in enumerate(agents):
                net = nets[who[seat]]
                if net is None:
                    continue
                player = net[agent]
                if memory[seat] is None:
                    memory[seat] = torch.zeros((1, player["memory"].hidden_size))
                picked, _, _, memory[seat] = learn.choose(player, senses[seat:seat + 1], memory[seat])
                actions[seat] = picked[0].numpy()
            learn.apply_actions(game, state, actions, rest)
            if learn.match_ended(game, state):
                break
    result = learn.finish_match(game, state)
    winner, seconds, cut = result[3], result[5], result[8]
    a_side = 1 if a_is_red else 0
    outcome = "draw" if winner < 0 else ("a" if winner == a_side else "b")
    heroes = result[4]
    return {"lineup": lineup, "a_plays": "red" if a_is_red else "blue", "mode": game["spec"]["modes"][mode_index]["name"],
            "winner": outcome, "seconds": round(seconds, 1), "ended": "cut" if cut else "rules",
            "a_heroes": "+".join(heroes[team_size:] if a_is_red else heroes[:team_size]),
            "b_heroes": "+".join(heroes[:team_size] if a_is_red else heroes[team_size:])}


def wilson(wins, total, z=1.96):
    """A 95% range for a win share, from wins out of total."""
    if total == 0:
        return 0.0, 1.0
    share = wins / total
    centre = (share + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return max(0.0, centre - half), min(1.0, centre + half)


def main():
    parser = argparse.ArgumentParser(description="Play saved learn.py networks against each other or against bots.")
    parser.add_argument("settings", help="the YAML settings file that gives the game (builds, senses, draft)")
    parser.add_argument("--a", required=True, help="a run folder, a state.pt, or a file from a run's frozen folder")
    parser.add_argument("--b", required=True, help="the same, or `bots`")
    parser.add_argument("--lineups", type=int, default=50, help="lineups to play, each twice with the sides swapped")
    parser.add_argument("--seed", type=int, default=1, help="which lineups: the same seed gives the same lineups")
    parser.add_argument("--workers", type=int, default=0, help="processes playing matches; 0 = one per CPU core")
    parser.add_argument("--out", default=None, help="a CSV file for one line per match (default: none)")
    args = parser.parse_args()

    cfg = learn.load_settings(args.settings)
    game = learn.describe_game(cfg)
    modes = game["spec"]["modes"]
    for path in [args.a] + ([] if args.b == "bots" else [args.b]):
        find_checkpoint(path)
    tasks = []
    for lineup in range(args.lineups):
        mode_index = lineup % len(modes)
        tasks += [(lineup, False, mode_index, args.seed), (lineup, True, mode_index, args.seed)]
    workers = args.workers or multiprocessing.cpu_count()
    print(f"{len(tasks)} matches ({args.lineups} lineups, each played from both sides) on {workers} processes")
    started = time.time()
    rows = []
    context = multiprocessing.get_context("spawn")
    with context.Pool(workers, initializer=worker_setup, initargs=(str(Path(args.settings).resolve()), args.a, args.b)) as pool:
        for row in pool.imap_unordered(play, tasks):
            rows.append(row)
            if len(rows) % 20 == 0:
                print(f"  {len(rows)}/{len(tasks)} matches, {time.time() - started:.0f}s", flush=True)

    def summary(selected, name):
        a = sum(1 for r in selected if r["winner"] == "a")
        b = sum(1 for r in selected if r["winner"] == "b")
        d = sum(1 for r in selected if r["winner"] == "draw")
        cut = sum(1 for r in selected if r["ended"] == "cut")
        low, high = wilson(a, a + b)
        share = a / max(1, a + b)
        print(f"{name:40s} a won {a}, b won {b}, drawn {d}" + (f", cut short {cut}" if cut else "")
              + f"; a took {share:.1%} of decided matches (95% range {low:.1%} to {high:.1%})")

    print(f"a: {args.a}\nb: {args.b}")
    summary(rows, "all matches")
    if len(modes) > 1:
        for mode in modes:
            summary([r for r in rows if r["mode"] == mode["name"]], "  " + mode["name"])
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda r: (r["lineup"], r["a_plays"])))
        print(f"one line per match: {args.out}")


if __name__ == "__main__":
    sys.exit(main())
