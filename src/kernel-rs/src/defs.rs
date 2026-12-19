//! Static content, typed: what a hero file, a ruleset file and a map say.
//!
//! The Python prototype keeps these as nested dictionaries straight from
//! YAML. Here they are parsed once, when a build loads, into the structures
//! below. Defaults are applied where the Python code applies them (often at
//! the point of use, and not always the same default in every place), so
//! optional values stay optional here.
use serde_yaml::Value;
use std::path::PathBuf;
use std::sync::Arc;

use crate::vecm::V3;

pub type Name = Arc<str>;

pub fn name(s: &str) -> Name {
    Arc::from(s)
}

// ------------------------------------------------------------- YAML helpers

pub fn get<'a>(v: &'a Value, key: &str) -> Option<&'a Value> {
    match v {
        Value::Mapping(m) => m.get(key).filter(|x| !x.is_null()),
        _ => None,
    }
}

pub fn has(v: &Value, key: &str) -> bool {
    matches!(v, Value::Mapping(m) if m.contains_key(key))
}

pub fn num(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        _ => None,
    }
}

pub fn get_num(v: &Value, key: &str) -> Option<f64> {
    get(v, key).and_then(num)
}

pub fn get_str<'a>(v: &'a Value, key: &str) -> Option<&'a str> {
    get(v, key).and_then(|x| x.as_str())
}

/// Python truthiness of a YAML value.
pub fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Sequence(s)) => !s.is_empty(),
        Some(Value::Mapping(m)) => !m.is_empty(),
        Some(Value::Tagged(_)) => true,
    }
}

pub fn vec3(v: &Value) -> Option<V3> {
    let seq = v.as_sequence()?;
    if seq.len() != 3 {
        return None;
    }
    Some([num(&seq[0])?, num(&seq[1])?, num(&seq[2])?])
}

pub fn get_vec3(v: &Value, key: &str) -> Option<V3> {
    get(v, key).and_then(vec3)
}

/// The entries of a mapping, in file order, with text keys.
pub fn entries(v: Option<&Value>) -> Vec<(String, &Value)> {
    match v {
        Some(Value::Mapping(m)) => m.iter().map(|(k, x)| (key_text(k), x)).collect(),
        _ => Vec::new(),
    }
}

pub fn key_text(k: &Value) -> String {
    match k {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        Value::Bool(b) => (if *b { "True" } else { "False" }).to_string(),
        other => format!("{other:?}"),
    }
}

/// A step or an effect is a one-key mapping: {kind: body}.
fn item(v: &Value) -> Result<(String, &Value), String> {
    match v {
        Value::Mapping(m) if m.len() == 1 => {
            let (k, body) = m.iter().next().unwrap();
            Ok((key_text(k), body))
        }
        _ => Err(format!("expected a one-key mapping, got {v:?}")),
    }
}

// ------------------------------------------------------------------- shapes

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ShapeKind {
    Sphere,
    Capsule,
    Box,
}

#[derive(Clone, Debug)]
pub struct ShapeDef {
    pub kind: ShapeKind,
    pub radius: Option<f64>,
    pub height: Option<f64>,
    pub size: Option<V3>,
    pub at: Option<V3>,
    pub tags: Vec<Name>,
    pub enabled: bool,
}

impl ShapeDef {
    pub fn parse(v: &Value, where_: &str) -> Result<ShapeDef, String> {
        let kind = match get_str(v, "shape") {
            Some("sphere") => ShapeKind::Sphere,
            Some("capsule") => ShapeKind::Capsule,
            Some("box") => ShapeKind::Box,
            other => return Err(format!("{where_}: bad shape {other:?} (use sphere, capsule or box)")),
        };
        Ok(ShapeDef {
            kind,
            radius: get_num(v, "radius"),
            height: get_num(v, "height"),
            size: get_vec3(v, "size"),
            at: get_vec3(v, "at"),
            tags: names(get(v, "tags")),
            enabled: get(v, "enabled").map(|x| truthy(Some(x))).unwrap_or(true),
        })
    }

    pub fn boxed(size: V3) -> ShapeDef {
        ShapeDef { kind: ShapeKind::Box, radius: None, height: None, size: Some(size), at: None, tags: Vec::new(), enabled: true }
    }

    pub fn capsule(height: f64, radius: f64) -> ShapeDef {
        ShapeDef { kind: ShapeKind::Capsule, radius: Some(radius), height: Some(height), size: None, at: None, tags: Vec::new(), enabled: true }
    }
}

/// A YAML scalar as text (a form's name).
fn scalar_name(v: Option<&Value>) -> String {
    v.map(key_text).unwrap_or_default()
}

fn names(v: Option<&Value>) -> Vec<Name> {
    match v {
        Some(Value::Sequence(s)) => s.iter().filter_map(|x| x.as_str()).map(name).collect(),
        Some(Value::String(s)) => s.chars().map(|c| name(&c.to_string())).collect(),
        _ => Vec::new(),
    }
}

/// One word or a list of words.
fn words(v: Option<&Value>) -> Vec<Name> {
    match v {
        Some(Value::String(s)) => vec![name(s)],
        other => names(other),
    }
}

// -------------------------------------------------------------------- sides

pub const ENEMIES: u8 = 1;
pub const ALLIES: u8 = 2;
pub const SELF: u8 = 4;
pub const ALL: u8 = 8;

pub fn sides(v: Option<&Value>) -> Option<u8> {
    let seq = v?.as_sequence()?;
    let mut mask = 0;
    for s in seq {
        mask |= match s.as_str() {
            Some("enemies") => ENEMIES,
            Some("allies") => ALLIES,
            Some("self") => SELF,
            Some("all") => ALL,
            _ => 0,
        };
    }
    Some(mask)
}

// -------------------------------------------------------------------- slots

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slot {
    Primary,
    Secondary,
    Ability1,
    Ability2,
    Ultimate,
    Reload,
    Jump,
    Melee,
    Ability3,
    Ability4,
    Ability5,
    Ability6,
    Ability7,
    Ability8,
    Crouch,
    Interact,
    Passive,
}

/// Every button, in the order of its bit in an input's button mask (the order
/// `heroshooter.replay.BUTTON_BITS` gives). The first seven are what a
/// version 1 to 3 replay's single byte holds.
pub const BUTTONS: [Slot; 16] = [
    Slot::Primary,
    Slot::Secondary,
    Slot::Ability1,
    Slot::Ability2,
    Slot::Ultimate,
    Slot::Reload,
    Slot::Jump,
    Slot::Melee,
    Slot::Ability3,
    Slot::Ability4,
    Slot::Ability5,
    Slot::Ability6,
    Slot::Ability7,
    Slot::Ability8,
    Slot::Crouch,
    Slot::Interact,
];

impl Slot {
    pub fn parse(s: &str) -> Option<Slot> {
        Some(match s {
            "primary" => Slot::Primary,
            "secondary" => Slot::Secondary,
            "ability_1" => Slot::Ability1,
            "ability_2" => Slot::Ability2,
            "ultimate" => Slot::Ultimate,
            "reload" => Slot::Reload,
            "jump" => Slot::Jump,
            "melee" => Slot::Melee,
            "ability_3" => Slot::Ability3,
            "ability_4" => Slot::Ability4,
            "ability_5" => Slot::Ability5,
            "ability_6" => Slot::Ability6,
            "ability_7" => Slot::Ability7,
            "ability_8" => Slot::Ability8,
            "crouch" => Slot::Crouch,
            "interact" => Slot::Interact,
            "passive" => Slot::Passive,
            _ => return None,
        })
    }

    pub fn text(self) -> &'static str {
        match self {
            Slot::Primary => "primary",
            Slot::Secondary => "secondary",
            Slot::Ability1 => "ability_1",
            Slot::Ability2 => "ability_2",
            Slot::Ultimate => "ultimate",
            Slot::Reload => "reload",
            Slot::Jump => "jump",
            Slot::Melee => "melee",
            Slot::Ability3 => "ability_3",
            Slot::Ability4 => "ability_4",
            Slot::Ability5 => "ability_5",
            Slot::Ability6 => "ability_6",
            Slot::Ability7 => "ability_7",
            Slot::Ability8 => "ability_8",
            Slot::Crouch => "crouch",
            Slot::Interact => "interact",
            Slot::Passive => "passive",
        }
    }

    /// The bit this button has in an input's button mask (the same order a replay file uses).
    pub fn bit(self) -> u16 {
        match BUTTONS.iter().position(|b| *b == self) {
            Some(i) => 1 << i,
            None => 0, // a passive has no button
        }
    }
}

// --------------------------------------------------------------- conditions

/// One line of a `when:`. The list, and what each one means, is the one in
/// `heroshooter/stdlib/conditions.py`; `conditions.rs` answers them.
#[derive(Clone, Debug)]
pub enum Cond {
    Form(Name),
    SelfHas(Name),
    SelfLacks(Name),
    TargetHas(Name),
    TargetLacks(Name),
    SelfHealthBelow(f64),
    SelfHealthFull(bool),
    TargetHealthBelow(f64),
    CooldownsReady(bool),
    ResourceAtLeast(Vec<(Name, f64)>),
    Airborne(bool),
    LookingDown(bool),
    Turning(bool),
    TargetMoving(bool),
    TargetSeesMe(bool),
    HasMark(bool),
    LosToMark(bool),
    TargetIsMark(bool),
    /// Every hero named is on this hero's team (as another hero, alive or not).
    AllyOnTeam(Vec<Name>),
    /// A living ally (that hero, if one is named) is within `range` metres.
    AllyNear { hero: Option<Name>, range: f64 },
    /// This hero is riding another.
    Riding(bool),
    /// Another hero is riding this one.
    Carrying(bool),
}

pub fn parse_when(v: Option<&Value>, where_: &str) -> Result<Vec<Cond>, String> {
    let mut out = Vec::new();
    for (key, want) in entries(v) {
        let text = || want.as_str().map(name).ok_or(format!("{where_}: condition {key} needs a name"));
        let number = || num(want).ok_or(format!("{where_}: condition {key} needs a number"));
        let flag = truthy(Some(want));
        out.push(match key.as_str() {
            "form" => Cond::Form(text()?),
            "self_has" => Cond::SelfHas(text()?),
            "self_lacks" => Cond::SelfLacks(text()?),
            "target_has" => Cond::TargetHas(text()?),
            "target_lacks" => Cond::TargetLacks(text()?),
            "self_health_below" => Cond::SelfHealthBelow(number()?),
            "self_health_full" => Cond::SelfHealthFull(flag),
            "target_health_below" => Cond::TargetHealthBelow(number()?),
            "cooldowns_ready" => Cond::CooldownsReady(flag),
            "resource_at_least" => Cond::ResourceAtLeast(
                entries(Some(want))
                    .into_iter()
                    .map(|(k, x)| Ok((name(&k), num(x).ok_or(format!("{where_}: resource_at_least {k} needs a number"))?)))
                    .collect::<Result<_, String>>()?,
            ),
            "airborne" => Cond::Airborne(flag),
            "looking_down" => Cond::LookingDown(flag),
            "turning" => Cond::Turning(flag),
            "target_moving" => Cond::TargetMoving(flag),
            "target_sees_me" => Cond::TargetSeesMe(flag),
            "has_mark" => Cond::HasMark(flag),
            "los_to_mark" => Cond::LosToMark(flag),
            "target_is_mark" => Cond::TargetIsMark(flag),
            "ally_on_team" => {
                let list = match want {
                    Value::Sequence(_) => names(Some(want)),
                    _ => vec![text()?],
                };
                if list.is_empty() {
                    return Err(format!("{where_}: ally_on_team needs a hero id, or a list of them"));
                }
                Cond::AllyOnTeam(list)
            }
            "ally_near" => match want {
                Value::Mapping(_) => Cond::AllyNear {
                    hero: get_str(want, "hero").map(name),
                    range: get_num(want, "range").ok_or(format!("{where_}: ally_near needs a range"))?,
                },
                _ => Cond::AllyNear { hero: None, range: number()? },
            },
            "riding" => Cond::Riding(flag),
            "carrying" => Cond::Carrying(flag),
            other => return Err(format!("{where_}: unknown condition {other:?}")),
        });
    }
    Ok(out)
}

// ------------------------------------------------------------------ effects

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EffectKind {
    Damage,
    Resource,
    Move,
    Status,
    Deploy,
    Perception,
    Kit,
    Custom,
}

impl EffectKind {
    pub fn text(self) -> &'static str {
        match self {
            EffectKind::Damage => "damage",
            EffectKind::Resource => "resource",
            EffectKind::Move => "move",
            EffectKind::Status => "status",
            EffectKind::Deploy => "deploy",
            EffectKind::Perception => "perception",
            EffectKind::Kit => "kit",
            EffectKind::Custom => "custom",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum To {
    Target,
    Self_,
    Owner,
    Attached,
    /// In a reaction: whoever set it off (the event's `attacker`).
    Attacker,
    /// The hero that carries this hero's `marked` status.
    Mark,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MoveKind {
    Push,
    Pull,
    Teleport,
    Unknown,
}

#[derive(Clone, Debug)]
pub struct MoveDef {
    pub kind: MoveKind,
    pub direction: Option<Name>,
    pub toward: Option<Name>,
    pub speed: Option<f64>,
    pub lift: Option<f64>,
    pub stop_distance: Option<f64>,
    pub to_point: Option<V3>,
    /// `point: aim`: a teleport to where the instigator is looking, at most `range` away.
    pub point_aim: bool,
    pub range: Option<f64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Place {
    Muzzle,
    Self_,
    AimPoint,
    GroundAtAim,
    Target,
    Here,
    /// In a reaction: where whoever set it off is standing.
    Attacker,
}

impl Place {
    fn parse(s: &str) -> Place {
        match s {
            "attacker" => Place::Attacker,
            "muzzle" => Place::Muzzle,
            "self" => Place::Self_,
            "aim_point" => Place::AimPoint,
            "ground_at_aim" => Place::GroundAtAim,
            "target" => Place::Target,
            _ => Place::Here,
        }
    }
}

#[derive(Clone, Debug)]
pub struct DeployDef {
    pub entity: usize,
    pub at: Option<Place>,
    pub range: Option<f64>,
    pub while_held: bool,
    /// The step's own offset from the place, in the hero's frame.
    pub offset: Option<V3>,
    /// `grid: {count: [across, deep], spacing}`: that many, laid out round the place.
    pub grid: Option<(i64, i64, f64)>,
}

/// `kit`: a change to what a hero is and can do.
#[derive(Clone, Debug)]
pub enum KitDef {
    Form { name: Name, duration: Option<f64> },
    Cycle(Vec<Name>),
    Cooldown { ability: Name, set: f64, start: bool },
    Possess { form: Name, duration: Option<f64> },
    /// Whoever applies it climbs onto the target (an ally) and is carried.
    Ride { offset: V3, hold: Vec<(Name, f64)>, duration: Option<f64> },
    /// The target gets off whoever it is riding.
    Dismount,
    Unknown,
}

/// `custom`: the effects with rules of their own that every ruleset has.
#[derive(Clone, Debug)]
pub enum CustomDef {
    Revive { radius: f64, health: f64 },
    SharedHeal { radius: f64 },
    Unknown,
}

#[derive(Clone, Debug)]
pub enum EffectBody {
    Damage { amount: f64 },
    Resource { resource: Name, delta: f64 },
    Move(MoveDef),
    Status { status: Name, duration: Option<f64>, strength: Option<f64>, remove: bool },
    Deploy(DeployDef),
    Perception { reveal: bool, duration: Option<f64> },
    Kit(KitDef),
    Custom(CustomDef),
}

#[derive(Clone, Debug)]
pub struct EffectDef {
    pub kind: EffectKind,
    pub to: To,
    pub tags: Vec<Name>,
    pub body: EffectBody,
    /// The effect is only requested if every one of these holds.
    pub when: Vec<Cond>,
}

impl EffectDef {
    fn parse(v: &Value, entity_names: &[String], where_: &str) -> Result<EffectDef, String> {
        let (kind, body) = item(v).map_err(|e| format!("{where_}: {e}"))?;
        let to = match get_str(body, "to") {
            Some("self") => To::Self_,
            Some("owner") => To::Owner,
            Some("attached") => To::Attached,
            Some("attacker") => To::Attacker,
            Some("mark") => To::Mark,
            _ => To::Target,
        };
        let tags = names(get(body, "tags"));
        let when = parse_when(get(body, "when"), where_)?;
        let (kind, body) = match kind.as_str() {
            "damage" => (
                EffectKind::Damage,
                EffectBody::Damage { amount: get_num(body, "amount").ok_or(format!("{where_}: damage needs amount"))? },
            ),
            "resource" => (
                EffectKind::Resource,
                EffectBody::Resource {
                    resource: name(get_str(body, "resource").ok_or(format!("{where_}: resource needs resource and delta"))?),
                    delta: get_num(body, "delta").ok_or(format!("{where_}: resource needs resource and delta"))?,
                },
            ),
            "move" => (
                EffectKind::Move,
                EffectBody::Move(MoveDef {
                    kind: match get_str(body, "kind") {
                        Some("push") => MoveKind::Push,
                        Some("pull") => MoveKind::Pull,
                        Some("teleport") => MoveKind::Teleport,
                        _ => MoveKind::Unknown,
                    },
                    direction: get_str(body, "direction").map(name),
                    toward: get_str(body, "toward").map(name),
                    speed: get_num(body, "speed"),
                    lift: get_num(body, "lift"),
                    stop_distance: get_num(body, "stop_distance"),
                    to_point: get_vec3(body, "to_point"),
                    point_aim: get_str(body, "point") == Some("aim"),
                    range: get_num(body, "range"),
                }),
            ),
            "status" => {
                let remove = truthy(get(body, "remove"));
                let duration = get_num(body, "duration");
                if !remove && duration.is_none() {
                    return Err(format!("{where_}: status needs duration or remove"));
                }
                (
                    EffectKind::Status,
                    EffectBody::Status {
                        status: name(get_str(body, "status").ok_or(format!("{where_}: status needs a name"))?),
                        duration,
                        strength: get_num(body, "strength"),
                        remove,
                    },
                )
            }
            "deploy" => (EffectKind::Deploy, EffectBody::Deploy(DeployDef::parse(body, entity_names, where_)?)),
            "perception" => (
                EffectKind::Perception,
                EffectBody::Perception { reveal: has(body, "reveal"), duration: get_num(body, "duration") },
            ),
            "kit" => {
                let kit = if has(body, "form") {
                    KitDef::Form { name: name(&scalar_name(get(body, "form"))), duration: get_num(body, "duration") }
                } else if has(body, "cycle") {
                    KitDef::Cycle(names(get(body, "cycle")))
                } else if let Some(c) = get(body, "cooldown") {
                    KitDef::Cooldown {
                        ability: name(get_str(c, "ability").unwrap_or("")),
                        set: get_num(c, "set").unwrap_or(0.0),
                        start: truthy(get(c, "start")),
                    }
                } else if has(body, "possess") {
                    KitDef::Possess { form: name(&scalar_name(get(body, "possess"))), duration: get_num(body, "duration") }
                } else if let Some(r) = get(body, "ride").filter(|r| truthy(Some(r))) {
                    KitDef::Ride {
                        offset: get_vec3(r, "offset").unwrap_or([0.0, 1.6, 0.0]),
                        hold: entries(get(r, "hold")).into_iter().map(|(k, x)| (name(&k), num(x).unwrap_or(1.0))).collect(),
                        duration: get_num(body, "duration"),
                    }
                } else if truthy(get(body, "dismount")) {
                    KitDef::Dismount
                } else {
                    KitDef::Unknown
                };
                (EffectKind::Kit, EffectBody::Kit(kit))
            }
            "custom" => {
                let custom = match get_str(body, "name") {
                    Some("revive") => CustomDef::Revive {
                        radius: get_num(body, "radius").unwrap_or(10.0),
                        health: get_num(body, "health").unwrap_or(0.5),
                    },
                    Some("shared_heal") => CustomDef::SharedHeal { radius: get_num(body, "radius").unwrap_or(8.0) },
                    _ => CustomDef::Unknown,
                };
                (EffectKind::Custom, EffectBody::Custom(custom))
            }
            other => return Err(format!("{where_}: unknown effect type {other:?}")),
        };
        Ok(EffectDef { kind, to, tags, body, when })
    }

    fn parse_list(v: Option<&Value>, entity_names: &[String], where_: &str) -> Result<Vec<EffectDef>, String> {
        match v {
            None => Ok(Vec::new()),
            Some(Value::Sequence(s)) => {
                s.iter().enumerate().map(|(i, e)| EffectDef::parse(e, entity_names, &format!("{where_}[{i}]"))).collect()
            }
            Some(_) => Err(format!("{where_}: effects must be a list")),
        }
    }
}

/// An effect list written as text (YAML or JSON), as a hero file would write it under
/// `effects:`. For effects applied by hand to a scene. `hero` says whose deployables
/// a `deploy` effect may name.
pub fn effects_from_text(text: &str, hero: &HeroDef) -> Result<Vec<EffectDef>, String> {
    let v: Value = serde_yaml::from_str(text).map_err(|e| format!("effects: {e}"))?;
    let names: Vec<String> = hero.entities.iter().map(|e| e.name.to_string()).collect();
    EffectDef::parse_list(Some(&v), &names, "effects")
}

/// A `deploy` step's body written as text (YAML or JSON), for a scene.
pub fn deploy_from_text(text: &str, hero: &HeroDef) -> Result<DeployDef, String> {
    let v: Value = serde_yaml::from_str(text).map_err(|e| format!("deploy: {e}"))?;
    let names: Vec<String> = hero.entities.iter().map(|e| e.name.to_string()).collect();
    DeployDef::parse(&v, &names, "deploy")
}

impl DeployDef {
    fn parse(body: &Value, entity_names: &[String], where_: &str) -> Result<DeployDef, String> {
        let ent = get_str(body, "entity").unwrap_or("");
        let entity = entity_names
            .iter()
            .position(|n| n == ent)
            .ok_or(format!("{where_}: deploys unknown entity {ent:?}"))?;
        Ok(DeployDef {
            entity,
            at: get_str(body, "at").map(Place::parse),
            range: get_num(body, "range"),
            while_held: truthy(get(body, "while_held")),
            offset: get_vec3(body, "offset").filter(|_| truthy(get(body, "offset"))),
            grid: match get(body, "grid") {
                Some(g) if truthy(Some(g)) => {
                    let count: Vec<f64> = match get(g, "count") {
                        Some(Value::Sequence(c)) => c.iter().filter_map(num).collect(),
                        _ => Vec::new(),
                    };
                    if count.len() != 2 {
                        return Err(format!("{where_}: grid needs count: [across, deep]"));
                    }
                    Some((count[0] as i64, count[1] as i64, get_num(g, "spacing").unwrap_or(2.0)))
                }
                _ => None,
            },
        })
    }
}

/// The effect lists of something that hits: one list for everyone, or one per side.
#[derive(Clone, Debug, Default)]
pub struct HitLists {
    pub on_hit: Option<Vec<EffectDef>>,
    pub on_hit_ally: Option<Vec<EffectDef>>,
    pub on_hit_enemy: Option<Vec<EffectDef>>,
}

impl HitLists {
    fn parse(body: &Value, entity_names: &[String], where_: &str) -> Result<HitLists, String> {
        let one = |key: &str| -> Result<Option<Vec<EffectDef>>, String> {
            if has(body, key) {
                Ok(Some(EffectDef::parse_list(get(body, key), entity_names, &format!("{where_}.{key}"))?))
            } else {
                Ok(None)
            }
        };
        Ok(HitLists { on_hit: one("on_hit")?, on_hit_ally: one("on_hit_ally")?, on_hit_enemy: one("on_hit_enemy")? })
    }

    /// Every effect in every list, in the order Python's `all_effect_lists` gives.
    pub fn all(&self) -> Vec<&EffectDef> {
        let mut out = Vec::new();
        for list in [&self.on_hit, &self.on_hit_ally, &self.on_hit_enemy].into_iter().flatten() {
            out.extend(list.iter());
        }
        out
    }
}

// -------------------------------------------------------------------- steps

#[derive(Clone, Debug)]
pub struct Falloff {
    pub start: f64,
    pub end: f64,
    pub min: f64,
}

#[derive(Clone, Debug)]
pub struct RayDef {
    pub range: f64,
    pub radius: Option<f64>,
    pub spread: f64,
    pub count: i64,
    pub affects: u8,
    pub pierce: bool,
    pub falloff: Option<Falloff>,
    pub hits: HitLists,
}

#[derive(Clone, Debug)]
pub struct BurstDef {
    pub at: Option<Name>,
    pub range: Option<f64>,
    pub radius: f64,
    pub affects: u8,
    pub hits: HitLists,
}

/// Everything in front of the hero within an angle of where it aims.
#[derive(Clone, Debug)]
pub struct ConeDef {
    pub range: f64,
    pub angle: f64,
    pub affects: u8,
    pub falloff: Option<Falloff>,
    pub hits: HitLists,
}

#[derive(Clone, Debug)]
pub struct SwingDef {
    pub shape: ShapeDef,
    pub at: Option<V3>,
    pub active: f64,
    pub affects: u8,
    pub hits: HitLists,
}

/// Python hooks the pack names with `script: module.function`. Pack scripts
/// are Python and cannot run here, so the two the packs use are built in.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hook {
    /// Heal for 20% of the damage just dealt to an enemy hero.
    Lifesteal,
}

#[derive(Clone, Debug)]
pub enum Step {
    Ray(RayDef),
    Burst(BurstDef),
    Deploy(DeployDef),
    SelfFx(Vec<EffectDef>),
    Wait(f64),
    WaitFor(Name),
    Swing(SwingDef),
    Script(Hook),
    Cone(ConeDef),
    /// `if: {when, do, else}`: one branch or the other.
    If { when: Vec<Cond>, do_: Vec<Step>, else_: Vec<Step> },
}

impl Step {
    fn parse(v: &Value, entity_names: &[String], where_: &str) -> Result<Step, String> {
        let (kind, body) = item(v).map_err(|e| format!("{where_}: {e}"))?;
        let affects = |b: &Value| sides(get(b, "affects")).filter(|m| *m != 0).ok_or(format!("{where_}: missing `affects`"));
        let falloff_of = |b: &Value| -> Result<Option<Falloff>, String> {
            Ok(match get(b, "falloff") {
                Some(f) if truthy(Some(f)) => Some(Falloff {
                    start: get_num(f, "start").ok_or(format!("{where_}: falloff needs start"))?,
                    end: get_num(f, "end").ok_or(format!("{where_}: falloff needs end"))?,
                    min: get_num(f, "min").unwrap_or(0.0),
                }),
                _ => None,
            })
        };
        Ok(match kind.as_str() {
            "cone" => Step::Cone(ConeDef {
                range: get_num(body, "range").ok_or(format!("{where_}: cone needs range"))?,
                angle: get_num(body, "angle").unwrap_or(30.0),
                affects: affects(body)?,
                falloff: falloff_of(body)?,
                hits: HitLists::parse(body, entity_names, where_)?,
            }),
            "if" => {
                let branch = |key: &str| -> Result<Vec<Step>, String> {
                    match get(body, key) {
                        Some(steps) if truthy(Some(steps)) => Step::parse_list(Some(steps), entity_names, &format!("{where_}.{key}")),
                        _ => Ok(Vec::new()),
                    }
                };
                Step::If { when: parse_when(get(body, "when"), where_)?, do_: branch("do")?, else_: branch("else")? }
            }
            "ray" => Step::Ray(RayDef {
                range: get_num(body, "range").ok_or(format!("{where_}: ray needs range"))?,
                radius: get_num(body, "radius"),
                spread: get_num(body, "spread").unwrap_or(0.0),
                count: get_num(body, "count").map(|c| c as i64).unwrap_or(1),
                affects: affects(body)?,
                pierce: truthy(get(body, "pierce")),
                falloff: match get(body, "falloff") {
                    Some(f) if truthy(Some(f)) => Some(Falloff {
                        start: get_num(f, "start").ok_or(format!("{where_}: falloff needs start"))?,
                        end: get_num(f, "end").ok_or(format!("{where_}: falloff needs end"))?,
                        min: get_num(f, "min").unwrap_or(0.0),
                    }),
                    _ => None,
                },
                hits: HitLists::parse(body, entity_names, where_)?,
            }),
            "burst" => Step::Burst(BurstDef {
                at: get(body, "at").filter(|x| truthy(Some(x))).and_then(|x| x.as_str()).map(name),
                range: get_num(body, "range"),
                radius: get_num(body, "radius").ok_or(format!("{where_}: burst needs radius"))?,
                affects: affects(body)?,
                hits: HitLists::parse(body, entity_names, where_)?,
            }),
            "swing" => Step::Swing(SwingDef {
                shape: ShapeDef::parse(get(body, "shape").unwrap_or(&Value::Null), where_)?,
                at: get_vec3(body, "at"),
                active: get_num(body, "active").ok_or(format!("{where_}: swing needs active"))?,
                affects: affects(body)?,
                hits: HitLists::parse(body, entity_names, where_)?,
            }),
            "deploy" => Step::Deploy(DeployDef::parse(body, entity_names, where_)?),
            "self" => Step::SelfFx(EffectDef::parse_list(Some(body), entity_names, where_)?),
            "wait" => Step::Wait(num(body).ok_or(format!("{where_}: wait needs a number of seconds"))?),
            "wait_for" => Step::WaitFor(name(body.as_str().unwrap_or(""))),
            "script" => {
                let reference = body.as_str().unwrap_or("");
                match reference {
                    "beefy_boi.lifesteal" | "brute.lifesteal" => Step::Script(Hook::Lifesteal),
                    _ => {
                        return Err(format!(
                            "{where_}: script {reference:?} is a Python hook with no built-in equivalent in the Rust kernel"
                        ))
                    }
                }
            }
            other => return Err(format!("{where_}: unknown step {other:?}")),
        })
    }

    fn parse_list(v: Option<&Value>, entity_names: &[String], where_: &str) -> Result<Vec<Step>, String> {
        match v {
            Some(Value::Sequence(s)) => {
                s.iter().enumerate().map(|(i, e)| Step::parse(e, entity_names, &format!("{where_}[{i}]"))).collect()
            }
            _ => Err(format!("{where_}: must be a list of steps")),
        }
    }
}

// ---------------------------------------------------------------- abilities

/// A plain value from YAML, for an event trigger's `where` filter.
#[derive(Clone, Debug, PartialEq)]
pub enum Scalar {
    Text(String),
    Int(i64),
    Float(f64),
    Bool(bool),
    Null,
}

impl Scalar {
    fn of(v: &Value) -> Scalar {
        match v {
            Value::String(s) => Scalar::Text(s.clone()),
            Value::Bool(b) => Scalar::Bool(*b),
            Value::Number(n) => match n.as_i64() {
                Some(i) => Scalar::Int(i),
                None => Scalar::Float(n.as_f64().unwrap_or(0.0)),
            },
            _ => Scalar::Null,
        }
    }
}

#[derive(Clone, Debug)]
pub enum Trigger {
    Press,
    Hold,
    Release,
    Every(f64),
    Event { event: Name, where_: Vec<(String, Scalar)> },
    /// A passive whose trigger is a mapping with neither `every` nor `event`.
    Never,
}

#[derive(Clone, Debug)]
pub struct AbilityDef {
    pub key: Name,
    pub name: String,
    pub slot: Slot,
    pub trigger: Trigger,
    pub cost: Vec<(Name, f64)>,
    pub cooldown: f64,
    pub cast_time: f64,
    pub animation: Option<Name>,
    pub look: Option<String>,
    pub sound: Option<String>,
    pub steps: Vec<Step>,
    /// The entity that exists only while this ability's button is held, if any.
    pub held: Option<usize>,
    /// The forms this ability exists in (`base` is the hero in no form). None: all of them.
    pub forms: Option<Vec<Name>>,
    /// One of several abilities for its slot that the player picks between.
    pub option: bool,
    /// Held to build up, let go to fire.
    pub charge: Option<Charge>,
}

#[derive(Clone, Debug)]
pub struct Charge {
    pub max: f64,
    pub min: f64,
    pub speed_min: f64,
}

// ----------------------------------------------------------------- entities

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Motion {
    Static,
    Scripted,
    Ballistic,
    Walker,
    /// Moves by itself: see `Behaviour`.
    Seeker,
}

/// How a seeker moves. `mirror`: the opposite way to its owner. Otherwise it hunts.
#[derive(Clone, Debug)]
pub struct Behaviour {
    pub mirror: bool,
    pub speed: f64,
    /// What to hunt, in order: true for things, false for heroes.
    pub targets: Vec<bool>,
    pub leash: f64,
    pub reach: f64,
    pub hover: f64,
    pub strike: Option<(f64, Vec<EffectDef>)>,
}

/// One rule of a sensor's `on_enter`.
#[derive(Clone, Debug)]
pub struct EnterRule {
    pub affects: u8,
    pub effects: Vec<EffectDef>,
    /// `then: destroy`: the entity is gone once this rule has fired.
    pub destroy: bool,
}

#[derive(Clone, Debug)]
pub struct ResDef {
    pub max: f64,
    /// None = "max".
    pub start: Option<Start>,
    pub regen: f64,
    pub regen_delay: f64,
}

#[derive(Clone, Copy, Debug)]
pub enum Start {
    Max,
    Value(f64),
}

fn parse_start(v: Option<&Value>) -> Option<Start> {
    match v {
        None => None,
        Some(Value::String(s)) if s == "max" => Some(Start::Max),
        Some(x) => num(x).map(Start::Value),
    }
}

fn parse_resources(v: Option<&Value>, where_: &str) -> Result<Vec<(Name, ResDef)>, String> {
    let mut out = Vec::new();
    for (key, r) in entries(v) {
        out.push((
            name(&key),
            ResDef {
                max: get_num(r, "max").ok_or(format!("{where_}.{key}: needs a max"))?,
                start: parse_start(get(r, "start")),
                regen: get_num(r, "regen").unwrap_or(0.0),
                regen_delay: get_num(r, "regen_delay").unwrap_or(0.0),
            },
        ));
    }
    Ok(out)
}

fn parse_hit_shapes(v: Option<&Value>, where_: &str) -> Result<Vec<(Name, ShapeDef)>, String> {
    entries(v)
        .into_iter()
        .map(|(key, s)| Ok((name(&key), ShapeDef::parse(s, &format!("{where_}.{key}"))?)))
        .collect()
}

#[derive(Clone, Debug)]
pub struct SensorFx {
    pub affects: u8,
    pub effects: Vec<EffectDef>,
    pub every: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct EntityDef {
    pub name: Name,
    pub motion: Motion,
    pub speed: Option<f64>,
    pub gravity_scale: Option<f64>,
    pub drag: f64,
    pub bounce: f64,
    pub lifetime: Option<f64>,
    pub on_contact: Option<Name>,
    pub body_shape: Option<ShapeDef>,
    pub attack_shape: Option<ShapeDef>,
    pub affects: Option<u8>,
    pub after_hit: Option<Name>,
    pub hits: HitLists,
    pub sensor: Option<ShapeDef>,
    pub on_enter: Vec<EnterRule>,
    pub while_inside: Option<SensorFx>,
    pub on_tick: Option<SensorFx>,
    pub on_end: Option<Vec<Step>>,
    pub attached_to: Option<Name>,
    pub offset: Option<V3>,
    pub solid: bool,
    pub solid_to: Option<u8>,
    pub resources: Vec<(Name, ResDef)>,
    pub hit_shapes: Vec<(Name, ShapeDef)>,
    pub hittable_by: Option<u8>,
    pub absorbs_into: Option<Name>,
    pub limit: Option<i64>,
    pub look: Option<String>,
    pub sound: Option<String>,
    pub behaviour: Option<Behaviour>,
    /// Seconds after it appears in which a hit on it is parried.
    pub parry_window: Option<f64>,
    /// Hides whoever is inside its sensor from the other team.
    pub veil: bool,
    /// A veil fails against an enemy this close to the hero it hides (metres).
    pub veil_reveal: Option<f64>,
    /// It ends when its owner uses an ability, and when its owner is damaged.
    pub ends_on_act: bool,
    pub ends_on_hurt: bool,
    /// Which sides are told about it at all (a view draws nothing for the rest). None: everyone.
    pub visible_to: Option<u8>,
    /// A sound it keeps making, and how often (seconds).
    pub noise: Option<(Name, f64)>,
}

impl EntityDef {
    fn parse(key: &str, v: &Value, entity_names: &[String], where_: &str) -> Result<EntityDef, String> {
        let shape = |k: &str| -> Result<Option<ShapeDef>, String> {
            match get(v, k) {
                Some(s) if truthy(Some(s)) => Ok(Some(ShapeDef::parse(s, &format!("{where_}.{k}"))?)),
                _ => Ok(None),
            }
        };
        let fx = |k: &str| -> Result<Option<SensorFx>, String> {
            match get(v, k) {
                Some(b) if truthy(Some(b)) => Ok(Some(SensorFx {
                    affects: sides(get(b, "affects")).unwrap_or(0),
                    effects: EffectDef::parse_list(get(b, "effects"), entity_names, &format!("{where_}.{k}.effects"))?,
                    every: get_num(b, "every"),
                })),
                _ => Ok(None),
            }
        };
        let motion = match get_str(v, "motion") {
            None | Some("static") => Motion::Static,
            Some("scripted") => Motion::Scripted,
            Some("ballistic") => Motion::Ballistic,
            Some("seeker") => Motion::Seeker,
            Some(other) => return Err(format!("{where_}: bad motion {other:?}")),
        };
        let enter_rule = |b: &Value, w: String| -> Result<EnterRule, String> {
            Ok(EnterRule {
                affects: sides(get(b, "affects")).unwrap_or(0),
                effects: EffectDef::parse_list(get(b, "effects"), entity_names, &format!("{w}.effects"))?,
                destroy: get_str(b, "then") == Some("destroy"),
            })
        };
        let on_enter = match get(v, "on_enter") {
            Some(Value::Sequence(rules)) => rules
                .iter()
                .enumerate()
                .map(|(i, b)| enter_rule(b, format!("{where_}.on_enter[{i}]")))
                .collect::<Result<Vec<_>, String>>()?,
            Some(b) if truthy(Some(b)) => vec![enter_rule(b, format!("{where_}.on_enter"))?],
            _ => Vec::new(),
        };
        let behaviour = match get(v, "behaviour") {
            Some(b) if truthy(Some(b)) => Some(Behaviour {
                mirror: get_str(b, "mode") == Some("mirror"),
                speed: get_num(b, "speed").unwrap_or(5.0),
                targets: match get(b, "targets") {
                    Some(Value::Sequence(t)) if !t.is_empty() => t.iter().map(|x| x.as_str() != Some("heroes")).collect(),
                    _ => vec![false],
                },
                leash: get_num(b, "leash").unwrap_or(15.0),
                reach: get_num(b, "reach").unwrap_or(2.0),
                hover: get_num(b, "hover").unwrap_or(0.0),
                strike: match get(b, "strike") {
                    Some(st) if truthy(Some(st)) => Some((
                        get_num(st, "every").ok_or(format!("{where_}: strike needs `every`"))?,
                        EffectDef::parse_list(get(st, "effects"), entity_names, &format!("{where_}.behaviour.strike.effects"))?,
                    )),
                    _ => None,
                },
            }),
            _ => None,
        };
        Ok(EntityDef {
            name: name(key),
            motion,
            speed: get_num(v, "speed"),
            gravity_scale: get_num(v, "gravity_scale"),
            drag: get_num(v, "drag").unwrap_or(0.0),
            bounce: get_num(v, "bounce").unwrap_or(0.0),
            lifetime: get_num(v, "lifetime"),
            on_contact: get_str(v, "on_contact").filter(|s| !s.is_empty()).map(name),
            body_shape: shape("body_shape")?,
            attack_shape: shape("attack_shape")?,
            affects: sides(get(v, "affects")),
            after_hit: get_str(v, "after_hit").map(name),
            hits: HitLists::parse(v, entity_names, where_)?,
            sensor: shape("sensor")?,
            on_enter,
            while_inside: fx("while_inside")?,
            on_tick: fx("on_tick")?,
            on_end: match get(v, "on_end") {
                Some(s) if truthy(Some(s)) => Some(Step::parse_list(Some(s), entity_names, &format!("{where_}.on_end"))?),
                _ => None,
            },
            attached_to: get_str(v, "attached_to").map(name),
            offset: get_vec3(v, "offset").filter(|_| truthy(get(v, "offset"))),
            solid: truthy(get(v, "solid")),
            solid_to: sides(get(v, "solid_to")),
            resources: parse_resources(get(v, "resources").filter(|r| truthy(Some(r))), &format!("{where_}.resources"))?,
            hit_shapes: parse_hit_shapes(get(v, "hit_shapes"), &format!("{where_}.hit_shapes"))?,
            hittable_by: sides(get(v, "hittable_by")),
            absorbs_into: get_str(v, "absorbs_into").filter(|s| !s.is_empty()).map(name),
            limit: get_num(v, "limit").map(|x| x as i64),
            look: get_str(v, "look").map(String::from),
            sound: get_str(v, "sound").map(String::from),
            behaviour,
            parry_window: get_num(v, "parry_window").filter(|w| *w != 0.0),
            veil: truthy(get(v, "veil")),
            veil_reveal: get(v, "veil").and_then(|x| get_num(x, "reveal_within")),
            ends_on_act: words(get(v, "ends_on")).iter().any(|n| &**n == "owner_acts"),
            ends_on_hurt: words(get(v, "ends_on")).iter().any(|n| &**n == "owner_hurt"),
            visible_to: sides(get(v, "visible_to")),
            noise: get(v, "noise").and_then(|n| Some((name(get_str(n, "sound")?), get_num(n, "every")?))),
        })
    }
}

// ------------------------------------------------------------------- heroes

#[derive(Clone, Debug)]
pub struct Movement {
    pub walk_speed: f64,
    pub jump_height: f64,
    pub air_control: Option<f64>,
    /// Metres per second up a wall the hero is pushing into.
    pub wall_climb: Option<f64>,
    /// Jumps the hero can make in the air.
    pub air_jumps: Option<i64>,
    /// Flying speed as a multiple of walking speed.
    pub fly_speed: Option<f64>,
    /// How far above where it last stood the hero can fly, and climb.
    pub fly_height: Option<f64>,
    pub climb_height: Option<f64>,
}

impl Movement {
    fn parse(v: &Value) -> Result<Movement, String> {
        Ok(Movement {
            walk_speed: get_num(v, "walk_speed").ok_or("movement: needs walk_speed")?,
            jump_height: get_num(v, "jump_height").ok_or("movement: needs jump_height")?,
            air_control: get_num(v, "air_control"),
            wall_climb: get_num(v, "wall_climb"),
            air_jumps: get_num(v, "air_jumps").map(|x| x as i64),
            fly_speed: get_num(v, "fly_speed"),
            fly_height: get_num(v, "fly_height"),
            climb_height: get_num(v, "climb_height"),
        })
    }

    /// This movement with a form's `movement` block laid over it.
    fn with(&self, over: Option<&Value>) -> Movement {
        let Some(v) = over else { return self.clone() };
        Movement {
            walk_speed: get_num(v, "walk_speed").unwrap_or(self.walk_speed),
            jump_height: get_num(v, "jump_height").unwrap_or(self.jump_height),
            air_control: get_num(v, "air_control").or(self.air_control),
            wall_climb: get_num(v, "wall_climb").or(self.wall_climb),
            air_jumps: get_num(v, "air_jumps").map(|x| x as i64).or(self.air_jumps),
            fly_speed: get_num(v, "fly_speed").or(self.fly_speed),
            fly_height: get_num(v, "fly_height").or(self.fly_height),
            climb_height: get_num(v, "climb_height").or(self.climb_height),
        }
    }
}

/// What a form changes about a hero, beyond which abilities it has.
#[derive(Clone, Debug, Default)]
pub struct FormDef {
    pub duration: Option<f64>,
    /// A health pool of the form's own; when it empties the form ends.
    pub health: Option<f64>,
    /// Statuses held for as long as the form lasts: (name, strength).
    pub statuses: Vec<(Name, f64)>,
}

#[derive(Clone, Debug)]
pub struct HeroDef {
    pub id: String,
    pub name: String,
    pub role: String,
    pub resources: Vec<(Name, ResDef)>,
    pub height: f64,
    pub radius: f64,
    pub eye_height: f64,
    pub mass: f64,
    pub hit_shapes: Vec<(Name, ShapeDef)>,
    pub movement: Movement,
    pub abilities: Vec<AbilityDef>,
    pub entities: Vec<EntityDef>,
    /// The hero this definition is a form of: its own index, or the hero's if
    /// this is "hero@form". Set by the loader.
    pub root: usize,
    /// The form's name, on a form's definition.
    pub form: Option<Name>,
    pub form_def: FormDef,
    /// One per ability: true if this definition does not have it.
    pub inactive: Vec<bool>,
    /// The form a hero of this definition is in to begin with (and goes back to).
    pub default_form: Option<Name>,
    /// When the player may change which option a slot uses.
    pub loadout_when: Vec<Cond>,
    pub loadout_while_defeated: bool,
    /// On the hero's own definition: its forms' definitions, to be given
    /// indices of their own by the loader.
    pub forms: Vec<HeroDef>,
    /// On the hero's own definition: where the loader put each form (name, index in the pack).
    pub form_ids: Vec<(Name, usize)>,
}

impl HeroDef {
    pub fn parse(label: &str, v: &Value) -> Result<HeroDef, Vec<String>> {
        Self::parse_inner(label, v).map_err(|e| vec![format!("{label}: {e}")])
    }

    fn parse_inner(_label: &str, v: &Value) -> Result<HeroDef, String> {
        if !v.is_mapping() {
            return Err("file is empty or not a mapping".into());
        }
        for key in ["id", "name", "role", "resources", "body", "hit_shapes", "movement", "abilities"] {
            if !has(v, key) {
                return Err(format!("top level: missing key {key:?}"));
            }
        }
        let body = get(v, "body").ok_or("body: missing")?;
        let movement = get(v, "movement").ok_or("movement: missing")?;
        let entity_names: Vec<String> = entries(get(v, "entities")).into_iter().map(|(k, _)| k).collect();
        let mut entities = Vec::new();
        for (key, e) in entries(get(v, "entities")) {
            entities.push(EntityDef::parse(&key, e, &entity_names, &format!("entities.{key}"))?);
        }
        let mut abilities = Vec::new();
        for (key, ab) in entries(get(v, "abilities")) {
            let w = format!("abilities.{key}");
            let slot = get_str(ab, "slot")
                .and_then(Slot::parse)
                .filter(|s| *s != Slot::Jump && *s != Slot::Crouch)
                .ok_or(format!("{w}: unknown slot"))?;
            let trig = get(ab, "trigger");
            let trigger = match trig {
                Some(Value::String(s)) if s == "press" => Trigger::Press,
                Some(Value::String(s)) if s == "hold" => Trigger::Hold,
                Some(Value::String(s)) if s == "release" => Trigger::Release,
                Some(t @ Value::Mapping(_)) => {
                    if has(t, "every") {
                        Trigger::Every(get_num(t, "every").ok_or(format!("{w}: `every` needs seconds"))?)
                    } else if has(t, "event") {
                        Trigger::Event {
                            event: name(get_str(t, "event").unwrap_or("")),
                            where_: entries(get(t, "where")).into_iter().map(|(k, x)| (k, Scalar::of(x))).collect(),
                        }
                    } else {
                        Trigger::Never
                    }
                }
                other => return Err(format!("{w}: bad trigger {other:?}")),
            };
            if slot != Slot::Passive && !matches!(trigger, Trigger::Press | Trigger::Hold | Trigger::Release) {
                return Err(format!("{w}: bad trigger for an input slot"));
            }
            let steps = Step::parse_list(get(ab, "do"), &entity_names, &format!("{w}.do"))?;
            let mut held = None;
            for step in &steps {
                if let Step::Deploy(d) = step {
                    if d.while_held {
                        held = Some(d.entity);
                    }
                }
            }
            abilities.push(AbilityDef {
                key: name(&key),
                name: get_str(ab, "name").unwrap_or(&key).to_string(),
                slot,
                trigger,
                cost: entries(get(ab, "cost").filter(|c| truthy(Some(c))))
                    .into_iter()
                    .map(|(k, x)| Ok((name(&k), num(x).ok_or(format!("{w}: cost {k} must be a number"))?)))
                    .collect::<Result<_, String>>()?,
                cooldown: get_num(ab, "cooldown").unwrap_or(0.0),
                cast_time: get_num(ab, "cast_time").unwrap_or(0.0),
                animation: get_str(ab, "animation").map(name),
                look: get_str(ab, "look").map(String::from),
                sound: get_str(ab, "sound").map(String::from),
                steps,
                held,
                forms: match get(ab, "form") {
                    None | Some(Value::Null) => None,
                    Some(Value::Sequence(_)) => Some(names(get(ab, "form"))),
                    Some(one) => Some(vec![name(&key_text(one))]),
                },
                option: truthy(get(ab, "option")),
                charge: match get(ab, "charge") {
                    Some(c) if truthy(Some(c)) => Some(Charge {
                        max: get_num(c, "max").ok_or(format!("{w}: charge needs max"))?,
                        min: get_num(c, "min").unwrap_or(0.0),
                        speed_min: get_num(c, "speed_min").unwrap_or(1.0),
                    }),
                    _ => None,
                },
            });
        }
        let height = get_num(body, "height").ok_or("body: needs a height")?;
        let loadout = get(v, "loadout");
        let mut hero = HeroDef {
            id: get_str(v, "id").unwrap_or("").to_string(),
            name: get_str(v, "name").unwrap_or("").to_string(),
            role: get_str(v, "role").unwrap_or("").to_string(),
            resources: parse_resources(get(v, "resources"), "resources")?,
            height,
            radius: get_num(body, "radius").ok_or("body: needs a radius")?,
            eye_height: get_num(body, "eye_height").ok_or("body: needs an eye_height")?,
            mass: get_num(body, "mass").unwrap_or(80.0),
            hit_shapes: parse_hit_shapes(get(v, "hit_shapes"), "hit_shapes")?,
            movement: Movement::parse(movement)?,
            abilities,
            entities,
            root: 0,
            form: None,
            form_def: FormDef::default(),
            inactive: Vec::new(),
            default_form: get(v, "default_form").filter(|x| truthy(Some(x))).map(|x| name(&key_text(x))),
            loadout_when: parse_when(loadout.and_then(|l| get(l, "when")), "loadout.when")?,
            loadout_while_defeated: loadout.and_then(|l| get(l, "while_defeated")).map(|x| truthy(Some(x))).unwrap_or(true),
            forms: Vec::new(),
            form_ids: Vec::new(),
        };
        // Every form is a definition of its own: the hero's, with the form's body, hit shapes
        // and movement laid over it and a different set of abilities switched on.
        // (`expand_forms` in heroshooter/packs.py.)
        hero.inactive = hero.inactive_in("base", None);
        for (fname, f) in entries(get(v, "forms")) {
            let w = format!("forms.{fname}");
            let keeps: Option<Vec<Slot>> = match get(f, "keeps") {
                Some(Value::Sequence(k)) => Some(k.iter().filter_map(|x| x.as_str().and_then(Slot::parse)).collect()),
                _ => None, // "all"
            };
            let fbody = get(f, "body");
            let part = |key: &str, base: f64| fbody.and_then(|b| get_num(b, key)).unwrap_or(base);
            let mut d = hero.clone();
            d.id = format!("{}@{fname}", hero.id);
            d.form = Some(name(&fname));
            d.form_def = FormDef {
                duration: get_num(f, "duration"),
                health: get_num(f, "health").filter(|h| *h != 0.0),
                statuses: entries(get(f, "statuses"))
                    .into_iter()
                    .map(|(k, x)| Ok((name(&k), num(x).ok_or(format!("{w}: status {k} needs a strength"))?)))
                    .collect::<Result<_, String>>()?,
            };
            d.inactive = hero.inactive_in(&fname, keeps.as_deref());
            d.movement = hero.movement.with(get(f, "movement"));
            d.height = part("height", hero.height);
            d.radius = part("radius", hero.radius);
            d.eye_height = part("eye_height", hero.eye_height);
            d.mass = part("mass", hero.mass);
            if truthy(get(f, "hit_shapes")) {
                d.hit_shapes = parse_hit_shapes(get(f, "hit_shapes"), &format!("{w}.hit_shapes"))?;
            }
            d.forms = Vec::new();
            hero.forms.push(d);
        }
        Ok(hero)
    }

    /// Which abilities a form does NOT have: one flag per ability.
    ///   - an ability that names forms exists only in those;
    ///   - any other exists in every form, unless the form's `keeps` list leaves
    ///     its slot out or a form-only ability uses the same slot.
    fn inactive_in(&self, form: &str, keeps: Option<&[Slot]>) -> Vec<bool> {
        let here = |ab: &AbilityDef| ab.forms.as_ref().is_some_and(|f| f.iter().any(|n| &**n == form));
        let taken: Vec<Slot> = self.abilities.iter().filter(|ab| ab.slot != Slot::Passive && here(ab)).map(|ab| ab.slot).collect();
        self.abilities
            .iter()
            .map(|ab| match &ab.forms {
                Some(_) => !here(ab),
                None => keeps.is_some_and(|k| !k.contains(&ab.slot)) || taken.contains(&ab.slot),
            })
            .collect()
    }

    pub fn ability_index(&self, key: &str) -> Option<usize> {
        self.abilities.iter().position(|a| &*a.key == key)
    }
}

// ------------------------------------------------------------------ ruleset

#[derive(Clone, Debug, Default)]
pub struct ResRule {
    /// Every hero has this pool, with this maximum, whether or not its file lists it.
    pub max: Option<f64>,
    /// Points lost per second, once `decay_delay` seconds have passed since it last changed.
    pub decay: f64,
    pub decay_delay: f64,
    pub start: Option<Start>,
    pub keep_on_respawn: bool,
    pub passive_gain: f64,
    pub gain_per_damage: f64,
    pub gain_per_healing: f64,
}

#[derive(Clone, Debug, Default)]
pub struct StatusRule {
    pub default_strength: Option<f64>,
    pub tick: Option<f64>,
    /// It ends the moment its holder takes damage (sleep).
    pub breaks_on_damage: bool,
    /// Its holder cannot move, cannot act (`stops: [move, act]`).
    pub stops_move: bool,
    pub stops_act: bool,
}

/// A pool that takes damage before health does (`damage.absorb` in a ruleset).
#[derive(Clone, Debug)]
pub struct AbsorbRule {
    pub pool: Name,
    /// The share of each hit it shrugs off while it lasts (0.3: hits cost 30% less).
    pub reduce: f64,
    /// Points taken off each hit while it lasts, never more than half the hit.
    pub block: f64,
}

/// The game mode. A ruleset pack's behaviour is a Python class, which cannot
/// run here, so the classes the packs ship with are built in.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Scoring {
    /// The base ruleset: defeats score nothing.
    None,
    /// `StandardRuleset`: team deathmatch, a point per defeat, first to `score_to_win`.
    TeamDeathmatch,
    /// `CaptureRuleset`: one flag in the middle; carry it to your goal and hold it there.
    Capture,
    /// `HillRuleset`: claim the hill, fill your meter, then clear the hill to win.
    Hill,
}

#[derive(Clone, Debug)]
pub struct Rules {
    pub id: String,
    pub tick_rate: i64,
    pub gravity: f64,
    pub warmup: f64,
    pub round_time: Option<f64>,
    pub respawn_time: f64,
    pub spawn_protection: f64,
    /// Seconds a hero stays immune after stepping out of a `safe` zone.
    pub safe_linger: f64,
    /// A health pack (a zone named `health`): what it restores, and how long until it is back.
    pub health_pack_amount: f64,
    pub health_pack_time: f64,
    pub score_to_win: i64,
    /// The mode's name as the ruleset file gives it, e.g. "capture_the_flag".
    pub mode: String,
    /// This ruleset's id and every ruleset it extends.
    pub family: Vec<String>,
    // capture the flag
    pub capture_time: f64,
    pub flag_downtime: f64,
    pub flag_return_time: Option<f64>,
    pub pickup_radius: f64,
    // king of the hill
    pub fill_time: f64,
    pub transfer_time: f64,
    /// Seconds into a round before the hill can be claimed (0: from the start).
    pub unlock_time: f64,
    pub soft_limit: f64,
    pub firm_limit: f64,
    pub hard_limit: f64,
    pub overtime_penalty: f64,
    pub enemies_block: bool,
    pub acceleration: f64,
    pub friction: f64,
    pub stop_speed: f64,
    pub step_height: f64,
    pub air_control: f64,
    /// Every hero's walking and flying speed is multiplied by this (1: as the hero files say).
    pub speed_scale: f64,
    pub resources: Vec<(String, ResRule)>,
    pub statuses: Vec<(String, StatusRule)>,
    pub critical_multiplier: f64,
    pub friendly_fire: bool,
    /// Pools that take damage before health, in order.
    pub absorb: Vec<AbsorbRule>,
    /// Does any status stop its holder moving or acting, or break on damage? (Saves looking when none does.)
    pub any_stops: bool,
    pub any_breaks: bool,
    pub scoring: Scoring,
    pub camera: String,
}

impl Rules {
    pub fn parse(id: &str, cfg: &Value) -> Result<Rules, String> {
        let null = Value::Null;
        let m = get(cfg, "match").unwrap_or(&null);
        let mv = get(cfg, "movement").unwrap_or(&null);
        let dmg = get(cfg, "damage").unwrap_or(&null);
        let scoring = match (get_str(cfg, "script"), get_str(cfg, "class")) {
            (None, _) => Scoring::None,
            (Some("standard.py"), Some("StandardRuleset")) => Scoring::TeamDeathmatch,
            (Some("capture.py"), Some("CaptureRuleset")) => Scoring::Capture,
            (Some("hill.py"), Some("HillRuleset")) => Scoring::Hill,
            (Some(script), class) => {
                return Err(format!(
                    "ruleset {id}: its behaviour is the Python class {} in {script}, which has no built-in \
                     equivalent in the Rust kernel",
                    class.unwrap_or("PackRuleset")
                ))
            }
        };
        let status_rules: Vec<(String, StatusRule)> = match get(cfg, "statuses") {
            Some(Value::Mapping(map)) => map
                .iter()
                .map(|(k, s)| {
                    (
                        key_text(k),
                        StatusRule {
                            default_strength: get_num(s, "default_strength"),
                            tick: get_num(s, "tick").filter(|x| *x != 0.0),
                            breaks_on_damage: truthy(get(s, "breaks_on_damage")),
                            stops_move: words(get(s, "stops")).iter().any(|n| &**n == "move"),
                            stops_act: words(get(s, "stops")).iter().any(|n| &**n == "act"),
                        },
                    )
                })
                .collect(),
            _ => Vec::new(),
        };
        Ok(Rules {
            any_stops: status_rules.iter().any(|(_, r)| r.stops_move || r.stops_act),
            any_breaks: status_rules.iter().any(|(_, r)| r.breaks_on_damage),
            id: id.to_string(),
            tick_rate: get_num(cfg, "tick_rate").map(|x| x as i64).unwrap_or(60),
            gravity: get(cfg, "world").and_then(|w| get_num(w, "gravity")).unwrap_or(18.0),
            warmup: get_num(m, "warmup").unwrap_or(3.0),
            round_time: get_num(m, "round_time").filter(|x| *x != 0.0),
            respawn_time: get_num(m, "respawn_time").unwrap_or(5.0),
            spawn_protection: get_num(m, "spawn_protection").unwrap_or(0.0),
            safe_linger: get_num(m, "safe_linger").unwrap_or(0.5),
            health_pack_amount: get_num(m, "health_pack_amount").unwrap_or(75.0),
            health_pack_time: get_num(m, "health_pack_time").unwrap_or(20.0),
            score_to_win: get_num(m, "score_to_win").map(|x| x as i64).unwrap_or(if scoring == Scoring::Capture { 3 } else { 20 }),
            mode: get_str(m, "mode").unwrap_or("").to_string(),
            family: vec![id.to_string()],
            capture_time: get_num(m, "capture_time").unwrap_or(1.0),
            flag_downtime: get_num(m, "flag_downtime").unwrap_or(10.0),
            flag_return_time: get_num(m, "flag_return_time"),
            pickup_radius: get_num(m, "pickup_radius").unwrap_or(1.6),
            fill_time: get_num(m, "fill_time").unwrap_or(100.0),
            transfer_time: get_num(m, "transfer_time").unwrap_or(1.0),
            unlock_time: get_num(m, "unlock_time").unwrap_or(0.0),
            soft_limit: get_num(m, "soft_limit").unwrap_or(240.0),
            firm_limit: get_num(m, "firm_limit").unwrap_or(360.0),
            hard_limit: get_num(m, "hard_limit").unwrap_or(480.0),
            overtime_penalty: get_num(m, "overtime_penalty").unwrap_or(1.0),
            enemies_block: get(cfg, "collision").map(|c| !has(c, "enemies_block") || truthy(get(c, "enemies_block"))).unwrap_or(true),
            acceleration: get_num(mv, "acceleration").unwrap_or(10.0),
            friction: get_num(mv, "friction").unwrap_or(8.0),
            stop_speed: get_num(mv, "stop_speed").unwrap_or(2.0),
            step_height: get_num(mv, "step_height").unwrap_or(0.4),
            air_control: get_num(mv, "air_control").unwrap_or(0.3),
            speed_scale: get_num(mv, "speed_scale").unwrap_or(1.0),
            resources: entries(get(cfg, "resources"))
                .into_iter()
                .map(|(k, r)| {
                    (
                        k,
                        ResRule {
                            max: get_num(r, "max"),
                            decay: get_num(r, "decay").unwrap_or(0.0),
                            decay_delay: get_num(r, "decay_delay").unwrap_or(0.0),
                            start: parse_start(get(r, "start")),
                            keep_on_respawn: truthy(get(r, "keep_on_respawn")),
                            passive_gain: get_num(r, "passive_gain").unwrap_or(0.0),
                            gain_per_damage: get_num(r, "gain_per_damage").unwrap_or(0.0),
                            gain_per_healing: get_num(r, "gain_per_healing").unwrap_or(0.0),
                        },
                    )
                })
                .collect(),
            statuses: status_rules,
            critical_multiplier: get_num(dmg, "critical_multiplier").unwrap_or(2.0),
            friendly_fire: truthy(get(dmg, "friendly_fire")),
            absorb: match get(dmg, "absorb") {
                Some(Value::Sequence(list)) => list
                    .iter()
                    .map(|a| {
                        Ok(AbsorbRule {
                            pool: name(get_str(a, "pool").ok_or(format!("ruleset {id}: every entry of damage.absorb needs a pool"))?),
                            reduce: get_num(a, "reduce").unwrap_or(0.0),
                            block: get_num(a, "block").unwrap_or(0.0),
                        })
                    })
                    .collect::<Result<_, String>>()?,
                _ => Vec::new(),
            },
            scoring,
            camera: get_str(cfg, "camera").unwrap_or("first_person").to_string(),
        })
    }

    pub fn resource(&self, name: &str) -> Option<&ResRule> {
        self.resources.iter().find(|(k, _)| k == name).map(|(_, r)| r)
    }

    pub fn status(&self, name: &str) -> Option<&StatusRule> {
        self.statuses.iter().find(|(k, _)| k == name).map(|(_, r)| r)
    }
}

// --------------------------------------------------------------------- maps

#[derive(Clone, Debug)]
pub struct MapSolid {
    pub at: V3,
    pub size: V3,
    /// Degrees, as written in the map.
    pub yaw: f64,
    pub name: String,
}

#[derive(Clone, Debug)]
pub struct Spawn {
    pub at: V3,
    /// Degrees.
    pub yaw: f64,
}

#[derive(Clone, Debug, Default)]
pub struct MapDef {
    pub id: String,
    pub name: String,
    pub solids: Vec<MapSolid>,
    pub spawns: Vec<(String, Vec<Spawn>)>,
    pub min: (f64, f64),
    pub max: (f64, f64),
    /// How many kit pieces a grid map placed (for the view; zero for a box map).
    pub pieces: usize,
    /// Named areas a game mode plays around.
    pub zones: Vec<Zone>,
    /// Which squares of a grid map have floor (None for a map made of boxes).
    pub squares: Option<Squares>,
    /// `outside: defeat`: a hero that leaves the map is defeated.
    pub outside_defeats: bool,
}

/// The floor of a grid map: `floor[row][column]`, rows from the far (north) side.
#[derive(Clone, Debug)]
pub struct Squares {
    pub cell: f64,
    pub width: usize,
    pub height: usize,
    pub floor: Vec<Vec<bool>>,
}

/// Metres past the last square of floor (or the bounds) before a hero counts as outside.
pub const OUTSIDE_MARGIN: f64 = 1.5;

impl MapDef {
    /// Whether a spot on the ground is in the map: on a square of floor, or
    /// within a step of one (walls stand on the edges of squares). A map made
    /// of boxes has no squares, so its bounds are used. Height does not matter.
    pub fn inside(&self, x: f64, z: f64) -> bool {
        let Some(sq) = &self.squares else {
            return self.min.0 - OUTSIDE_MARGIN <= x && x <= self.max.0 + OUTSIDE_MARGIN && self.min.1 - OUTSIDE_MARGIN <= z && z <= self.max.1 + OUTSIDE_MARGIN;
        };
        for dx in [0.0, -OUTSIDE_MARGIN, OUTSIDE_MARGIN] {
            for dz in [0.0, -OUTSIDE_MARGIN, OUTSIDE_MARGIN] {
                let ix = ((x + dx) / sq.cell + sq.width as f64 / 2.0).floor();
                let iz = (sq.height as f64 / 2.0 - (z + dz) / sq.cell).floor();
                if ix >= 0.0 && iz >= 0.0 && (ix as usize) < sq.width && (iz as usize) < sq.height && sq.floor[iz as usize][ix as usize] {
                    return true;
                }
            }
        }
        false
    }
}

/// A named circle on the ground, sometimes owned by a team: a hill, a flag
/// spot, a goal.
#[derive(Clone, Debug)]
pub struct Zone {
    pub name: String,
    /// (x, z)
    pub at: (f64, f64),
    pub radius: f64,
    pub team: Option<String>,
}

// --------------------------------------------------------------------- pack

/// Everything static that a build provides.
#[derive(Clone, Debug)]
pub struct Pack {
    pub root: PathBuf,
    pub build_path: PathBuf,
    pub build_name: String,
    pub heroes: Vec<HeroDef>,
    /// Team name and the heroes on it (indices into `heroes`), in build order.
    pub teams: Vec<(String, Vec<usize>)>,
    pub map: MapDef,
    pub rules: Rules,
    pub player: Option<String>,
    pub notices: Vec<String>,
    /// Does any deployable end when its owner acts or is hurt? (Saves looking when none does.)
    pub any_ends_on: bool,
}

impl Pack {
    pub fn hero_index(&self, id: &str) -> Option<usize> {
        self.heroes.iter().position(|h| h.id == id)
    }

    pub fn team_index(&self, team: &str) -> Option<u8> {
        self.teams.iter().position(|(t, _)| t == team).map(|i| i as u8)
    }

    pub fn team_name(&self, team: u8) -> &str {
        &self.teams[team as usize].0
    }

    /// The same content with different teams: (team name, hero ids). Every
    /// hero must already be loaded (see `LoadOptions::all_heroes`), and the
    /// map must have spawn points for every team named. The same hero may be
    /// on more than one team, and more than once on a team.
    pub fn with_teams(&self, teams: &[(String, Vec<String>)]) -> Result<Pack, String> {
        if teams.len() < 2 {
            return Err("a match needs at least two teams".into());
        }
        let mut out = Vec::new();
        for (team, ids) in teams {
            if !self.map.spawns.iter().any(|(t, _)| t == team) {
                let known: Vec<&str> = self.map.spawns.iter().map(|(t, _)| t.as_str()).collect();
                return Err(format!("the map has no spawns for team {team:?} (it has: {})", known.join(", ")));
            }
            if out.iter().any(|(t, _): &(String, Vec<usize>)| t == team) {
                return Err(format!("team {team:?} is listed twice"));
            }
            let mut members = Vec::new();
            for id in ids {
                members.push(self.hero_index(id).ok_or_else(|| format!("hero {id:?} is not loaded in this pack"))?);
            }
            out.push((team.clone(), members));
        }
        Ok(Pack { teams: out, ..self.clone() })
    }
}
