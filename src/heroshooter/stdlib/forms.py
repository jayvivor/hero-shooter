"""Forms: a hero turned, for a while, into a different version of itself.

A hero file can list `forms`. Each form is the same hero with some things
replaced: which abilities it has, how it moves, its body and hit shapes, a
health pool of its own, statuses it holds for as long as the form lasts. When
a pack is loaded every form becomes a hero definition of its own (its id is
"hero@form"), so being in a form is nothing more than pointing the hero at
that definition. The rest of the kernel does not know forms exist.

Also here, because it is the same switch aimed at someone else: one hero
driving another (`possess`). The driven hero takes a form from the driver's
file, fights for the driver's team and is moved by the driver's input.

All of it is in hero.state, so it is in snapshots and replays:
    base_def    the hero's own definition id, whatever form it is in
    form        None, or {name, root, time, saved_health, saved_ab}
    driven_by   the id of the hero whose input moves this one, or absent
    driving     the id of the hero this one is moving, or absent
    true_team   the team to go back to, while driven
"""


def init_hero(world, hero, hdef):
    hero.state["base_def"] = hdef["root"]
    hero.state["form"] = None
    start = hdef.get("default_form")
    if start:
        enter(world, hero, start, quiet=True)


def input_of(world, hero):
    """The input that moves this hero: its own, or its driver's."""
    driver = hero.state.get("driven_by")
    if driver is not None:
        d = world.entities.get(driver)
        if d is not None:
            return d.input
    return hero.input


def form_name(world, hero):
    return world.pack.heroes[hero.def_key].get("form") or "base"


def apply_def(hero, hdef):
    """Give a hero the body, hit shapes and movement of a definition."""
    b = hdef["body"]
    hero.body = {"shape": "capsule", "height": float(b["height"]), "radius": float(b["radius"])}
    hero.hit_shapes = {n: dict(sd) for n, sd in hdef["hit_shapes"].items()}
    hero.mass = float(b.get("mass", 80.0))
    hero.eye_height = float(b["eye_height"])
    hero.movement = dict(hdef["movement"])


def _switch(world, hero, def_id):
    old = world.pack.heroes[hero.def_key]
    new = world.pack.heroes[def_id]
    st = hero.state
    hero.def_key = def_id
    apply_def(hero, new)
    # whatever was running stops if the new form does not have it: an ability part-way
    # through its steps, and a swing still held out after its ability has finished
    other = new["root"] != old["root"]
    seq, swing = st.get("seq"), st.get("swing")
    if seq is not None and (other or seq["ability"] in new["_inactive"]):
        st["seq"] = None
        st["swing"] = None
    elif swing is not None and (other or swing["ability"] in new["_inactive"]):
        st["swing"] = None


def enter(world, hero, name, root=None, duration=None, quiet=False):
    """Put a hero into a form (`base` for none). `root` is the hero file the
    form comes from, when it is not the hero's own."""
    st = hero.state
    base = st["base_def"]
    if st.get("form") is not None:
        _restore(world, hero)
    root = root or base
    if name == "base" and root == base:
        home = world.pack.heroes[base].get("default_form")
        if home:
            name = home
    if name == "base":
        _switch(world, hero, base)
        if not quiet:
            world.emit("form_changed", hero=hero.id, form="base")
        return True
    def_id = f"{root}@{name}"
    new = world.pack.heroes.get(def_id)
    if new is None:
        return False
    fdef = new["form_def"]
    form = {"name": name, "root": root, "saved_health": None, "saved_ab": None,
            "time": float(duration) if duration is not None else fdef.get("duration")}
    if root != base:                    # somebody else's kit: put this hero's own cooldowns aside
        form["saved_ab"] = st["ab"]
        st["ab"] = {n: {"cd": 0.0, "timer": 0.0} for n in new["abilities"]}
        st["buffer"] = {}
    if fdef.get("health"):              # a health pool of its own; the hero's waits underneath
        top = float(fdef["health"])
        form["saved_health"] = st["res"]["health"]
        st["res"]["health"] = {"value": top, "max": top, "start": top, "regen": 0.0, "regen_delay": 0.0, "since": 999.0}
    _switch(world, hero, def_id)
    st["form"] = form
    if not quiet:
        world.emit("form_changed", hero=hero.id, form=name)
    return True


def _restore(world, hero):
    """Undo what the current form put aside. The caller chooses the next definition."""
    st = hero.state
    form = st["form"]
    if form["saved_health"] is not None:
        st["res"]["health"] = form["saved_health"]
    if form["saved_ab"] is not None:
        st["ab"] = form["saved_ab"]
        st["seq"] = None
        st["swing"] = None
        st["buffer"] = {}
    st["form"] = None
    release(world, hero)


def leave(world, hero, quiet=False):
    """Back to the hero's own shape (or the form it always starts in)."""
    if hero.state.get("form") is None:
        return
    enter(world, hero, "base", quiet=quiet)


def breaks(world, hero):
    """Called when a hero's health reaches zero. If that health belonged to a
    form, the form ends and the hero carries on with its own. Returns True then."""
    form = hero.state.get("form")
    if form is None or form["saved_health"] is None:
        return False
    leave(world, hero)
    world.emit("form_broken", hero=hero.id, form=form["name"])
    return True


def on_defeat(world, hero):
    """A defeated hero is nobody's puppet and in no form."""
    st = hero.state
    driving = st.pop("driving", None)
    if driving is not None:
        victim = world.entities.get(driving)
        if victim is not None and victim.state.get("driven_by") == hero.id:
            leave(world, victim)
    if st.get("form") is not None:
        leave(world, hero, quiet=True)
    release(world, hero)


def possess(world, driver, victim, name, duration=None):
    """`driver` takes over `victim`, who takes the form `name` from the driver's file."""
    if victim.kind != "hero" or victim.id == driver.id or victim.state.get("driven_by") is not None:
        return False
    old = driver.state.get("driving")
    if old is not None and old in world.entities:
        leave(world, world.entities[old])
    if not enter(world, victim, name, root=driver.state["base_def"], duration=duration):
        return False
    victim.state["driven_by"] = driver.id
    victim.state["true_team"] = victim.team
    victim.team = driver.team
    driver.state["driving"] = victim.id
    return True


def release(world, hero):
    """Give a driven hero back to itself."""
    st = hero.state
    driver = st.pop("driven_by", None)
    if driver is None:
        return
    hero.team = st.pop("true_team", hero.team)
    d = world.entities.get(driver)
    if d is not None and d.state.get("driving") == hero.id:
        del d.state["driving"]
        d.state["statuses"].pop("channeling", None)


def tick(world, dt):
    """Once a tick, from the ruleset: forms run out, the statuses a form
    holds are kept up, and a driver who stops channelling lets go."""
    rs = world.ruleset
    for hero in world.heroes():
        st = hero.state
        form = st.get("form")
        if form is None or not st.get("alive", True):
            continue
        driver = st.get("driven_by")
        if driver is not None:
            d = world.entities.get(driver)
            if d is None or not rs.is_alive(d) or not rs.has_status(d, "channeling"):
                leave(world, hero)
                continue
        if form["time"] is not None:
            form["time"] -= dt
            if form["time"] <= 0:
                leave(world, hero)
                continue
        held = world.pack.heroes[hero.def_key]["form_def"].get("statuses")
        if held:
            statuses = st["statuses"]
            for name, strength in held.items():
                cur = statuses.get(name)
                if cur is not None:
                    cur["time"] = max(cur["time"], 0.1)
                    cur["strength"] = max(cur["strength"], float(strength))
                else:
                    statuses[name] = {"time": 0.1, "strength": float(strength), "tick": 0.0,
                                      "source": hero.id, "ability": None}
