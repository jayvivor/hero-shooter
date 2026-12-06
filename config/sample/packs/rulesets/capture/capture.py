"""Capture the flag. See ruleset.yaml beside this file for the rules in words.

The flag is not a physics object. It is a few lines of match state that this
ruleset owns: where it is, who carries it, and its timers. That keeps it in
snapshots and replays with no extra work.
"""
import math

from heroshooter.stdlib.ruleset import Ruleset


class CaptureRuleset(Ruleset):
    needs_zones = ("flag", "goal:team")

    def setup(self, world):
        super().setup(world)
        home = self.zone(world, "flag")["at"]
        world.state["match"]["flag"] = {
            "state": "home",            # home | carried | dropped | away
            "pos": (home[0], 0.0, home[1]),
            "carrier": None,
            "timer": 0.0,               # dropped: until it returns. away: until it is back
            "hold": 0.0,                # how long the carrier has held the goal
        }

    # ---------------------------------------------------------------- rules
    def tick_mode(self, world, dt):
        m = world.state["match"]
        flag = m["flag"]
        cfg = self.match_cfg
        if flag["state"] == "away":
            flag["timer"] -= dt
            if flag["timer"] <= 0:
                self._send_home(world, flag)
                self.announce(world, "The flag is back in the middle", sound="round_start", big=True)
            return
        if flag["state"] == "carried":
            carrier = world.entities.get(flag["carrier"])
            if carrier is None or not carrier.state.get("alive", True):
                self._drop(world, flag, carrier)
                return
            flag["pos"] = carrier.pos
            goal = self.zone(world, "goal", carrier.team)
            inside = self.teams_in(world, goal)
            holding = carrier in inside.get(carrier.team, ())
            contested = any(team != carrier.team for team in inside)
            flag["hold"] = flag["hold"] + dt if holding and not contested else 0.0
            if flag["hold"] >= float(cfg.get("capture_time", 1.0)):
                m["scores"][carrier.team] += 1
                flag.update(state="away", carrier=None, hold=0.0, timer=float(cfg.get("flag_downtime", 10.0)))
                self.announce(world, f"{carrier.name} captured the flag for {carrier.team}", team=carrier.team,
                              sound="victory", big=True)
                if m["scores"][carrier.team] >= int(cfg.get("score_to_win", 3)):
                    self.end_round(world, carrier.team)
            return
        # at home or lying where it fell: the first hero to touch it takes it
        reach = float(cfg.get("pickup_radius", 1.6))
        fx, fy, fz = flag["pos"]
        taker, best = None, reach
        for h in world.heroes():
            if not h.state.get("alive", True) or abs(h.pos[1] - fy) > 2.5:
                continue
            d = math.hypot(h.pos[0] - fx, h.pos[2] - fz)
            if d <= best:
                taker, best = h, d
        if taker is not None:
            flag.update(state="carried", carrier=taker.id, hold=0.0, timer=0.0)
            self.announce(world, f"{taker.name} has the flag", team=taker.team, sound="pickup")
        elif flag["state"] == "dropped" and float(cfg.get("flag_return_time", 0.0)) > 0:
            flag["timer"] -= dt
            if flag["timer"] <= 0:
                self._send_home(world, flag)
                self.announce(world, "The flag went back to the middle", sound="expire")

    def _send_home(self, world, flag):
        home = self.zone(world, "flag")["at"]
        flag.update(state="home", pos=(home[0], 0.0, home[1]), carrier=None, hold=0.0, timer=0.0)

    def _drop(self, world, flag, carrier):
        flag.update(state="dropped", carrier=None, hold=0.0,
                    timer=float(self.match_cfg.get("flag_return_time", 20.0)))
        who = carrier.name if carrier is not None else "Someone"
        self.announce(world, f"{who} dropped the flag", sound="break")

    def on_defeat(self, world, hero, instigator):
        flag = world.state["match"]["flag"]
        if flag["state"] == "carried" and flag["carrier"] == hero.id:
            flag["pos"] = hero.pos
            self._drop(world, flag, hero)

    # ------------------------------------------------------------ for views
    def objective(self, world):
        flag = world.state["match"]["flag"]
        cfg = self.match_cfg
        carrier = world.entities.get(flag["carrier"]) if flag["carrier"] is not None else None
        zones = [{"name": "goal", "at": z["at"], "radius": z["radius"], "team": z["team"],
                  "fill": flag["hold"] / float(cfg.get("capture_time", 1.0))
                  if carrier is not None and carrier.team == z["team"] else 0.0}
                 for z in world.pack.map["zones"] if z["name"] == "goal"]
        return {"mode": "capture", "zones": zones,
                "flag": {"state": flag["state"], "pos": flag["pos"], "carrier": flag["carrier"],
                         "team": carrier.team if carrier is not None else None,
                         "who": carrier.name if carrier is not None else None,
                         "timer": flag["timer"]}}

    # ------------------------------------------------------------- for bots
    def bot_goal(self, world, hero):
        flag = world.state["match"]["flag"]
        if flag["state"] == "away":
            home = self.zone(world, "flag")["at"]
            return (home[0], home[1], 12.0)                 # wait near the middle
        if flag["state"] != "carried":
            return (flag["pos"][0], flag["pos"][2], 0.6)    # go and touch it
        carrier = world.entities.get(flag["carrier"])
        goal = self.zone(world, "goal", carrier.team)
        if carrier.id == hero.id:
            return (goal["at"][0], goal["at"][1], goal["radius"] * 0.4)
        if carrier.team == hero.team:
            return (carrier.pos[0], carrier.pos[2], 7.0)    # stay with the carrier
        if hero.id % 2:                                     # half the team stands in the goal to block it
            return (goal["at"][0], goal["at"][1], goal["radius"] * 0.6)
        return (carrier.pos[0], carrier.pos[2], 9.0)        # the rest hunt the carrier
