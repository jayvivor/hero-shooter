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
               graphics cards. With several cards, the players are shared out
               between them.
    learning   after `play.rollout` decisions, every network learns from the
               decisions it made while alive and in play. A network whose
               matches all carried on through the stretch (no result to
               learn from) only improves its judgement of how matches go.
               With `play.overlap` on, the cards learn from one stretch of
               play while the workers play the next, so neither waits.
    rewards    a win and a loss, told when the match ends. In king of the
               hill there can be more, all off unless `learning.hill` sets
               them: the players who claimed the hill are paid as their
               team's meter fills; every player of a team pays as the
               enemy's meter fills, and while an enemy stands on a hill the
               team owns; the players on the hill who stop an enemy taking
               it, or stop an enemy winning, are paid for as long as they do.
               Standing on your own hill with no enemy on it pays nothing.
    controls   stepping, turning and looking are each a short menu
               (`controls`): do nothing, or one of a few fixed steps either
               way. A player picks one option from each menu at every
               decision, as a person holds a key or does not, and moves the
               mouse a little, a lot, or not at all. "Do not turn" is an
               option like any other, and a network starts out as likely to
               pick any option as any other. Up and down, the options are
               heights to look at (`senses.look`).
    ladder     a win adds a fixed amount of rating, a loss takes it away.
    check-ins  the run is saved as it goes and carries on from where it
               stopped; copies of every network are kept at intervals; a
               match is saved now and then as a replay the game can play.
    reports    progress.csv, players.csv, modes.csv and matches.csv.

Run it from anywhere:

    python src/training/learn.py config/training/learn.yaml          run, or carry on a run
    python src/training/learn.py config/training/learn.yaml --plan   show the size of the run and stop

Everything that can be changed is in the YAML file.

Needs: torch, hskernel, hssenses, numpy, pyyaml, pydantic (version 2), and evolve.py
beside this file. On an AMD card, install the ROCm build of PyTorch.
"""
import multiprocessing
import os

if multiprocessing.current_process().name != "MainProcess":
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(name, "1")    # before numpy loads: each worker is a process of its own

import argparse
import concurrent.futures
import contextlib
import csv
import json
import signal
import sys
import time
from collections import deque
from multiprocessing import connection, shared_memory
from pathlib import Path
from typing import Annotated, List, Literal, Optional

import numpy as np
import yaml
from pydantic import Field, ValidationError

import hskernel as hs
import hssenses

import builds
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
    gpus: int = Field(0, ge=0)


class LadderSettings(Strict):
    matchmaking: Literal["random", "rating"] = "random"
    rating_spread: float = Field(50, ge=0)
    rating_start: float = 1000
    rating_change: float = Field(10, gt=0)


class NetworkSettings(Strict):
    width: int = Field(512, ge=1)
    memory: int = Field(640, ge=1)
    thing_kinds: int = Field(0, ge=0)


class PlaySettings(Strict):
    matches: Optional[int] = Field(None, ge=1)
    matches_per_worker: int = Field(24, ge=1)
    rollout: int = Field(256, ge=2)
    overlap: bool = True
    stagger: float = Field(0.25, ge=0, lt=1)
    rest_rate: float = Field(0.25, ge=0, le=1)      # no longer used: kept so older settings files still load


Steps = Annotated[List[Annotated[float, Field(gt=0, le=1)]], Field(min_length=1)]


class ControlSettings(Strict):
    """The menu a player picks from for each control, at every decision. A
    menu is: do nothing, or one of these steps, either way. A step is a share
    of the most that control can do: 1 is full speed, the fastest turn
    (`senses.turn_speed`), or as far up or down as a view goes."""
    sidestep: Steps = [1.0]
    forward: Steps = [1.0]
    turn: Steps = [0.015, 0.03, 0.06, 0.1, 0.16, 0.24, 0.35, 0.5, 0.7, 1.0]
    look: Steps = [0.25, 0.5, 0.75, 1.0]


class HillRewards(Strict):
    holding: float = Field(0.0, ge=0)
    conceding: float = Field(0.0, ge=0)
    blocking: float = Field(0.0, ge=0)
    contested: float = Field(0.0, ge=0)


class DeathmatchRewards(Strict):
    kill: float = Field(0.0, ge=0)
    death: float = Field(0.0, ge=0)
    teammate_death: float = Field(0.0, ge=0)


class LearningSettings(Strict):
    rate: float = Field(0.00025, gt=0)
    discount: float = Field(1.0, gt=0, le=1)
    trace: float = Field(0.99, ge=0, le=1)
    clip: float = Field(0.2, gt=0)
    passes: int = Field(2, ge=1)
    batches: int = Field(4, ge=1)
    value_weight: float = Field(0.5, ge=0)
    entropy: float = Field(0.003, ge=0)
    max_gradient: float = Field(1.0, gt=0)
    spread: float = Field(0.6, gt=0)                # no longer used: kept so older settings files still load
    win: float = 1.0
    loss: float = -1.0
    draw: float = 0.0
    scoreless_draw: float | None = None      # a draw in which neither side scored; None = the same as any draw
    deathmatch: DeathmatchRewards = Field(default_factory=DeathmatchRewards)
    hill: HillRewards = Field(default_factory=HillRewards)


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
    controls: ControlSettings = Field(default_factory=ControlSettings)
    learning: LearningSettings = Field(default_factory=LearningSettings)
    checkins: CheckinSettings = Field(default_factory=CheckinSettings)


TIME_MAJOR = ("senses", "actions", "chance", "value", "owner", "reset", "done", "active", "reward", "gain", "target")   # held as (decision, seat)
SHARED = [("senses", np.float32), ("actions", np.float32), ("rewards", np.float32), ("done", np.uint8), ("owner", np.int32)]
MENUS = ("sidestep", "forward", "turn", "look")     # the controls that are a menu: right/left, forward/back, turn, look up/down
MOVES = len(MENUS)
# A network's output layers: one set of scores per menu, then a leaning per button. (The menus' layers carry
# "pick_" because a PyTorch network cannot have a layer called `forward`.)
HEADS = tuple("pick_" + name for name in MENUS) + ("buttons",)
# A seat's choices are one row: the option it picked from each menu (counted from 0), then each button (1 pressed, 0 not).


def menus_of(cfg):
    """Each menu's options, as amounts from -1 to 1: every step one way, nothing, every step the other way."""
    menus = []
    for name in MENUS:
        steps = sorted(set(float(step) for step in getattr(cfg.controls, name)))
        menus.append(np.array([-step for step in reversed(steps)] + [0.0] + steps))
    return menus


def match_columns(teams):
    """The columns of matches.csv. `ended` is rules (the match ended by its
    own rules) or cut (it ran out of time and went to the side ahead)."""
    return ["match", "update", "game_mode", "seconds", "winner", "score_" + teams[0], "score_" + teams[1],
            "heroes_" + teams[0], "heroes_" + teams[1], "players_" + teams[0], "players_" + teams[1], "ended"]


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
    # a run's build may name its content and list several maps: the kernels get one plain build per map
    cfg.run.builds = builds.expand_all(cfg.run.builds, Path(cfg.run.folder) / "builds_used")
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
    heroes = len(roster["heroes"])
    kinds = int(cfg.network.thing_kinds) or len(evolve.deployable_kinds(packs)) + 1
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
        for nth in range(int(sizes[index])):
            labels.append(variant["label"] + ("" if sizes[index] == 1 else "#" + str(nth + 1)))
    lobby = 2 * team_size
    return {
        "packs": packs, "scenes": [hssenses.Scene(build) for build in cfg.run.builds], "roster": roster, "shared": shared, "spec": spec, "variants": variants,
        "agent_variant": agent_variant, "agent_count": int(sizes.sum()), "labels": labels,
        "slots": evolve.role_slots(shared, roster), "team_size": team_size, "lobby": lobby,
        "vectors": {"hero_vectors": np.broadcast_to(np.eye(heroes), (lobby, heroes, heroes)),
                    "thing_vectors": np.broadcast_to(np.eye(kinds), (lobby, kinds, kinds))},
        "bits": (1 << np.arange(len(evolve.BUTTONS))).astype(np.float64),
        "menus": menus_of(cfg),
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


def skip_ahead(game, state):
    """Let a match run with nobody pressing anything for a random share of
    its round (up to `play.stagger`), before any player decides. Used only
    for the first match in each slot, so the first matches do not all end
    together. Nothing from this stretch is learned from."""
    share = float(game["cfg"].play.stagger)
    if share <= 0 or state["record"] is not None:
        return
    step = int(game["shared"].match.decide_every)
    longest = int(share * (state["mode"]["round_time"] or 300.0) * game["spec"]["tick_rate"] / step)
    rng = np.random.default_rng([int(game["shared"].run.seed), 5, state["serial"]])
    state["match"].step(int(rng.integers(0, longest + 1)) * step)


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
    scene = game["scenes"][state["mode_index"]]
    senses, yaw, pitch = evolve.build_senses(match, scene, game["shared"], spec, state["mode"], game["vectors"],
                                             state["last_action"], hit_from, noisy, state["pool_seats"])
    state["yaw"], state["pitch"] = yaw, pitch
    return senses


def moves_of(menus, actions):
    """The amount, -1 to 1, that each seat's pick from each menu stands for."""
    picks = np.rint(np.asarray(actions)[:, :MOVES]).astype(np.int64)
    moves = np.empty(picks.shape, dtype=np.float64)
    for k, menu in enumerate(menus):
        moves[:, k] = menu[np.clip(picks[:, k], 0, len(menu) - 1)]
    return moves


def apply_actions(game, state, actions):
    """Turn every seat's choices into inputs and play on to the next decision."""
    cfg, spec, match = game["shared"], game["spec"], state["match"]
    step = int(cfg.match.decide_every)
    turn = float(cfg.senses.turn_speed) * step / spec["tick_rate"]
    n = len(state["agents"])
    moves = moves_of(game["menus"], actions)
    buttons = actions[:, MOVES:] > 0.5
    inputs = np.empty((n, 5), dtype=np.float64)
    inputs[:, 0] = moves[:, 0]                                                   # right / left
    inputs[:, 1] = moves[:, 1]                                                   # forward / back
    inputs[:, 2] = state["yaw"] + moves[:, 2] * turn                             # turn from where it faces
    inputs[:, 3] = evolve.look_height(moves[:, 3], state["pitch"], turn, cfg)    # look up / down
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


def hill_rewards(game, state):
    """What each seat is paid for the decision just played, in king of the hill.

    Only for things that change how the hill stands (learning.hill):

      holding     a team's meter filling pays the players who made the claim
                  it rests on (those on the hill when it was taken), split
                  between them, wherever they are now. A claim is worth what
                  it led to: one that lasts two seconds pays almost nothing.
                  The amount is for a whole meter.
      conceding   the enemy's meter filling costs every player of the team.
                  The amount is for a whole meter.
      contested   an enemy standing on a hill the team owns costs every
                  player of the team, by the second, until it is seen off.
      blocking    paid by the second, split between the players doing it:
                  those on their own hill while an enemy is on it (without
                  them it would be taken), and those on an enemy's hill once
                  its meter is full (without them the enemy would win).

    Nothing is paid for standing on your own hill with no enemy on it (the
    meter fills without you), or for standing among the enemy on a hill
    that is theirs or nobody's (that changes nothing until they are cleared
    off it).
    """
    pay, mode, n = game["cfg"].learning.hill, state["mode"], len(state["agents"])
    out = np.zeros(n)
    if mode.get("kind") != "hill" or not (pay.holding or pay.conceding or pay.blocking or pay.contested):
        return out
    spec, match, team_size = game["spec"], state["match"], game["team_size"]
    names, c = spec["teams"], spec["col"]
    side = np.repeat(np.arange(2), team_size)
    hill, raw = match.objective()["hill"], match.observe()
    x, z, radius = mode["hill"]
    on = (raw[:, c["alive"]] > 0.5) & (np.hypot(raw[:, c["x"]] - x, raw[:, c["z"]] - z) <= radius)
    owner = names.index(hill["owner"]) if hill["owner"] in names else -1
    meters = [float(hill["meter"][name]) for name in names]
    was = state.get("hill_was")
    if was is None:
        was = state["hill_was"] = {"owner": -1, "meters": [0.0, 0.0], "claimed": [[], []], "on": np.zeros(n, dtype=bool)}
        state["extra_pay"] = np.zeros(n)
    if owner >= 0 and owner != was["owner"]:            # the hill has just been taken: by whom?
        takers = np.flatnonzero(on & (side == owner))
        if takers.size == 0:                            # they stepped off (or fell) in the same moment
            takers = np.flatnonzero(was["on"] & (side == owner))
        was["claimed"][owner] = [int(seat) for seat in takers]
    for team in range(2):
        filled = max(0.0, meters[team] - was["meters"][team]) / 100.0
        if filled > 0.0:
            if was["claimed"][team]:
                out[was["claimed"][team]] += pay.holding * filled / len(was["claimed"][team])
            out[side != team] -= pay.conceding * filled
    if owner >= 0:
        seconds = int(game["shared"].match.decide_every) / spec["tick_rate"]
        enemies, defenders = on & (side != owner), on & (side == owner)
        if enemies.any():
            out[side == owner] -= pay.contested * seconds
            if defenders.any():
                out[defenders] += pay.blocking * seconds / defenders.sum()
            if meters[owner] >= 100.0:
                out[enemies] += pay.blocking * seconds / enemies.sum()
    was.update(owner=owner, meters=meters, on=on)
    state["extra_pay"] += out
    return out


def deathmatch_rewards(game, state):
    """What each seat is paid for the decision just played, in team deathmatch
    (learning.deathmatch). All three sizes are given as positive numbers.

      kill             paid to the player who landed the last hit on an enemy.
      death            taken from a player each time it is defeated, however
                       that happened (leaving the map counts).
      teammate_death   taken from every other player of the team each time
                       one of them is defeated.
    """
    pay, n = game["cfg"].learning.deathmatch, len(state["agents"])
    out = np.zeros(n)
    if not state["mode"].get("deathmatch") or not (pay.kill or pay.death or pay.teammate_death):
        return out
    kills, deaths = np.zeros(n), np.zeros(n)
    for row in state["match"].stats():
        if row["number"] is not None:
            kills[row["number"]], deaths[row["number"]] = row["elims"], row["deaths"]
    was = state.get("deathmatch_was")
    if was is None:
        was = state["deathmatch_was"] = {"kills": np.zeros(n), "deaths": np.zeros(n)}
        if "extra_pay" not in state:
            state["extra_pay"] = np.zeros(n)
    new_kills, new_deaths = kills - was["kills"], deaths - was["deaths"]
    out += pay.kill * new_kills - pay.death * new_deaths
    team_size = game["team_size"]
    for side in range(2):
        seats = slice(side * team_size, (side + 1) * team_size)
        lost = new_deaths[seats].sum()
        if lost:
            out[seats] -= pay.teammate_death * (lost - new_deaths[seats])      # every death on the team but its own
    was["kills"], was["deaths"] = kills, deaths
    state["extra_pay"] += out
    return out


def match_ended(game, state):
    match, max_seconds = state["match"], game["shared"].match.max_seconds
    return bool(match.over or match.tick >= state["tick_cap"] or (max_seconds is not None and match.time >= max_seconds))


def finish_match(game, state):
    """Who won and what every seat did. Saves the replay if this match was
    being recorded. Returns (number, players, mode, winning side or -1,
    heroes, seconds, the two scores, and per seat: eliminations, deaths,
    damage, healing, and what the hill paid)."""
    spec, match = game["spec"], state["match"]
    scores = match.scores
    if match.over:
        winner = spec["teams"].index(match.winner) if match.winner in spec["teams"] else -1
    else:                                               # stopped early: the side ahead takes it
        a, b = scores[spec["teams"][0]], scores[spec["teams"][1]]
        winner = 0 if a > b else 1 if b > a else -1
    totals = [(0, 0, 0.0, 0.0, 0.0)] * len(state["agents"])
    paid = state.get("extra_pay")
    for row in match.stats():
        if row["number"] is not None:
            totals[row["number"]] = (int(row["elims"]), int(row["deaths"]), float(row["damage"]), float(row["healing"]),
                                     0.0 if paid is None else float(paid[row["number"]]))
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
            (int(scores[spec["teams"][0]]), int(scores[spec["teams"][1]])), totals, not match.over)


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
    game["cfg"] = cfg
    held = {name: attach_block(block["name"]) for name, block in blocks.items()}
    area = {name: np.ndarray(blocks[name]["shape"], dtype=blocks[name]["dtype"], buffer=held[name].buf) for name in blocks}
    team_size = game["team_size"]
    reward_for = {"win": float(cfg.learning.win), "loss": float(cfg.learning.loss), "draw": float(cfg.learning.draw)}
    reward_for["scoreless"] = reward_for["draw"] if cfg.learning.scoreless_draw is None else float(cfg.learning.scoreless_draw)
    states = [None] * count
    try:
        while True:
            message = conn.recv()
            if message[0] == "stop":
                break
            if message[0] == "start":
                for k, task in enumerate(message[1]):
                    states[k] = start_match(game, task)
                    skip_ahead(game, states[k])
                    area["owner"][first + k] = task[1]
                    area["rewards"][first + k] = 0.0
                    area["done"][first + k] = 0
            else:
                ended, results = [], []
                for k in range(count):
                    env = first + k
                    apply_actions(game, states[k], area["actions"][env])
                    area["rewards"][env] = hill_rewards(game, states[k]) + deathmatch_rewards(game, states[k])
                    if match_ended(game, states[k]):
                        result = finish_match(game, states[k])
                        winner = result[3]
                        for side in range(2):
                            outcome = "win" if winner == side else "loss" if winner >= 0 else "draw" if any(result[6]) else "scoreless"
                            area["rewards"][env, side * team_size:(side + 1) * team_size] += reward_for[outcome]
                        area["done"][env] = 1
                        ended.append(k)
                        results.append(result)
                    else:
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


# ------------------------------------------------------------------ how players move

def note_moves(since, menus, actions, owner, active):
    """Count one decision of every seat toward each player's average sidestep
    and turn, for the report. A player that turns one way as often as the
    other averages nothing; one that spins averages far from it."""
    owner = np.asarray(owner).reshape(-1).astype(np.int64)
    keep = np.asarray(active).reshape(-1) > 0.5
    moves = moves_of(menus, np.asarray(actions).reshape(owner.size, -1))
    players = since["moved"].size
    since["sidestep"] += np.bincount(owner[keep], weights=moves[keep, 0], minlength=players)
    since["turn"] += np.bincount(owner[keep], weights=moves[keep, 2], minlength=players)
    since["moved"] += np.bincount(owner[keep], minlength=players)


# --------------------------------------------------------------------- ladder
# These run in the main process. `book` is the ladder's running record.

def take_tasks(book, count):
    """The next `count` matches to start. Lobbies come a round at a time from
    evolve.make_lobbies (every player in one lobby per round), and the game
    modes are dealt out in equal numbers, as evolve deals them."""
    tasks = []
    for _ in range(count):
        if not book["pending"]:
            lobbies, fillers = evolve.make_lobbies(book["agent_count"], book["lobby"], book["rating"], book["shared"], book["rng"])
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
    for serial, agents, mode_index, winner, heroes, seconds, scores, stats, cut in results:
        agents = np.array(agents)
        sides = (agents[:team_size], agents[team_size:])
        book["matches"] += 1
        since["matches"] += 1
        since["seconds"] += seconds
        since["mode_matches"][mode_index] += 1
        since["mode_seconds"][mode_index] += seconds
        since["cut"] += int(cut)
        since["mode_cut"][mode_index] += int(cut)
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
        for seat, (elims, deaths, damage, healing, hill) in enumerate(stats):
            agent = agents[seat]
            since["elims"][agent] += elims
            since["deaths"][agent] += deaths
            since["damage"][agent] += damage
            since["healing"][agent] += healing
            since["hill"][agent] += hill
        if book["matches_table"] is not None:
            names = book["team_names"]
            book["matches_table"].writerow([
                serial, book["update"], modes[mode_index]["name"], round(seconds, 1),
                "draw" if winner < 0 else names[winner], scores[0], scores[1],
                "+".join(heroes[:team_size]), "+".join(heroes[team_size:]),
                "+".join(str(int(a)) for a in sides[0]), "+".join(str(int(a)) for a in sides[1]), "cut" if cut else "rules"])


def fresh_totals(agent_count, mode_count):
    """Empty running totals, for the stretch between two reports."""
    return {
        "matches": 0, "drawn": 0, "cut": 0, "seconds": 0.0, "decisions": 0, "started": time.time(),
        "playing": 0.0, "in_matches": 0.0, "learning": 0.0, "waiting": 0.0,      # seconds of this process's own time
        "mode_matches": np.zeros(mode_count, dtype=np.int64), "mode_drawn": np.zeros(mode_count, dtype=np.int64),
        "mode_cut": np.zeros(mode_count, dtype=np.int64),
        "mode_seconds": np.zeros(mode_count),
        "played": np.zeros(agent_count, dtype=np.int64), "wins": np.zeros(agent_count, dtype=np.int64),
        "losses": np.zeros(agent_count, dtype=np.int64), "draws": np.zeros(agent_count, dtype=np.int64),
        "elims": np.zeros(agent_count, dtype=np.int64), "deaths": np.zeros(agent_count, dtype=np.int64),
        "damage": np.zeros(agent_count), "healing": np.zeros(agent_count), "hill": np.zeros(agent_count),
        "learned": np.zeros(agent_count, dtype=np.int64), "policy_loss": np.zeros(agent_count),
        "value_loss": np.zeros(agent_count), "entropy": np.zeros(agent_count), "value_fit": np.zeros(agent_count),
        "skipped": np.zeros(agent_count, dtype=np.int64),
        "sidestep": np.zeros(agent_count), "turn": np.zeros(agent_count), "moved": np.zeros(agent_count, dtype=np.int64),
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
    then its outputs: a score for every option of every menu, a leaning
    toward every button, and how well the player thinks the match is going
    (used only while learning). `actions` is the length of a seat's row of
    choices: one per menu, then one per button."""
    width, memory = int(cfg.network.width), int(cfg.network.memory)
    sizes = [len(menu) for menu in menus_of(cfg)] + [actions - MOVES]
    player = torch.nn.ModuleDict({
        "read": torch.nn.Linear(senses, width),
        "think": torch.nn.Linear(width, width),
        "memory": torch.nn.GRUCell(width, memory),
        "after": torch.nn.Linear(memory, width),
        "judge": torch.nn.Linear(width, 1),
    })
    for name, size in zip(HEADS, sizes):
        player[name] = torch.nn.Linear(width, size)
        torch.nn.init.orthogonal_(player[name].weight, 0.01)    # start with no leaning: every option as likely as any other
        torch.nn.init.zeros_(player[name].bias)
    torch.nn.init.orthogonal_(player["judge"].weight, 0.01)     # start out judging every match even, not at random
    torch.nn.init.zeros_(player["judge"].bias)
    return player.to(device)


def encode(player, senses):
    return torch.relu(player["think"](torch.relu(player["read"](senses))))


def decide(player, memory):
    """From memory to: each menu's scores, the leaning toward each button, and the judged value."""
    reading = torch.relu(player["after"](memory))
    return [player[name](reading) for name in HEADS[:-1]], player[HEADS[-1]](reading), player["judge"](reading)[:, 0]


def draw(scores, leaning):
    """Choices drawn at random: from each menu one option, as likely as its
    score makes it, and each button pressed as often as its leaning says.
    Returns one row per seat: the options picked, then the buttons."""
    picks = []
    for menu in scores:
        chance = torch.rand_like(menu).clamp_min(1e-20)
        picks.append((menu - torch.log(-torch.log(chance))).argmax(dim=-1))       # the same as drawing by the menu's odds
    buttons = torch.bernoulli(torch.sigmoid(leaning))
    return torch.cat([torch.stack(picks, dim=-1).to(buttons.dtype), buttons], dim=-1)


def chance_of(scores, leaning, actions):
    """The logarithm of how likely these scores and leanings were to give
    these choices, and how undecided they are (entropy): most when every
    option of every menu is as likely as any other and every button is a
    coin toss, nothing when the same choices would be made every time."""
    picks, buttons = actions[..., :MOVES].long(), actions[..., MOVES:]
    chance = -torch.nn.functional.binary_cross_entropy_with_logits(leaning, buttons, reduction="none").sum(dim=-1)
    undecided = torch.nn.functional.binary_cross_entropy_with_logits(
        leaning, torch.sigmoid(leaning), reduction="none").sum(dim=-1)
    for k, menu in enumerate(scores):
        odds = torch.log_softmax(menu, dim=-1)
        chance = chance + odds.gather(-1, picks[..., k:k + 1])[..., 0]
        undecided = undecided - (odds.exp() * odds).sum(dim=-1)
    return chance, undecided


def choose(player, senses, memory):
    """One decision for a batch of seats this player sits in. Choices are
    drawn at random, by the odds the network gives them; that is how a
    player tries things. Returns the choices, how likely they were, the
    judged value, and the new memory."""
    memory = player["memory"](encode(player, senses), memory)
    scores, leaning, value = decide(player, memory)
    actions = draw(scores, leaning)
    chance, undecided = chance_of(scores, leaning, actions)
    return actions, chance, value, memory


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
    scores, leaning, value = decide(player, torch.stack(memories).reshape(steps * seats, -1))
    chance, undecided = chance_of(scores, leaning, actions.reshape(steps * seats, -1))
    return chance.reshape(steps, seats), undecided.reshape(steps, seats), value.reshape(steps, seats)


def learn(player, optimiser, cfg, data, number):
    """Adjust one player's network using only the decisions that player made.

    data holds the last stretch of play for every seat: senses, actions, how
    likely each action was, `owner` (which player sat there at each decision),
    `reset` (a new match began), `done` (the match ended), `active` (the hero
    was alive and the match in play, so the inputs counted), the memory at
    the start, and for every decision its `gain` (how much better the match
    went than the player judged it would) and `target` (how it went, for the
    judge to learn).

    The judge learns from every decision. What the player does is adjusted
    only from its active decisions, and only if something happened to it in
    the stretch: one of its matches ended, or it was paid or charged for
    something on the way (a kill, a death, the hill). With neither, the gains
    are the judge's own noise, and steering by them would be steering by
    nothing.
    Returns the losses, or None if the player made no decisions.
    """
    settings = cfg.learning
    mine = data["owner"] == number
    seats = mine.any(dim=0).nonzero(as_tuple=True)[0]
    if seats.numel() == 0:
        return None
    count = mine.sum().clamp(min=1)
    steering = mine & (data["active"] > 0.5)
    ended = bool((mine & (data["done"] > 0.5)).any())
    paid = bool((data["reward"][mine] != 0).any())
    steer = (ended or paid) and bool(steering.any())
    gains = data["gain"][steering] if steer else data["gain"][mine]
    centre = gains.mean()
    scale = gains.std().clamp(min=0.05) if gains.numel() > 1 else torch.ones((), device=gains.device)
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
            live = steering[:, part].float() if steer else torch.zeros_like(mask)
            live_share = live.sum().clamp(min=1.0)
            chance, undecided, value = replay_choices(player, data["senses"][:, part], data["memory"][part],
                                                      data["reset"][:, part], data["actions"][:, part])
            gain = (data["gain"][:, part] - centre) / scale
            ratio = (chance - data["chance"][:, part]).exp()
            held_back = torch.min(ratio * gain, ratio.clamp(1.0 - settings.clip, 1.0 + settings.clip) * gain)
            policy_loss = -(held_back * live).sum() / live_share
            value_loss = (((value - data["target"][:, part]) ** 2) * mask).sum() / share
            entropy = (undecided * live).sum() / live_share
            loss = policy_loss + settings.value_weight * value_loss - settings.entropy * entropy
            optimiser.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(player.parameters(), float(settings.max_gradient))
            optimiser.step()
            sums["policy_loss"] += policy_loss.item()
            sums["value_loss"] += value_loss.item()
            sums["entropy"] += entropy.item()
            rounds += 1
    out = {name: total / max(1, rounds) for name, total in sums.items()}
    out["value_fit"] = value_fit
    out["decisions"] = int(count)
    out["skipped"] = not steer
    return out


# ----------------------------------------------------------------- check-ins

def pick_devices(wanted, limit):
    """The devices the networks run on: every graphics card PyTorch can see
    (or the first `limit` of them), or the processor."""
    if wanted == "cpu":
        return [torch.device("cpu")]
    if torch.cuda.is_available():                       # AMD cards also answer here, through the ROCm build of PyTorch
        count = torch.cuda.device_count()
        if limit:
            count = min(count, limit)
        return [torch.device("cuda", i) for i in range(count)]
    if wanted == "gpu":
        raise SystemExit("run.device is gpu, but PyTorch cannot see a graphics card. On an AMD card, install the ROCm "
                         "build of PyTorch.")
    print("PyTorch cannot see a graphics card: the networks will run on the processor, which is far slower")
    return [torch.device("cpu")]


def new_buffers(rollout, seats, senses, actions):
    """Room for one stretch of play, for every seat, in ordinary memory. It is
    sent to the cards a player at a time when that player learns."""
    return {
        "senses": torch.zeros((rollout, seats, senses)),
        "actions": torch.zeros((rollout, seats, actions)),
        "chance": torch.zeros((rollout, seats)),
        "value": torch.zeros((rollout, seats)),
        "reward": torch.zeros((rollout, seats)),
        "done": torch.zeros((rollout, seats)),
        "active": torch.zeros((rollout, seats)),
        "reset": torch.zeros((rollout, seats)),
        "owner": torch.zeros((rollout, seats), dtype=torch.long),
    }


def stack_players(players, numbers):
    """Copies of the weights of the players in `numbers`, stacked so one card
    can run all of them at once: each network is still separate, the stack
    only lets the card do their arithmetic side by side. Made again after
    every round of learning."""
    with torch.no_grad():
        def stacked(read):
            return torch.stack([read(players[n]).detach() for n in numbers]).contiguous()
        out = {}
        for name in ("read", "think", "after", "judge"):
            out[name + "_w"] = stacked(lambda p: p[name].weight.t())
            out[name + "_b"] = stacked(lambda p: p[name].bias)[:, None, :]
        out["act_w"] = stacked(lambda p: torch.cat([p[name].weight for name in HEADS]).t())     # every output, side by side
        out["act_b"] = stacked(lambda p: torch.cat([p[name].bias for name in HEADS]))[:, None, :]
        out["sizes"] = [players[numbers[0]][name].out_features for name in HEADS]
        out["ih_w"] = stacked(lambda p: p["memory"].weight_ih.t())
        out["ih_b"] = stacked(lambda p: p["memory"].bias_ih)[:, None, :]
        out["hh_w"] = stacked(lambda p: p["memory"].weight_hh.t())
        out["hh_b"] = stacked(lambda p: p["memory"].bias_hh)[:, None, :]
        return out


def run_stacked(w, senses, memory):
    """The same arithmetic as encode, the memory cell and decide, for a stack
    of players: senses and memory are (players, seats, n)."""
    seen = torch.relu(torch.baddbmm(w["think_b"], torch.relu(torch.baddbmm(w["read_b"], senses, w["read_w"])), w["think_w"]))
    size = memory.shape[2]
    gi = torch.baddbmm(w["ih_b"], seen, w["ih_w"])
    gh = torch.baddbmm(w["hh_b"], memory, w["hh_w"])
    reset = torch.sigmoid(gi[..., :size] + gh[..., :size])                  # the cell's gates, in PyTorch's order
    keep = torch.sigmoid(gi[..., size:2 * size] + gh[..., size:2 * size])
    fresh = torch.tanh(gi[..., 2 * size:] + reset * gh[..., 2 * size:])
    memory = (1.0 - keep) * fresh + keep * memory
    reading = torch.relu(torch.baddbmm(w["after_b"], memory, w["after_w"]))
    out = torch.split(torch.baddbmm(w["act_b"], reading, w["act_w"]), w["sizes"], dim=-1)
    value = torch.baddbmm(w["judge_b"], reading, w["judge_w"])[..., 0]
    return out[:-1], out[-1], value, memory


def act(stacks, groups, place, now, owner, memory, actions, chance, value):
    """One decision for every seat. `now` (senses), `owner` (which player
    sits there) and `memory` are tensors in ordinary memory, one row per seat;
    each seat's choices, their chance and its judged value are written into
    `actions`, `chance` and `value`, and its new memory into `memory`.

    `groups` lists each card with the players whose networks it holds,
    `stacks` their stacked weights, and `place` gives each player's card and
    position on it. Each card runs all its players in one go (seats padded
    to the busiest player's count), and every card is set working before any
    result is read back, so the cards work at the same time."""
    card, slot_of = place[0][owner], place[1][owner]
    launched = []
    for g, (device, numbers) in enumerate(groups):
        at = (card == g).nonzero(as_tuple=True)[0]
        if at.numel() == 0:
            continue
        who = slot_of[at]
        order = torch.argsort(who, stable=True)
        at, who = at[order], who[order]
        counts = torch.bincount(who, minlength=len(numbers))
        first = torch.cumsum(counts, 0) - counts
        row = torch.arange(at.numel()) - first[who]
        width = int(counts.max())
        on = {"who": who.to(device), "row": row.to(device)}
        senses = torch.zeros((len(numbers), width, now.shape[1]), device=device)
        held = torch.zeros((len(numbers), width, memory.shape[1]), device=device)
        senses[on["who"], on["row"]] = now[at].to(device)
        held[on["who"], on["row"]] = memory[at].to(device)
        scores, leaning, judged, remembered = run_stacked(stacks[g], senses, held)
        picked = draw(scores, leaning)
        likely = chance_of(scores, leaning, picked)[0]
        launched.append((at, picked[on["who"], on["row"]], likely[on["who"], on["row"]], judged[on["who"], on["row"]],
                         remembered[on["who"], on["row"]]))
    for at, picked, likely, judged, remembered in launched:
        actions[at] = picked.cpu()
        chance[at] = likely.cpu()
        value[at] = judged.cpu()
        memory[at] = remembered.cpu()


def learn_group(device, numbers, stream, players, optimisers, cfg, data):
    """Every player in `numbers` learns, one after another, on `device`. Each
    is sent only the seats it sat in. Runs in a thread of its own, on a
    stream of its own, so play can use the same card meanwhile. Returns each
    player's losses (None for a player that made no decisions)."""
    results = {}
    on_card = device.type == "cuda"
    with torch.cuda.device(device) if on_card else contextlib.nullcontext():
        with torch.cuda.stream(stream) if on_card else contextlib.nullcontext():
            for number in numbers:
                cols = (data["owner"] == number).any(dim=0).nonzero(as_tuple=True)[0]
                if cols.numel() == 0:
                    results[number] = None
                    continue
                mine = {name: data[name][:, cols].to(device) for name in TIME_MAJOR}
                mine["memory"] = data["memory"][cols].to(device)
                results[number] = learn(players[number], optimisers[number], cfg, mine, number)
            if on_card:
                stream.synchronize()
    return results


def start_learning(executor, groups, streams, players, optimisers, cfg, data):
    """Set every card learning from one stretch of play. Returns the jobs, one per card."""
    return [executor.submit(timed, learn_group, device, numbers, stream, players, optimisers, cfg, data)
            for (device, numbers), stream in zip(groups, streams)]


def timed(work, *args):
    """Do the work; return what it returned and how many seconds it took."""
    began = time.time()
    out = work(*args)
    return out, time.time() - began


def wrap_up(job, book, players, stacks, groups):
    """Wait for a round of learning to end, count it, and give the networks
    that play the weights just learned."""
    since = book["since"]
    began, slowest = time.time(), 0.0
    for future in job:
        results, took = future.result()
        slowest = max(slowest, took)
        for number, learned in results.items():
            if learned is None:
                continue
            since["learned"][number] += 1
            since["skipped"][number] += int(learned["skipped"])
            for name in ("policy_loss", "value_loss", "entropy", "value_fit"):
                since[name][number] += learned[name]
    since["waiting"] += time.time() - began
    since["learning"] += slowest
    stacks[:] = [stack_players(players, numbers) for device, numbers in groups]
    book["update"] += 1


def check_in(folder, book, players, optimisers, cfg, senses, hours, matches_file):
    """After each round of learning: the reports, the save and the kept copies, when they are due."""
    update = book["update"]
    if update % int(cfg.checkins.report_every) == 0:
        write_reports(folder, book, players, book["decisions"], hours)
        book["since"] = fresh_totals(len(book["labels"]), len(book["modes"]))
        if matches_file is not None:
            matches_file.flush()
    if update % int(cfg.checkins.save_every) == 0:
        save_run(folder, players, optimisers, book, senses, book["decisions"], hours)
    if cfg.checkins.keep_every > 0 and update % int(cfg.checkins.keep_every) == 0:
        torch.save({"players": [player.state_dict() for player in players], "labels": book["labels"],
                    "rating": book["rating"].copy(), "update": update, "menus": book["menus"]},
                   folder / "frozen" / f"update_{update:06d}.pt")


def save_run(folder, players, optimisers, book, senses, decisions, hours):
    """Everything needed to carry on later, written so that a crash mid-save leaves the last one intact."""
    temp = folder / "state.saving.pt"
    torch.save({
        "players": [player.state_dict() for player in players],
        "optimisers": [optimiser.state_dict() for optimiser in optimisers],
        "rating": book["rating"].copy(), "update": book["update"], "serial": book["serial"], "round": book["round"],
        "matches": book["matches"], "decisions": decisions, "hours": hours, "senses": senses, "labels": book["labels"],
        "menus": book["menus"],
    }, temp)
    os.replace(temp, folder / "state.pt")


def append_rows(path, header, rows):
    """Add rows to a table, writing its header first if it is new. If the
    file has different columns (written by an older version), it is kept
    under a new name and a fresh table is started."""
    if path.exists():
        with open(path, newline="", encoding="utf-8") as f:
            existing = next(csv.reader(f), None)
        if existing is not None and existing != [str(h) for h in header]:
            path.rename(path.with_name(path.stem + ".before" + path.suffix))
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
                 "decisions_per_second", "matches_per_day", "cut_short",
                 # where the time went: playing (of which, waiting on the matches and senses; the rest is the
                 # networks choosing), learning (the slowest card each round), and play held up waiting for learning
                 "seconds_playing", "seconds_playing_in_matches", "seconds_learning", "seconds_waiting_for_learning"],
                [[update, round(hours, 3), book["matches"], decisions, matches, round(drawn, 4), round(average, 1),
                  int(per_second), int(matches / took * 86400), since["cut"],
                  round(since["playing"], 2), round(since["in_matches"], 2), round(since["learning"], 2), round(since["waiting"], 2)]])
    append_rows(folder / "modes.csv", ["update", "game_mode", "matches", "draw_share", "average_seconds", "cut_short"],
                [[update, mode["name"], int(since["mode_matches"][i]),
                  round(float(since["mode_drawn"][i]) / max(1, int(since["mode_matches"][i])), 4),
                  round(float(since["mode_seconds"][i]) / max(1, int(since["mode_matches"][i])), 1), int(since["mode_cut"][i])]
                 for i, mode in enumerate(book["modes"])])
    rows = []
    for a, label in enumerate(book["labels"]):
        played, learned = max(1, int(since["played"][a])), max(1, int(since["learned"][a]))
        moved = max(1, int(since["moved"][a]))
        rows.append([update, a, label, round(float(book["rating"][a]), 1), int(since["played"][a]), int(since["wins"][a]),
                     int(since["losses"][a]), int(since["draws"][a]), evolve.win_share(since["wins"][a], since["losses"][a]),
                     round(since["damage"][a] / played, 1), round(since["healing"][a] / played, 1),
                     round(since["elims"][a] / played, 2), round(since["deaths"][a] / played, 2),
                     round(since["policy_loss"][a] / learned, 5), round(since["value_loss"][a] / learned, 5),
                     round(since["entropy"][a] / learned, 4), round(since["value_fit"][a] / learned, 4),
                     int(since["skipped"][a]), round(since["sidestep"][a] / moved, 4), round(since["turn"][a] / moved, 4),
                     round(since["hill"][a] / played, 4)])
    append_rows(folder / "players.csv",
                ["update", "player", "label", "rating", "matches", "wins", "losses", "draws", "win_share", "damage_per_match",
                 "healing_per_match", "elims_per_match", "deaths_per_match", "policy_loss", "value_loss", "entropy",
                 "value_fit", "updates_without_a_result", "average_sidestep", "average_turn",
                 "extra_reward_per_match"], rows)
    best, worst = int(np.argmax(book["rating"])), int(np.argmin(book["rating"]))
    print(f"update {update}: {hours:.2f} hours, {book['matches']} matches so far; since the last report {matches} matches, "
          f"{drawn:.0%} drawn, average {average:.0f}s of play, {per_second:,.0f} decisions a second "
          f"({matches / took * 86400:,.0f} matches a day)" + (f"; {since['cut']} cut short" if since["cut"] else ""))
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
    rollout = int(cfg.play.rollout)
    if cfg.play.matches is not None:                    # a fixed number of matches, shared out between the workers
        matches_at_once = int(cfg.play.matches)
        workers = min(workers, matches_at_once)
        share = [matches_at_once // workers + (1 if w < matches_at_once % workers else 0) for w in range(workers)]
    else:
        share = [int(cfg.play.matches_per_worker)] * workers
        matches_at_once = sum(share)
    firsts = [sum(share[:w]) for w in range(workers)]
    seats = matches_at_once * lobby
    senses, actions = int(spec["senses"]), int(spec["actions"])

    torch.manual_seed(int(cfg.run.seed))
    devices = pick_devices(cfg.run.device, int(cfg.run.gpus))
    if devices[0].type != "cpu":
        torch.set_num_threads(1)                        # leave the processor to the matches
    device_of = [devices[n % len(devices)] for n in range(agent_count)]       # players are dealt out to the cards in turn
    groups = [(device, [n for n in range(agent_count) if device_of[n] == device]) for device in devices[:agent_count]]
    card_of, slot_of = [0] * agent_count, [0] * agent_count
    for g, (device, members) in enumerate(groups):
        for k, n in enumerate(members):
            card_of[n], slot_of[n] = g, k
    place = (torch.tensor(card_of, dtype=torch.long), torch.tensor(slot_of, dtype=torch.long))    # each player's card, and its place on it
    overlap = bool(cfg.play.overlap)
    players = [make_player(senses, actions, cfg, device_of[n]) for n in range(agent_count)]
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
    full_turn = np.degrees(float(cfg.senses.turn_speed) * int(cfg.match.decide_every) / spec["tick_rate"])
    turns = ", ".join(f"{step * full_turn:.3g}" for step in game["menus"][2] if step > 0)
    print("controls, one pick from each menu at every decision: "
          + ", ".join(f"{name} {len(menu)} options" for name, menu in zip(MENUS, game["menus"]))
          + f"; the turns are {turns} degrees, either way, or none")
    held_gb = rollout * seats * senses * 4 / 1e9 * (2 if overlap else 1)
    print(f"play: {matches_at_once} matches side by side, shared between {workers} workers")
    print("networks on " + ", ".join(f"{device} ({len(numbers)} players)" for device, numbers in groups)
          + (", learning while the next stretch is played" if overlap else ""))
    print(f"each update: {rollout} decisions a seat, {rollout * seats:,} decisions in all "
          f"({held_gb:.2f} GB of memory held for them); stops after update {cfg.run.updates}")
    if args.plan:
        return

    folder = Path(cfg.run.folder)
    folder.mkdir(parents=True, exist_ok=True)
    book = {
        "pending": deque(), "round": 0, "serial": 0, "matches": 0, "update": 0, "replay_due": False,
        "rating": np.full(agent_count, float(cfg.ladder.rating_start)), "rng": None, "shared": game["shared"],
        "agent_count": agent_count, "lobby": lobby, "team_size": team_size, "change": float(cfg.ladder.rating_change),
        "modes": spec["modes"], "labels": labels, "team_names": spec["teams"], "folder": folder,
        "matches_table": None, "since": fresh_totals(agent_count, len(spec["modes"])), "decisions": 0,
        "menus": [menu.tolist() for menu in game["menus"]],
    }
    hours_before = 0.0
    state_path = folder / "state.pt"
    if state_path.exists():
        state = torch.load(state_path, map_location="cpu", weights_only=False)     # each network is then copied to its own card
        if len(state["players"]) != agent_count or int(state["senses"]) != senses or list(state["labels"]) != labels:
            raise SystemExit(f"{folder} holds a run with different players or senses. Use another run.folder, or delete that one.")
        if state.get("menus") != book["menus"]:
            raise SystemExit(f"{folder} holds a run whose players chose from different menus (or from none: a run from "
                             "before controls became menus). Use another run.folder, or delete that one.")
        for player, optimiser, weights, optimiser_state in zip(players, optimisers, state["players"], state["optimisers"]):
            player.load_state_dict(weights)
            optimiser.load_state_dict(optimiser_state)
        book.update(rating=np.array(state["rating"], dtype=np.float64), update=int(state["update"]), serial=int(state["serial"]),
                    round=int(state["round"]), matches=int(state["matches"]))
        book["decisions"], hours_before = int(state["decisions"]), float(state["hours"])
        print(f"carrying on {folder} from update {book['update']} ({book['matches']} matches played)")
    else:
        print(f"starting {folder}")
        (folder / "settings_used.yaml").write_text(yaml.safe_dump(cfg.model_dump(), sort_keys=False), encoding="utf-8")
        (folder / "network.json").write_text(json.dumps({
            "about": "state.pt and the files in frozen/ hold one network per player, in the order of `players`. Each is "
                     "a PyTorch state dict with the layers named in `layers`.",
            "players": labels, "senses": senses, "actions": actions, "buttons": list(evolve.BUTTONS),
            "menus": dict(zip(MENUS, book["menus"])),
            "choices": "a seat's choices are one row: the option picked from each menu in `menus` (counted from 0), then "
                       "each button (1 pressed). A network gives a score to every option of every menu (the layers named "
                       "pick_ and the menu) and a leaning toward every button (`buttons`).",
            "layers": {name: list(value.shape) for name, value in players[0].state_dict().items()},
            "roster": roster["heroes"], "teams": spec["teams"], "settings": cfg.model_dump(),
        }, indent=1, default=str), encoding="utf-8")
    book["rng"] = np.random.default_rng([int(cfg.run.seed), 2, book["serial"]])
    stacks = [stack_players(players, numbers) for device, numbers in groups]   # what plays; remade after each round of learning
    streams = [torch.cuda.Stream(device=device) if device.type == "cuda" else None for device, numbers in groups]
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(groups))
    job = None                                                      # the round of learning under way, if any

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
        append_rows(folder / "matches.csv", match_columns(spec["teams"]), [])      # the header, if the table is new
        matches_file = open(folder / "matches.csv", "a", newline="", encoding="utf-8")
        book["matches_table"] = csv.writer(matches_file)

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
                                    args=(theirs, cfg, firsts[w], share[w], blocks, replay_builds, project))
            process.start()
            theirs.close()
            conns.append(ours)
            processes.append(process)
        for conn, count in zip(conns, share):
            conn.send(("start", take_tasks(book, count)))
        serve(conns, book)

        # ---- room for a stretch of play (two with overlap: one played into while the other is learned from)
        buffers = [new_buffers(rollout, seats, senses, actions) for _ in range(2 if overlap else 1)]
        side = 0
        memory = torch.zeros((seats, int(cfg.network.memory)))
        fresh = torch.ones(seats)                       # 1 where a new match has just begun, so the memory is cleared
        discount, trace = float(cfg.learning.discount), float(cfg.learning.trace)
        target = int(cfg.run.updates)

        while True:
            if job is not None and not overlap:         # without overlap, learning ends before play goes on
                finished, job = job, None
                wrap_up(finished, book, players, stacks, groups)
                check_in(folder, book, players, optimisers, cfg, senses, hours_before + (time.time() - started) / 3600.0, matches_file)
            under_way = 1 if job is not None else 0
            if book["update"] + under_way >= target:
                break
            if cfg.checkins.replay_every > 0 and (book["update"] + under_way) % int(cfg.checkins.replay_every) == 0:
                book["replay_due"] = True
            buf = buffers[side]
            memory_at_start = memory.clone()
            # ---- play: every seat makes `rollout` decisions
            play_began, in_matches = time.time(), 0.0
            with torch.no_grad():
                for t in range(rollout):
                    buf["senses"][t].copy_(torch.from_numpy(area["senses"]).reshape(seats, senses))
                    buf["owner"][t].copy_(torch.from_numpy(area["owner"]).reshape(seats))
                    buf["reset"][t].copy_(fresh)
                    buf["active"][t].copy_(((buf["senses"][t][:, spec["alive_col"]] > 0.5)
                                            & (buf["senses"][t][:, spec["playing_col"]] > 0.5)).float())
                    memory.mul_((1.0 - fresh).unsqueeze(1))
                    act(stacks, groups, place, buf["senses"][t], buf["owner"][t], memory,
                        buf["actions"][t], buf["chance"][t], buf["value"][t])
                    area["actions"][...] = buf["actions"][t].numpy().reshape(matches_at_once, lobby, actions)
                    note_moves(book["since"], game["menus"], area["actions"], area["owner"], buf["active"][t].numpy())
                    step_began = time.time()
                    for conn in conns:
                        conn.send(("step", None))
                    serve(conns, book)
                    in_matches += time.time() - step_began
                    buf["reward"][t].copy_(torch.from_numpy(area["rewards"]).reshape(seats))
                    fresh = torch.from_numpy(area["done"].astype(np.float32)).repeat_interleave(lobby)
                    buf["done"][t].copy_(fresh)
                # ---- how each seat's match is judged to stand now, to score the last decisions against
                now = torch.from_numpy(area["senses"]).reshape(seats, senses).clone()
                owner = torch.from_numpy(area["owner"]).reshape(seats).long()
                cleared = memory * (1.0 - fresh).unsqueeze(1)
                standing = torch.zeros(seats)
                act(stacks, groups, place, now, owner, cleared, torch.zeros((seats, actions)), torch.zeros(seats), standing)
                # ---- for every decision: how much better things went than the player judged they would
                gain = torch.zeros((rollout, seats))
                running = torch.zeros(seats)
                for t in reversed(range(rollout)):
                    carries_on = 1.0 - buf["done"][t]
                    ahead = buf["value"][t + 1] if t + 1 < rollout else standing
                    surprise = buf["reward"][t] + discount * ahead * carries_on - buf["value"][t]
                    running = surprise + discount * trace * carries_on * running
                    gain[t] = running
            data = {"senses": buf["senses"], "actions": buf["actions"], "chance": buf["chance"], "value": buf["value"],
                    "owner": buf["owner"], "reset": buf["reset"], "done": buf["done"], "active": buf["active"],
                    "reward": buf["reward"], "memory": memory_at_start, "gain": gain,
                    "target": gain + buf["value"]}
            book["since"]["playing"] += time.time() - play_began
            book["since"]["in_matches"] += in_matches
            book["since"]["decisions"] += rollout * seats
            book["decisions"] += rollout * seats

            # ---- learn: each network from its own decisions, on its own card
            if job is not None:                         # with overlap: the round started last time ends first
                finished, job = job, None
                wrap_up(finished, book, players, stacks, groups)
                check_in(folder, book, players, optimisers, cfg, senses, hours_before + (time.time() - started) / 3600.0, matches_file)
            job = start_learning(executor, groups, streams, players, optimisers, cfg, data)
            side = (side + 1) % len(buffers)

        if job is not None:
            finished, job = job, None
            wrap_up(finished, book, players, stacks, groups)
            check_in(folder, book, players, optimisers, cfg, senses, hours_before + (time.time() - started) / 3600.0, matches_file)
        save_run(folder, players, optimisers, book, senses, book["decisions"], hours_before + (time.time() - started) / 3600.0)
        print(f"done: update {book['update']}")
    except KeyboardInterrupt:
        executor.shutdown(wait=True)                    # let any learning under way finish, so the save is whole
        save_run(folder, players, optimisers, book, senses, book["decisions"], hours_before + (time.time() - started) / 3600.0)
        print(f"\nstopped at update {book['update']}; saved. Run the same command to carry on.")
    finally:
        executor.shutdown(wait=True)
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