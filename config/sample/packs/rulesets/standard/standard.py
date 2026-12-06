"""The standard ruleset's behaviour: team deathmatch.

Everything about resources, statuses and how effects resolve is inherited
from the base Ruleset in the standard library. A ruleset pack overrides the
parts it wants to change. This one only adds scoring and the win condition.

To change what damage does, override review() or apply_damage(). To give
`kit` or `custom` effects a meaning, add apply_kit() or apply_custom().
"""
from heroshooter.stdlib.ruleset import Ruleset


class StandardRuleset(Ruleset):
    def on_defeat(self, world, hero, instigator):
        """A defeat scores a point for the other side."""
        scores = world.state["match"]["scores"]
        if instigator is not None and instigator.team != hero.team:
            scorer = instigator.team
        else:
            others = [t for t in scores if t != hero.team]
            scorer = others[0] if len(others) == 1 else None
        if scorer is None:
            return
        scores[scorer] += 1
        if scores[scorer] >= int(self.match_cfg.get("score_to_win", 20)):
            self.end_round(world, scorer)
