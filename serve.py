"""Starts the game server. The Godot view runs this when you press Play there.

    python serve.py --port 47600 --exit-when-view-leaves

It is the same as `python -m heroshooter serve`, but works from any folder.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from heroshooter.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["serve"] + sys.argv[1:]))
