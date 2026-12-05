"""Per-hero totals, gathered by listening to events. Not part of the rules."""
from collections import Counter


class Stats:
    def __init__(self, world):
        self.per = {h.id: {"name": h.name, "team": h.team, "elims": 0, "deaths": 0,
                           "damage": 0.0, "healing": 0.0, "used": Counter()}
                    for h in world.heroes()}
        self.blocked = Counter()
        world.listeners.append(self.on_event)

    def on_event(self, world, ev):
        name = ev["name"]
        if name == "effect_applied":
            inst = self.per.get(ev["instigator"])
            if ev["blocked"]:
                self.blocked[ev["type"]] += 1
                return
            if inst is None or ev["target"] == ev["instigator"]:
                return
            if ev["type"] == "damage" and ev["target"] in self.per:
                inst["damage"] += ev["amount"]
            elif ev["type"] == "resource" and ev["resource"] == "health" and ev["amount"] > 0:
                inst["healing"] += ev["amount"]
        elif name == "defeated":
            if ev["target"] in self.per:
                self.per[ev["target"]]["deaths"] += 1
            if ev["instigator"] in self.per and ev["instigator"] != ev["target"]:
                self.per[ev["instigator"]]["elims"] += 1
        elif name == "ability_used":
            self.per[ev["hero"]]["used"][ev["ability"]] += 1

    def table(self):
        lines = [f"{'hero':16} {'team':5} {'elims':>5} {'deaths':>6} {'damage':>7} {'healing':>7}"]
        for row in sorted(self.per.values(), key=lambda r: (r["team"], -r["elims"])):
            lines.append(f"{row['name']:16} {row['team']:5} {row['elims']:>5} {row['deaths']:>6} "
                         f"{row['damage']:>7.0f} {row['healing']:>7.0f}")
        return "\n".join(lines)
