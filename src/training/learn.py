"""A ranked ladder of players that learn by deep learning.

Every player is its own network with a memory, and nothing is shared between
players. A player sees what would be on its screen, decides what to press ten
times a second, and is told only whether its team won. After every stretch
of play each network is adjusted, using its own decisions alone, toward what
it did in matches that went well.

The draft, the profiles, the matchmaking, the rating and the senses are the
ones in evolve.py, called from here, so both ways of training play the same
game by the same rules.

    players    one per variant that population.profiles turns on (the twelve
               One Trick Ponies as shipped). Each has its own network.
    play       worker processes play many matches side by side on the
               processor; the networks decide for every seat at once on the
               graphics card.
    learning   after `play.rollout` decisions, every network learns from the
               decisions it made, then play carries on where it stopped.
    ladder     a win adds a fixed amount of rating, a loss takes it away.
    check-ins  the run is saved as it goes and carries on from where it
               stopped; copies of every network are kept at intervals; a
               match is saved now and then as a replay the game can play.
    reports    progress.csv, players.csv, modes.csv and matches.csv.

Run it from anywhere:

    python src/training/learn.py config/training/learn.yaml          run, or carry on a run
    python src/training/learn.py config/training/learn.yaml --plan   show the size of the run and stop

Everything that can be changed is in the YAML file.

Needs: torch, hskernel, numpy, pyyaml, pydantic (version 2), and evolve.py
beside this file. On an AMD card, install the ROCm build of PyTorch.
"""
import argparse
import csv
import json
import math
import multiprocessing
import os
import signal
import sys
import time
from collections import deque
from multiprocessing import connection, shared_memory
from pathlib import Path
from typing import List, Literal, Optional

import numpy as np
import yaml
from pydantic import Field, ValidationError

import hskernel as hs

import evolve
from evolve import Strict

if multiprocessing.current_process().name == "MainProcess":
    import torch          # only the main process uses the networks; the workers that play matches never load it


class RunSettings(Strict):
    folder: str = "../../data/training/learn/runs/deep"
    builds: List[str] = Field(default_factory=lambda: ["../builds/default.yaml", "../builds/ctf.yaml", "../builds/koth.yaml"], min_length=1)
    seed: int = Field(1, ge=0)
    workers: int = Field(0, ge=0)
    updates: int = Field(100000, ge=1)
    device: Literal["auto", "gpu", "cpu"] = "auto"


class LadderSettings(Strict):
    matchmaking: Literal["random", "rating"] = "random"
    rating_spread: float = Field(50, ge=0)
    rating_start: float = 1000
    rating_change: float = Field(10, gt=0)


class NetworkSettings(Strict):
    width: int = Field(512, ge=1)
    memory: int = Field(640, ge=1)
    thing_kinds: int = Field(16, ge=1)


class PlaySettings(Strict):
    matches_per_worker: int = Field(24, ge=1)
    rollout: int = Field(128, ge=2)


class LearningSettings(Strict):
    rate: float = Field(0.00025, gt=0)
    discount: float = Field(0.9995, gt=0, le=1)
    trace: float = Field(0.95, ge=0, le=1)
    clip: float = Field(0.2, gt=0)
    passes: int = Field(2, ge=1)
    batches: int = Field(4, ge=1)
    value_weight: float = Field(0.5, ge=0)
    entropy: float = Field(0.003, ge=0)
    max_gradient: float = Field(1.0, gt=0)
    spread: float = Field(0.6, gt=0)
    win: float = 1.0
    loss: float = -1.0
    draw: float = 0.0


class CheckinSettings(Strict):
    report_every: int = Field(10, ge=1)
    save_every: int = Field(20, ge=1)
    keep_every: int = Field(500, ge=0)
    replay_every: int = Field(200, ge=0)
    matches_table: bool = True


def one_tricks_only():
    return evolve.PopulationSettings(
        agents_per_variant=1,
        profiles=evolve.ProfileSettings(one_trick=True, flex_role=False, main_and_backups=False, ultraflex=False))


class Settings(Strict):
    """Everything in the YAML file. Anything left out takes the value shown here."""
    run: RunSettings = Field(default_factory=RunSettings)
    population: evolve.PopulationSettings = Field(default_factory=one_tricks_only)
    draft: evolve.DraftSettings = Field(default_factory=evolve.DraftSettings)
    ladder: LadderSettings = Field(default_factory=LadderSettings)
    match: evolve.MatchSettings = Field(default_factory=evolve.MatchSettings)
    senses: evolve.SenseSettings = Field(default_factory=evolve.SenseSettings)
    network: NetworkSettings = Field(default_factory=NetworkSettings)
    play: PlaySettings = Field(default_factory=PlaySettings)
    learning: LearningSettings = Field(default_factory=LearningSettings)
    checkins: CheckinSettings = Field(default_factory=CheckinSettings)


SHARED = [("senses", np.float32), ("actions", np.float32), ("rewards", np.float32), ("done", np.uint8), ("owner", np.int32)]
MOVES = 4          # the choices that are amounts, not buttons: right/left, forward/back, turn, look up/down


# ------------------------------------------------------------------ settings

def load_settings(path):
    """Read and check the YAML file. Paths in it are relative to the file."""
    path = Path(path).resolve()
    if not path.exists():
        raise SystemExit(f"settings file not found: {path}")
    try:
        cfg = Settings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except ValidationError as problem:
        raise SystemExit(f"{path}:\n{problem}")
    cfg.run.folder = str((path.parent / cfg.run.folder).resolve())
    cfg.run.builds = [str((path.parent / build).resolve()) for build in cfg.run.builds]
    return cfg


def game_folder(cfg):
    """The folder holding the game's own Python code (needed to save replays), or None."""
    project = Path(__file__).resolve().parents[1]         # src, where heroshooter sits beside this script's folder
    return str(project) if (project / "heroshooter").is_dir() else None


def describe_game(cfg):
    """Load every mode's build and work out everything that is fixed for the
    whole run: the roster, the players, and what a player senses. The same
    in the main process and in every worker.

    The functions borrowed from evolve.py read their settings from an
    evolve.Settings, so one is made here from this file's settings. Where
    evolve gives each agent a few learned numbers to tell heroes (and kinds
    of deployable) apart, a player here is simply told which one it is: one
    sense per hero, set to 1 for the right one. Its network learns what to
    make of that.
    """
    packs = [hs.load(build) for build in cfg.run.builds]
    roster = evolve.describe_roster(packs[0])
    for build, pack in zip(cfg.run.builds[1:], packs[1:]):
        if [h["id"] for h in pack.heroes] != roster["heroes"]:
            raise SystemExit(f"{build} does not list the same heroes as {cfg.run.builds[0]}")
        if list(pack.hero_columns) != list(packs[0].hero_columns) or pack.tick_rate != packs[0].tick_rate:
            raise SystemExit(f"{build} does not share its resources, statuses and tick rate with {cfg.run.builds[0]}")
        if list(pack.map_teams)[:2] != list(packs[0].map_teams)[:2]:
            raise SystemExit(f"{build} names its teams differently from {cfg.run.builds[0]}")
    heroes, kinds = len(roster["heroes"]), int(cfg.network.thing_kinds)
    team_size = int(cfg.draft.team_size)
    if team_size > heroes:
        raise SystemExit(f"draft.team_size is {team_size} but the roster has only {heroes} heroes")
    shared = evolve.Settings(
        run=evolve.RunSettings(folder=cfg.run.folder, builds=cfg.run.builds, seed=cfg.run.seed),
        population=cfg.population, draft=cfg.draft, match=cfg.match, senses=cfg.senses,
        ladder=evolve.LadderSettings(matchmaking=cfg.ladder.matchmaking, rating_spread=cfg.ladder.rating_spread,
                                     rating_start=cfg.ladder.rating_start, rating_change=cfg.ladder.rating_change),
        network=evolve.NetworkSettings(hero_vector=heroes, thing_vector=kinds, thing_kinds=kinds))
    spec = evolve.build_spec(shared, packs, roster)
    variants = evolve.build_variants(shared, roster, np.random.default_rng([int(cfg.run.seed), 1]))
    sizes = evolve.variant_sizes(shared, variants)
    agent_variant = np.repeat(np.arange(len(variants)), sizes)
    labels = []
    for index, variant in enumerate(variants):
        for copy in range(int(sizes[index])):
            labels.append(variant["label"] + ("" if sizes[index] == 1 else "#" + str(copy + 1)))
    lobby = 2 * team_size
    return {
        "packs": packs, "roster": roster, "shared": shared, "spec": spec, "variants": variants,
        "agent_variant": agent_variant, "agent_count": int(sizes.sum()), "labels": labels,
        "slots": evolve.role_slots(shared, roster), "team_size": team_size, "lobby": lobby,
        "vectors": {"hero_vectors": np.broadcast_to(np.eye(heroes), (lobby, heroes, heroes)),
                    "thing_vectors": np.broadcast_to(np.eye(kinds), (lobby, kinds, kinds))},
        "bits": (1 << np.arange(len(hs.BUTTONS))).astype(np.float64),
        "replay_builds": None,
    }


# ---------------------------------------------------------------------- match
# These run in the worker processes. They follow evolve.play_lobby step for
# step; the one difference is that the decisions come from the main process.

def start_match(game, task):
    """Draft both teams and start the match. `task` is (the match's number,
    the players in seat order, the game mode, and what to record or None)."""
    serial, agents, mode_index, record = task
    cfg, spec, roster = game["shared"], game["spec"], game["roster"]
    mode = spec["modes"][mode_index]
    team_size = game["team_size"]
    rng = np.random.default_rng([int(cfg.run.seed), 3, int(serial)])
    picks = []
    for side in range(2):
        seats = agents[side * team_size:(side + 1) * team_size]
        profiles = [game["variants"][game["agent_variant"][a]] for a in seats]
        heroes, notes = evolve.run_draft(profiles, roster, game["slots"], rng)
        picks.append(heroes)
    teams = {spec["teams"][0]: picks[0], spec["teams"][1]: picks[1]}
    pack = game["packs"][mode_index].with_teams(teams)
    match_seed = int(rng.integers(2 ** 31 - 1))
    match = hs.Match(pack, seed=match_seed, players="all", events=spec["events"])
    n = len(agents)
    pool_seats = []                                    # seats whose hero has a pool of its own
    if spec["own_pools"] > 0:
        pool_seats = [i for i in range(n) if any(name not in spec["resources"] for name in match.hero(i)["resources"])]
    state = {
        "serial": int(serial), "agents": list(agents), "mode_index": int(mode_index), "mode": mode, "match": match,
        "heroes": picks[0] + picks[1], "teams": teams, "seed": match_seed, "pool_seats": pool_seats,
        "last_action": np.zeros((n, spec["actions"]), dtype=np.float32),
        "tick_cap": int(((mode["round_time"] or 600.0) + 30.0) * spec["tick_rate"]),
        "yaw": None, "pitch": None, "record": None,
    }
    if record is not None and game["replay_builds"] is not None:
        # for a replay: each seat's input whenever it changes, and a checksum every few seconds
        seat_names = [spec["teams"][side] + ":" + str(i) for side in range(2) for i in range(team_size)]
        state.update(record=record, seat_names=seat_names, tape={name: {} for name in seat_names}, last_packed=[None] * n,
                     entities=[h["entity"] for h in match.heroes], checks=[], next_check=evolve.CHECK_EVERY)
    return state


def sense_match(game, state):
    """One row of senses per seat, exactly as evolve builds them."""
    match, spec = state["match"], game["spec"]
    n = len(state["agents"])
    hit_from = np.full(n, -1, dtype=np.int64)
    noisy = np.zeros(n, dtype=bool)
    if spec["events"]:
        for event in match.events():
            kind = event["event"]
            if kind == "effect_applied":
                victim, source = event["target"], event["instigator"]
                if (event["type"] == "damage" and not event["blocked"] and event["amount"] > 0
                        and victim is not None and source is not None and victim != source):
                    hit_from[victim] = source
            elif kind in ("ray", "burst", "ability_used") and event["hero"] is not None:
                noisy[event["hero"]] = True
    senses, yaw, pitch = evolve.build_senses(match, game["shared"], spec, state["mode"], game["vectors"],
                                             state["last_action"], hit_from, noisy, state["pool_seats"])
    state["yaw"], state["pitch"] = yaw, pitch
    return senses


def apply_actions(game, state, actions):
    """Turn every seat's choices into inputs and play on to the next decision."""
    cfg, spec, match = game["shared"], game["spec"], state["match"]
    step = int(cfg.match.decide_every)
    turn = float(cfg.senses.turn_speed) * step / spec["tick_rate"]
    n = len(state["agents"])
    moves = np.tanh(actions[:, :MOVES].astype(np.float64))
    buttons = actions[:, MOVES:] > 0.5
    inputs = np.empty((n, 5), dtype=np.float64)
    inputs[:, 0] = moves[:, 0]                                                   # right / left
    inputs[:, 1] = moves[:, 1]                                                   # forward / back
    inputs[:, 2] = state["yaw"] + moves[:, 2] * turn                             # turn from where it faces
    inputs[:, 3] = np.clip(state["pitch"] + moves[:, 3] * turn, -1.4, 1.4)       # look up / down
    inputs[:, 4] = buttons @ game["bits"]
    used, packed = evolve.round_inputs(inputs)
    if state["record"] is not None:
        for i in range(n):
            now = tuple(int(v) for v in packed[i])
            if now != state["last_packed"][i]:
                state["tape"][state["seat_names"][i]][match.tick] = now
                state["last_packed"][i] = now
    match.set_inputs(used)
    state["last_action"] = np.concatenate([moves, buttons], axis=1).astype(np.float32)
    match.step(step)
    if state["record"] is not None and match.tick >= state["next_check"]:
        state["checks"].append([match.tick, evolve.world_checksum(match, spec, state["entities"])])
        state["next_check"] = match.tick - match.tick % evolve.CHECK_EVERY + evolve.CHECK_EVERY


def match_ended(game, state):
    match, max_seconds = state["match"], game["shared"].match.max_seconds
    return bool(match.over or match.tick >= state["tick_cap"] or (max_seconds is not None and match.time >= max_seconds))


def finish_match(game, state):
    """Who won and what every seat did. Saves the replay if this match was
    being recorded. Returns (number, players, mode, winning side or -1,
    heroes, seconds, the two scores, and per seat: eliminations, deaths,
    damage, healing)."""
    spec, match = game["spec"], state["match"]
    scores = match.scores
    if match.over:
        winner = spec["teams"].index(match.winner) if match.winner in spec["teams"] else -1
    else:                                               # stopped early: the side ahead takes it
        a, b = scores[spec["teams"][0]], scores[spec["teams"][1]]
        winner = 0 if a > b else 1 if b > a else -1
    totals = [(0, 0, 0.0, 0.0)] * len(state["agents"])
    for row in match.stats():
        if row["number"] is not None:
            totals[row["number"]] = (int(row["elims"]), int(row["deaths"]), float(row["damage"]), float(row["healing"]))
    record = state["record"]
    if record is not None:
        from heroshooter.replay import save_seat_replay
        follow = state["seat_names"][state["agents"].index(record["follow"])] if record.get("follow") in state["agents"] else None
        made_with = game["replay_builds"][state["mode_index"]]
        save_seat_replay(record["path"], build=state["mode"]["build"], fingerprint=made_with["fingerprint"], seed=state["seed"],
                         teams=state["teams"], inputs=state["tape"], ticks=int(match.tick), tick_rate=int(spec["tick_rate"]),
                         checks=state["checks"], final=evolve.world_checksum(match, spec, state["entities"]),
                         scores={team: int(score) for team, score in scores.items()}, winner=match.winner,
                         finished=bool(match.over), map_id=made_with["map"], follow=follow, note=record.get("note"))
    return (state["serial"], state["agents"], state["mode_index"], winner, state["heroes"], float(match.time),
            (int(scores[spec["teams"][0]]), int(scores[spec["teams"][1]])), totals)


def attach_block(name):
    """Open a block of memory the main process made, without taking charge of it."""
    try:
        return shared_memory.SharedMemory(name=name, track=False)
    except TypeError:                                   # Python before 3.13 has no such choice
        return shared_memory.SharedMemory(name=name)


def worker_loop(conn, cfg, first, count, blocks, replay_builds, project):
    """One worker process: it plays `count` matches side by side, numbers
    `first` onward. Each time the main process says "step" it applies the
    choices waiting in shared memory, plays every match on to its next
    decision, starts a new match wherever one ended, and leaves every seat's
    senses in shared memory for the networks to read."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)        # the main process decides when to stop
    if project and project not in sys.path:
        sys.path.insert(0, project)
    game = describe_game(cfg)
    game["replay_builds"] = replay_builds
    held = {name: attach_block(block["name"]) for name, block in blocks.items()}
    area = {name: np.ndarray(blocks[name]["shape"], dtype=blocks[name]["dtype"], buffer=held[name].buf) for name in blocks}
    team_size = game["team_size"]
    reward_for = {"win": float(cfg.learning.win), "loss": float(cfg.learning.loss), "draw": float(cfg.learning.draw)}
    states = [None] * count
    try:
        while True:
            message = conn.recv()
            if message[0] == "stop":
                break
            if message[0] == "start":
                for k, task in enumerate(message[1]):
                    states[k] = start_match(game, task)
                    area["owner"][first + k] = task[1]
                    area["rewards"][first + k] = 0.0
                    area["done"][first + k] = 0
            else:
                ended, results = [], []
                for k in range(count):
                    env = first + k
                    apply_actions(game, states[k], area["actions"][env])
                    if match_ended(game, states[k]):
                        result = finish_match(game, states[k])
                        winner = result[3]
                        for side in range(2):
                            outcome = "draw" if winner < 0 else "win" if winner == side else "loss"
                            area["rewards"][env, side * team_size:(side + 1) * team_size] = reward_for[outcome]
                        area["done"][env] = 1
                        ended.append(k)
                        results.append(result)
                    else:
                        area["rewards"][env] = 0.0
                        area["done"][env] = 0
                if ended:
                    conn.send(("need", results))
                    tasks = conn.recv()
                    if isinstance(tasks, tuple):        # told to stop while waiting for new matches
                        break
                    for k, task in zip(ended, tasks):
                        states[k] = start_match(game, task)
                        area["owner"][first + k] = task[1]
            for k in range(count):
                area["senses"][first + k] = sense_match(game, states[k])
            conn.send(("ready", None))
    finally:
        area.clear()
        for block in held.values():
            try:
                block.close()
            except BufferError:
                pass


# --------------------------------------------------------------------- ladder
# These run in the main process. `book` is the ladder's running record.

def take_tasks(book, count):
    """The next `count` matches to start. Lobbies come a round at a time from
    evolve.make_lobbies (every player in one lobby per round), and the game
    modes are dealt out in equal numbers, as evolve deals them."""
    tasks = []
    for _ in range(count):
        if not book["pending"]:
            lobbies = evolve.make_lobbies(book["agent_count"], book["lobby"], book["rating"], book["shared"], book["rng"])
            dealt = (np.arange(len(lobbies)) + book["round"]) % len(book["modes"])
            book["rng"].shuffle(dealt)
            book["round"] += 1
            for lobby, mode_index in zip(lobbies, dealt):
                book["pending"].append(([int(a) for a in lobby], int(mode_index)))
        agents, mode_index = book["pending"].popleft()
        record = None
        if book["replay_due"]:
            book["replay_due"] = False
            best = max(agents, key=lambda a: book["rating"][a])
            name = f"update_{book['update']:06d}_{book['modes'][mode_index]['name'].replace(':', '_')}.rep"
            record = {"path": str(book["folder"] / "replays" / name), "follow": int(best),
                      "note": f"update {book['update']}, {book['modes'][mode_index]['name']}, following {book['labels'][best]}"}
        tasks.append((book["serial"], agents, mode_index, record))
        book["serial"] += 1
    return tasks


def record_results(book, results):
    """Move ratings and add each finished match to the running totals."""
    team_size, change, modes = book["team_size"], book["change"], book["modes"]
    since = book["since"]
    for serial, agents, mode_index, winner, heroes, seconds, scores, stats in results:
        agents = np.array(agents)
        sides = (agents[:team_size], agents[team_size:])
        book["matches"] += 1
        since["matches"] += 1
        since["seconds"] += seconds
        since["mode_matches"][mode_index] += 1
        since["mode_seconds"][mode_index] += seconds
        np.add.at(since["played"], agents, 1)
        if winner < 0:
            since["drawn"] += 1
            since["mode_drawn"][mode_index] += 1
            np.add.at(since["draws"], agents, 1)
        else:
            np.add.at(since["wins"], sides[winner], 1)
            np.add.at(since["losses"], sides[1 - winner], 1)
            np.add.at(book["rating"], sides[winner], change)
            np.add.at(book["rating"], sides[1 - winner], -change)
        for seat, (elims, deaths, damage, healing) in enumerate(stats):
            agent = agents[seat]
            since["elims"][agent] += elims
            since["deaths"][agent] += deaths
            since["damage"][agent] += damage
            since["healing"][agent] += healing
        if book["matches_table"] is not None:
            names = book["team_names"]
            book["matches_table"].writerow([
                serial, book["update"], modes[mode_index]["name"], round(seconds, 1),
                "draw" if winner < 0 else names[winner], scores[0], scores[1],
                "+".join(heroes[:team_size]), "+".join(heroes[team_size:]),
                "+".join(str(int(a)) for a in sides[0]), "+".join(str(int(a)) for a in sides[1])])


def fresh_totals(agent_count, mode_count):
    """Empty running totals, for the stretch between two reports."""
    return {
        "matches": 0, "drawn": 0, "seconds": 0.0, "decisions": 0, "started": time.time(),
        "mode_matches": np.zeros(mode_count, dtype=np.int64), "mode_drawn": np.zeros(mode_count, dtype=np.int64),
        "mode_seconds": np.zeros(mode_count),
        "played": np.zeros(agent_count, dtype=np.int64), "wins": np.zeros(agent_count, dtype=np.int64),
        "losses": np.zeros(agent_count, dtype=np.int64), "draws": np.zeros(agent_count, dtype=np.int64),
        "elims": np.zeros(agent_count, dtype=np.int64), "deaths": np.zeros(agent_count, dtype=np.int64),
        "damage": np.zeros(agent_count), "healing": np.zeros(agent_count),
        "learned": np.zeros(agent_count, dtype=np.int64), "policy_loss": np.zeros(agent_count),
        "value_loss": np.zeros(agent_count), "entropy": np.zeros(agent_count), "value_fit": np.zeros(agent_count),
    }


def serve(conns, book):
    """Wait until every worker has played its matches on to the next decision.
    A worker with finished matches reports them and is handed new ones."""
    waiting = list(conns)
    while waiting:
        for conn in connection.wait(waiting):
            try:
                kind, results = conn.recv()
            except EOFError:
                raise SystemExit("a worker process stopped unexpectedly; its error is printed above")
            if kind == "need":
                record_results(book, results)
                conn.send(take_tasks(book, len(results)))
            else:
                waiting.remove(conn)


# -------------------------------------------------------------------- network

def make_player(senses, actions, cfg, device):
    """One player's network: two layers that read the senses, a memory that
    is carried from one decision to the next, a layer that reads the memory,
    then two outputs: what to do, and how well the player thinks the match is
    going (used only while learning)."""
    width, memory = int(cfg.network.width), int(cfg.network.memory)
    player = torch.nn.ModuleDict({
        "read": torch.nn.Linear(senses, width),
        "think": torch.nn.Linear(width, width),
        "memory": torch.nn.GRUCell(width, memory),
        "after": torch.nn.Linear(memory, width),
        "act": torch.nn.Linear(width, actions),
        "judge": torch.nn.Linear(width, 1),
        # how widely a player's move amounts vary around what its network proposes (learned; stored as a logarithm)
        "spread": torch.nn.ParameterDict({"log": torch.nn.Parameter(torch.full((MOVES,), math.log(float(cfg.learning.spread))))}),
    })
    torch.nn.init.orthogonal_(player["act"].weight, 0.01)        # start with no leaning toward any choice
    torch.nn.init.zeros_(player["act"].bias)
    torch.nn.init.orthogonal_(player["judge"].weight, 1.0)
    torch.nn.init.zeros_(player["judge"].bias)
    return player.to(device)


def encode(player, senses):
    return torch.relu(player["think"](torch.relu(player["read"](senses))))


def decide(player, memory):
    """From memory to: the proposed move amounts, the leaning toward each button, and the judged value."""
    reading = torch.relu(player["after"](memory))
    out = player["act"](reading)
    return out[:, :MOVES], out[:, MOVES:], player["judge"](reading)[:, 0]


def log_spread(player):
    return player["spread"]["log"].clamp(-3.0, 0.5)


def chance_of(player, mean, leaning, moves, buttons):
    """The logarithm of how likely this network was to make these choices, and how undecided it was (entropy)."""
    logs = log_spread(player)
    chance = (-0.5 * ((moves - mean) / logs.exp()) ** 2 - logs - 0.5 * math.log(2.0 * math.pi)).sum(dim=1)
    chance = chance - torch.nn.functional.binary_cross_entropy_with_logits(leaning, buttons, reduction="none").sum(dim=1)
    undecided = (logs + 0.5 * math.log(2.0 * math.pi * math.e)).sum()
    undecided = undecided + torch.nn.functional.binary_cross_entropy_with_logits(
        leaning, torch.sigmoid(leaning), reduction="none").sum(dim=1)
    return chance, undecided


def choose(player, senses, memory):
    """One decision for a batch of seats this player sits in. Choices are
    drawn at random around what the network proposes; that is how a player
    tries things. Returns the choices, how likely they were, the judged
    value, and the new memory."""
    memory = player["memory"](encode(player, senses), memory)
    mean, leaning, value = decide(player, memory)
    moves = mean + log_spread(player).exp() * torch.randn_like(mean)
    buttons = torch.bernoulli(torch.sigmoid(leaning))
    chance, undecided = chance_of(player, mean, leaning, moves, buttons)
    return torch.cat([moves, buttons], dim=1), chance, value, memory


def replay_choices(player, senses, memory, reset, actions):
    """Run a network back over stretches of play it took part in: `senses` is
    (decisions, seats, senses). The memory starts as it was at the time and is
    cleared wherever a new match began. Returns, for every decision, how likely
    the network now is to make the choice that was made, how undecided it is,
    and its judged value."""
    steps, seats = senses.shape[0], senses.shape[1]
    seen = encode(player, senses.reshape(steps * seats, -1)).reshape(steps, seats, -1)
    memories = []
    for t in range(steps):
        memory = player["memory"](seen[t], memory * (1.0 - reset[t]).unsqueeze(1))
        memories.append(memory)
    mean, leaning, value = decide(player, torch.stack(memories).reshape(steps * seats, -1))
    flat = actions.reshape(steps * seats, -1)
    chance, undecided = chance_of(player, mean, leaning, flat[:, :MOVES], flat[:, MOVES:])
    return chance.reshape(steps, seats), undecided.reshape(steps, seats), value.reshape(steps, seats)


def learn(player, optimiser, cfg, data, number):
    """Adjust one player's network using only the decisions that player made.

    data holds the last stretch of play for every seat: senses, actions, how
    likely each action was, `owner` (which player sat there at each decision),
    `reset` (a new match began), the memory at the start, and for every
    decision its `gain` (how much better the match went than the player
    judged it would) and `target` (how it went, for the judge to learn).
    Returns the losses, or None if the player made no decisions.
    """
    settings = cfg.learning
    mine = data["owner"] == number
    seats = mine.any(dim=0).nonzero(as_tuple=True)[0]
    if seats.numel() == 0:
        return None
    count = mine.sum().clamp(min=1)
    gains = data["gain"][mine]
    centre, scale = gains.mean(), gains.std().clamp(min=1e-6) if gains.numel() > 1 else 1.0
    judged, target = data["value"][mine], data["target"][mine]
    spread_of_target = target.var() if target.numel() > 1 else torch.zeros(())
    value_fit = float(1.0 - (target - judged).var() / spread_of_target) if float(spread_of_target) > 1e-12 else 0.0
    sums = {"policy_loss": 0.0, "value_loss": 0.0, "entropy": 0.0}
    rounds = 0
    for _ in range(int(settings.passes)):
        order = seats[torch.randperm(seats.numel(), device=seats.device)]
        for part in order.chunk(min(int(settings.batches), seats.numel())):
            mask = mine[:, part].float()
            share = mask.sum().clamp(min=1.0)
            chance, undecided, value = replay_choices(player, data["senses"][:, part], data["memory"][part],
                                                      data["reset"][:, part], data["actions"][:, part])
            gain = (data["gain"][:, part] - centre) / scale
            ratio = (chance - data["chance"][:, part]).exp()
            held_back = torch.min(ratio * gain, ratio.clamp(1.0 - settings.clip, 1.0 + settings.clip) * gain)
            policy_loss = -(held_back * mask).sum() / share
            value_loss = (((value - data["target"][:, part]) ** 2) * mask).sum() / share
            entropy = (undecided * mask).sum() / share
            loss = policy_loss + settings.value_weight * value_loss - settings.entropy * entropy
            optimiser.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(player.parameters(), float(settings.max_gradient))
            optimiser.step()
            sums["policy_loss"] += float(policy_loss)
            sums["value_loss"] += float(value_loss)
            sums["entropy"] += float(entropy)
            rounds += 1
    out = {name: total / max(1, rounds) for name, total in sums.items()}
    out["value_fit"] = value_fit
    out["decisions"] = int(count)
    return out


# ----------------------------------------------------------------- check-ins

def pick_device(wanted):
    if wanted == "cpu":
        return torch.device("cpu")
    if torch.cuda.is_available():                       # AMD cards also answer here, through the ROCm build of PyTorch
        return torch.device("cuda")
    if wanted == "gpu":
        raise SystemExit("run.device is gpu, but PyTorch cannot see a graphics card. On an AMD card, install the ROCm "
                         "build of PyTorch.")
    print("PyTorch cannot see a graphics card: the networks will run on the processor, which is far slower")
    return torch.device("cpu")


def save_run(folder, players, optimisers, book, senses, decisions, hours):
    """Everything needed to carry on later, written so that a crash mid-save leaves the last one intact."""
    temp = folder / "state.saving.pt"
    torch.save({
        "players": [player.state_dict() for player in players],
        "optimisers": [optimiser.state_dict() for optimiser in optimisers],
        "rating": book["rating"].copy(), "update": book["update"], "serial": book["serial"], "round": book["round"],
        "matches": book["matches"], "decisions": decisions, "hours": hours, "senses": senses, "labels": book["labels"],
    }, temp)
    os.replace(temp, folder / "state.pt")


def append_rows(path, header, rows):
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(header)
        writer.writerows(rows)


def write_reports(folder, book, players, decisions, hours):
    """Add one set of rows to each table for the stretch since the last report, and print a line."""
    since, update = book["since"], book["update"]
    took = max(time.time() - since["started"], 1e-9)
    matches, per_second = since["matches"], since["decisions"] / took
    drawn = since["drawn"] / max(1, matches)
    average = since["seconds"] / max(1, matches)
    append_rows(folder / "progress.csv",
                ["update", "hours", "matches_so_far", "decisions_so_far", "matches", "draw_share", "average_seconds",
                 "decisions_per_second", "matches_per_day"],
                [[update, round(hours, 3), book["matches"], decisions, matches, round(drawn, 4), round(average, 1),
                  int(per_second), int(matches / took * 86400)]])
    append_rows(folder / "modes.csv", ["update", "game_mode", "matches", "draw_share", "average_seconds"],
                [[update, mode["name"], int(since["mode_matches"][i]),
                  round(float(since["mode_drawn"][i]) / max(1, int(since["mode_matches"][i])), 4),
                  round(float(since["mode_seconds"][i]) / max(1, int(since["mode_matches"][i])), 1)]
                 for i, mode in enumerate(book["modes"])])
    rows = []
    for a, label in enumerate(book["labels"]):
        played, learned = max(1, int(since["played"][a])), max(1, int(since["learned"][a]))
        rows.append([update, a, label, round(float(book["rating"][a]), 1), int(since["played"][a]), int(since["wins"][a]),
                     int(since["losses"][a]), int(since["draws"][a]), evolve.win_share(since["wins"][a], since["losses"][a]),
                     round(since["damage"][a] / played, 1), round(since["healing"][a] / played, 1),
                     round(since["elims"][a] / played, 2), round(since["deaths"][a] / played, 2),
                     round(since["policy_loss"][a] / learned, 5), round(since["value_loss"][a] / learned, 5),
                     round(since["entropy"][a] / learned, 4), round(since["value_fit"][a] / learned, 4),
                     round(float(players[a]["spread"]["log"].detach().clamp(-3.0, 0.5).exp().mean()), 4)])
    append_rows(folder / "players.csv",
                ["update", "player", "label", "rating", "matches", "wins", "losses", "draws", "win_share", "damage_per_match",
                 "healing_per_match", "elims_per_match", "deaths_per_match", "policy_loss", "value_loss", "entropy",
                 "value_fit", "move_spread"], rows)
    best, worst = int(np.argmax(book["rating"])), int(np.argmin(book["rating"]))
    print(f"update {update}: {hours:.2f} hours, {book['matches']} matches so far; since the last report {matches} matches, "
          f"{drawn:.0%} drawn, average {average:.0f}s of play, {per_second:,.0f} decisions a second "
          f"({matches / took * 86400:,.0f} matches a day)")
    print(f"  top {book['labels'][best]} {book['rating'][best]:.0f}, bottom {book['labels'][worst]} {book['rating'][worst]:.0f}")


def main():
    parser = argparse.ArgumentParser(description="A ranked ladder of players that learn by deep learning.")
    parser.add_argument("settings", nargs="?", default=str(Path(__file__).resolve().parents[2] / "config" / "training" / "learn.yaml"), help="the YAML settings file")
    parser.add_argument("--plan", action="store_true", help="show how big the run is, then stop")
    args = parser.parse_args()
    cfg = load_settings(args.settings)
    game = describe_game(cfg)
    spec, roster, labels = game["spec"], game["roster"], game["labels"]
    agent_count, lobby, team_size = game["agent_count"], game["lobby"], game["team_size"]
    if agent_count < lobby:
        raise SystemExit(f"{agent_count} players is too few for matches of {lobby}")
    workers = int(cfg.run.workers) or max(1, (os.cpu_count() or 2) - 1)
    per_worker, rollout = int(cfg.play.matches_per_worker), int(cfg.play.rollout)
    matches_at_once = workers * per_worker
    seats = matches_at_once * lobby
    senses, actions = int(spec["senses"]), int(spec["actions"])

    torch.manual_seed(int(cfg.run.seed))
    device = pick_device(cfg.run.device)
    if device.type != "cpu":
        torch.set_num_threads(1)                        # leave the processor to the matches
    players = [make_player(senses, actions, cfg, device) for _ in range(agent_count)]
    optimisers = [torch.optim.Adam(player.parameters(), lr=float(cfg.learning.rate), eps=1e-5) for player in players]
    numbers = sum(p.numel() for p in players[0].parameters())

    role_sizes = [str(sum(1 for h in roster["heroes"] if roster["role_of"][h] == r)) + " " + r for r in roster["roles"]]
    print("roster: " + str(len(roster["heroes"])) + " heroes (" + ", ".join(role_sizes) + ")")
    print(f"players: {agent_count}, each its own network of {numbers:,} numbers ({senses} senses, memory {cfg.network.memory})")
    for label in labels[:24]:
        print("  " + label)
    if agent_count > 24:
        print(f"  ... and {agent_count - 24} more")
    print("game modes, in equal numbers: " + ", ".join(m["name"] + " on " + m["map"] for m in spec["modes"]))
    print(f"play: {workers} workers x {per_worker} matches = {matches_at_once} matches side by side, networks on {device}")
    print(f"each update: {rollout} decisions a seat, {rollout * seats:,} decisions in all "
          f"({rollout * seats * senses * 4 / 1e9:.2f} GB held while learning); stops after update {cfg.run.updates}")
    if args.plan:
        return

    folder = Path(cfg.run.folder)
    folder.mkdir(parents=True, exist_ok=True)
    book = {
        "pending": deque(), "round": 0, "serial": 0, "matches": 0, "update": 0, "replay_due": False,
        "rating": np.full(agent_count, float(cfg.ladder.rating_start)), "rng": None, "shared": game["shared"],
        "agent_count": agent_count, "lobby": lobby, "team_size": team_size, "change": float(cfg.ladder.rating_change),
        "modes": spec["modes"], "labels": labels, "team_names": spec["teams"], "folder": folder,
        "matches_table": None, "since": fresh_totals(agent_count, len(spec["modes"])),
    }
    decisions, hours_before = 0, 0.0
    state_path = folder / "state.pt"
    if state_path.exists():
        state = torch.load(state_path, map_location=device, weights_only=False)
        if len(state["players"]) != agent_count or int(state["senses"]) != senses or list(state["labels"]) != labels:
            raise SystemExit(f"{folder} holds a run with different players or senses. Use another run.folder, or delete that one.")
        for player, optimiser, weights, optimiser_state in zip(players, optimisers, state["players"], state["optimisers"]):
            player.load_state_dict(weights)
            optimiser.load_state_dict(optimiser_state)
        book.update(rating=np.array(state["rating"], dtype=np.float64), update=int(state["update"]), serial=int(state["serial"]),
                    round=int(state["round"]), matches=int(state["matches"]))
        decisions, hours_before = int(state["decisions"]), float(state["hours"])
        print(f"carrying on {folder} from update {book['update']} ({book['matches']} matches played)")
    else:
        print(f"starting {folder}")
        (folder / "settings_used.yaml").write_text(yaml.safe_dump(cfg.model_dump(), sort_keys=False), encoding="utf-8")
        (folder / "network.json").write_text(json.dumps({
            "about": "state.pt and the files in frozen/ hold one network per player, in the order of `players`. Each is "
                     "a PyTorch state dict with the layers named in `layers`.",
            "players": labels, "senses": senses, "actions": actions, "moves": MOVES, "buttons": list(hs.BUTTONS),
            "layers": {name: list(value.shape) for name, value in players[0].state_dict().items()},
            "roster": roster["heroes"], "teams": spec["teams"], "settings": cfg.model_dump(),
        }, indent=1, default=str), encoding="utf-8")
    book["rng"] = np.random.default_rng([int(cfg.run.seed), 2, book["serial"]])

    replay_builds, project = None, game_folder(cfg)
    if cfg.checkins.replay_every > 0:
        if project is None:
            raise SystemExit("checkins.replay_every is on, but the game's heroshooter folder was not found beside this "
                             "script's folder. Keep training and heroshooter side by side in src, or set "
                             "checkins.replay_every to 0.")
        replay_builds = evolve.prepare_replays(game["shared"])
        (folder / "replays").mkdir(exist_ok=True)
    if cfg.checkins.keep_every > 0:
        (folder / "frozen").mkdir(exist_ok=True)
    matches_file = None
    if cfg.checkins.matches_table:
        new = not (folder / "matches.csv").exists()
        matches_file = open(folder / "matches.csv", "a", newline="", encoding="utf-8")
        book["matches_table"] = csv.writer(matches_file)
        if new:
            book["matches_table"].writerow(["match", "update", "game_mode", "seconds", "winner", "score_" + spec["teams"][0],
                                            "score_" + spec["teams"][1], "heroes_" + spec["teams"][0], "heroes_" + spec["teams"][1],
                                            "players_" + spec["teams"][0], "players_" + spec["teams"][1]])

    # ---- memory the workers and this process both see, and the workers themselves
    shapes = {"senses": (matches_at_once, lobby, senses), "actions": (matches_at_once, lobby, actions),
              "rewards": (matches_at_once, lobby), "done": (matches_at_once,), "owner": (matches_at_once, lobby)}
    held, blocks, area = {}, {}, {}
    for name, dtype in SHARED:
        size = int(np.prod(shapes[name])) * np.dtype(dtype).itemsize
        held[name] = shared_memory.SharedMemory(create=True, size=size)
        blocks[name] = {"name": held[name].name, "shape": shapes[name], "dtype": np.dtype(dtype).str}
        area[name] = np.ndarray(shapes[name], dtype=dtype, buffer=held[name].buf)
        area[name][...] = 0
    spawn = multiprocessing.get_context("spawn")
    conns, processes = [], []
    started = time.time()
    try:
        for w in range(workers):
            ours, theirs = spawn.Pipe()
            process = spawn.Process(target=worker_loop, daemon=True,
                                    args=(theirs, cfg, w * per_worker, per_worker, blocks, replay_builds, project))
            process.start()
            theirs.close()
            conns.append(ours)
            processes.append(process)
        for conn in conns:
            conn.send(("start", take_tasks(book, per_worker)))
        serve(conns, book)

        # ---- what is kept of one stretch of play, for every seat
        kept = {
            "senses": torch.zeros((rollout, seats, senses), device=device),
            "actions": torch.zeros((rollout, seats, actions), device=device),
            "chance": torch.zeros((rollout, seats), device=device),
            "value": torch.zeros((rollout, seats), device=device),
            "reward": torch.zeros((rollout, seats), device=device),
            "done": torch.zeros((rollout, seats), device=device),
            "reset": torch.zeros((rollout, seats), device=device),
            "owner": torch.zeros((rollout, seats), dtype=torch.long, device=device),
        }
        memory = torch.zeros((seats, int(cfg.network.memory)), device=device)
        fresh = torch.ones(seats, device=device)        # 1 where a new match has just begun, so the memory is cleared
        discount, trace = float(cfg.learning.discount), float(cfg.learning.trace)
        chosen = torch.zeros((seats, actions), device=device)
        chance = torch.zeros(seats, device=device)
        value = torch.zeros(seats, device=device)

        while book["update"] < int(cfg.run.updates):
            if cfg.checkins.replay_every > 0 and book["update"] % int(cfg.checkins.replay_every) == 0:
                book["replay_due"] = True
            memory_at_start = memory.clone()
            # ---- play: every seat makes `rollout` decisions
            with torch.no_grad():
                for t in range(rollout):
                    now = torch.tensor(area["senses"]).reshape(seats, senses).to(device)
                    owner = torch.tensor(area["owner"]).reshape(seats).long().to(device)
                    memory = memory * (1.0 - fresh).unsqueeze(1)
                    for number in range(agent_count):
                        at = (owner == number).nonzero(as_tuple=True)[0]
                        if at.numel() == 0:
                            continue
                        picked, how_likely, judged, remembered = choose(players[number], now[at], memory[at])
                        chosen[at], chance[at], value[at], memory[at] = picked, how_likely, judged, remembered
                    kept["senses"][t], kept["owner"][t], kept["reset"][t] = now, owner, fresh
                    kept["actions"][t], kept["chance"][t], kept["value"][t] = chosen, chance, value
                    area["actions"][...] = chosen.cpu().numpy().reshape(matches_at_once, lobby, actions)
                    for conn in conns:
                        conn.send(("step", None))
                    serve(conns, book)
                    kept["reward"][t] = torch.tensor(area["rewards"]).reshape(seats).to(device)
                    fresh = torch.tensor(area["done"]).float().repeat_interleave(lobby).to(device)
                    kept["done"][t] = fresh
                # ---- how each seat's match is judged to stand now, to score the last decisions against
                now = torch.tensor(area["senses"]).reshape(seats, senses).to(device)
                owner = torch.tensor(area["owner"]).reshape(seats).long().to(device)
                cleared = memory * (1.0 - fresh).unsqueeze(1)
                standing = torch.zeros(seats, device=device)
                for number in range(agent_count):
                    at = (owner == number).nonzero(as_tuple=True)[0]
                    if at.numel():
                        picked, how_likely, judged, remembered = choose(players[number], now[at], cleared[at])
                        standing[at] = judged
                # ---- for every decision: how much better things went than the player judged they would
                gain = torch.zeros((rollout, seats), device=device)
                running = torch.zeros(seats, device=device)
                for t in reversed(range(rollout)):
                    carries_on = 1.0 - kept["done"][t]
                    ahead = kept["value"][t + 1] if t + 1 < rollout else standing
                    surprise = kept["reward"][t] + discount * ahead * carries_on - kept["value"][t]
                    running = surprise + discount * trace * carries_on * running
                    gain[t] = running
            data = {"senses": kept["senses"], "actions": kept["actions"], "chance": kept["chance"], "value": kept["value"],
                    "owner": kept["owner"], "reset": kept["reset"], "memory": memory_at_start, "gain": gain,
                    "target": gain + kept["value"]}
            book["since"]["decisions"] += rollout * seats
            decisions += rollout * seats

            # ---- learn: each network from its own decisions
            for number in range(agent_count):
                learned = learn(players[number], optimisers[number], cfg, data, number)
                if learned is not None:
                    book["since"]["learned"][number] += 1
                    for name in ("policy_loss", "value_loss", "entropy", "value_fit"):
                        book["since"][name][number] += learned[name]
            book["update"] += 1

            hours = hours_before + (time.time() - started) / 3600.0
            if book["update"] % int(cfg.checkins.report_every) == 0:
                write_reports(folder, book, players, decisions, hours)
                book["since"] = fresh_totals(agent_count, len(spec["modes"]))
                if matches_file is not None:
                    matches_file.flush()
            if book["update"] % int(cfg.checkins.save_every) == 0:
                save_run(folder, players, optimisers, book, senses, decisions, hours)
            if cfg.checkins.keep_every > 0 and book["update"] % int(cfg.checkins.keep_every) == 0:
                torch.save({"players": [player.state_dict() for player in players], "labels": labels,
                            "rating": book["rating"].copy(), "update": book["update"]},
                           folder / "frozen" / f"update_{book['update']:06d}.pt")
        save_run(folder, players, optimisers, book, senses, decisions, hours_before + (time.time() - started) / 3600.0)
        print(f"done: update {book['update']}")
    except KeyboardInterrupt:
        save_run(folder, players, optimisers, book, senses, decisions, hours_before + (time.time() - started) / 3600.0)
        print(f"\nstopped at update {book['update']}; saved. Run the same command to carry on.")
    finally:
        for conn in conns:
            try:
                conn.send(("stop", None))
            except (OSError, ValueError):
                pass
        for process in processes:
            process.join(timeout=2)
            if process.is_alive():
                process.terminate()
        if matches_file is not None:
            matches_file.close()
        area.clear()
        for block in held.values():
            try:
                block.close()
            except BufferError:
                pass
            block.unlink()


if __name__ == "__main__":
    main()