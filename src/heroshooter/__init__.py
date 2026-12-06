"""Hero shooter framework: Python prototype.

Layers, from the bottom up:
  kernel/     entities, shapes, physics, events, tick loop
  contracts   the pinned shapes every pack shares (effects, events)
  stdlib/     abilities, default walker, base ruleset, bots (all forkable)
  view/       a plain debug view, standing in for the presentation layer
Content lives outside the package, in config/packs/ and config/builds/.
"""
__version__ = "0.1.0"
