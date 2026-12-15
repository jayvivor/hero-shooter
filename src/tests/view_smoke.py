"""Draws every screen of the debug view without a window, to catch crashes.

    python tests/view_smoke.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

import pygame                                                   # noqa: E402

from heroshooter.packs import create_world, load_build          # noqa: E402
from heroshooter.view.app import View                           # noqa: E402
from heroshooter.view.audio import Audio                        # noqa: E402


def main():
    pygame.init()
    screen = pygame.display.set_mode((960, 540))
    pack = load_build(ROOT / "config" / "builds" / "original.yaml")

    def frames(view, world, n):
        for _ in range(n):
            view.read_input()
            world.step()
            world.step()
            view.take_events()
            view.draw(1 / 30, 30.0, 0.5)
            pygame.display.flip()

    world, hero = create_world(pack, seed=5, player="arso", scene=True)
    audio = Audio(pack)                           # on a machine with no sound device this stays silent
    view = View(screen, world, hero, None, audio)
    frames(view, world, 300)                      # warmup, then play in first person
    for _ in range(3):                            # third person, top down, back to first
        view.cycle_camera()
        frames(view, world, 90)
    world.ruleset.declare_defeat(world, hero, None, None)
    frames(view, world, 30)                       # the defeated screen
    world.ruleset.end_round(world, "red")
    frames(view, world, 5)                        # the round-over scoreboard

    world, _ = create_world(pack, seed=6)
    view = View(screen, world, None, None, audio)  # watching: overview, then following a hero
    frames(view, world, 200)
    view.cycle_camera()
    view.follow += 3
    frames(view, world, 200)

    pack = load_build(ROOT / "config" / "builds" / "default.yaml")     # the build whose heroes have models
    world, hero = create_world(pack, seed=7, player="bolt", scene=True)
    view = View(screen, world, hero, "third_person", audio)
    frames(view, world, 400)
    if any(m is not None for m in view.models.values()):
        print("models drawn for", sum(m is not None for m in view.models.values()), "heroes")
    else:
        print("no baked models found (or numpy missing): heroes drawn from hit shapes")
    view.show_shapes = True                       # H: hit shapes instead of models
    frames(view, world, 60)
    world.ruleset.declare_defeat(world, hero, None, None)
    view.show_shapes = False
    frames(view, world, 60)                       # the defeat animation
    if audio.enabled:
        print("sound:", len(audio.sounds), "sounds loaded,", sum(audio.played.values()), "played")
    else:
        print("sound: no device, stayed silent")
    audio.toggle()                                # N: sound off
    frames(view, world, 10)
    pygame.quit()
    print("view ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
