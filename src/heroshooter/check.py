"""Checks a hero file against the format, so mistakes show up as readable
errors when a build loads instead of as crashes in the middle of a round."""

from .stdlib.conditions import KEYS as CONDITIONS

# Where an ability can sit. There are sixteen buttons (see replay.BUTTON_BITS);
# `jump` and `crouch` belong to movement, the rest can each hold an ability.
SLOTS = {"primary", "secondary", "melee", "ability_1", "ability_2", "ability_3", "ability_4", "ability_5",
         "ability_6", "ability_7", "ability_8", "ultimate", "reload", "interact", "passive"}
INPUT_TRIGGERS = {"press", "hold", "release"}
STEPS = {"ray", "cone", "swing", "burst", "deploy", "self", "wait", "wait_for", "script", "if"}
EFFECTS = {"damage", "resource", "move", "status", "deploy", "perception", "kit", "custom"}
SHAPES = {"sphere", "capsule", "box"}
SIDES = {"enemies", "allies", "self", "all"}
PLACES = {"muzzle", "self", "aim_point", "ground_at_aim", "target", "here", "attacker"}
MOVE_KINDS = {"push", "pull", "teleport"}
MOTIONS = {"static", "scripted", "ballistic", "seeker"}
OPTIONAL_TOP_KEYS = {"forms", "default_form", "loadout"}
FORM_KEYS = {"name", "duration", "movement", "body", "hit_shapes", "health", "statuses", "keeps", "scale", "color"}
KIT_CHANGES = {"form", "cycle", "cooldown", "possess", "ride", "dismount"}
SEEKER_KEYS = {"mode", "speed", "targets", "leash", "reach", "strike", "hover"}
TOP_KEYS = {
    "schema", "id", "name", "role", "tags", "tuned_for", "resources", "body",
    "hit_shapes", "movement", "model", "cameras", "abilities", "entities",
}
ENTITY_KEYS = {
    "motion", "speed", "gravity_scale", "drag", "bounce", "lifetime", "on_contact",
    "body_shape", "attack_shape", "affects", "after_hit", "on_hit",
    "on_hit_ally", "on_hit_enemy", "sensor", "on_enter", "while_inside",
    "on_tick", "on_end", "attached_to", "offset", "solid", "solid_to",
    "resources", "hit_shapes", "hittable_by", "absorbs_into", "limit", "model", "color", "sound", "look",
    "behaviour", "noise", "veil", "parry_window", "looks_like", "ends_on", "visible_to",
}
ABILITY_KEYS = {"name", "slot", "trigger", "cost", "cooldown", "cast_time", "animation", "sound", "look", "do",
                "form", "option", "charge"}
# The looks a view knows how to draw for shots, bursts, zones and trails. Like
# sound names, a hero names a look and the view decides how to draw it.
# (Called `look`, not `effect`: an effect is what an ability does to the game.)
LOOKS = {"fire", "frost", "heal", "dark", "dust", "gold"}
MODEL_KEYS = {"file", "part", "fit", "height", "at", "yaw", "ghost", "spin", "anchor"}


class HeroChecker:
    def __init__(self, label, data, ruleset_cfg=None, scripts=None, sounds=None):
        self.label = label
        self.d = data
        self.errors = []
        self.rule_resources = set((ruleset_cfg or {}).get("resources") or {})
        self.rule_statuses = set((ruleset_cfg or {}).get("statuses") or {})
        self.have_rules = ruleset_cfg is not None
        self.scripts = scripts
        self.sounds = sounds            # names in the sound list, or None when there is no list to check against
        self.resources = set(data.get("resources") or {})
        # pools the ruleset gives every hero (a resource with a `max` of its own)
        self.resources |= {n for n, r in ((ruleset_cfg or {}).get("resources") or {}).items()
                           if isinstance(r, dict) and "max" in r}
        self.entities = data.get("entities") or {}
        self.used_entities = set()
        self.forms = data.get("forms") or {}

    def when(self, where, cond):
        if cond is None:
            return
        if not isinstance(cond, dict):
            self.err(where, "`when` must be a mapping of conditions")
            return
        for key, want in cond.items():
            if key not in CONDITIONS:
                self.err(where, f"unknown condition {key!r}")
            elif key == "form" and want != "base" and want not in self.forms:
                self.err(where, f"condition names unknown form {want!r}")
            elif key in ("self_has", "self_lacks", "target_has", "target_lacks") and self.have_rules \
                    and want not in self.rule_statuses:
                self.err(where, f"condition names status {want!r}, which the ruleset does not provide")

    def form_name(self, where, name):
        if name != "base" and name not in self.forms:
            self.err(where, f"unknown form {name!r}")

    def err(self, where, msg):
        self.errors.append(f"{self.label}: {where}: {msg}")

    def sound(self, where, d):
        name = d.get("sound")
        if name is not None and self.sounds is not None and name not in self.sounds:
            self.err(where, f"sound {name!r} is not in packs/sounds/sounds.yaml")
        look = d.get("look")
        if look is not None and look not in LOOKS:
            self.err(where, f"look {look!r} is not one of {sorted(LOOKS)}")

    def thing_model(self, where, model):
        for i, m in enumerate(model if isinstance(model, list) else [model]):
            if not isinstance(m, dict) or "file" not in m:
                self.err(where, f"model[{i}] needs a `file`")
                continue
            for key in m:
                if key not in MODEL_KEYS:
                    self.err(where, f"model[{i}]: unknown key {key!r}")

    def shape(self, where, s):
        if not isinstance(s, dict) or s.get("shape") not in SHAPES:
            self.err(where, f"bad shape {s!r} (use sphere, capsule or box)")

    def sides(self, where, v):
        if not v:
            self.err(where, "missing `affects`")
            return
        for side in v:
            if side not in SIDES:
                self.err(where, f"unknown side {side!r}")

    def effects(self, where, items):
        if not isinstance(items, (list, tuple)):
            self.err(where, "effects must be a list")
            return
        for i, eff in enumerate(items):
            w = f"{where}[{i}]"
            if not isinstance(eff, dict) or len(eff) != 1:
                self.err(w, f"each effect must be one key, got {eff!r}")
                continue
            (kind, body), = eff.items()
            if kind not in EFFECTS:
                self.err(w, f"unknown effect type {kind!r}")
                continue
            if kind == "damage" and "amount" not in body:
                self.err(w, "damage needs amount")
            if kind == "resource":
                if "resource" not in body or "delta" not in body:
                    self.err(w, "resource needs resource and delta")
                elif body.get("to") == "self" and body["resource"] not in self.resources:
                    self.err(w, f"resource {body['resource']!r} is not declared on this hero")
            if kind == "status":
                name = body.get("status")
                if name == "all":
                    if not body.get("remove"):
                        self.err(w, "`status: all` can only be removed")
                elif self.have_rules and name not in self.rule_statuses:
                    self.err(w, f"status {name!r} is not provided by the ruleset")
                if not body.get("remove") and "duration" not in body:
                    self.err(w, "status needs duration or remove")
            if kind == "kit":
                found = [k for k in body if k in KIT_CHANGES]
                if len(found) != 1:
                    self.err(w, f"kit needs exactly one of {sorted(KIT_CHANGES)}")
                elif found[0] == "form":
                    self.form_name(w, body["form"])
                elif found[0] == "cycle":
                    for name in body["cycle"] if isinstance(body["cycle"], list) else [None]:
                        self.form_name(w, name)
                elif found[0] == "possess":
                    self.form_name(w, body["possess"])
                elif found[0] == "cooldown":
                    c = body["cooldown"]
                    if not isinstance(c, dict) or c.get("ability") not in (self.d.get("abilities") or {}):
                        self.err(w, f"cooldown names unknown ability {c.get('ability') if isinstance(c, dict) else c!r}")
            if kind == "custom" and not isinstance(body.get("name"), str):
                self.err(w, "custom needs a name")
            self.when(w, body.get("when"))
            if kind == "move" and body.get("kind") not in MOVE_KINDS:
                self.err(w, f"unknown move kind {body.get('kind')!r}")
            if kind == "deploy":
                self.deploy(w, body)
            if "to" in body and body["to"] not in {"self", "target", "owner", "attached", "attacker", "mark"}:
                self.err(w, f"unknown `to` {body['to']!r}")

    def deploy(self, where, body):
        name = body.get("entity")
        if name not in self.entities:
            self.err(where, f"deploys unknown entity {name!r}")
        else:
            self.used_entities.add(name)
        if body.get("at", "muzzle") not in PLACES:
            self.err(where, f"unknown place {body.get('at')!r}")

    def hit_step(self, where, body):
        self.sides(where, body.get("affects"))
        found = False
        for key in ("on_hit", "on_hit_ally", "on_hit_enemy"):
            if key in body:
                found = True
                self.effects(f"{where}.{key}", body[key])
        if not found:
            self.err(where, "no on_hit effects")

    def steps(self, where, items):
        if not isinstance(items, (list, tuple)):
            self.err(where, "must be a list of steps")
            return
        for i, step in enumerate(items):
            w = f"{where}[{i}]"
            if not isinstance(step, dict) or len(step) != 1:
                self.err(w, f"each step must be one key, got {step!r}")
                continue
            (kind, body), = step.items()
            if kind not in STEPS:
                self.err(w, f"unknown step {kind!r}")
            elif kind == "if":
                if not isinstance(body, dict) or not ("do" in body or "else" in body):
                    self.err(w, "if needs `when` and `do` (and, if you like, `else`)")
                    continue
                self.when(w, body.get("when"))
                for branch in ("do", "else"):
                    if branch in body:
                        self.steps(f"{w}.{branch}", body[branch])
            elif kind in ("ray", "burst", "cone"):
                self.hit_step(w, body)
                if kind in ("ray", "cone") and "range" not in body:
                    self.err(w, f"{kind} needs range")
                if kind == "burst" and "radius" not in body:
                    self.err(w, "burst needs radius")
            elif kind == "swing":
                self.shape(w, body.get("shape"))
                self.hit_step(w, body)
                if "active" not in body:
                    self.err(w, "swing needs active")
            elif kind == "deploy":
                self.deploy(w, body)
            elif kind == "self":
                self.effects(w, body)
            elif kind == "script" and self.scripts is not None:
                module, _, func = str(body).rpartition(".")
                if not hasattr(self.scripts.get(module), func):
                    self.err(w, f"script {body!r} not found in heroes/scripts")

    def run(self):
        d = self.d
        for key in d:
            if key not in TOP_KEYS and key not in OPTIONAL_TOP_KEYS:
                self.err("top level", f"unknown key {key!r}")
        for key in sorted(TOP_KEYS):
            if key not in d:
                self.err("top level", f"missing key {key!r}")
        if self.errors:
            return self.errors
        for name, r in d["resources"].items():
            if not isinstance(r, dict) or "max" not in r:
                self.err(f"resources.{name}", "needs a max")
            elif self.have_rules and name not in self.rule_resources and not r.get("custom"):
                self.err(f"resources.{name}",
                         "not a ruleset resource; add `custom: true` if it is a hero-only pool")
        if "health" not in self.resources:
            self.err("resources", "no health")
        self.shape("body", d.get("body"))
        for name, s in (d.get("hit_shapes") or {}).items():
            self.shape(f"hit_shapes.{name}", s)

        for fname, fdef in self.forms.items():
            w = f"forms.{fname}"
            if fname == "base" or "@" in str(fname):
                self.err(w, "a form cannot be called `base` or have an @ in its name")
            for key in fdef or {}:
                if key not in FORM_KEYS:
                    self.err(w, f"unknown key {key!r}")
            for status in (fdef or {}).get("statuses") or {}:
                if self.have_rules and status not in self.rule_statuses:
                    self.err(w, f"status {status!r} is not provided by the ruleset")
            for sname, shape in ((fdef or {}).get("hit_shapes") or {}).items():
                self.shape(f"{w}.hit_shapes.{sname}", shape)
        if d.get("default_form") is not None:
            self.form_name("default_form", d["default_form"])
        self.when("loadout.when", (d.get("loadout") or {}).get("when"))

        slots_seen = {}
        abilities = d.get("abilities") or {}
        # one ability per button in each form, unless they are options the player picks between
        for fname in ["base"] + list(self.forms):
            keeps = (self.forms.get(fname) or {}).get("keeps", "all")
            only_here = {ab.get("slot") for ab in abilities.values()
                         if fname in _as_list(ab.get("form")) and ab.get("slot") != "passive"}
            used = {}
            for name, ab in abilities.items():
                slot = ab.get("slot")
                if slot == "passive" or slot not in SLOTS:
                    continue
                forms_in = _as_list(ab.get("form")) if ab.get("form") is not None else None
                if forms_in is not None:
                    if fname not in forms_in:
                        continue
                elif (keeps != "all" and slot not in keeps) or slot in only_here:
                    continue
                other = used.get(slot)
                if other is not None and not (ab.get("option") and abilities[other].get("option")):
                    self.err(f"abilities.{name}", f"slot {slot!r} is already used by {other}"
                             + ("" if fname == "base" else f" in form {fname!r}"))
                used.setdefault(slot, name)
        for name, ab in abilities.items():
            w = f"abilities.{name}"
            for key in ab:
                if key not in ABILITY_KEYS:
                    self.err(w, f"unknown key {key!r}")
            slot = ab.get("slot")
            if slot not in SLOTS:
                self.err(w, f"unknown slot {slot!r}")
            elif slot != "passive":
                slots_seen[slot] = name
            for fname in _as_list(ab.get("form")):
                self.form_name(w, fname)
            charge = ab.get("charge")
            if charge is not None and (not isinstance(charge, dict) or "max" not in charge
                                       or ab.get("trigger") != "release"):
                self.err(w, "charge needs `max` seconds and `trigger: release`")
            trig = ab.get("trigger")
            if slot == "passive":
                if not (isinstance(trig, dict) and ("every" in trig or "event" in trig)):
                    self.err(w, "a passive needs an `every` or `event` trigger")
            elif trig not in INPUT_TRIGGERS:
                self.err(w, f"bad trigger {trig!r}")
            self.sound(w, ab)
            for res in ab.get("cost") or {}:
                if res not in self.resources:
                    self.err(w, f"cost uses undeclared resource {res!r}")
            self.steps(f"{w}.do", ab.get("do"))
        if "ammo" in self.resources and "reload" not in slots_seen:
            self.err("abilities", "has ammo but no reload ability")

        for name, ent in self.entities.items():
            w = f"entities.{name}"
            for key in ent:
                if key not in ENTITY_KEYS:
                    self.err(w, f"unknown key {key!r}")
            self.sound(w, ent)
            if ent.get("model") is not None:
                self.thing_model(w, ent["model"])
            if ent.get("motion") not in MOTIONS:
                self.err(w, f"bad motion {ent.get('motion')!r}")
            if ent.get("motion") == "seeker":
                b = ent.get("behaviour")
                if not isinstance(b, dict):
                    self.err(w, "a seeker needs a `behaviour`")
                else:
                    for key in b:
                        if key not in SEEKER_KEYS:
                            self.err(w, f"behaviour: unknown key {key!r}")
                    if b.get("mode", "hunt") not in ("hunt", "mirror"):
                        self.err(w, f"behaviour: unknown mode {b.get('mode')!r}")
                    if "strike" in b:
                        self.effects(f"{w}.behaviour.strike.effects", (b["strike"] or {}).get("effects"))
                if (ent.get("body_shape") or {}).get("shape") != "capsule":
                    self.err(w, "a seeker needs a capsule body_shape")
            for key in ("body_shape", "attack_shape", "sensor"):
                if key in ent:
                    self.shape(f"{w}.{key}", ent[key])
            if ent.get("solid") and (ent.get("body_shape") or {}).get("shape") != "box":
                self.err(w, "a solid entity needs a box body_shape")
            if ent.get("motion") == "ballistic" and (ent.get("attack_shape") or {}).get("shape", "sphere") != "sphere":
                self.err(w, "a ballistic entity's attack_shape must be a sphere")
            for sname, s in (ent.get("hit_shapes") or {}).items():
                self.shape(f"{w}.hit_shapes.{sname}", s)
            if "attack_shape" in ent:
                self.hit_step(w, ent)
            for key in ("on_enter", "while_inside"):
                if key in ent:
                    if "sensor" not in ent:
                        self.err(w, f"{key} without a sensor")
                    rules = ent[key] if key == "on_enter" and isinstance(ent[key], list) else [ent[key]]
                    for i, rule in enumerate(rules):
                        self.sides(f"{w}.{key}[{i}]", rule.get("affects"))
                        self.effects(f"{w}.{key}[{i}].effects", rule.get("effects"))
            if ent.get("veil") and "sensor" not in ent:
                self.err(w, "a veil needs a sensor: its shape is what it hides")
            if "on_tick" in ent:
                self.effects(f"{w}.on_tick.effects", ent["on_tick"].get("effects"))
            if "on_end" in ent:
                self.steps(f"{w}.on_end", ent["on_end"])
            if "absorbs_into" in ent and ent["absorbs_into"] not in self.resources:
                self.err(w, f"absorbs_into undeclared resource {ent['absorbs_into']!r}")
            if ("resources" in ent or "absorbs_into" in ent) and "hit_shapes" not in ent:
                self.err(w, "a destructible entity needs hit_shapes")
        for name in self.entities:
            if name not in self.used_entities:
                self.err(f"entities.{name}", "defined but never deployed")
        return self.errors


def _as_list(v):
    return [] if v is None else v if isinstance(v, list) else [v]


def check_hero(label, data, ruleset_cfg=None, scripts=None, sounds=None):
    if not isinstance(data, dict):
        return [f"{label}: file is empty or not a mapping"]
    return HeroChecker(label, data, ruleset_cfg, scripts, sounds).run()
