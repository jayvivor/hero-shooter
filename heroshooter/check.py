"""Checks a hero file against the format, so mistakes show up as readable
errors when a build loads instead of as crashes in the middle of a round."""

SLOTS = {"primary", "secondary", "ability_1", "ability_2", "ultimate", "reload", "passive"}
INPUT_TRIGGERS = {"press", "hold", "release"}
STEPS = {"ray", "swing", "burst", "deploy", "self", "wait", "wait_for", "script"}
EFFECTS = {"damage", "resource", "move", "status", "deploy", "perception", "kit", "custom"}
SHAPES = {"sphere", "capsule", "box"}
SIDES = {"enemies", "allies", "self", "all"}
PLACES = {"muzzle", "self", "aim_point", "ground_at_aim", "target", "here"}
MOVE_KINDS = {"push", "pull", "teleport"}
MOTIONS = {"static", "scripted", "ballistic"}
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
}
ABILITY_KEYS = {"name", "slot", "trigger", "cost", "cooldown", "cast_time", "animation", "sound", "look", "do"}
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
        self.entities = data.get("entities") or {}
        self.used_entities = set()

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
                if self.have_rules and name not in self.rule_statuses:
                    self.err(w, f"status {name!r} is not provided by the ruleset")
                if not body.get("remove") and "duration" not in body:
                    self.err(w, "status needs duration or remove")
            if kind == "move" and body.get("kind") not in MOVE_KINDS:
                self.err(w, f"unknown move kind {body.get('kind')!r}")
            if kind == "deploy":
                self.deploy(w, body)
            if "to" in body and body["to"] not in {"self", "target", "owner", "attached"}:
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
            elif kind in ("ray", "burst"):
                self.hit_step(w, body)
                if kind == "ray" and "range" not in body:
                    self.err(w, "ray needs range")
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
            if key not in TOP_KEYS:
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

        slots_seen = {}
        for name, ab in (d.get("abilities") or {}).items():
            w = f"abilities.{name}"
            for key in ab:
                if key not in ABILITY_KEYS:
                    self.err(w, f"unknown key {key!r}")
            slot = ab.get("slot")
            if slot not in SLOTS:
                self.err(w, f"unknown slot {slot!r}")
            elif slot != "passive":
                if slot in slots_seen:
                    self.err(w, f"slot {slot!r} is already used by {slots_seen[slot]}")
                slots_seen[slot] = name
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
                    self.sides(f"{w}.{key}", ent[key].get("affects"))
                    self.effects(f"{w}.{key}.effects", ent[key].get("effects"))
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


def check_hero(label, data, ruleset_cfg=None, scripts=None, sounds=None):
    if not isinstance(data, dict):
        return [f"{label}: file is empty or not a mapping"]
    return HeroChecker(label, data, ruleset_cfg, scripts, sounds).run()
