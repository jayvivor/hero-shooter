"""Command line.

    python -m heroshooter play            play a round (you plus eleven bots)
    python -m heroshooter watch           watch twelve bots play
    python -m heroshooter sim             run a round with no window, print the result
    python -m heroshooter check           check every hero file
    python -m heroshooter bake            prepare hero models for the debug view
"""
import argparse
import sys
import time
from pathlib import Path

from .packs import PackError, check_all_heroes, create_world, load_build
from .stats import Stats

ROOT = Path(__file__).resolve().parents[2]         # the project folder: config/, data/ and src/ are in it
BUILDS = ROOT / "config" / "builds"
PACKS = ROOT / "config" / "packs"
DEFAULT_BUILD = BUILDS / "default.yaml"


def _load(args):
    pack = load_build(args.build)
    for note in pack.notices:
        print("note:", note)
    return pack


def cmd_check(args):
    build = load_build(args.build) if Path(args.build).exists() else None
    root = build.root if build else PACKS
    rid = build.build.get("ruleset", "standard") if build else "standard"
    report = check_all_heroes(root, rid)
    bad = 0
    for name, errors in report.items():
        print(f"{name:26} {'ok' if not errors else str(len(errors)) + ' problem(s)'}")
        for e in errors:
            print("   ", e)
        bad += len(errors)
    print(f"\n{len(report)} hero files, {bad} problem(s). Build {Path(args.build).name} loads.")
    return 1 if bad else 0


def cmd_bake(args):
    try:
        from .view.bake import bake_all
    except ImportError as exc:
        print(f"Baking needs numpy and pygame: pip install numpy pygame-ce   ({exc})")
        return 1
    import importlib.util
    if importlib.util.find_spec("fast_simplification") is None:
        print("note: fast-simplification is not installed, so models keep every triangle "
              "and will draw slowly.\n      pip install fast-simplification")
    root = load_build(args.build).root if Path(args.build).exists() else PACKS
    print(f"Baking hero models in {root / 'heroes'}")
    results = bake_all(root, only=set(args.heroes) or None)
    print(f"{len(results)} model(s) baked into {root / 'heroes' / 'models' / 'baked'}")
    return 0


def cmd_sim(args):
    pack = _load(args)
    world, _ = create_world(pack, seed=args.seed)
    stats = Stats(world)
    match = world.state["match"]
    limit = args.seconds or float(pack.ruleset_cfg.get("match", {}).get("round_time", 300)) + 10
    manager, spent = None, {}
    if args.bots == "playbook":
        from .bots import BotManager
        manager = BotManager(world, seed=args.seed)
    t0 = time.perf_counter()
    while match["phase"] != "over" and world.time < limit:
        if manager is not None:
            manager.play()
            for b in manager.bots.values():
                if b.state:
                    row = spent.setdefault(b.subrole, {})
                    row[b.state] = row.get(b.state, 0) + 1
        world.step()
    wall = time.perf_counter() - t0
    if manager is not None:
        print("Bots: " + ", ".join(f"{hero} ({sub.replace('_', ' ')})" for _, hero, _, sub in manager.roster()))
        if args.states:
            for sub, row in sorted(spent.items()):
                total = sum(row.values())
                print(f"  {sub.replace('_', ' '):16} " + ", ".join(
                    f"{name} {n * 100 // total}%" for name, n in sorted(row.items(), key=lambda kv: -kv[1])[:9]))
            plays = [(b, play) for b in manager.bots.values() for play in b.plays]
            cues = {}
            for _, (_, _, why) in plays:
                for cue in why:
                    cues[cue] = cues.get(cue, 0) + 1
            print(f"  chances taken    {len(plays)}" + (": " + ", ".join(
                f"{c.replace('_', ' ')} {n}" for c, n in sorted(cues.items(), key=lambda kv: -kv[1])) if plays else ""))
    winner = match["winner"] or ("draw" if match["phase"] == "over" else "(stopped early)")
    print(f"Round: {match['time']:.0f}s played. Winner: {winner}. Scores: {match['scores']}")
    print(stats.table())
    if args.verbose:
        print("\nAbility uses:")
        for row in stats.per.values():
            hdef = pack.heroes[next(h.def_key for h in world.heroes() if h.name == row["name"])]
            uses = ", ".join(f"{n}={row['used'].get(n, 0)}" for n, ab in hdef["abilities"].items()
                             if ab["slot"] != "passive")
            print(f"  {row['name']:16} {uses}")
        print("\nBlocked effects by type:", dict(stats.blocked))
    print(f"\n{world.tick} ticks in {wall:.1f}s ({wall / max(world.tick, 1) * 1000:.2f} ms per tick, "
          f"budget {world.dt * 1000:.1f} ms)")
    return 0


def cmd_view(args, spectate):
    try:
        from .view.app import run
    except ImportError as exc:
        print(f"The view needs pygame: pip install pygame-ce   ({exc})")
        return 1
    pack = _load(args)
    player = None if spectate else (args.hero or pack.build.get("player"))
    rounds = [0]

    def make_world():                       # a fresh round each time; the seed moves on so bots differ
        world, hero = create_world(pack, seed=args.seed + rounds[0], player=player)
        rounds[0] += 1
        return world, hero

    return run(make_world, camera=args.camera, size=(args.width, args.height),
               screenshot=args.screenshot, frames=args.frames, skip=args.skip, follow=args.follow,
               sound=not args.no_sound, volume=max(0.0, min(1.0, args.volume)))


def find_godot(given=None):
    """The Godot 4 program: the one named, else $GODOT, else whatever is on the PATH."""
    import os
    import shutil
    candidates = [given, os.environ.get("GODOT"), "godot", "godot4", "Godot", "godot.exe",
                  "/Applications/Godot.app/Contents/MacOS/Godot"]
    for c in candidates:
        if not c:
            continue
        found = shutil.which(c) or (c if os.path.isfile(c) else None)
        if found:
            return found
    return None


REPLAYS = ROOT / "data" / "replays"


def _open_replay(args):
    """Load the replay named on the command line and the build it was made with.
    Returns (pack, replay), or (None, None) after explaining what is wrong."""
    from .replay import Replay
    path = Path(args.replay)
    if not path.exists() and (REPLAYS / path.name).exists():
        path = REPLAYS / path.name
    replay = Replay(path)
    build = BUILDS / replay.header.get("build", "")
    if not build.exists():
        print(f"This replay was made with the build {replay.header.get('build')!r}, which is not in the builds folder.")
        return None, None
    if replay.unknown_buttons:
        print("note: this replay presses buttons this program does not have ("
              + ", ".join(sorted(replay.unknown_buttons)) + "); those presses are left out.")
    pack = replay.load_pack(build)          # the build, with the replay's own teams if it carries any
    if not replay.matches(pack):
        print("The hero, ruleset, map or kernel files have changed since this replay was recorded,\n"
              "so it would not play out the same way."
              + ("  Playing it anyway (--force)." if args.force else "  Add --force to play it anyway."))
        if not args.force:
            return None, None
    return pack, replay


def _server(args, **more):
    """The game server for `serve` and `godot`: a new match, or a replay."""
    from .net.server import Server
    host = "0.0.0.0" if args.open else "127.0.0.1"       # open = reachable from other machines
    if args.replay:
        pack, replay = _open_replay(args)
        if pack is None:
            return None
        return Server(pack, replay=replay, start=args.start, host=host, **more)
    tuner = None
    if args.tune:                                    # tuning: the match is played from a working copy of the pack
        from .tuning import Tuner
        _load(args)                                  # first as it is on disk, so a broken pack is explained as usual
        tuner = Tuner(args.build)
        pack = tuner.load()
        print("Tuning mode: save a hero, ruleset or sound file and the match takes the change at once.\n"
              "In the view, F1 opens the sliders. Nothing is recorded, and sliders never change your files:\n"
              "Export writes the changed ones to a folder beside your builds folder.")
    else:
        pack = _load(args)
    player = None if args.watch else (args.hero or pack.build.get("player"))
    return Server(pack, seed=args.seed, player=player, record_to=None if args.no_record else REPLAYS, host=host,
                  lobby=args.lobby, min_players=args.min_players, lag_ms=args.lag, bots=args.bots, tuner=tuner, **more)


def cmd_serve(args):
    """Run the game server on its own and wait for a view to connect."""
    server = _server(args, port=args.port, exit_when_client_leaves=args.exit_when_view_leaves)
    if server is None:
        return 1
    return server.run(wait_for_client=60.0 if args.exit_when_view_leaves else None)


def cmd_replay(args):
    """List the saved replays, or check that one still plays out as recorded."""
    from .replay import Replay, ReplayError, run_headless
    if not args.replay:
        files = sorted(REPLAYS.glob("*.rep"))
        if not files:
            print(f"No replays yet. Every round played in the Godot view is saved to {REPLAYS}.")
            return 0
        for f in files:
            try:
                print(f"{f.name}\n    {Replay(f).describe()}")
            except ReplayError as exc:
                print(f"{f.name}\n    {exc}")
        print("\nWatch one:  python -m heroshooter godot --replay NAME      Check one:  python -m heroshooter replay NAME")
        return 0
    pack, replay = _open_replay(args)
    if pack is None:
        return 1
    print(replay.describe())
    world, drifted = run_headless(replay, pack)
    if drifted is None:
        print(f"Played {replay.ticks} ticks again with no view: identical to the recording.")
        return 0
    print(f"Played it again and it went differently from tick {drifted} ({drifted / 60:.0f} s in).")
    return 1


def _address(text, default_port=47600):
    host, _, port = text.partition(":")
    return host or "127.0.0.1", int(port) if port else default_port


def cmd_client(args):
    """Join a game as a scripted player with no screen (for testing multiplayer)."""
    from .net.client import ScriptedPlayer
    host, port = _address(args.join)
    try:
        player = ScriptedPlayer(host, port, name=args.name, hero=args.hero)
    except ConnectionError as exc:
        print(exc)
        return 1
    print(f"{args.name}: connected to {host}:{port}")
    try:
        player.play(args.seconds)
    except KeyboardInterrupt:
        pass
    finally:
        player.close()
    return 0


def cmd_godot(args):
    """Start the game server and open the Godot view on it."""
    import subprocess
    godot = find_godot(args.godot)
    project = ROOT / "src" / "godot"
    if godot is None:
        print("Could not find Godot 4. Either:\n"
              "  - pass it:      python -m heroshooter godot --godot /path/to/Godot\n"
              "  - or set GODOT to that path\n"
              f"  - or open the folder {project} in the Godot editor and press Play (F5);\n"
              "    the view starts the game server by itself.")
        return 1
    if args.join:                                    # somebody else is running the game: only open the view
        host, port = _address(args.join)
        cmd = [godot, "--path", str(project), "--", "--join", f"{host}:{port}"]
        if args.name:
            cmd += ["--name", args.name]
        return subprocess.call(cmd)
    server = _server(args, port=args.port if (args.lobby or args.open) else 0, exit_when_client_leaves=True)
    if server is None:
        return 1
    cmd = [godot, "--path", str(project)] + list(args.godot_args or []) + ["--", "--port", str(server.port)]
    if args.lobby:
        cmd.append("--lobby")
    if args.name:
        cmd += ["--name", args.name]
    view = subprocess.Popen(cmd)
    try:
        return server.run(wait_for_client=90.0, give_up=lambda: view.poll() is not None)
    finally:
        if view.poll() is None:
            view.terminate()


def cmd_sounds(args):
    """List the sound names, or play some so you can hear what is behind them."""
    from .packs import load_sound_list
    pack = _load(args)
    sounds = load_sound_list(pack.root)
    users = {}
    for hid, hdef in pack.heroes.items():
        for kind in ("abilities", "entities"):
            for d in (hdef.get(kind) or {}).values():
                if d.get("sound"):
                    users.setdefault(d["sound"], set()).add(hdef.get("name", hid))
    names = list(sounds) if args.all else args.names
    if not names:
        for name, entry in sounds.items():
            used = ", ".join(sorted(users.get(name, ())))
            print(f"{name:14} {', '.join(entry.get('files') or []):58} {used}")
        print("\nPlay one:  python -m heroshooter sounds NAME      Play all:  python -m heroshooter sounds --all")
        return 0
    try:
        import pygame
        from .view.audio import Audio
    except ImportError as exc:
        print(f"Playing sounds needs pygame: pip install pygame-ce   ({exc})")
        return 1
    audio = Audio(pack, max(0.0, min(1.0, args.volume)))
    if not audio.enabled:
        print("No sound device found, or no sound files.")
        return 1
    for name in names:
        if name not in audio.sounds:
            print(f"{name}: not in the sound list")
            continue
        entry, variants = audio.sounds[name]
        print(f"{name:14} {', '.join(entry.get('files') or [])}")
        for sound in variants[::max(1, len(variants) // 2)][:2]:      # two takes, to hear the variation
            ch = sound.play()
            if ch is not None:
                ch.set_volume(audio.master * float(entry.get("volume", 0.7)))
            pygame.time.wait(int(min(sound.get_length(), 2.5) * 1000) + 250)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="heroshooter", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("--build", default=str(DEFAULT_BUILD), help="build file to load")
        p.add_argument("--seed", type=int, default=1, help="random seed (same seed, same bot round)")

    def view_args(p):
        common(p)
        p.add_argument("--camera", choices=["first_person", "third_person", "top_down"])
        p.add_argument("--width", type=int, default=1280)
        p.add_argument("--height", type=int, default=720)
        p.add_argument("--no-sound", action="store_true", help="start with sound off")
        p.add_argument("--volume", type=float, default=0.8, help="0 to 1 (default 0.8)")
        p.add_argument("--screenshot", help=argparse.SUPPRESS)
        p.add_argument("--frames", type=int, default=0, help=argparse.SUPPRESS)
        p.add_argument("--skip", type=float, default=0.0, help=argparse.SUPPRESS)
        p.add_argument("--follow", type=int, default=0, help=argparse.SUPPRESS)

    p = sub.add_parser("play", help="play a round")
    view_args(p)
    p.add_argument("--hero", help="hero id to control (default: the build's player)")
    p = sub.add_parser("watch", help="watch bots play")
    view_args(p)
    p = sub.add_parser("sim", help="run a round with no window")
    common(p)
    p.add_argument("--seconds", type=float, help="stop after this many seconds")
    p.add_argument("--bots", choices=["playbook", "kernel"], default="playbook",
                   help="the bot library's state machines (the default) or the simple bot built into the kernel")
    p.add_argument("--states", action="store_true", help="with the playbook bots: how long each sub-role spent in each state")
    p.add_argument("-v", "--verbose", action="store_true")
    p = sub.add_parser("check", help="check every hero file")
    common(p)
    p = sub.add_parser("bake", help="prepare hero models for the debug view")
    common(p)
    p.add_argument("heroes", nargs="*", help="hero ids to bake (default: all with a model file)")
    p = sub.add_parser("bake-sounds", help="prepare the sound files for the Godot view")
    common(p)

    for name, text in (("serve", "run the game server and wait for a view"),
                       ("godot", "play in the Godot view")):
        p = sub.add_parser(name, help=text)
        common(p)
        p.add_argument("--hero", help="hero id to control (default: the build's player)")
        p.add_argument("--watch", action="store_true", help="control nobody: watch twelve bots")
        p.add_argument("--replay", help="play back a saved replay instead of a new match")
        p.add_argument("--start", type=float, default=0.0, help="with --replay: begin this many seconds in")
        p.add_argument("--force", action="store_true", help="with --replay: play it even if the game files have changed")
        p.add_argument("--no-record", action="store_true", help="do not save this session's rounds as replays")
        p.add_argument("--lobby", action="store_true",
                       help="multiplayer: players pick heroes and ready up; bots fill the rest")
        p.add_argument("--open", action="store_true",
                       help="accept views from other machines, not only this one")
        p.add_argument("--min-players", type=int, default=1, help="with --lobby: wait for this many players")
        p.add_argument("--bots", choices=["playbook", "kernel"],
                       help="who plays the heroes no player has: the bot library's state machines "
                            "(playbook, the default) or the simple bot built into the kernel")
        p.add_argument("--tune", action="store_true",
                       help="tuning mode: the match follows your pack files as you save them, and the view "
                            "gets a panel of sliders (F1). Not recorded")
        p.add_argument("--lag", type=float, default=0.0,
                       help="hold every message back to imitate a slow connection (round trip, in ms)")
        p.add_argument("--port", type=int, default=47600)
        if name == "serve":
            p.add_argument("--exit-when-view-leaves", action="store_true",
                           help="stop when the view disconnects (used when a view starts the server)")
        else:
            p.add_argument("--join", metavar="ADDRESS", help="join a game someone else is running, e.g. 192.168.1.20:47600")
            p.add_argument("--name", help="your name in the lobby")
            p.add_argument("--godot", help="path to the Godot 4 program (default: $GODOT, then the PATH)")
            p.add_argument("godot_args", nargs="*", help=argparse.SUPPRESS)
    p = sub.add_parser("client", help="join a game as a scripted player with no screen (for testing)")
    p.add_argument("--join", metavar="ADDRESS", default="127.0.0.1:47600", help="the server, e.g. server:47600")
    p.add_argument("--name", default="Robot")
    p.add_argument("--hero", help="hero id to pick (default: any free one)")
    p.add_argument("--seconds", type=float, help="leave after this long (default: stay)")
    p = sub.add_parser("replay", help="list saved replays, or check one still plays the same")
    p.add_argument("replay", nargs="?", help="a replay file (default: list them all)")
    p.add_argument("--force", action="store_true", help="check it even if the game files have changed")
    p = sub.add_parser("sounds", help="list the sound names, or play them")
    common(p)
    p.add_argument("names", nargs="*", help="sound names to play (default: list them all)")
    p.add_argument("--all", action="store_true", help="play every sound in turn")
    p.add_argument("--volume", type=float, default=0.8, help="0 to 1 (default 0.8)")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        if args.command == "check":
            return cmd_check(args)
        if args.command == "sim":
            return cmd_sim(args)
        if args.command == "bake":
            return cmd_bake(args)
        if args.command == "serve":
            return cmd_serve(args)
        if args.command == "godot":
            return cmd_godot(args)
        if args.command == "client":
            return cmd_client(args)
        if args.command == "replay":
            return cmd_replay(args)
        if args.command == "sounds":
            return cmd_sounds(args)
        if args.command == "bake-sounds":
            from .view.audio import bake_sounds
            bake_sounds(_load(args).root)
            return 0
        return cmd_view(args, spectate=args.command == "watch")
    except PackError as exc:
        print("The content does not fit together:")
        for problem in exc.problems:
            print("  -", problem)
        return 2


if __name__ == "__main__":
    sys.exit(main())
