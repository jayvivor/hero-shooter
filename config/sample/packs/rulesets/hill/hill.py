"""King of the hill. See ruleset.yaml beside this file for the rules in words."""
import math

from heroshooter.stdlib.ruleset import Ruleset


class HillRuleset(Ruleset):
    needs_zones = ("hill",)

    def setup(self, world):
        super().setup(world)
        m = world.state["match"]
        m["hill"] = {
            "owner": None,
            "claimer": None, "claim": 0.0,          # who is taking it, and for how long so far
            "meter": {t: 0.0 for t in m["scores"]}, # percent
            "secure": 0.0,                          # how long a full meter has gone untouched by the enemy
            "stage": "normal",                      # normal | soft | firm
            "penalty": 0.0,                         # extra respawn seconds, grows after the soft limit
        }

    # ---------------------------------------------------------------- rules
    def tick_mode(self, world, dt):
        m = world.state["match"]
        hill = m["hill"]
        cfg = self.match_cfg
        transfer = float(cfg.get("transfer_time", 1.0))
        on_hill = set(self.teams_in(world, self.zone(world, "hill")))

        # claiming: one team on the hill, alone, that does not already own it
        alone = next(iter(on_hill)) if len(on_hill) == 1 else None
        if alone is not None and alone != hill["owner"]:
            if hill["claimer"] != alone:
                hill["claimer"], hill["claim"] = alone, 0.0
            hill["claim"] += dt
            if hill["claim"] >= transfer:
                hill.update(owner=alone, claimer=None, claim=0.0, secure=0.0)
                self.announce(world, f"{alone} holds the hill", team=alone, sound="buff", big=True)
        else:
            hill["claimer"], hill["claim"] = None, 0.0

        owner = hill["owner"]
        if owner is not None:
            meter = hill["meter"]
            was = meter[owner]
            meter[owner] = min(100.0, was + 100.0 * dt / float(cfg.get("fill_time", 100.0)))
            m["scores"][owner] = int(meter[owner])
            if meter[owner] >= 100.0:
                if was < 100.0:
                    self.announce(world, f"{owner} must clear the hill to win", team=owner, sound="ult_ready", big=True)
                enemy_on_hill = any(t != owner for t in on_hill)
                hill["secure"] = 0.0 if enemy_on_hill else hill["secure"] + dt
                if hill["secure"] >= transfer:
                    self.end_round(world, owner)
                    return

        # the three time limits
        t = m["time"]
        if hill["stage"] == "normal" and t >= float(cfg.get("soft_limit", 240)):
            hill["stage"] = "soft"
            self.announce(world, "Overtime: every defeat makes respawns slower", sound="ult_ready", big=True)
        if hill["stage"] == "soft" and t >= float(cfg.get("firm_limit", 360)):
            hill["stage"] = "firm"
            self.announce(world, "Sudden death: no more respawns", sound="ult_ready", big=True)

    def respawn_delay(self, world, hero):
        hill = world.state["match"]["hill"]
        if hill["stage"] == "firm":
            return None
        if hill["stage"] == "soft":
            hill["penalty"] += float(self.match_cfg.get("overtime_penalty", 1.0))
        return float(self.match_cfg.get("respawn_time", 5.0)) + hill["penalty"]

    def check_round_end(self, world):
        m = world.state["match"]
        if m["time"] >= float(self.match_cfg.get("hard_limit", 480)):
            self.end_round(world, None)                 # a draw, whatever the meters say
        elif m["hill"]["stage"] == "firm" and not m["respawns"] and not any(
                h.state.get("alive", True) for h in world.heroes()):
            self.end_round(world, None)                 # nobody is left to finish it

    # ------------------------------------------------------------ for views
    def objective(self, world):
        hill = world.state["match"]["hill"]
        cfg = self.match_cfg
        z = self.zone(world, "hill")
        transfer = float(cfg.get("transfer_time", 1.0))
        return {"mode": "hill",
                "zones": [{"name": "hill", "at": z["at"], "radius": z["radius"], "team": hill["owner"],
                           "fill": hill["claim"] / transfer, "fill_team": hill["claimer"]}],
                "hill": {"owner": hill["owner"], "meter": hill["meter"], "claimer": hill["claimer"],
                         "secure": hill["secure"] / transfer, "stage": hill["stage"],
                         "penalty": hill["penalty"]}}

    # ------------------------------------------------------------- for bots
    def bot_goal(self, world, hero):
        """Each bot gets its own spot on the hill, so they do not all push for the middle."""
        from heroshooter.stdlib import bots
        z = self.zone(world, "hill")
        grid = bots.nav(world)
        for k in range(8):
            angle = (hero.id * 2.399963 + k * 0.785398) % (2.0 * math.pi)
            x = z["at"][0] + math.sin(angle) * z["radius"] * 0.6
            y = z["at"][1] + math.cos(angle) * z["radius"] * 0.6
            if grid.free(*grid.cell_of(x, y)):
                return (x, y, 1.5)
        return (z["at"][0], z["at"][1], z["radius"] * 0.8)
