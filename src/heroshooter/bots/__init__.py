"""Bots: heroes played by a state machine, from outside the kernel.

    from heroshooter.bots import BotManager

    playbook.py   the states and how each role and sub-role uses them (edit this)
    brain.py      one bot: the facts it can ask about and the state machine
    hands.py      carrying a state out for any kit: aim, walk, press
    kit.py        reading a hero file: what each ability is for, which sub-role
    sense.py      what bots can see: teams, places, the map
    manager.py    runs every bot in a match, waking each only when it matters
"""
from .manager import BotManager

__all__ = ["BotManager"]
