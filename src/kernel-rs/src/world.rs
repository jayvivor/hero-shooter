//! The kernel's world: the entity store, the event queue and the tick loop.
//!
//! Everything in the physical world is an Entity. All gameplay state lives
//! here (on entities, or in `World::m`, the match), so the whole world can be
//! copied and restored. That is what makes rewind possible later.
//!
//! The geometric questions here know nothing about health or damage. The
//! standard library's systems run in a fixed order once per tick.
use std::collections::{BTreeMap, VecDeque};
use std::sync::Arc;

use crate::bots::{BotState, Profile};
use crate::defs::*;
use crate::nav::NavGrid;
use crate::physics::{Grid, Picks, Solid};
use crate::pyrand::PyRandom;
use crate::shapes::{self, Shape};
use crate::stats::Stats;
use crate::vecm::V3;

pub const UP: V3 = [0.0, 1.0, 0.0];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Hero,
    Thing,
    Solid,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Controller {
    Bot,
    Human,
}

/// What a controller (a bot or a player) is asking a hero to do this tick.
#[derive(Clone, Debug, Default)]
pub struct Input {
    pub move_x: f64,
    pub move_z: f64,
    pub yaw: f64,
    pub pitch: f64,
    /// One bit per button; see `Slot::bit`.
    pub buttons: u16,
}

impl Input {
    pub fn has(&self, slot: Slot) -> bool {
        self.buttons & slot.bit() != 0
    }
}

#[derive(Clone, Debug)]
pub struct Pool {
    pub value: f64,
    pub max: f64,
    pub start: f64,
    pub regen: f64,
    pub regen_delay: f64,
    /// Seconds since the pool last went down.
    pub since: f64,
}

#[derive(Clone, Debug)]
pub struct Status {
    pub time: f64,
    pub strength: f64,
    pub tick: f64,
    pub source: u32,
    pub ability: Option<Name>,
}

#[derive(Clone, Debug)]
pub struct AbState {
    pub cd: f64,
    pub timer: f64,
    /// Seconds a charged ability's button has been held so far.
    pub charge: f64,
}

/// The form a hero is in (see `forms.rs`).
#[derive(Clone, Debug)]
pub struct FormState {
    pub name: Name,
    /// The hero definition the form comes from: the hero's own, or a caster's.
    pub root: usize,
    pub time: Option<f64>,
    /// The hero's own health pool, put aside while the form's is in use.
    pub saved_health: Option<Pool>,
    /// The hero's own cooldowns, put aside while it has somebody else's kit.
    pub saved_ab: Option<Vec<AbState>>,
}

/// The ability currently running its steps.
#[derive(Clone, Debug)]
pub struct Seq {
    pub ability: usize,
    pub i: usize,
    pub wait: f64,
    pub cond: Option<Name>,
    pub air: bool,
    pub timeout: f64,
    /// Inside `if` steps: (index of the if, true for its `do` branch, where to carry on afterwards).
    pub path: Vec<(usize, bool, usize)>,
    /// A charged ability: how far it was drawn, 0 to 1.
    pub drawn: Option<f64>,
}

/// An attack shape currently held out.
#[derive(Clone, Debug)]
pub struct Swing {
    pub ability: usize,
    pub index: usize,
    pub time: f64,
    pub hit: Vec<u32>,
    /// The `if` branches the swing step is inside (see `Seq::path`).
    pub path: Vec<(usize, bool, usize)>,
}

#[derive(Clone, Debug)]
pub struct Forced {
    pub vel: V3,
    pub time: f64,
}

/// Everything only a hero has.
#[derive(Clone, Debug)]
pub struct HeroState {
    /// Index of the hero's definition in the pack.
    pub def: usize,
    pub alive: bool,
    /// In the order they were applied.
    pub statuses: Vec<(Name, Status)>,
    /// Goes up when a defeat clears `statuses`; what they were is kept in
    /// `cleared_statuses` until the ruleset's status pass has finished.
    pub statuses_gen: u64,
    pub cleared_statuses: Vec<(Name, Status)>,
    pub ab: Vec<AbState>,
    pub seq: Option<Seq>,
    /// Goes up every time `seq` is replaced or cleared, so code that started
    /// a sequence can tell whether it is still the one running.
    pub seq_gen: u64,
    pub swing: Option<Swing>,
    pub swing_gen: u64,
    pub buffer: Vec<(Slot, f64)>,
    pub prev_buttons: u16,
    pub forced: Option<Forced>,
    pub launch: f64,
    pub bot: BotState,
    pub controller: Controller,
    pub input: Input,
    pub eye_height: f64,
    pub grounded: bool,
    pub movement: Movement,
    /// The hero's own definition, whatever form it is in.
    pub base_def: usize,
    pub form: Option<FormState>,
    /// Where several abilities are options for one slot: the one in use.
    pub loadout: Vec<(Slot, usize)>,
    /// The hero whose input moves this one (a polymorph), and the one this hero is moving.
    pub driven_by: Option<u32>,
    pub driving: Option<u32>,
    /// The team to go back to, while driven.
    pub true_team: Option<u8>,
    /// Radians per second the hero turned this tick.
    pub turn_rate: f64,
    /// The tick of the last parry, and who was parried on it.
    pub parry_seen: (u64, Vec<u32>),
    pub air_jumps: i64,
    pub jump_held: bool,
    /// The wall the hero ran into last tick: its normal's x and z.
    pub at_wall: Option<(f64, f64)>,
    /// The height the hero last stood at, kept while it can fly or climb.
    pub stood_y: Option<f64>,
    /// The hero this one is riding, if any.
    pub riding: Option<Ride>,
}

/// One hero carried by another. The rider goes where the carrier goes, can
/// still aim and use its abilities, and is still hit on its own shapes.
#[derive(Clone, Debug)]
pub struct Ride {
    pub carrier: u32,
    /// Where the rider sits, in the carrier's frame (x right, y up, z forward).
    pub offset: V3,
    /// Statuses the rider has for as long as it rides, with their strengths.
    pub hold: Vec<(Name, f64)>,
    /// Seconds left, if the ride has a time limit.
    pub time: Option<f64>,
}

impl HeroState {
    pub fn set_seq(&mut self, seq: Option<Seq>) {
        self.seq = seq;
        self.seq_gen += 1;
    }

    pub fn set_swing(&mut self, swing: Option<Swing>) {
        self.swing = swing;
        self.swing_gen += 1;
    }

    pub fn has_status(&self, name: &str) -> bool {
        self.statuses.iter().any(|(n, _)| &**n == name)
    }
}

/// Everything only a deployed thing has.
#[derive(Clone, Debug)]
pub struct ThingState {
    /// (hero definition, entity definition) in the pack.
    pub def: (usize, usize),
    pub ability: Option<Name>,
    pub inside: Vec<u32>,
    pub timer: f64,
    pub tick_timer: f64,
    pub hit: Vec<u32>,
    pub age: f64,
    pub held_slot: Option<Slot>,
    pub absorbs_into: Option<Name>,
    /// Thrown by a charged ability: how hard it hits.
    pub scale: Option<f64>,
    pub parry_window: f64,
    pub veil: bool,
    /// Metres added to a projectile's width by its owner's steadied aim.
    pub wider: f64,
    // a seeker's own state
    pub seek: f64,
    pub strike: f64,
    pub path: Vec<(f64, f64)>,
    pub quarry: Option<u32>,
    /// Seconds since it last made the sound it keeps making.
    pub noise: f64,
}

/// One thing in the world.
#[derive(Clone, Debug)]
pub struct Entity {
    // identity
    pub id: u32,
    pub kind: Kind,
    pub name: Name,
    pub owner: Option<u32>,
    pub team: Option<u8>,
    // placement
    pub pos: V3,
    pub yaw: f64,
    pub pitch: f64,
    pub attached_to: Option<u32>,
    pub offset: Option<V3>,
    // shapes and solidness
    pub body: Option<ShapeDef>,
    pub hit_shapes: Vec<(Name, ShapeDef)>,
    pub solid: bool,
    pub solid_to: Option<u8>,
    pub sensor: Option<ShapeDef>,
    pub hittable_by: Option<u8>,
    // motion
    pub motion: Motion,
    pub vel: V3,
    pub gravity_scale: f64,
    pub drag: f64,
    pub bounce: f64,
    pub on_contact: Option<Name>,
    pub mass: f64,
    // lifetime
    pub lifetime: Option<f64>,
    pub active: bool,
    // presentation
    pub animation: Option<Name>,
    pub animation_time: f64,
    // gameplay state
    pub res: Vec<(Name, Pool)>,
    pub hero: Option<Box<HeroState>>,
    pub thing: Option<Box<ThingState>>,
}

impl Entity {
    pub fn new(id: u32, kind: Kind) -> Entity {
        Entity {
            id,
            kind,
            name: name(""),
            owner: None,
            team: None,
            pos: [0.0, 0.0, 0.0],
            yaw: 0.0,
            pitch: 0.0,
            attached_to: None,
            offset: None,
            body: None,
            hit_shapes: Vec::new(),
            solid: false,
            solid_to: None,
            sensor: None,
            hittable_by: None,
            motion: Motion::Static,
            vel: [0.0, 0.0, 0.0],
            gravity_scale: 1.0,
            drag: 0.0,
            bounce: 0.0,
            on_contact: None,
            mass: 80.0,
            lifetime: None,
            active: true,
            animation: None,
            animation_time: 0.0,
            res: Vec::new(),
            hero: None,
            thing: None,
        }
    }

    pub fn eye(&self) -> V3 {
        let eh = self.hero.as_ref().map(|h| h.eye_height).unwrap_or(1.6);
        [self.pos[0], self.pos[1] + eh, self.pos[2]]
    }

    /// `state.get("alive", True)`: only heroes can be anything but alive.
    pub fn alive_flag(&self) -> bool {
        self.hero.as_ref().map(|h| h.alive).unwrap_or(true)
    }

    pub fn h(&self) -> &HeroState {
        self.hero.as_ref().expect("not a hero")
    }

    pub fn h_mut(&mut self) -> &mut HeroState {
        self.hero.as_mut().expect("not a hero")
    }

    pub fn t(&self) -> &ThingState {
        self.thing.as_ref().expect("not a thing")
    }

    pub fn t_mut(&mut self) -> &mut ThingState {
        self.thing.as_mut().expect("not a thing")
    }

    pub fn pool(&self, name: &str) -> Option<&Pool> {
        self.res.iter().find(|(n, _)| &**n == name).map(|(_, p)| p)
    }

    pub fn pool_mut(&mut self, name: &str) -> Option<&mut Pool> {
        self.res.iter_mut().find(|(n, _)| &**n == name).map(|(_, p)| p)
    }

    pub fn grounded(&self) -> bool {
        self.hero.as_ref().map(|h| h.grounded).unwrap_or(false)
    }
}

// ------------------------------------------------------------------- events

#[derive(Clone, Debug)]
pub enum Event {
    AbilityUsed { hero: u32, ability: Name, slot: Slot },
    EffectApplied {
        kind: EffectKind,
        source: u32,
        instigator: u32,
        target: u32,
        ability: Option<Name>,
        tags: Vec<Name>,
        shape: Option<Name>,
        resource: Option<Name>,
        status: Option<Name>,
        amount: f64,
        blocked: bool,
        crit: bool,
        defeated: bool,
    },
    Defeated { target: u32, instigator: u32, ability: Option<Name> },
    Respawned { hero: u32, yaw: f64 },
    Landed { hero: u32 },
    Jumped { hero: u32 },
    EntitySpawned { id: u32, def: (usize, usize), owner: u32 },
    EntityRemoved { id: u32, def: Option<(usize, usize)>, pos: V3 },
    EntityDestroyed { id: u32, by: u32, def: Option<(usize, usize)>, pos: V3 },
    RoundStarted,
    RoundOver { winner: Option<u8>, scores: Vec<i64> },
    /// Something about the objective, for views: a feed line and a sound.
    Objective { text: String, team: Option<u8>, sound: Option<&'static str>, big: bool },
    Ray { hero: u32, team: Option<u8>, start: V3, end: V3, radius: f64, hit: bool, helpful: bool, ability: Option<Name> },
    Burst { hero: u32, team: Option<u8>, at: V3, radius: f64, helpful: bool, ability: Option<Name> },
    /// A hero turned something aside.
    Parried { hero: u32, attacker: u32 },
    /// A marked hero was defeated; `hero` is who had marked it.
    MarkLost { hero: u32, target: u32, reason: &'static str },
    FormChanged { hero: u32, form: Name },
    FormBroken { hero: u32, form: Name },
    LoadoutChanged { hero: u32, slot: Slot, ability: Name },
    Mounted { hero: u32, carrier: u32 },
    Dismounted { hero: u32, carrier: u32 },
    /// For views only: a cone step was used (drawn as a wide shot).
    Cone { hero: u32, team: Option<u8>, start: V3, end: V3, angle: f64, helpful: bool, ability: Option<Name> },
    /// For views only: a deployable made the sound it keeps making.
    Noise { id: u32, pos: V3, sound: Name },
}

impl Event {
    pub fn name(&self) -> &'static str {
        match self {
            Event::AbilityUsed { .. } => "ability_used",
            Event::EffectApplied { .. } => "effect_applied",
            Event::Defeated { .. } => "defeated",
            Event::Respawned { .. } => "respawned",
            Event::Landed { .. } => "landed",
            Event::Jumped { .. } => "jumped",
            Event::EntitySpawned { .. } => "entity_spawned",
            Event::EntityRemoved { .. } => "entity_removed",
            Event::EntityDestroyed { .. } => "entity_destroyed",
            Event::RoundStarted => "round_started",
            Event::RoundOver { .. } => "round_over",
            Event::Objective { .. } => "objective",
            Event::Ray { .. } => "ray",
            Event::Burst { .. } => "burst",
            Event::Parried { .. } => "parried",
            Event::MarkLost { .. } => "mark_lost",
            Event::FormChanged { .. } => "form_changed",
            Event::FormBroken { .. } => "form_broken",
            Event::LoadoutChanged { .. } => "loadout_changed",
            Event::Mounted { .. } => "mounted",
            Event::Dismounted { .. } => "dismounted",
            Event::Cone { .. } => "cone",
            Event::Noise { .. } => "noise",
        }
    }

    /// Does this event's field `key` equal `want`? `me` is the id that the
    /// word `self` stands for. This is what an event trigger's `where` asks.
    pub fn field_is(&self, key: &str, want: &Scalar, me: u32) -> bool {
        let id_is = |id: u32| match want {
            Scalar::Text(s) if s == "self" => id == me,
            Scalar::Int(i) => *i == id as i64,
            _ => false,
        };
        let text_is = |text: Option<&str>| match (want, text) {
            (Scalar::Text(s), Some(t)) => s != "self" && s == t,
            (Scalar::Null, None) => true,
            _ => false,
        };
        match (self, key) {
            (Event::EffectApplied { instigator, .. }, "instigator") => id_is(*instigator),
            (Event::EffectApplied { target, .. }, "target") => id_is(*target),
            (Event::EffectApplied { source, .. }, "source") => id_is(*source),
            (Event::EffectApplied { kind, .. }, "type") => text_is(Some(kind.text())),
            (Event::EffectApplied { ability, .. }, "ability") => text_is(ability.as_deref()),
            (Event::EffectApplied { resource, .. }, "resource") => text_is(resource.as_deref()),
            (Event::EffectApplied { status, .. }, "status") => text_is(status.as_deref()),
            (Event::EffectApplied { blocked, .. }, "blocked") => *want == Scalar::Bool(*blocked),
            (Event::EffectApplied { crit, .. }, "crit") => *want == Scalar::Bool(*crit),
            (Event::EffectApplied { defeated, .. }, "defeated") => *want == Scalar::Bool(*defeated),
            (Event::Defeated { instigator, .. }, "instigator") => id_is(*instigator),
            (Event::Defeated { target, .. }, "target") => id_is(*target),
            (Event::Defeated { ability, .. }, "ability") => text_is(ability.as_deref()),
            (Event::AbilityUsed { hero, .. }, "hero") => id_is(*hero),
            (Event::AbilityUsed { ability, .. }, "ability") => text_is(Some(ability)),
            (Event::AbilityUsed { slot, .. }, "slot") => text_is(Some(slot.text())),
            (Event::Respawned { hero, .. }, "hero") | (Event::Landed { hero }, "hero") | (Event::Jumped { hero }, "hero") => id_is(*hero),
            (Event::EntitySpawned { owner, .. }, "owner") => id_is(*owner),
            (Event::EntitySpawned { id, .. }, "id") | (Event::EntityRemoved { id, .. }, "id") | (Event::EntityDestroyed { id, .. }, "id") => id_is(*id),
            (Event::EntityDestroyed { by, .. }, "by") => id_is(*by),
            (Event::Ray { hero, .. }, "hero") | (Event::Burst { hero, .. }, "hero") | (Event::Cone { hero, .. }, "hero") => id_is(*hero),
            (Event::Noise { id, .. }, "id") => id_is(*id),
            (Event::Parried { hero, .. }, "hero") | (Event::MarkLost { hero, .. }, "hero") => id_is(*hero),
            (Event::FormChanged { hero, .. }, "hero") | (Event::FormBroken { hero, .. }, "hero") => id_is(*hero),
            (Event::LoadoutChanged { hero, .. }, "hero") => id_is(*hero),
            (Event::Mounted { hero, .. }, "hero") | (Event::Dismounted { hero, .. }, "hero") => id_is(*hero),
            (Event::Mounted { carrier, .. }, "carrier") | (Event::Dismounted { carrier, .. }, "carrier") => id_is(*carrier),
            (Event::Parried { attacker, .. }, "attacker") => id_is(*attacker),
            (Event::MarkLost { target, .. }, "target") => id_is(*target),
            (Event::MarkLost { reason, .. }, "reason") => text_is(Some(reason)),
            (Event::FormChanged { form, .. }, "form") | (Event::FormBroken { form, .. }, "form") => text_is(Some(form)),
            _ => *want == Scalar::Null,
        }
    }
}

// -------------------------------------------------------------------- match

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Warmup,
    Playing,
    Over,
}

/// The match: `world.state["match"]` in the prototype.
#[derive(Clone, Debug)]
pub struct MatchState {
    pub phase: Phase,
    pub countdown: f64,
    pub time: f64,
    /// One score per team, indexed like `Pack::teams`.
    pub scores: Vec<i64>,
    pub winner: Option<u8>,
    /// (hero id, seconds left), in the order the heroes were defeated.
    pub respawns: Vec<(u32, f64)>,
    /// (team, seconds left): teams that can currently see enemies through walls.
    pub reveals: Vec<(u8, f64)>,
    pub spawn_index: Vec<usize>,
    /// One per zone named `health`, in map order: seconds until that health pack is back (0: it is there).
    pub packs: Vec<f64>,
    /// Capture the flag: the flag. It is match state, not a physics object.
    pub flag: Option<Flag>,
    /// King of the hill: who owns the hill, the meters, the time limits.
    pub hill: Option<Hill>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FlagState {
    Home,
    Carried,
    Dropped,
    /// Gone for a while after a capture.
    Away,
}

impl FlagState {
    pub fn text(self) -> &'static str {
        match self {
            FlagState::Home => "home",
            FlagState::Carried => "carried",
            FlagState::Dropped => "dropped",
            FlagState::Away => "away",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Flag {
    pub state: FlagState,
    pub pos: V3,
    pub carrier: Option<u32>,
    /// Dropped: until it returns. Away: until it is back.
    pub timer: f64,
    /// How long the carrier has held the goal.
    pub hold: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HillStage {
    Normal,
    /// Past the soft limit: every defeat makes respawns slower.
    Soft,
    /// Past the firm limit: nobody respawns.
    Firm,
}

impl HillStage {
    pub fn text(self) -> &'static str {
        match self {
            HillStage::Normal => "normal",
            HillStage::Soft => "soft",
            HillStage::Firm => "firm",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Hill {
    pub owner: Option<u8>,
    /// Who is taking it, and for how long so far.
    pub claimer: Option<u8>,
    pub claim: f64,
    /// Percent, one per team.
    pub meter: Vec<f64>,
    /// How long a full meter has gone untouched by the enemy.
    pub secure: f64,
    pub stage: HillStage,
    /// Extra respawn seconds, grows after the soft limit.
    pub penalty: f64,
    /// Whether it can be claimed yet (see `unlock_time`).
    pub open: bool,
}

impl MatchState {
    pub fn revealed(&self, team: Option<u8>) -> bool {
        team.is_some_and(|t| self.reveals.iter().any(|(r, _)| *r == t))
    }
}

/// One hit a ray found: distance, entity, shape name, shape tags.
pub type RayHit = (f64, u32, Name, Vec<Name>);

/// A copy of everything that makes up one moment.
#[derive(Clone)]
pub struct Snapshot {
    entities: BTreeMap<u32, Entity>,
    m: MatchState,
    next_id: u32,
    tick: u64,
    rng: PyRandom,
}

#[derive(Clone)]
pub struct World {
    pub dt: f64,
    pub gravity: f64,
    pub tick: u64,
    pub time: f64,
    pub rng: PyRandom,
    pub entities: BTreeMap<u32, Entity>,
    pub next_id: u32,
    pub m: MatchState,
    pub events: VecDeque<Event>,
    pub frame_events: Vec<Event>,
    pub keep_frame_events: bool,
    pub pack: Arc<Pack>,
    pub solids: Vec<Solid>,
    /// Which solids are where, so rays and movement only test the ones nearby.
    pub grid: Grid,
    hero_ids: Vec<u32>,
    hittable_ids: Vec<u32>,
    /// While true, spawning does not rebuild the derived lists (used while a world is being built).
    pub(crate) batch: bool,
    pub(crate) nav: Option<Arc<NavGrid>>,
    /// Per hero definition: how a bot uses each ability, and its preferred range.
    pub bot_profiles: Arc<Vec<(Vec<Profile>, f64)>>,
    pub stats: Option<Stats>,
}

impl World {
    pub fn new(pack: Arc<Pack>, seed: i64) -> World {
        let teams = pack.teams.len();
        World {
            dt: 1.0 / pack.rules.tick_rate as f64,
            gravity: pack.rules.gravity,
            tick: 0,
            time: 0.0,
            rng: PyRandom::from_int(seed),
            entities: BTreeMap::new(),
            next_id: 1,
            m: MatchState {
                phase: Phase::Warmup,
                countdown: 0.0,
                time: 0.0,
                scores: vec![0; teams],
                winner: None,
                respawns: Vec::new(),
                reveals: Vec::new(),
                spawn_index: vec![0; teams],
                packs: Vec::new(),
                flag: None,
                hill: None,
            },
            events: VecDeque::new(),
            frame_events: Vec::new(),
            keep_frame_events: false,
            pack,
            solids: Vec::new(),
            grid: Grid::default(),
            hero_ids: Vec::new(),
            hittable_ids: Vec::new(),
            batch: false,
            nav: None,
            bot_profiles: Arc::new(Vec::new()),
            stats: None,
        }
    }

    // ------------------------------------------------------------ entities
    /// Add an entity. `build` fills in everything but its id.
    pub fn spawn(&mut self, kind: Kind, build: impl FnOnce(&mut Entity)) -> u32 {
        let id = self.next_id;
        self.next_id += 1;
        let mut e = Entity::new(id, kind);
        build(&mut e);
        let solid = e.solid;
        self.entities.insert(id, e);
        self.invalidate(solid);
        id
    }

    pub fn remove(&mut self, id: u32) -> Option<Entity> {
        let mut e = self.entities.remove(&id)?;
        e.active = false;
        self.invalidate(e.solid);
        self.emit(Event::EntityRemoved { id, def: e.thing.as_ref().map(|t| t.def), pos: e.pos });
        Some(e)
    }

    fn invalidate(&mut self, solid: bool) {
        if self.batch {
            return;
        }
        if solid {
            self.rebuild_solids();
        }
        self.rebuild_lists();
    }

    pub(crate) fn rebuild_lists(&mut self) {
        self.hero_ids = self.entities.values().filter(|e| e.kind == Kind::Hero).map(|e| e.id).collect();
        self.hittable_ids = self.entities.values().filter(|e| !e.hit_shapes.is_empty()).map(|e| e.id).collect();
    }

    /// The boxes movement and rays collide with. Rebuilt only when a solid
    /// entity appears or disappears, exactly as in the prototype.
    pub fn rebuild_solids(&mut self) {
        self.solids = self.entities.values().filter(|e| e.solid && e.body.is_some()).map(Solid::new).collect();
        self.grid = Grid::new(&self.solids);
    }

    pub fn ent(&self, id: u32) -> Option<&Entity> {
        self.entities.get(&id)
    }

    pub fn ent_mut(&mut self, id: u32) -> Option<&mut Entity> {
        self.entities.get_mut(&id)
    }

    /// Hero ids, in the order the heroes were created.
    pub fn hero_ids(&self) -> Vec<u32> {
        self.hero_ids.clone()
    }

    pub fn heroes(&self) -> impl Iterator<Item = &Entity> {
        self.hero_ids.iter().filter_map(|id| self.entities.get(id))
    }

    pub fn thing_ids(&self) -> Vec<u32> {
        self.entities.values().filter(|e| e.kind == Kind::Thing).map(|e| e.id).collect()
    }

    pub fn hero_def(&self, e: &Entity) -> &HeroDef {
        &self.pack.heroes[e.h().def]
    }

    // -------------------------------------------------- geometric questions
    /// First thing a ray hits among the ground and shot-blocking solids.
    /// Returns (distance, normal), or None if nothing within max_t.
    pub fn raycast_solids(&self, o: V3, d: V3, max_t: f64) -> Option<(f64, V3)> {
        let [ox, oy, oz] = o;
        let [dx, dy, dz] = d;
        if !self.grid.usable() || ![ox, oz, dx, dz, max_t].iter().all(|v| v.is_finite()) {
            return self.raycast_every_solid(o, d, max_t);
        }
        let mut best = max_t;
        let mut normal: Option<V3> = None;
        if dy < -1e-9 && oy >= 0.0 {
            let t = -oy / dy;
            if t < best {
                best = t;
                normal = Some(UP);
            }
        }
        // The solids are met cell by cell outward from the start, not in list
        // order. The whole list keeps the first of two solids hit at exactly
        // the same distance, so `owner` remembers which solid holds the
        // nearest hit and gives way only to one earlier in the list. The
        // ground comes before every solid.
        let mut owner: Option<u32> = None;
        let solids = &self.solids;
        let mut short = [0u64; 16];
        let mut long = Vec::new();
        let words = solids.len().div_ceil(64);
        let seen: &mut [u64] = if words <= short.len() {
            &mut short[..words]
        } else {
            long.resize(words, 0);
            &mut long
        };
        self.grid.walk(ox, oz, dx, dz, best, |cell| {
            for &k in cell {
                let (word, bit) = (k as usize / 64, 1u64 << (k % 64));
                if seen[word] & bit != 0 {
                    continue;
                }
                seen[word] |= bit;
                let s = &solids[k as usize];
                if s.solid_to.is_some() {
                    continue;
                }
                let (mx, my, mz) = (s.cx - ox, s.cy - oy, s.cz - oz);
                let proj = mx * dx + my * dy + mz * dz;
                if proj < -s.bound || proj > best + s.bound {
                    continue;
                }
                if mx * mx + my * my + mz * mz - proj * proj > s.bound * s.bound {
                    continue;
                }
                if let Some((t, n)) = shapes::ray_box(o, d, &s.shape, 0.0) {
                    if t < best || (t == best && owner.is_some_and(|held| k < held)) {
                        best = t;
                        normal = Some(n);
                        owner = Some(k);
                    }
                }
            }
            best
        });
        normal.map(|n| (best, n))
    }

    /// The same question answered by testing every solid. Kept as the
    /// reference the indexed version is checked against.
    pub fn raycast_every_solid(&self, o: V3, d: V3, max_t: f64) -> Option<(f64, V3)> {
        self.raycast_among(o, d, max_t, 0..self.solids.len())
    }

    fn raycast_among(&self, o: V3, d: V3, max_t: f64, among: impl Iterator<Item = usize>) -> Option<(f64, V3)> {
        let mut best = max_t;
        let mut normal: Option<V3> = None;
        let [ox, oy, oz] = o;
        let [dx, dy, dz] = d;
        if dy < -1e-9 && oy >= 0.0 {
            let t = -oy / dy;
            if t < best {
                best = t;
                normal = Some(UP);
            }
        }
        for s in among.map(|k| &self.solids[k]) {
            if s.solid_to.is_some() {
                continue;
            }
            let (mx, my, mz) = (s.cx - ox, s.cy - oy, s.cz - oz);
            let proj = mx * dx + my * dy + mz * dz;
            if proj < -s.bound || proj > best + s.bound {
                continue;
            }
            if mx * mx + my * my + mz * mz - proj * proj > s.bound * s.bound {
                continue;
            }
            if let Some((t, n)) = shapes::ray_box(o, d, &s.shape, 0.0) {
                if t < best {
                    best = t;
                    normal = Some(n);
                }
            }
        }
        normal.map(|n| (best, n))
    }

    /// True if nothing solid lies between two points.
    pub fn los(&self, a: V3, b: V3) -> bool {
        let (dx, dy, dz) = (b[0] - a[0], b[1] - a[1], b[2] - a[2]);
        let n = (dx * dx + dy * dy + dz * dz).sqrt();
        if n < 1e-6 {
            return true;
        }
        self.raycast_solids(a, [dx / n, dy / n, dz / n], n - 0.05).is_none()
    }

    /// Height of the highest surface at or below point p.
    pub fn ground_below(&self, p: V3) -> f64 {
        let mut picks = Picks::default();
        self.grid.near(&mut picks, p[0], p[2], 0.0);
        self.ground_among(p, picks.iter())
    }

    /// The same question answered by testing every solid.
    pub fn ground_below_every_solid(&self, p: V3) -> f64 {
        self.ground_among(p, 0..self.solids.len())
    }

    fn ground_among(&self, p: V3, among: impl Iterator<Item = usize>) -> f64 {
        let mut best = 0.0;
        for s in among.map(|k| &self.solids[k]) {
            if s.solid_to.is_some() || s.y1 > p[1] + 0.1 || s.y1 <= best {
                continue;
            }
            let (ddx, ddz) = (p[0] - s.cx, p[2] - s.cz);
            let lx = ddx * s.c - ddz * s.s;
            let lz = ddx * s.s + ddz * s.c;
            if lx.abs() <= s.hx && lz.abs() <= s.hz {
                best = s.y1;
            }
        }
        best
    }

    /// World-space hit shapes of an entity.
    pub fn hit_shapes_of<'a>(&self, e: &'a Entity) -> impl Iterator<Item = (&'a Name, &'a [Name], Shape)> + 'a {
        let (pos, yaw) = (e.pos, e.yaw);
        e.hit_shapes.iter().filter(|(_, sd)| sd.enabled).map(move |(n, sd)| (n, sd.tags.as_slice(), shapes::make(sd, pos, yaw, sd.at, false)))
    }

    /// Hit shapes a (possibly thick) ray touches, nearest first, one per entity.
    pub fn query_hits(&self, o: V3, d: V3, max_t: f64, radius: f64, accept: &dyn Fn(&World, &Entity) -> bool) -> Vec<RayHit> {
        let mut found: Vec<RayHit> = Vec::new();
        for id in &self.hittable_ids {
            let Some(e) = self.entities.get(id) else { continue };
            if !accept(self, e) {
                continue;
            }
            let mut best: Option<(f64, &Name, &[Name])> = None;
            for (n, tags, shape) in self.hit_shapes_of(e) {
                if let Some(t) = shapes::ray(o, d, &shape, radius) {
                    if t <= max_t && best.is_none_or(|b| t < b.0) {
                        best = Some((t, n, tags));
                    }
                }
            }
            if let Some((t, n, tags)) = best {
                found.push((t, e.id, n.clone(), tags.to_vec()));
            }
        }
        found.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        found
    }

    /// Entities with a hit shape touching the given shape.
    pub fn query_overlaps(&self, shape: &Shape, accept: &dyn Fn(&World, &Entity) -> bool) -> Vec<u32> {
        let mut found = Vec::new();
        for id in &self.hittable_ids {
            let Some(e) = self.entities.get(id) else { continue };
            if !accept(self, e) {
                continue;
            }
            if self.hit_shapes_of(e).any(|(_, _, hs)| shapes::overlap(shape, &hs)) {
                found.push(e.id);
            }
        }
        found
    }

    // ------------------------------------------------------------- events
    pub fn emit(&mut self, event: Event) {
        if self.keep_frame_events {
            self.frame_events.push(event.clone());
        }
        self.events.push_back(event);
    }

    pub fn dispatch(&mut self) {
        let mut handled = 0;
        while let Some(event) = self.events.pop_front() {
            crate::ruleset::on_event(self, &event);
            crate::abilities::on_event(self, &event);
            if let Some(mut stats) = self.stats.take() {
                stats.on_event(&event);
                self.stats = Some(stats);
            }
            handled += 1;
            if handled > 20000 {
                // a runaway chain of events; stop it
                self.events.clear();
                break;
            }
        }
    }

    pub fn drain_frame_events(&mut self) -> Vec<Event> {
        std::mem::take(&mut self.frame_events)
    }

    // ---------------------------------------------------------- tick loop
    /// Play one tick: the standard systems, in order, with events dispatched after each.
    pub fn step(&mut self) {
        crate::bots::controllers_system(self); // bots decide what to press
        self.dispatch();
        crate::walker::aim_system(self); // heroes turn to where their controller points
        self.dispatch();
        crate::abilities::abilities_system(self); // buttons and timers become effects
        self.dispatch();
        crate::walker::walker_system(self); // heroes move
        self.dispatch();
        crate::things::things_system(self); // projectiles, zones, barriers
        self.dispatch();
        crate::abilities::swings_system(self); // melee shapes that stay out for a while
        self.dispatch();
        crate::ruleset::tick(self); // statuses, resources, respawns, win check
        self.dispatch();
        self.tick += 1;
        self.time = self.tick as f64 * self.dt;
    }

    // ------------------------------------------------- snapshot / restore
    /// Copy of everything that makes up the current moment.
    pub fn snapshot(&self) -> Snapshot {
        Snapshot { entities: self.entities.clone(), m: self.m.clone(), next_id: self.next_id, tick: self.tick, rng: self.rng.clone() }
    }

    pub fn restore(&mut self, snap: &Snapshot) {
        self.entities = snap.entities.clone();
        self.m = snap.m.clone();
        self.next_id = snap.next_id;
        self.tick = snap.tick;
        self.time = self.tick as f64 * self.dt;
        self.rng = snap.rng.clone();
        self.events.clear();
        self.rebuild_lists();
        self.rebuild_solids();
    }
}