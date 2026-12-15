"""A ranked ladder of agents that learn only by evolution.

Every agent is a small network with a memory. It sees what would be on its
screen, decides what to press ten times a second, and is never told what a
good move was. The only thing that counts is whether its team won.

    profiles   how an agent drafts: One Trick Pony, Flex Role, Main and
               Backups, Ultraflex. Fixed rules, never learned.
    draft      each team picks in turns: stubborn agents lock, flexible ones
               hover first; two locks on one hero are settled by a coin flip.
    modes      every match is played in one of several game modes (team
               deathmatch, capture the flag, king of the hill), each from its
               own build file, in equal numbers and in random order. One
               network plays them all: it is told which mode it is in, and
               the senses that belong to another mode are blanked out.
    match      played in the Rust kernel through hskernel.
    ladder     a win adds a fixed amount of rating, a loss takes it away.
    evolution  within each variant, the agents with the worst record are
               replaced by children of the ones with the best: a copy of one
               survivor, or (with `crossover`) a mix of two, then nudged.
    check-ins  each generation, the best and the worst agent on the whole
               ladder have their weights kept and one of their matches saved
               as a replay the game can play back.
    reports    tables, one set of rows per generation: team compositions,
               heroes, how far players were from what they prefer, the draft.

Run it from anywhere:

    python src/training/evolve.py config/training/evolve.yaml          run, or carry on a run
    python src/training/evolve.py config/training/evolve.yaml --plan   show the size of the run and stop

Everything that can be changed is in the YAML file.

Needs: hskernel, hssenses, numpy, pyyaml and pydantic (version 2).
"""
import os
import multiprocessing

if __name__ == "__main__" or multiprocessing.current_process().name != "MainProcess":
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(name, "1")    # before numpy loads: every worker is already a process of its own

import argparse
import csv
import gzip
import itertools
import json
import math
import struct
import sys
import time
import zlib
from multiprocessing import Pool
from pathlib import Path
from typing import Dict, List, Literal, Optional

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import hskernel as hs
import hssenses

import builds

class Strict(BaseModel):
    """A group of settings. A key the script does not know is an error."""
    model_config = ConfigDict(extra="forbid")


class RunSettings(Strict):
    folder: str = "../../data/training/evolve/runs/first"
    builds: List[str] = Field(default_factory=lambda: ["../builds/default.yaml", "../builds/ctf.yaml", "../builds/koth.yaml"], min_length=1)
    seed: int = Field(1, ge=0)
    workers: int = Field(0, ge=0)
    generations: int = Field(200, ge=1)


class ProfileSettings(Strict):
    one_trick: bool = True
    flex_role: bool = True
    main_and_backups: bool = True
    ultraflex: bool = True


class PopulationSettings(Strict):
    agents_per_variant: int = Field(4, ge=1)
    profiles: ProfileSettings = Field(default_factory=ProfileSettings)
    main_and_backups_sample: Optional[int] = Field(24, ge=1)
    main_and_backups_fraction: float = Field(1.0, gt=0, le=1)


class DraftSettings(Strict):
    team_size: int = Field(6, ge=1)
    role_slots: Optional[Dict[str, int]] = None


class LadderSettings(Strict):
    matchmaking: Literal["random", "rating"] = "random"
    rating_spread: float = Field(50, ge=0)
    rating_start: float = 1000
    rating_change: float = Field(10, gt=0)
    matches_per_agent: int = Field(30, ge=1)


class EvolutionSettings(Strict):
    survivors: float = Field(0.5, gt=0, le=1)
    mutation: float = Field(0.02, ge=0)
    mutation_scale: Literal["relative", "absolute"] = "relative"
    crossover: float = Field(0.5, ge=0, le=1)
    select_by: Literal["record", "rating", "skill"] = "record"
    skill_prior: float = Field(1.0, gt=0)
    child_rating: Literal["parent", "start"] = "parent"


class MatchSettings(Strict):
    decide_every: int = Field(6, ge=1)
    max_seconds: Optional[float] = Field(None, gt=0)


class NetworkSettings(Strict):
    encoder: int = Field(64, ge=1)
    memory: int = Field(64, ge=1)
    hero_vector: int = Field(4, ge=0)
    thing_vector: int = Field(4, ge=0)
    thing_kinds: int = Field(0, ge=0)
    initial_scale: float = Field(1.0, gt=0)


class SenseSettings(Strict):
    view_degrees: float = Field(103, gt=0, le=360)
    view_degrees_vertical: float = Field(70, gt=0, le=180)
    wall_rays: int = Field(7, ge=1)
    wall_pitches: list[float] = [0.0, -15.0, -40.0, 30.0]   # degrees: each ray is cast level, then at these heights,
                                                            # so floors, steps, ledges and low walls show up
    wall_distance: float = Field(30, gt=0)
    thing_slots: int = Field(4, ge=0)
    pack_slots: int = Field(2, ge=0)            # nearest health packs on screen; 0 = none
    own_pools: int = Field(2, ge=0)
    own_position: bool = False
    kill_feed: bool = True
    hit_direction: bool = True
    hearing: bool = True
    hearing_distance: float = Field(25, gt=0)
    turn_speed: float = Field(6.0, gt=0)
    look: Literal["point", "nudge"] = "point"


class CheckinSettings(Strict):
    freeze: bool = True
    replays: bool = True


class ReportSettings(Strict):
    detail: Literal["all", "sample", "none"] = "all"
    sample_share: float = Field(0.05, gt=0, le=1)


class Settings(Strict):
    """Everything in the YAML file. Anything left out takes the value shown here."""
    run: RunSettings = Field(default_factory=RunSettings)
    population: PopulationSettings = Field(default_factory=PopulationSettings)
    draft: DraftSettings = Field(default_factory=DraftSettings)
    ladder: LadderSettings = Field(default_factory=LadderSettings)
    evolution: EvolutionSettings = Field(default_factory=EvolutionSettings)
    match: MatchSettings = Field(default_factory=MatchSettings)
    network: NetworkSettings = Field(default_factory=NetworkSettings)
    senses: SenseSettings = Field(default_factory=SenseSettings)
    checkins: CheckinSettings = Field(default_factory=CheckinSettings)
    reports: ReportSettings = Field(default_factory=ReportSettings)


WORKER = {}          # what each worker process keeps between matches
# The buttons a network can press: the game's first seven (primary, secondary, ability_1, ability_2, ultimate,
# reload, jump). The game has sixteen; the rest (melee, ability_3 to ability_8, crouch, interact) are left out so
# that networks keep the shape they were trained with. To train heroes that use more, list more here (in the
# game's order, with no gaps) and start a new run.
BUTTONS = list(hs.BUTTONS[:7])
ANGLE = math.pi / 32767.0     # the size of one step of yaw or pitch in a replay file
CHECK_EVERY = 300             # ticks between the checksums a replay carries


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


# ------------------------------------------------------------------- profiles

def describe_roster(pack):
    """The heroes agents draft from, and their roles, as the build lists them."""
    heroes = [h["id"] for h in pack.heroes]
    role_of = {h["id"]: h["role"] for h in pack.heroes}
    roles = []
    for hero in heroes:
        if role_of[hero] not in roles:
            roles.append(role_of[hero])
    return {"heroes": heroes, "role_of": role_of, "roles": roles}


def role_slots(cfg, roster):
    """How many of each role a team wants."""
    given = cfg.draft.role_slots
    if given:
        unknown = sorted(set(given) - set(roster["roles"]))
        if unknown:
            raise SystemExit(f"draft.role_slots names roles the roster does not have: {', '.join(unknown)}")
        return {role: int(given.get(role, 0)) for role in roster["roles"]}
    size, count = cfg.draft.team_size, len(roster["roles"])
    return {role: size // count + (1 if i < size % count else 0) for i, role in enumerate(roster["roles"])}


def even_sample(combos, heroes, sample, rng):
    """Pick `sample` Main and Backups combinations so that every hero is the
    main about equally often, and a backup about equally often. Mains are
    dealt out in turn; each takes the combination whose backups have been
    used least so far. Several deals are tried and the most even one kept."""
    by_main = {}
    for at, (main, backups) in enumerate(combos):
        by_main.setdefault(main, []).append(at)
    best, best_spread = None, None
    for attempt in range(50):
        mains = {hero: 0 for hero in by_main}
        backed = {hero: 0 for hero in heroes}
        unused = {hero: list(rng.permutation(by_main[hero])) for hero in by_main}
        picked = []
        while len(picked) < sample:
            fewest = min(mains[hero] for hero in unused if unused[hero])
            waiting = [hero for hero in unused if unused[hero] and mains[hero] == fewest]
            main = waiting[int(rng.integers(len(waiting)))]
            at = min(unused[main], key=lambda i: sum(backed[b] for b in combos[i][1]))     # the first of equals; the list is shuffled
            unused[main].remove(at)
            picked.append(int(at))
            mains[main] += 1
            for backup in combos[at][1]:
                backed[backup] += 1
        spread = max(backed.values()) - min(backed.values())
        if best is None or spread < best_spread:
            best, best_spread = picked, spread
        if spread <= 1:
            break
    return [combos[i] for i in sorted(best)]


def build_variants(cfg, roster, rng):
    """Every kind of player on the ladder. Each variant gets its own agents."""
    on = cfg.population.profiles
    heroes, role_of, roles = roster["heroes"], roster["role_of"], roster["roles"]
    variants = []
    if on.one_trick:
        for hero in heroes:
            variants.append({"kind": "one_trick", "stubborn": True, "hero": hero, "label": f"one_trick:{hero}"})
    if on.flex_role:
        for role in roles:
            for stubborn in (True, False):
                mode = "stubborn" if stubborn else "flexible"
                variants.append({"kind": "flex_role", "stubborn": stubborn, "role": role, "label": f"flex_role:{role}:{mode}"})
    if on.main_and_backups:
        combos = []
        for main in heroes:
            choices = []
            for role in [role_of[main]] + [r for r in roles if r != role_of[main]]:     # the main's own role first
                options = [h for h in heroes if role_of[h] == role and h != main]
                if options:
                    choices.append(options)
            for backups in itertools.product(*choices):
                combos.append((main, list(backups)))
        sample = cfg.population.main_and_backups_sample
        if sample is not None and sample < len(combos):
            combos = even_sample(combos, heroes, int(sample), rng)
        for main, backups in combos:
            for stubborn in (True, False):
                mode = "stubborn" if stubborn else "flexible"
                variants.append({"kind": "main_and_backups", "stubborn": stubborn, "main": main, "backups": backups,
                                 "label": f"main_and_backups:{main}>{'+'.join(backups)}:{mode}"})
    if on.ultraflex:
        variants.append({"kind": "ultraflex", "stubborn": False, "label": "ultraflex"})
    if not variants:
        raise SystemExit("population.profiles turns every profile off")
    return variants


def variant_sizes(cfg, variants):
    """How many agents each variant gets. Main and Backups has far more
    variants than any other profile, so each of its variants can be given a
    fraction of the usual number (never fewer than one)."""
    usual = int(cfg.population.agents_per_variant)
    fewer = max(1, int(round(usual * cfg.population.main_and_backups_fraction)))
    return np.array([fewer if v["kind"] == "main_and_backups" else usual for v in variants], dtype=np.int64)


# ---------------------------------------------------------------------- draft

def choose_hero(profile, roster, slots, taken, claimed, rng):
    """The hero this player goes for now.

    taken: heroes teammates have locked. claimed: those, plus heroes other
    teammates are currently going for. A role is unfilled while fewer
    teammates have claimed it than the team wants.
    """
    role_of = roster["role_of"]
    free = [h for h in roster["heroes"] if h not in taken]
    need = dict(slots)
    for hero in claimed:
        need[role_of[hero]] = need.get(role_of[hero], 0) - 1
    unfilled = {role for role, short in need.items() if short > 0}
    kind = profile["kind"]

    if kind == "one_trick" and profile["hero"] in free:
        return profile["hero"]
    if kind == "main_and_backups":
        if profile["main"] in free:
            return profile["main"]
        backups = [h for h in profile["backups"] if h in free]
        for tier in ([h for h in backups if h not in claimed and role_of[h] in unfilled],
                     [h for h in backups if h not in claimed],
                     backups):
            if tier:
                own_role = [h for h in tier if role_of[h] == role_of[profile["main"]]]
                return own_role[0] if own_role else tier[int(rng.integers(len(tier)))]
    if kind == "flex_role":
        mine = [h for h in free if role_of[h] == profile["role"]]
        for tier in ([h for h in mine if h not in claimed], mine):
            if tier:
                return tier[int(rng.integers(len(tier)))]

    # Ultraflex, and anyone whose own choices are gone: fill what the team lacks.
    wanted = unfilled
    if kind == "ultraflex" and unfilled:
        most = max(need[role] for role in unfilled)
        wanted = {role for role in unfilled if need[role] == most}
    for tier in ([h for h in free if h not in claimed and role_of[h] in wanted],
                 [h for h in free if h not in claimed and role_of[h] in unfilled],
                 [h for h in free if h not in claimed],
                 free):
        if tier:
            return tier[int(rng.integers(len(tier)))]
    raise RuntimeError("the roster has fewer heroes than a team has players")


def run_draft(profiles, roster, slots, rng):
    """One team's draft. Returns the hero each player ends up on, and for each
    player a note of how it went: (the hero it first went for, coin flips it
    lost, the turn it locked on).

    It goes in turns until everyone has a hero. On a turn, a stubborn player
    tries to lock the hero it is going for. A flexible player hovers that hero
    first and tries to lock it on a later turn, unless a teammate locked it in
    between. When several players try to lock the same hero on the same turn,
    a coin flip decides who gets it; the others wait and choose again.
    (Bans would be a step before this loop.)
    """
    count = len(profiles)
    locked = [None] * count
    target = [None] * count          # the hero each player is going for
    shown = [False] * count          # whether that hero has been hovered on an earlier turn
    first = [None] * count           # the hero each player went for before anything got in the way
    lost = [0] * count
    locked_on = [0] * count
    turns = 0
    while any(hero is None for hero in locked):
        turns += 1
        taken = {hero for hero in locked if hero is not None}
        if turns > 4 * count + 8:                      # cannot happen; a guard against an endless draft
            for p in range(count):
                if locked[p] is None:
                    free = [h for h in roster["heroes"] if h not in taken]
                    locked[p] = free[int(rng.integers(len(free)))]
                    locked_on[p] = turns
                    taken.add(locked[p])
            break
        for p in range(count):                         # a hero someone else locked is no longer a target
            if locked[p] is None and target[p] in taken:
                target[p], shown[p] = None, False
        before = list(target)                          # everyone chooses from the same view of the board
        for p in range(count):
            if locked[p] is None and target[p] is None:
                claimed = set(taken)
                claimed.update(before[q] for q in range(count) if q != p and locked[q] is None and before[q] is not None)
                target[p] = choose_hero(profiles[p], roster, slots, taken, claimed, rng)
                if first[p] is None:
                    first[p] = target[p]
        attempts = {}
        for p in range(count):
            if locked[p] is not None:
                continue
            if profiles[p]["stubborn"] or shown[p]:
                attempts.setdefault(target[p], []).append(p)
            else:
                shown[p] = True                        # hover
        for hero, players in attempts.items():
            winner = players[int(rng.integers(len(players)))] if len(players) > 1 else players[0]
            locked[winner] = hero
            locked_on[winner] = turns
            for p in players:
                if p != winner:
                    lost[p] += 1
    return locked, [(first[p] or locked[p], lost[p], locked_on[p]) for p in range(count)]


def describe_fit(profile, hero, roster):
    """How the hero a player ended up on compares with what it prefers.
    Returns a short class (preferred, backup, off or ultraflex) and the same
    thing in words, naming the profile and both heroes."""
    kind, role_of = profile["kind"], roster["role_of"]
    if kind == "one_trick":
        own = profile["hero"]
        if hero == own:
            return "preferred", f"one trick for {own}, playing {own}"
        return "off", f"one trick for {own}, playing {hero} instead"
    if kind == "flex_role":
        role = profile["role"]
        if role_of[hero] == role:
            return "preferred", f"flex {role}, playing {hero} ({role})"
        return "off", f"flex {role}, playing {hero} ({role_of[hero]}) instead"
    if kind == "main_and_backups":
        main = profile["main"]
        if hero == main:
            return "preferred", f"main {main}, playing its main"
        if hero in profile["backups"]:
            return "backup", f"main {main}, playing its backup {hero}"
        return "off", f"main {main}, playing {hero}, which is neither its main nor a backup"
    return "ultraflex", f"ultraflex, playing {hero} ({role_of[hero]})"


def composition_text(heroes, roster):
    """A team's make-up by role, e.g. "2 tank / 2 dps / 2 healer"."""
    return " / ".join(str(sum(1 for h in heroes if roster["role_of"][h] == role)) + " " + role for role in roster["roles"])


# -------------------------------------------------------------------- network

MARKERS = 3            # objective markers an agent can be shown: the flag or hill, its own goal, the enemy's goal
PACK_SIZE = 5          # on screen, sine and cosine of the direction to it, distance, whether it is there to take
PACK_HEIGHT = 2.5      # a health pack shows as a marker this far above its spot, so one on a raised block can be seen
MARKER_SIZE = 5        # shown, sine and cosine of the direction to it, distance, whether the agent is at it
FLAG_SENSES = 7        # home, dropped, away, carried by us, carried by them, capture progress, time until it is back
HILL_SENSES = 15       # ours, theirs, we are claiming, they are claiming, claim progress, our meter, their meter,
                       # securing progress, overtime, sudden death, respawn penalty,
                       # the share of the time left before overtime and before sudden death,
                       # whether the hill is still locked, and the share of the lock that is left


def describe_modes(cfg, packs, teams):
    """What a match in each game mode needs to know that is fixed for the
    whole run: its build, its limits, where its objective is, and which of
    the objective senses mean something in it (the mask).

    Agents are told which kind of game they are playing (deathmatch, flag,
    hill), not which build: several builds of one mode on different maps
    share one sense, so an agent cannot tell the maps apart by it."""
    kinds = []
    for build, pack in zip(cfg.run.builds, packs):
        kind = pack.mode or Path(build).stem
        if kind not in kinds:
            kinds.append(kind)
    count = len(kinds)
    size = count + MARKERS * MARKER_SIZE + FLAG_SENSES + HILL_SENSES
    flag_at, hill_at = count + MARKERS * MARKER_SIZE, count + MARKERS * MARKER_SIZE + FLAG_SENSES
    modes, seen = [], {}
    for index, (build, pack) in enumerate(zip(cfg.run.builds, packs)):
        name = pack.mode or Path(build).stem
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1 or sum(1 for other in packs if (other.mode or "") == pack.mode) > 1:
            name = name + ":" + Path(build).stem          # two builds of one mode are told apart by their file
        zones, numbers = pack.zones, pack.mode_settings
        mask = [0.0] * size
        mask[:count] = [1.0] * count                      # every match is told which kind of game it is
        mode = {"name": name, "index": index, "slot": kinds.index(pack.mode or Path(build).stem), "build": build,
                "kind": "none", "map": pack.map,
                "deathmatch": pack.mode == "team_deathmatch",
                "packs": [(z["at"][0], z["at"][1]) for z in zones if z["name"] == "health"],     # in the order of Match.packs
                "round_time": pack.round_time, "score_to_win": pack.score_to_win}
        if pack.mode == "capture_the_flag":
            goals = {teams.index(z["team"]): (z["at"][0], z["at"][1], z["radius"]) for z in zones
                     if z["name"] == "goal" and z["team"] in teams}
            if len(goals) != 2:
                raise SystemExit(f"{build}: capture the flag needs a goal zone for each of {teams}")
            mask[count:flag_at + FLAG_SENSES] = [1.0] * (MARKERS * MARKER_SIZE + FLAG_SENSES)
            mode.update(kind="flag", goals=[goals[0], goals[1]], capture_time=float(numbers["capture_time"]),
                        flag_wait=max(float(numbers["flag_downtime"]), float(numbers["flag_return_time"] or 0.0), 1e-6))
        elif pack.mode == "king_of_the_hill":
            hill = [z for z in zones if z["name"] == "hill"]
            if not hill:
                raise SystemExit(f"{build}: king of the hill needs a zone named hill")
            mask[count:count + MARKER_SIZE] = [1.0] * MARKER_SIZE
            mask[hill_at:hill_at + HILL_SENSES] = [1.0] * HILL_SENSES
            mode.update(kind="hill", hill=(hill[0]["at"][0], hill[0]["at"][1], hill[0]["radius"]),
                        transfer_time=max(float(numbers["transfer_time"]), 1e-6),
                        unlock_time=max(float(numbers.get("unlock_time", 0.0)), 1e-6),
                        soft_limit=max(float(numbers["soft_limit"]), 1e-6), firm_limit=max(float(numbers["firm_limit"]), 1e-6))
        mode["mask"] = mask
        modes.append(mode)
    return modes, size


def deployable_kinds(packs):
    """Every kind of deployable the loaded heroes can make, by name, in a
    fixed order. A deployable's kind is its position in this list; anything
    not in it (none should be) shares the one extra kind after the end."""
    names = set()
    for pack in packs:
        for entities in hssenses.Scene(pack.build).entities:
            names.update(entities)
    return sorted(names)


def build_spec(cfg, packs, roster):
    """Everything about the shape of an agent: what it senses, and where each
    group of its numbers sits in its row of the weights file."""
    pack = packs[0]
    net, senses, team_size = cfg.network, cfg.senses, cfg.draft.team_size
    columns = list(pack.hero_columns)
    col = {name: i for i, name in enumerate(columns)}
    resources = [name for name in columns if name + "_max" in col]
    cooldowns = [col[name] for name in columns if name.startswith("cd_")]
    statuses = [col[name] for name in columns if name.startswith("status_")]
    actions = 4 + len(BUTTONS)
    hero_vec, thing_vec = int(net.hero_vector), int(net.thing_vector)
    kind_names = deployable_kinds(packs)
    thing_kinds = int(net.thing_kinds) or len(kind_names) + 1
    if thing_kinds < len(kind_names) + 1:
        raise SystemExit(f"network.thing_kinds is {thing_kinds}, but the heroes make {len(kind_names)} kinds of deployable "
                         f"(plus one for anything else): set it to at least {len(kind_names) + 1}, or to 0 for exactly that")

    half = (int(senses.wall_rays) - 1) // 2
    if half > 0:
        ring = max(2 * half + 1, int(round(2 * half * 360.0 / senses.view_degrees)))
        ray_cols = [ring - k for k in range(half, 0, -1)] + list(range(0, half + 1))       # left to right
    else:
        ring, ray_cols = 1, [0]

    allies, enemies = team_size - 1, team_size
    per_hero = 11 + len(statuses) + hero_vec
    per_thing = 6 + thing_vec
    own_pools = int(senses.own_pools)
    me = (hero_vec + len(resources) + own_pools + len(cooldowns) + len(statuses) + 4 + 3 + 1 + actions
          + (4 if senses.own_position else 0))
    game = 4 + (2 if senses.kill_feed else 0)
    teams = list(pack.map_teams)[:2]
    if len(teams) < 2:
        raise SystemExit("the map needs spawn points for two teams")
    modes, objective = describe_modes(cfg, packs, teams)
    total = (me + game + objective + len(ray_cols) * len(senses.wall_pitches) + (3 if senses.hit_direction else 0) + (4 if senses.hearing else 0)
             + int(senses.pack_slots) * PACK_SIZE + (allies + enemies) * per_hero + int(senses.thing_slots) * per_thing)

    encoder, memory = int(net.encoder), int(net.memory)
    layout, at = [], 0
    for name, shape in [("hero_vectors", (len(roster["heroes"]), hero_vec)),
                        ("thing_vectors", (thing_kinds, thing_vec)),
                        ("in_w", (total, encoder)), ("in_b", (encoder,)),
                        ("z_w", (encoder + memory, memory)), ("z_b", (memory,)),
                        ("r_w", (encoder + memory, memory)), ("r_b", (memory,)),
                        ("n_w", (encoder + memory, memory)), ("n_b", (memory,)),
                        ("out_w", (memory, actions)), ("out_b", (actions,))]:
        size = int(np.prod(shape))
        layout.append((name, shape, at, size))
        at += size
    return {
        "col": col, "resources": resources, "cooldown_cols": cooldowns, "status_cols": statuses, "actions": actions,
        "ring": ring, "ray_cols": ray_cols, "own_pools": own_pools, "allies": allies, "enemies": enemies, "per_thing": per_thing,
        "senses": total, "memory": memory, "layout": layout, "parameters": at, "teams": teams,
        "events": bool(senses.hit_direction or senses.hearing),
        "tick_rate": pack.tick_rate, "modes": modes, "objective": objective,
        "thing_kinds": thing_kinds, "thing_kind": {name: k for k, name in enumerate(kind_names)},
        # where two of an agent's own senses sit in its row: whether it is alive, and whether play is on
        "alive_col": hero_vec + len(resources) + own_pools + len(cooldowns) + len(statuses),
        "playing_col": me + 3,
    }


def random_weights(spec, count, rng, scale):
    """Brand-new agents: every number random, nothing learned."""
    out = np.zeros((count, spec["parameters"]), dtype=np.float32)
    for name, shape, at, size in spec["layout"]:
        if size == 0 or name.endswith("_b"):
            continue
        spread = 0.5 if name.endswith("_vectors") else scale / math.sqrt(shape[0])
        out[:, at:at + size] = rng.standard_normal((count, size), dtype=np.float32) * spread
    return out


def mutation_scale(spec, cfg):
    """How big a nudge each number gets, per unit of `mutation`. Relative:
    the spread each group of numbers started with, so every part of the
    network is nudged by the same share of its own size (a bias by the size
    of its layer's weights). Absolute: 1 for every number."""
    scale = np.ones(spec["parameters"], dtype=np.float32)
    if cfg.evolution.mutation_scale == "absolute":
        return scale
    spread = {}
    for name, shape, at, size in spec["layout"]:
        if name.endswith("_vectors"):
            spread[name] = 0.5
        elif not name.endswith("_b"):
            spread[name] = float(cfg.network.initial_scale) / math.sqrt(max(1, shape[0]))
    for name, shape, at, size in spec["layout"]:
        scale[at:at + size] = spread[name] if name in spread else spread[name[:-2] + "_w"]
    return scale


def unpack(block, spec):
    """A block of agents' rows as named groups, one of each per agent."""
    return {name: block[:, at:at + size].reshape((block.shape[0],) + tuple(shape)) for name, shape, at, size in spec["layout"]}


def squash(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def think(net, senses, memory):
    """One decision for every seat at once: senses and memory in, outputs and new memory out."""
    seen = np.tanh(np.matmul(senses[:, None, :], net["in_w"])[:, 0, :] + net["in_b"])
    both = np.concatenate([seen, memory], axis=1)[:, None, :]
    keep = squash(np.matmul(both, net["z_w"])[:, 0, :] + net["z_b"])
    recall = squash(np.matmul(both, net["r_w"])[:, 0, :] + net["r_b"])
    gated = np.concatenate([seen, recall * memory], axis=1)[:, None, :]
    fresh = np.tanh(np.matmul(gated, net["n_w"])[:, 0, :] + net["n_b"])
    memory = (1.0 - keep) * fresh + keep * memory
    out = np.matmul(memory[:, None, :], net["out_w"])[:, 0, :] + net["out_b"]
    return out, memory


# --------------------------------------------------------------------- senses

def wrap_angle(a):
    return (a + np.pi) % (2.0 * np.pi) - np.pi


def nearest_slots(features, mask, distance, slots):
    """For each observer, the features of its nearest `slots` targets among those
    the mask allows, nearest first, zeros where there are fewer."""
    n, width = mask.shape[0], features.shape[2]
    out = np.zeros((n, slots, width))
    if slots > 0 and mask.shape[1] > 0:
        key = np.where(mask, distance, np.inf)
        order = np.argsort(key, axis=1)[:, :slots]
        found = np.take_along_axis(key, order, axis=1) < np.inf
        picked = features[np.arange(n)[:, None], order] * found[:, :, None]
        out[:, :picked.shape[1], :] = picked
    return out.reshape(n, slots * width)


def sense_packs(match, mode, view, senses, pos, yaw, pitch, alive, half_wide, half_tall):
    """The nearest health packs on each agent's screen: where, and whether
    each is there to take. A pack behind a wall or out of view is not sensed,
    like anything else, so a player has to remember where it saw one."""
    slots, n = int(senses.pack_slots), pos.shape[0]
    spots = mode["packs"]
    if not spots:
        return np.zeros((n, slots * PACK_SIZE))
    where = np.array([(x, PACK_HEIGHT, z) for x, z in spots], dtype=np.float64)
    ready = np.array(match.packs, dtype=np.float64) <= 0.0
    eye = pos + np.array([0.0, 1.5, 0.0])
    delta = where[None, :, :] - eye[:, None, :]
    flat = np.hypot(delta[:, :, 0], delta[:, :, 2])
    distance = np.sqrt(flat ** 2 + delta[:, :, 1] ** 2)
    bearing = wrap_angle(np.arctan2(delta[:, :, 0], delta[:, :, 2]) - yaw[:, None])
    elevation = np.arctan2(delta[:, :, 1], flat) - pitch[:, None]
    seen = alive[:, None] & (np.abs(bearing) <= half_wide) & (np.abs(elevation) <= half_tall) & (distance <= 2.0 * senses.wall_distance)
    check = seen & (distance > 0.5)                    # a wall in the way hides it
    if check.any():
        i, t = np.nonzero(check)
        hidden = view.blocked([tuple(v) for v in eye[i].tolist()], [tuple(v) for v in delta[i, t].tolist()],
                               (distance[i, t] - 0.3).tolist())
        seen[i[hidden > 0], t[hidden > 0]] = False
    features = np.concatenate([
        np.ones((n, len(spots), 1)), np.sin(bearing)[:, :, None], np.cos(bearing)[:, :, None],
        np.minimum(flat / 30.0, 2.0)[:, :, None], np.broadcast_to(ready[None, :, None], (n, len(spots), 1)),
    ], axis=2)
    return nearest_slots(features, seen, distance, slots)


def sense_things(things, view, cfg, spec, thing_vectors, pos, yaw, pitch, alive, team, half_wide, half_tall):
    """The nearest deployables on each agent's screen: whose side, where, what kind."""
    senses = cfg.senses
    slots, n = int(senses.thing_slots), pos.shape[0]
    if slots == 0 or not things:
        return np.zeros((n, slots * spec["per_thing"]))
    where = np.array([t["pos"] for t in things], dtype=np.float64)
    side_index = np.array([spec["teams"].index(t["team"]) if t["team"] in spec["teams"] else -1 for t in things])
    other = spec["thing_kinds"] - 1
    kinds = np.array([spec["thing_kind"].get(t["name"], other) for t in things])
    eye = pos + np.array([0.0, 1.5, 0.0])
    delta = where[None, :, :] - eye[:, None, :]
    flat = np.hypot(delta[:, :, 0], delta[:, :, 2])
    distance = np.sqrt(flat ** 2 + delta[:, :, 1] ** 2)
    bearing = wrap_angle(np.arctan2(delta[:, :, 0], delta[:, :, 2]) - yaw[:, None])
    elevation = np.arctan2(delta[:, :, 1], flat) - pitch[:, None]
    seen = alive[:, None] & (np.abs(bearing) <= half_wide) & (np.abs(elevation) <= half_tall) & (distance <= 2.0 * senses.wall_distance)
    check = seen & (distance > 0.5)                    # a wall in the way hides it
    if check.any():
        i, t = np.nonzero(check)
        hidden = view.blocked([tuple(v) for v in eye[i].tolist()], [tuple(v) for v in delta[i, t].tolist()],
                               (distance[i, t] - 0.3).tolist())
        seen[i[hidden > 0], t[hidden > 0]] = False
    side = np.where(side_index[None, :] == team[:, None], 1.0, -1.0)
    features = np.concatenate([
        np.ones((n, len(things), 1)), side[:, :, None],
        np.sin(bearing)[:, :, None], np.cos(bearing)[:, :, None], elevation[:, :, None],
        np.minimum(distance / 30.0, 2.0)[:, :, None],
        thing_vectors[np.arange(n)[:, None], kinds[None, :]],
    ], axis=2)
    return nearest_slots(features, seen, distance, slots)


def place_marker(out, start, slot, pos, yaw, x, z, at_it):
    """Fill one objective marker for every agent: that it is shown, which way
    it lies from where the agent faces, how far, and whether the agent is at it."""
    dx, dz = x - pos[:, 0], z - pos[:, 2]
    bearing = wrap_angle(np.arctan2(dx, dz) - yaw)
    c = start + slot * MARKER_SIZE
    out[:, c] = 1.0
    out[:, c + 1] = np.sin(bearing)
    out[:, c + 2] = np.cos(bearing)
    out[:, c + 3] = np.minimum(np.hypot(dx, dz) / 60.0, 2.0)
    out[:, c + 4] = at_it


def sense_objective(match, spec, mode, pos, yaw, team):
    """What the game mode shows every player about its objective, the way a
    game marks it on screen whatever is in the way.

    The block has the same layout in every mode: which mode this is, three
    markers, the flag's state, the hill's state. Whatever does not belong to
    this match's mode is left at zero by the mode's mask, so one network can
    play every mode.
    """
    n = pos.shape[0]
    count = spec["objective"] - MARKERS * MARKER_SIZE - FLAG_SENSES - HILL_SENSES     # one per kind of game
    markers = count
    flag_at = count + MARKERS * MARKER_SIZE
    hill_at = flag_at + FLAG_SENSES
    out = np.zeros((n, spec["objective"]))
    out[:, mode["slot"]] = 1.0
    state = match.objective()
    if mode["kind"] == "flag":
        flag = state["flag"]
        carrier = flag["carrier"]
        carrying = np.zeros(n)
        if carrier is not None:
            carrying[carrier] = 1.0
        if flag["state"] != "away":                        # the flag, wherever it is or whoever has it
            place_marker(out, markers, 0, pos, yaw, flag["pos"][0], flag["pos"][2], carrying)
        ours = np.array([mode["goals"][t] for t in team])           # where this agent's team scores
        theirs = np.array([mode["goals"][1 - t] for t in team])     # where the other team scores
        for slot, goal in ((1, ours), (2, theirs)):
            inside = np.hypot(goal[:, 0] - pos[:, 0], goal[:, 1] - pos[:, 2]) <= goal[:, 2]
            place_marker(out, markers, slot, pos, yaw, goal[:, 0], goal[:, 1], inside)
        carried = flag["state"] == "carried" and carrier is not None
        out[:, flag_at] = flag["state"] == "home"
        out[:, flag_at + 1] = flag["state"] == "dropped"
        out[:, flag_at + 2] = flag["state"] == "away"
        if carried:
            out[:, flag_at + 3] = team == team[carrier]
            out[:, flag_at + 4] = team != team[carrier]
        out[:, flag_at + 5] = min(flag["hold"] / mode["capture_time"], 1.0)
        out[:, flag_at + 6] = min(max(flag["timer"], 0.0) / mode["flag_wait"], 1.0)
    elif mode["kind"] == "hill":
        hill = state["hill"]
        x, z, radius = mode["hill"]
        place_marker(out, markers, 0, pos, yaw, x, z, np.hypot(x - pos[:, 0], z - pos[:, 2]) <= radius)
        names = spec["teams"]
        owner = names.index(hill["owner"]) if hill["owner"] in names else -1
        claimer = names.index(hill["claimer"]) if hill["claimer"] in names else -1
        meters = np.array([hill["meter"][name] for name in names])
        out[:, hill_at] = (owner >= 0) & (team == owner)
        out[:, hill_at + 1] = (owner >= 0) & (team != owner)
        out[:, hill_at + 2] = (claimer >= 0) & (team == claimer)
        out[:, hill_at + 3] = (claimer >= 0) & (team != claimer)
        out[:, hill_at + 4] = min(hill["claim"] / mode["transfer_time"], 1.0)
        out[:, hill_at + 5] = meters[team] / 100.0
        out[:, hill_at + 6] = meters[1 - team] / 100.0
        out[:, hill_at + 7] = min(hill["secure"] / mode["transfer_time"], 1.0)
        out[:, hill_at + 8] = hill["stage"] in ("soft", "firm")
        out[:, hill_at + 9] = hill["stage"] == "firm"
        out[:, hill_at + 10] = min(hill["penalty"] / 10.0, 1.0)
        out[:, hill_at + 11] = min(max(mode["soft_limit"] - match.time, 0.0) / mode["soft_limit"], 1.0)   # the clock a player sees
        out[:, hill_at + 12] = min(max(mode["firm_limit"] - match.time, 0.0) / mode["firm_limit"], 1.0)
        opens_in = float(hill.get("opens_in", 0.0))
        out[:, hill_at + 13] = opens_in > 0.0
        out[:, hill_at + 14] = min(opens_in / mode["unlock_time"], 1.0)
    return out * np.asarray(mode["mask"])


def build_senses(match, scene, cfg, spec, mode, net, last_action, hit_from, noisy, pool_seats):
    """What each agent has to go on this decision: one row of numbers per seat.

    An agent knows its own state (including pools only its hero has, such as a
    barrier; `pool_seats` lists the seats that have one), the scoreboard, the
    game mode's objective (`mode` is this match's entry in spec["modes"]), and
    what is on its screen:
    heroes and deployables inside its field of view with no wall in the way,
    and the distance to walls across that view. Everything else is absent.
    `scene` is the hssenses.Scene for this match's build: it answers which
    walls are in the way.
    Returns the rows and each hero's current yaw and pitch.
    """
    senses, c = cfg.senses, spec["col"]
    raw = match.observe()
    n = raw.shape[0]
    rows = np.arange(n)
    team = raw[:, c["team"]].astype(np.int64)
    hero = raw[:, c["hero"]].astype(np.int64)
    alive = raw[:, c["alive"]] > 0.5
    pos = raw[:, [c["x"], c["y"], c["z"]]]
    vel = raw[:, [c["vx"], c["vy"], c["vz"]]]
    yaw, pitch = raw[:, c["yaw"]], raw[:, c["pitch"]]
    sin_yaw, cos_yaw = np.sin(yaw), np.cos(yaw)
    half_wide = math.radians(senses.view_degrees) / 2.0
    half_tall = math.radians(senses.view_degrees_vertical) / 2.0
    hero_vectors = net["hero_vectors"]
    things = match.things()
    view = scene.view(things, hero.tolist())               # the walls right now, deployed ones included
    places = [tuple(v) for v in pos.tolist()]

    # ---- where everyone is, from each agent's point of view (observer i, target j)
    delta = pos[None, :, :] - pos[:, None, :]
    flat = np.hypot(delta[:, :, 0], delta[:, :, 2])
    distance = np.sqrt(flat ** 2 + delta[:, :, 1] ** 2)
    bearing = wrap_angle(np.arctan2(delta[:, :, 0], delta[:, :, 2]) - yaw[:, None])
    elevation = np.arctan2(delta[:, :, 1], flat) - pitch[:, None]
    in_view = alive[:, None] & alive[None, :] & (np.abs(bearing) <= half_wide) & (np.abs(elevation) <= half_tall)
    on_screen = in_view & (view.visibility(places, in_view) > 0)     # walls are checked only where they could matter
    np.fill_diagonal(on_screen, False)
    same_team = team[:, None] == team[None, :]

    # ---- the agent itself
    fractions = []
    for name in spec["resources"]:
        top = raw[:, c[name + "_max"]]
        fractions.append(np.divide(raw[:, c[name]], top, out=np.zeros(n), where=top > 0))
    resources = np.stack(fractions, axis=1) if fractions else np.zeros((n, 0))
    health = fractions[spec["resources"].index("health")] if "health" in spec["resources"] else np.zeros(n)
    statuses = np.clip(raw[:, spec["status_cols"]] / 5.0, 0.0, 1.0)
    own_pools = np.zeros((n, spec["own_pools"]))          # pools only this hero has, in the order its file lists them
    for i in pool_seats:
        slot = 0
        for name, (value, top) in match.hero(i)["resources"].items():
            if name in spec["resources"]:
                continue
            if slot >= spec["own_pools"]:
                break
            own_pools[i, slot] = value / top if top > 0 else 0.0
            slot += 1
    parts = [
        hero_vectors[rows, hero], resources, own_pools, np.clip(raw[:, spec["cooldown_cols"]] / 10.0, 0.0, 1.0), statuses,
        alive[:, None], raw[:, [c["grounded"]]], raw[:, [c["busy"]]], np.clip(raw[:, [c["respawn_in"]]] / 10.0, 0.0, 1.0),
        ((vel[:, 0] * sin_yaw + vel[:, 2] * cos_yaw) / 10.0)[:, None],
        ((vel[:, 0] * cos_yaw - vel[:, 2] * sin_yaw) / 10.0)[:, None],
        (vel[:, 1] / 10.0)[:, None], pitch[:, None], last_action,
    ]
    if senses.own_position:                         # mirrored for the second team, so both see the map the same way
        flip = np.where(team == 0, 1.0, -1.0)
        parts += [(pos[:, 0] * flip / 30.0)[:, None], (pos[:, 2] * flip / 30.0)[:, None], (sin_yaw * flip)[:, None], (cos_yaw * flip)[:, None]]

    # ---- the scoreboard
    scores = match.scores
    score = np.array([scores[name] for name in spec["teams"]], dtype=np.float64)
    to_win = max(1, mode["score_to_win"])
    time_left = 1.0 - match.time / mode["round_time"] if mode["round_time"] else 0.0
    parts += [(score[team] / to_win)[:, None], (score[1 - team] / to_win)[:, None],
              np.full((n, 1), time_left), np.full((n, 1), 1.0 if match.phase == "playing" else 0.0)]
    if senses.kill_feed:
        allies_up = (same_team & alive[None, :]).sum(axis=1) - alive
        enemies_up = (~same_team & alive[None, :]).sum(axis=1)
        parts += [(allies_up / max(1, spec["allies"]))[:, None], (enemies_up / max(1, spec["enemies"]))[:, None]]

    # ---- the objective, as this match's mode shows it
    parts.append(sense_objective(match, spec, mode, pos, yaw, team))

    # ---- walls across the view
    rays = view.lidar(places, yaw.tolist(), spec["ring"], spec["ray_cols"], float(senses.wall_distance),
                      [math.radians(p) for p in senses.wall_pitches])
    parts.append(rays / senses.wall_distance)

    # ---- health packs on screen
    if senses.pack_slots:
        parts.append(sense_packs(match, mode, view, senses, pos, yaw, pitch, alive, half_wide, half_tall))

    # ---- which way damage just came from, and the nearest thing heard off screen
    if senses.hit_direction:
        got_hit = hit_from >= 0
        source = np.where(got_hit, hit_from, 0)
        parts += [got_hit[:, None], (np.sin(bearing[rows, source]) * got_hit)[:, None], (np.cos(bearing[rows, source]) * got_hit)[:, None]]
    if senses.hearing:
        radius = float(senses.hearing_distance)
        audible = noisy[None, :] & ~on_screen & (distance <= radius) & alive[:, None]
        np.fill_diagonal(audible, False)
        key = np.where(audible, distance, np.inf)
        nearest = np.argmin(key, axis=1)
        heard = key[rows, nearest] < np.inf
        parts += [heard[:, None], (np.sin(bearing[rows, nearest]) * heard)[:, None], (np.cos(bearing[rows, nearest]) * heard)[:, None],
                  (np.where(heard, distance[rows, nearest], 0.0) / radius)[:, None]]

    # ---- heroes on screen: nearest teammates, then nearest enemies
    facing = yaw[None, :] - yaw[:, None]
    pair = np.concatenate([
        np.ones((n, n, 1)),
        np.sin(bearing)[:, :, None], np.cos(bearing)[:, :, None], elevation[:, :, None],
        np.minimum(distance / 30.0, 2.0)[:, :, None],
        ((vel[None, :, 0] * sin_yaw[:, None] + vel[None, :, 2] * cos_yaw[:, None]) / 10.0)[:, :, None],
        ((vel[None, :, 0] * cos_yaw[:, None] - vel[None, :, 2] * sin_yaw[:, None]) / 10.0)[:, :, None],
        np.broadcast_to((vel[:, 1] / 10.0)[None, :, None], (n, n, 1)),
        np.sin(facing)[:, :, None], np.cos(facing)[:, :, None],
        np.broadcast_to(health[None, :, None], (n, n, 1)),
        np.broadcast_to(statuses[None, :, :], (n, n, statuses.shape[1])),
        hero_vectors[rows[:, None], hero[None, :]],          # each observer's own idea of the target's hero
    ], axis=2)
    parts.append(nearest_slots(pair, on_screen & same_team, distance, spec["allies"]))
    parts.append(nearest_slots(pair, on_screen & ~same_team, distance, spec["enemies"]))

    # ---- deployables on screen
    parts.append(sense_things(things, view, cfg, spec, net["thing_vectors"], pos, yaw, pitch, alive, team, half_wide, half_tall))

    out = np.concatenate([np.asarray(p, dtype=np.float32) for p in parts], axis=1)
    if out.shape[1] != spec["senses"]:
        raise RuntimeError(f"the senses came to {out.shape[1]} numbers but the networks were sized for {spec['senses']}")
    return out, yaw, pitch


# ---------------------------------------------------------------------- match

def worker_setup(cfg, spec, variants, agent_variant, weights_path, agent_count):
    """Run once in each worker process: load every mode's build and open the weights file."""
    packs = [hs.load(build) for build in cfg.run.builds]
    roster = describe_roster(packs[0])
    WORKER.update(
        cfg=cfg, spec=spec, variants=variants, agent_variant=agent_variant, packs=packs, roster=roster,
        scenes=[hssenses.Scene(build) for build in cfg.run.builds],
        slots=role_slots(cfg, roster),
        weights=np.memmap(weights_path, dtype=np.float32, mode="r", shape=(agent_count, spec["parameters"])),
    )


LOOK_LIMIT = 1.4              # how far up or down a view can tilt, radians


def look_height(amount, pitch, turn, cfg):
    """Where a view tilts to this decision. `amount` is the up/down choice, -1..1.

    point (senses.look): the choice is a height to look at. 0 is level, 1 and
    -1 are as far up and down as a view goes, and the view swings there no
    faster than it can turn. Small amounts stay close to level (a quarter of
    the way out is about 5 degrees, half way about 18, three quarters about
    40), so a player that has not learned where to look still keeps level
    ground on its screen most of the time.

    nudge: the choice tilts the view up or down from where it is, as turning
    does. Tilts add up, so a small steady leaning ends against the limit.
    """
    if cfg.senses.look == "nudge":
        return np.clip(pitch + amount * turn, -LOOK_LIMIT, LOOK_LIMIT)
    wanted = LOOK_LIMIT * (0.25 * amount + 0.75 * amount ** 3)
    return pitch + np.clip(wanted - pitch, -turn, turn)


def round_inputs(inputs):
    """Round inputs to what a replay file can hold, exactly as the game server
    does for a person's input, so a saved match plays back the same. Returns
    the rounded inputs to use, and the whole numbers a replay stores for them."""
    packed = np.empty(inputs.shape, dtype=np.int64)
    packed[:, 0] = np.rint(np.clip(inputs[:, 0], -1.0, 1.0) * 127)
    packed[:, 1] = np.rint(np.clip(inputs[:, 1], -1.0, 1.0) * 127)
    wrapped = (inputs[:, 2] + math.pi) % (2 * math.pi) - math.pi
    packed[:, 2] = np.clip(np.rint(wrapped / ANGLE), -32767, 32767)
    packed[:, 3] = np.clip(np.rint(np.clip(inputs[:, 3], -1.5, 1.5) / ANGLE), -32767, 32767)
    packed[:, 4] = inputs[:, 4]
    used = np.empty(inputs.shape, dtype=np.float64)
    used[:, 0] = packed[:, 0] / 127.0
    used[:, 1] = packed[:, 1] / 127.0
    used[:, 2] = packed[:, 2] * ANGLE
    used[:, 3] = packed[:, 3] * ANGLE
    used[:, 4] = packed[:, 4]
    return used, packed


def world_checksum(match, spec, entities):
    """The number heroshooter.replay.checksum gives for this moment, worked out
    from what hskernel reports. A replay carries these so playback can tell
    whether it is still the match that was recorded."""
    raw, c = match.observe(), spec["col"]
    parts = [struct.pack("<I", match.tick)]
    for i, entity in enumerate(entities):
        health = float(raw[i, c["health"]]) if "health" in c else 0.0
        parts.append(struct.pack("<I5d", entity, raw[i, c["x"]], raw[i, c["y"]], raw[i, c["z"]], raw[i, c["yaw"]], health))
    scores = match.scores
    for team in sorted(scores):
        parts.append(f"{team}{scores[team]}".encode())
    return zlib.crc32(b"".join(parts))


def play_lobby(task, record=None):
    """One ranked match: draft both teams, play it in the task's game mode,
    report who won and what every player did. The draft does not know the mode.

    record: when given, the match is also saved as a replay. It is a dict
    with `path`, the agent to `follow`, a `note` for the replay list, and
    `builds`: what prepare_replays returned.
    """
    generation, round_index, lobby_index, agents, mode_index = task
    mode = WORKER["spec"]["modes"][mode_index]
    cfg, spec, roster = WORKER["cfg"], WORKER["spec"], WORKER["roster"]
    team_size = cfg.draft.team_size
    rng = np.random.default_rng([cfg.run.seed, 3, generation, round_index, lobby_index])

    picks, draft_notes = [], []
    for side in range(2):
        seats = agents[side * team_size:(side + 1) * team_size]
        profiles = [WORKER["variants"][WORKER["agent_variant"][a]] for a in seats]
        heroes, notes = run_draft(profiles, roster, WORKER["slots"], rng)
        picks.append(heroes)
        draft_notes += notes
    teams = {spec["teams"][0]: picks[0], spec["teams"][1]: picks[1]}
    pack = WORKER["packs"][mode_index].with_teams(teams)
    match_seed = int(rng.integers(2 ** 31 - 1))
    match = hs.Match(pack, seed=match_seed, players="all", events=spec["events"])

    net = unpack(np.array(WORKER["weights"][np.sort(np.array(agents))]), spec)       # read in file order, then put in seat order
    order = np.argsort(np.argsort(np.array(agents)))
    net = {name: group[order] for name, group in net.items()}
    n = len(agents)
    memory = np.zeros((n, spec["memory"]), dtype=np.float32)
    last_action = np.zeros((n, spec["actions"]), dtype=np.float32)
    bits = (1 << np.arange(len(BUTTONS))).astype(np.float64)
    step = int(cfg.match.decide_every)
    turn = float(cfg.senses.turn_speed) * step / spec["tick_rate"]
    max_seconds = cfg.match.max_seconds
    tick_cap = int(((mode["round_time"] or 600.0) + 30.0) * spec["tick_rate"])

    pool_seats = []                                    # seats whose hero has a pool of its own
    if spec["own_pools"] > 0:
        pool_seats = [i for i in range(n) if any(name not in spec["resources"] for name in match.hero(i)["resources"])]

    # for a replay: each seat's input whenever it changes, and a checksum every few seconds
    seat_names = [spec["teams"][side] + ":" + str(i) for side in range(2) for i in range(team_size)]
    tape = {name: {} for name in seat_names} if record is not None else None
    last_packed = [None] * n
    entities = [h["entity"] for h in match.heroes] if record is not None else None
    checks, next_check = [], CHECK_EVERY

    while not match.over and match.tick < tick_cap:
        if max_seconds is not None and match.time >= max_seconds:
            break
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
        senses, yaw, pitch = build_senses(match, WORKER["scenes"][mode_index], cfg, spec, mode, net, last_action, hit_from, noisy, pool_seats)
        out, memory = think(net, senses, memory)
        moves = np.tanh(out[:, :4])
        buttons = out[:, 4:] > 0
        inputs = np.empty((n, 5), dtype=np.float64)
        inputs[:, 0] = moves[:, 0]                                         # right / left
        inputs[:, 1] = moves[:, 1]                                         # forward / back
        inputs[:, 2] = yaw + moves[:, 2] * turn                            # turn from where it faces
        inputs[:, 3] = look_height(moves[:, 3], pitch, turn, cfg)          # look up / down
        inputs[:, 4] = buttons @ bits
        used, packed = round_inputs(inputs)
        if tape is not None:
            for i in range(n):
                now = tuple(int(v) for v in packed[i])
                if now != last_packed[i]:
                    tape[seat_names[i]][match.tick] = now
                    last_packed[i] = now
        match.set_inputs(used)
        last_action = np.concatenate([moves, buttons], axis=1).astype(np.float32)
        match.step(step)
        if tape is not None and match.tick >= next_check:
            checks.append([match.tick, world_checksum(match, spec, entities)])
            next_check = match.tick - match.tick % CHECK_EVERY + CHECK_EVERY

    scores = match.scores
    if match.over:
        winner = spec["teams"].index(match.winner) if match.winner in spec["teams"] else -1
    else:                                               # stopped early: the side ahead takes it
        a, b = scores[spec["teams"][0]], scores[spec["teams"][1]]
        winner = 0 if a > b else 1 if b > a else -1
    totals = [(0, 0, 0.0, 0.0)] * n                     # eliminations, deaths, damage, healing for each seat
    for row in match.stats():
        if row["number"] is not None:
            totals[row["number"]] = (int(row["elims"]), int(row["deaths"]), float(row["damage"]), float(row["healing"]))
    detail = {"scores": (int(scores[spec["teams"][0]]), int(scores[spec["teams"][1]])), "stats": totals, "draft": draft_notes,
              "mode": mode_index, "cut": not match.over}

    if tape is not None:
        from heroshooter.replay import save_seat_replay
        follow = seat_names[agents.index(record["follow"])] if record.get("follow") in agents else None
        made_with = record["builds"][mode_index]
        save_seat_replay(record["path"], build=mode["build"], fingerprint=made_with["fingerprint"], seed=match_seed,
                         teams=teams, inputs=tape, ticks=int(match.tick), tick_rate=int(spec["tick_rate"]),
                         checks=checks, final=world_checksum(match, spec, entities),
                         scores={team: int(score) for team, score in scores.items()}, winner=match.winner,
                         finished=bool(match.over), map_id=made_with["map"], follow=follow, note=record.get("note"))
    return (round_index, lobby_index), agents, winner, picks[0] + picks[1], float(match.time), detail


# --------------------------------------------------------------------- ladder

def make_lobbies(agent_count, lobby_size, rating, cfg, rng):
    """One round: every agent in one lobby, seats shuffled. With `random`
    matchmaking the lobbies are drawn at random; with `rating`, agents of
    similar rating are put together. When the agents do not fill the last
    lobby, some play a second match to fill it; that match does not count
    for them, so every agent's record has the same number of matches.
    Returns the lobbies and, seat by seat, whether the seat is a filler."""
    if cfg.ladder.matchmaking == "rating":
        order = np.argsort(rating + rng.normal(0.0, float(cfg.ladder.rating_spread), agent_count))
    else:
        order = rng.permutation(agent_count)
    filler = np.zeros(agent_count, dtype=bool)
    over = agent_count % lobby_size
    if over:
        extra = rng.choice(order[:agent_count - over], size=lobby_size - over, replace=False)
        order = np.concatenate([order, extra])
        filler = np.concatenate([filler, np.ones(lobby_size - over, dtype=bool)])
    order, filler = order.reshape(-1, lobby_size), filler.reshape(-1, lobby_size)
    for row in range(order.shape[0]):
        seats = rng.permutation(lobby_size)
        order[row], filler[row] = order[row][seats], filler[row][seats]
    return order, filler


def fit_skill(agent_count, matches, team_size, prior):
    """Each agent's skill, judged only from who won: the chance a team wins
    is taken to grow with the sum of its players' skills minus the other
    team's. Fitted over one generation's decided matches, so an agent is not
    credited for its teammates or blamed for them. `prior` keeps skills near
    zero where there is little evidence. Used only to choose survivors; the
    ladder's rating is untouched."""
    decided = [(agents, winner) for agents, winner in matches if winner >= 0]
    skill = np.zeros(agent_count)
    if not decided:
        return skill
    rows = len(decided)
    sides = np.zeros((rows, agent_count))
    won = np.zeros(rows)
    for r, (agents, winner) in enumerate(decided):
        np.add.at(sides[r], agents[:team_size], 1.0)
        np.add.at(sides[r], agents[team_size:], -1.0)
        won[r] = 1.0 if winner == 0 else 0.0
    for _ in range(25):                                 # Newton's method on the penalised likelihood
        chance = 1.0 / (1.0 + np.exp(-(sides @ skill)))
        gradient = sides.T @ (won - chance) - prior * skill
        weight = chance * (1.0 - chance)
        hessian = (sides * weight[:, None]).T @ sides + prior * np.eye(agent_count)
        step = np.linalg.solve(hessian, gradient)
        skill += step
        if np.abs(step).max() < 1e-6:
            break
    return skill


def evolve(weights, rating, record, born, lifetime, sizes, cfg, spec, generation, rng, skill=None):
    """Within each variant, replace the agents with the worst record by
    children of the ones with the best. A child is a copy of one survivor,
    or with chance `crossover` a mix of two (each number from one or the
    other at random), then nudged. Ties are broken at random. `sizes` is how
    many agents each variant has; a variant with a single agent is left as
    it is. Returns how many were replaced."""
    sigma = float(cfg.evolution.mutation)
    scale = mutation_scale(spec, cfg) * np.float32(sigma)
    primary = {"record": record, "rating": rating, "skill": skill}[cfg.evolution.select_by]
    coin = rng.random(len(rating))
    replaced_total = 0
    first = 0
    for size in sizes:
        size = int(size)
        members = np.arange(first, first + size)
        first += size
        keep = max(1, int(math.ceil(size * cfg.evolution.survivors)))
        if keep >= size:
            continue
        best_first = members[np.lexsort((coin[members], primary[members]))[::-1]]
        parents, replaced = best_first[:keep], best_first[keep:]
        chosen = rng.choice(parents, size=len(replaced))
        mixed = (rng.random(len(replaced)) < float(cfg.evolution.crossover)) & (len(parents) > 1)
        partner = np.array([rng.choice(parents[parents != first]) if mix else first for first, mix in zip(chosen, mixed)])
        for at in range(0, len(replaced), 64):                              # in pieces, to bound memory
            slots_now, from_now, with_now = replaced[at:at + 64], chosen[at:at + 64], partner[at:at + 64]
            lookup = np.sort(np.unique(np.concatenate([from_now, with_now])))
            rows = np.array(weights[lookup])
            source = rows[np.searchsorted(lookup, from_now)]
            other = rows[np.searchsorted(lookup, with_now)]
            take = rng.random(source.shape) < 0.5
            source = np.where(take, other, source)          # where the partner is the parent itself, nothing changes
            nudge = rng.standard_normal(source.shape, dtype=np.float32) * scale
            for k, slot in enumerate(slots_now):
                weights[int(slot)] = source[k] + nudge[k]
        rating[replaced] = rating[chosen] if cfg.evolution.child_rating == "parent" else float(cfg.ladder.rating_start)
        born[replaced] = generation + 1
        lifetime[replaced] = 0
        replaced_total += len(replaced)
    weights.flush()
    return replaced_total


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


def tally(table, key, result, numbers=()):
    """Count one more appearance under `key` in a table whose rows are
    [times, wins, losses, draws, then a running sum of each of `numbers`]."""
    row = table.setdefault(key, [0, 0, 0, 0] + [0.0] * len(numbers))
    row[0] += 1
    row[1 + ("win", "loss", "draw").index(result)] += 1
    for i, value in enumerate(numbers):
        row[4 + i] += value


def win_share(wins, losses):
    """Wins as a share of the matches that had a winner."""
    return round(float(wins) / max(1, wins + losses), 4)


def prepare_replays(cfg):
    """What a saved replay needs from the game's own Python code, for each
    mode's build: the fingerprint of the files that decide how a match plays,
    and the map's id. The game checks the fingerprint before it plays a
    replay back."""
    project = Path(__file__).resolve().parents[1]         # src, where heroshooter sits beside this script's folder
    if not (project / "heroshooter").is_dir():
        raise SystemExit("checkins.replays is on, but the game's heroshooter folder was not found beside this script's "
                         "folder. Keep training and heroshooter side by side in src, or turn checkins.replays off.")
    if str(project) not in sys.path:
        sys.path.insert(0, str(project))
    from heroshooter.packs import load_build
    from heroshooter.replay import fingerprint
    out = []
    for build in cfg.run.builds:
        pack = load_build(build)
        out.append({"fingerprint": fingerprint(pack), "map": pack.map.get("id")})
    return out


def save_state(folder, generation, rating, born, lifetime, sizes, parameters):
    temp = folder / "state.saving.npz"
    np.savez(temp, generation=generation, rating=rating, born=born, lifetime=lifetime, agent_count=int(sizes.sum()),
             parameters=parameters, sizes=sizes)
    os.replace(temp, folder / "state.npz")


def main():
    parser = argparse.ArgumentParser(description="A ranked ladder of agents that learn only by evolution.")
    parser.add_argument("settings", nargs="?", default=str(Path(__file__).resolve().parents[2] / "config" / "training" / "evolve.yaml"), help="the YAML settings file")
    parser.add_argument("--plan", action="store_true", help="show how big the run is, then stop")
    args = parser.parse_args()
    cfg = load_settings(args.settings)
    seed = int(cfg.run.seed)

    packs = [hs.load(build) for build in cfg.run.builds]
    roster = describe_roster(packs[0])
    for build, pack in zip(cfg.run.builds, packs):       # one roster and one network have to fit every mode
        other = describe_roster(pack)
        if other["heroes"] != roster["heroes"] or other["role_of"] != roster["role_of"]:
            raise SystemExit(f"{build} does not have the same heroes and roles as {cfg.run.builds[0]}; every mode must share one roster")
        if list(pack.hero_columns) != list(packs[0].hero_columns) or pack.tick_rate != packs[0].tick_rate:
            raise SystemExit(f"{build} does not share its resources, statuses and tick rate with {cfg.run.builds[0]}")
        if list(pack.map_teams)[:2] != list(packs[0].map_teams)[:2]:
            raise SystemExit(f"{build} names its teams differently from {cfg.run.builds[0]}")
    slots = role_slots(cfg, roster)
    team_size = int(cfg.draft.team_size)
    if team_size > len(roster["heroes"]):
        raise SystemExit(f"draft.team_size is {team_size} but the roster has only {len(roster['heroes'])} heroes")
    variants = build_variants(cfg, roster, np.random.default_rng([seed, 1]))
    spec = build_spec(cfg, packs, roster)
    modes = spec["modes"]
    sizes = variant_sizes(cfg, variants)                 # agents in each variant
    starts = np.concatenate([[0], np.cumsum(sizes)[:-1]])
    agent_count = int(sizes.sum())
    agent_variant = np.repeat(np.arange(len(variants)), sizes)
    lobby_size = 2 * team_size
    if agent_count < 2 * lobby_size:
        raise SystemExit(f"{agent_count} agents is too few for lobbies of {lobby_size}")
    rounds = int(cfg.ladder.matches_per_agent)
    lobbies_per_round = math.ceil(agent_count / lobby_size)
    workers = int(cfg.run.workers) or os.cpu_count() or 1

    kinds = []
    for v in variants:
        if v["kind"] not in kinds:
            kinds.append(v["kind"])
    role_sizes = [str(sum(1 for h in roster["heroes"] if roster["role_of"][h] == r)) + " " + r for r in roster["roles"]]
    wants = [str(k) + " " + r for r, k in slots.items()]
    print("roster: " + str(len(roster["heroes"])) + " heroes (" + ", ".join(role_sizes) + ")")
    print("a team wants: " + ", ".join(wants))
    for kind in kinds:
        of_kind = np.array([v["kind"] == kind for v in variants])
        each = int(sizes[of_kind][0])
        print(f"  {kind:18} {int(of_kind.sum()):6} variants x {each:3} agents = {int(sizes[of_kind].sum()):8} agents"
              + ("   (one agent each: these variants cannot evolve)" if each == 1 else ""))
    print(f"agents: {agent_count}, each {spec['parameters']} numbers ({spec['senses']} senses, memory {spec['memory']})")
    print(f"weights file: {agent_count * spec['parameters'] * 4 / 1e9:.2f} GB")
    print("game modes, in equal numbers: " + ", ".join(m["name"] + " on " + m["map"] for m in modes))
    print(f"each generation: {rounds * lobbies_per_round} matches on {workers} workers, {cfg.run.generations} generations")
    if args.plan:
        return

    folder = Path(cfg.run.folder)
    folder.mkdir(parents=True, exist_ok=True)
    weights_path = folder / "weights.dat"
    state_path = folder / "state.npz"
    shape = (agent_count, spec["parameters"])
    if state_path.exists():
        state = np.load(state_path)
        same_sizes = "sizes" not in state.files or np.array_equal(state["sizes"], sizes)
        if int(state["agent_count"]) != agent_count or int(state["parameters"]) != spec["parameters"] or not same_sizes:
            raise SystemExit(f"{folder} holds a run of a different size ({int(state['agent_count'])} agents of "
                             f"{int(state['parameters'])} numbers). Use another run.folder, or delete that one.")
        generation = int(state["generation"])
        rating, born, lifetime = state["rating"].copy(), state["born"].copy(), state["lifetime"].copy()
        weights = np.memmap(weights_path, dtype=np.float32, mode="r+", shape=shape)
        print(f"carrying on {folder} from generation {generation}")
    else:
        print(f"starting {folder}: making {agent_count} random agents")
        weights = np.memmap(weights_path, dtype=np.float32, mode="w+", shape=shape)
        init_rng = np.random.default_rng([seed, 0])
        for first in range(0, agent_count, 256):
            last = min(agent_count, first + 256)
            weights[first:last] = random_weights(spec, last - first, init_rng, float(cfg.network.initial_scale))
        weights.flush()
        generation = 0
        rating = np.full(agent_count, float(cfg.ladder.rating_start))
        born = np.zeros(agent_count, dtype=np.int64)
        lifetime = np.zeros(agent_count, dtype=np.int64)         # matches played since the agent was made
        with open(folder / "agents.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["agent", "variant", "kind", "label"])
            for a in range(agent_count):
                v = variants[agent_variant[a]]
                writer.writerow([a, int(agent_variant[a]), v["kind"], v["label"]])
        (folder / "settings_used.yaml").write_text(yaml.safe_dump(cfg.model_dump(), sort_keys=False), encoding="utf-8")
        save_state(folder, generation, rating, born, lifetime, sizes, spec["parameters"])

    change = float(cfg.ladder.rating_change)
    hero_number = {h: i for i, h in enumerate(roster["heroes"])}
    replay_info = prepare_replays(cfg) if cfg.checkins.replays else None
    if cfg.checkins.freeze:
        (folder / "frozen").mkdir(exist_ok=True)
        about = folder / "frozen" / "network.json"
        if not about.exists():                           # what is needed to load a frozen agent again
            about.write_text(json.dumps({
                "about": "Each .npy file here is one agent: a row of numbers laid out as `layout` says (name, shape), in order.",
                "layout": [[name, list(shape)] for name, shape, at, size in spec["layout"]],
                "senses": spec["senses"], "memory": spec["memory"], "actions": spec["actions"],
                "roster": roster["heroes"], "teams": spec["teams"], "modes": modes, "settings": cfg.model_dump(),
            }, indent=1), encoding="utf-8")
    if cfg.reports.detail != "none":
        (folder / "seats").mkdir(exist_ok=True)
    worker_setup(cfg, spec, variants, agent_variant, str(weights_path), agent_count)     # so this process can re-play a match itself
    WORKER["weights"] = weights
    seat_header = ["generation", "round", "lobby", "game_mode", "team", "seat", "agent", "variant", "kind", "style", "hero", "role",
                   "fit", "fit_in_words", "first_choice", "got_first_choice", "coin_flips_lost", "lock_turn", "result",
                   "team_roles", "team_stubborn", "damage", "healing", "elims", "deaths", "seconds", "score_for", "score_against"]

    while generation < int(cfg.run.generations):
        started = time.time()
        rng = np.random.default_rng([seed, 2, generation])
        wins = np.zeros(agent_count, dtype=np.int64)
        losses = np.zeros(agent_count, dtype=np.int64)
        draws = np.zeros(agent_count, dtype=np.int64)
        damage = np.zeros(agent_count)                   # per agent, summed over this generation's matches
        healing = np.zeros(agent_count)
        elims = np.zeros(agent_count, dtype=np.int64)
        deaths = np.zeros(agent_count, dtype=np.int64)
        off_preference = np.zeros(agent_count, dtype=np.int64)
        heroes_played = np.zeros((agent_count, len(roster["heroes"])), dtype=np.int32)
        last_win = np.full(agent_count, -1, dtype=np.int64)       # the number of one match each agent won, lost, played
        last_loss = np.full(agent_count, -1, dtype=np.int64)
        last_match = np.full(agent_count, -1, dtype=np.int64)
        wins_in = np.zeros((agent_count, len(modes)), dtype=np.int32)       # per agent, per game mode
        losses_in = np.zeros((agent_count, len(modes)), dtype=np.int32)
        total = rounds * lobbies_per_round
        outcome = np.full(total, -2, dtype=np.int8)
        mode_of_match = np.zeros(total, dtype=np.int8)
        round_lobbies, round_fillers, skill_matches = [], [], []
        cut_short = 0
        compositions, stubborn_table, hero_table, fit_table, draft_table, mode_table = {}, {}, {}, {}, {}, {}
        played = drawn = 0
        seconds_played = 0.0
        last_report = started
        seat_file = seat_rows = None
        if cfg.reports.detail != "none":
            seat_file = gzip.open(folder / "seats" / f"generation_{generation:05d}.csv.gz", "wt", newline="", encoding="utf-8")
            seat_rows = csv.writer(seat_file)
            seat_rows.writerow(seat_header)
        # a fresh set of workers each generation, so they see the weights evolution just wrote
        with Pool(workers, initializer=worker_setup, initargs=(cfg, spec, variants, agent_variant, str(weights_path), agent_count)) as pool:
            for round_index in range(rounds):
                lobbies, fillers = make_lobbies(agent_count, lobby_size, rating, cfg, rng)
                round_lobbies.append(lobbies)
                round_fillers.append(fillers)
                # the modes in equal numbers, dealt out to this round's lobbies at random
                dealt_modes = (np.arange(len(lobbies)) + round_index) % len(modes)
                rng.shuffle(dealt_modes)
                mode_of_match[round_index * lobbies_per_round:round_index * lobbies_per_round + len(lobbies)] = dealt_modes
                tasks = [(generation, round_index, i, [int(a) for a in lobby], int(dealt_modes[i])) for i, lobby in enumerate(lobbies)]
                for key, agents, winner, heroes, seconds, detail in pool.imap_unordered(play_lobby, tasks, chunksize=2):
                    number = key[0] * lobbies_per_round + key[1]
                    outcome[number] = winner
                    counts = ~round_fillers[key[0]][key[1]]           # seats whose result counts for their agent
                    skill_matches.append((np.array(agents), winner))
                    cut_short += int(detail["cut"])
                    game_mode = detail["mode"]
                    mode_name = modes[game_mode]["name"]
                    tally(mode_table, mode_name, "draw" if winner < 0 else "win", (seconds,))
                    played += 1
                    seconds_played += seconds
                    seated = np.array(agents)
                    sides = (seated[:team_size][counts[:team_size]], seated[team_size:][counts[team_size:]])
                    lifetime[seated[counts]] += 1
                    if winner < 0:
                        drawn += 1
                        draws[seated[counts]] += 1
                    else:
                        wins[sides[winner]] += 1
                        losses[sides[1 - winner]] += 1
                        wins_in[sides[winner], game_mode] += 1
                        losses_in[sides[1 - winner], game_mode] += 1
                        rating[sides[winner]] += change
                        rating[sides[1 - winner]] -= change
                    keep = seat_rows is not None and (
                        cfg.reports.detail == "all"
                        or zlib.crc32(f"{generation}:{key[0]}:{key[1]}".encode()) / 2 ** 32 < cfg.reports.sample_share)
                    for side in range(2):
                        result = "draw" if winner < 0 else "win" if winner == side else "loss"
                        seats = range(side * team_size, (side + 1) * team_size)
                        roles_text = composition_text([heroes[x] for x in seats], roster)
                        stubborn = sum(1 for x in seats if variants[agent_variant[agents[x]]]["stubborn"])
                        tally(compositions, (mode_name, roles_text), result)
                        tally(stubborn_table, (mode_name, stubborn), result)
                        for x in seats:
                            if not counts[x]:
                                continue
                            agent, hero = agents[x], heroes[x]
                            profile = variants[agent_variant[agent]]
                            style = "stubborn" if profile["stubborn"] else "flexible"
                            fit, in_words = describe_fit(profile, hero, roster)
                            kills, died, dealt, healed = detail["stats"][x]
                            first, flips_lost, lock_turn = detail["draft"][x]
                            damage[agent] += dealt
                            healing[agent] += healed
                            elims[agent] += kills
                            deaths[agent] += died
                            heroes_played[agent, hero_number[hero]] += 1
                            if fit == "off":
                                off_preference[agent] += 1
                            last_match[agent] = number
                            if result == "win":
                                last_win[agent] = number
                            elif result == "loss":
                                last_loss[agent] = number
                            tally(hero_table, (mode_name, hero), result, (dealt, healed, kills, died))
                            tally(fit_table, (mode_name, profile["kind"], style, fit), result, (dealt, healed))
                            tally(draft_table, (profile["kind"], style), result, (1.0 if first == hero else 0.0, flips_lost, lock_turn))
                            if keep:
                                seat_rows.writerow([
                                    generation, key[0], key[1], mode_name, spec["teams"][side], x - side * team_size, agent,
                                    int(agent_variant[agent]), profile["kind"], style, hero, roster["role_of"][hero],
                                    fit, in_words, first, int(first == hero), flips_lost, lock_turn, result,
                                    roles_text, stubborn, round(dealt, 1), round(healed, 1), kills, died, round(seconds, 1),
                                    detail["scores"][side], detail["scores"][1 - side]])
                    now = time.time()
                    if now - last_report > 30:
                        last_report = now
                        rate = played / (now - started)
                        print(f"  generation {generation}: {played}/{total} matches, {rate:.1f} a second, "
                              f"about {(total - played) / max(rate, 1e-9) / 60:.0f} minutes left", flush=True)
        if seat_file is not None:
            seat_file.close()

        # ---- results of the generation
        minutes = (time.time() - started) / 60.0
        record = wins - losses
        decided = np.maximum(wins + losses, 1)
        matches_each = np.maximum(wins + losses + draws, 1)
        rows = []
        for index, v in enumerate(variants):
            members = slice(int(starts[index]), int(starts[index] + sizes[index]))
            rows.append([generation, v["kind"], v["label"], int(sizes[index]), round(float(rating[members].mean()), 2),
                         float(rating[members].max()), int(wins[members].sum()), int(losses[members].sum()), int(draws[members].sum())])
        append_rows(folder / "variants.csv", ["generation", "kind", "variant", "agents", "rating_mean", "rating_best", "wins", "losses", "draws"], rows)
        rows = []
        print(f"generation {generation}: {played} matches in {minutes:.1f} minutes, {drawn / max(played, 1):.0%} drawn, "
              f"average {seconds_played / max(played, 1):.0f}s of play")
        for kind in kinds:
            members = np.array([v["kind"] == kind for v in variants])[agent_variant]
            share = float(wins[members].sum() / max(1, wins[members].sum() + losses[members].sum()))
            rows.append([generation, kind, int(members.sum()), round(float(rating[members].mean()), 2), float(rating[members].max()), round(share, 4)])
            print(f"  {kind:18} rating {rating[members].mean():8.1f} (best {rating[members].max():.0f})  won {share:.1%} of decided matches")
        append_rows(folder / "profiles.csv", ["generation", "kind", "agents", "rating_mean", "rating_best", "win_share"], rows)
        append_rows(folder / "generations.csv", ["generation", "matches", "draw_share", "average_seconds", "minutes", "best_win_share",
                                                 "cut_short"],
                    [[generation, played, round(drawn / max(played, 1), 4), round(seconds_played / max(played, 1), 1),
                      round(minutes, 2), round(float((wins / decided).max()), 4), cut_short]])
        if cut_short:
            print(f"  {cut_short} matches did not end by their own rules and were cut short (given to the side ahead)")

        # ---- reports, by game mode: how each mode went, what teams looked like, how heroes did,
        # ---- who played outside what they prefer
        append_rows(folder / "modes.csv", ["generation", "game_mode", "matches", "decided", "draws", "draw_share", "average_seconds"],
                    [[generation, m["name"], row[0], row[1], row[3], round(row[3] / max(1, row[0]), 4), round(row[4] / max(1, row[0]), 1)]
                     for m, row in ((m, mode_table.get(m["name"], [0, 0, 0, 0, 0.0])) for m in modes)])
        for m in modes:
            row = mode_table.get(m["name"], [0, 0, 0, 0, 0.0])
            print(f"  {m['name']:18} {row[0]:6} matches, {row[3] / max(1, row[0]):.0%} drawn, average {row[4] / max(1, row[0]):.0f}s")
        empty_hero = [0, 0, 0, 0, 0.0, 0.0, 0.0, 0.0]
        rows = []
        for m in modes:
            seats_in_mode = max(1, sum(row[0] for (name, h), row in hero_table.items() if name == m["name"]))
            for h in roster["heroes"]:
                row = hero_table.get((m["name"], h), empty_hero)
                rows.append([generation, m["name"], h, roster["role_of"][h], row[0], round(row[0] / seats_in_mode, 4), row[1], row[2], row[3],
                             win_share(row[1], row[2]), round(row[4] / max(1, row[0]), 1), round(row[5] / max(1, row[0]), 1),
                             round(row[6] / max(1, row[0]), 2), round(row[7] / max(1, row[0]), 2)])
        append_rows(folder / "heroes.csv",
                    ["generation", "game_mode", "hero", "role", "picks", "pick_share", "wins", "losses", "draws", "win_share",
                     "damage_per_match", "healing_per_match", "elims_per_match", "deaths_per_match"], rows)
        append_rows(folder / "compositions.csv", ["generation", "game_mode", "team_roles", "teams", "wins", "losses", "draws", "win_share"],
                    [[generation, k[0], k[1], row[0], row[1], row[2], row[3], win_share(row[1], row[2])]
                     for k, row in sorted(compositions.items(), key=lambda item: (item[0][0], -item[1][0]))])
        append_rows(folder / "stubborn.csv", ["generation", "game_mode", "stubborn_players_on_team", "teams", "wins", "losses", "draws", "win_share"],
                    [[generation, k[0], k[1], row[0], row[1], row[2], row[3], win_share(row[1], row[2])] for k, row in sorted(stubborn_table.items())])
        append_rows(folder / "fit.csv",
                    ["generation", "game_mode", "kind", "style", "fit", "seats", "wins", "losses", "draws", "win_share",
                     "damage_per_match", "healing_per_match"],
                    [[generation, k[0], k[1], k[2], k[3], row[0], row[1], row[2], row[3], win_share(row[1], row[2]),
                      round(row[4] / max(1, row[0]), 1), round(row[5] / max(1, row[0]), 1)] for k, row in sorted(fit_table.items())])
        append_rows(folder / "draft.csv",
                    ["generation", "kind", "style", "seats", "got_first_choice_share", "coin_flips_lost_per_draft", "lock_turn_average"],
                    [[generation, k[0], k[1], row[0], round(row[4] / max(1, row[0]), 4), round(row[5] / max(1, row[0]), 4),
                      round(row[6] / max(1, row[0]), 2)] for k, row in sorted(draft_table.items())])

        # ---- check-ins: the best and the worst agent on the whole ladder this generation
        order = np.lexsort((np.random.default_rng([seed, 5, generation]).random(agent_count), rating, record))
        rows = []
        for which, agent in (("best", int(order[-1])), ("worst", int(order[0]))):
            profile = variants[agent_variant[agent]]
            frozen_name = replay_name = same_result = ""
            if cfg.checkins.freeze:
                frozen_name = f"generation_{generation:05d}_{which}_agent_{agent}.npy"
                np.save(folder / "frozen" / frozen_name, np.array(weights[agent]))
            if replay_info is not None:
                number = int(last_win[agent] if which == "best" else last_loss[agent])
                if number < 0:
                    number = int(last_match[agent])
                if number >= 0:                          # play that match again, this time writing it down
                    r, i = divmod(number, lobbies_per_round)
                    replay_name = f"generation_{generation:05d}_{which}_agent_{agent}.rep"
                    again = play_lobby((generation, r, i, [int(a) for a in round_lobbies[r][i]], int(mode_of_match[number])), record=dict(
                        builds=replay_info, path=str(folder / "replays" / replay_name), follow=agent,
                        note=which + " of generation " + str(generation) + ", " + modes[int(mode_of_match[number])]["name"] + ": " + profile["label"]))
                    same_result = "yes" if again[2] == int(outcome[number]) else "no"
            games = int(matches_each[agent])
            most_played = roster["heroes"][int(heroes_played[agent].argmax())]
            by_mode = ", ".join(m["name"] + " " + str(int(wins_in[agent, m["index"]])) + "-" + str(int(losses_in[agent, m["index"]])) for m in modes)
            rows.append([generation, which, agent, int(agent_variant[agent]), profile["kind"], profile["label"], float(rating[agent]),
                         int(wins[agent]), int(losses[agent]), int(draws[agent]), win_share(wins[agent], losses[agent]), by_mode,
                         most_played, int(heroes_played[agent].max()), round(float(off_preference[agent]) / games, 4),
                         round(float(damage[agent]) / games, 1), round(float(healing[agent]) / games, 1),
                         round(float(elims[agent]) / games, 2), round(float(deaths[agent]) / games, 2),
                         frozen_name, replay_name, same_result])
            print(f"  {which:5} agent {agent} ({profile['label']}): won {wins[agent]}, lost {losses[agent]}, drew {draws[agent]}, "
                  f"rating {rating[agent]:.0f}, mostly on {most_played}")
        append_rows(folder / "notable.csv",
                    ["generation", "which", "agent", "variant", "kind", "label", "rating", "wins", "losses", "draws", "win_share",
                     "wins_and_losses_by_mode", "most_played_hero", "matches_on_it", "off_preference_share", "damage_per_match", "healing_per_match",
                     "elims_per_match", "deaths_per_match", "frozen_weights", "replay", "replay_same_result"], rows)

        # ---- the next generation
        skill = fit_skill(agent_count, skill_matches, team_size, float(cfg.evolution.skill_prior)) \
            if cfg.evolution.select_by == "skill" else None
        replaced = evolve(weights, rating, record, born, lifetime, sizes, cfg, spec, generation, np.random.default_rng([seed, 4, generation]),
                          skill=skill)
        generation += 1
        save_state(folder, generation, rating, born, lifetime, sizes, spec["parameters"])
        print(f"  replaced {replaced} agents; saved. Next: generation {generation}", flush=True)
    print(f"finished {generation} generations; results are in {folder}")


if __name__ == "__main__":
    main()