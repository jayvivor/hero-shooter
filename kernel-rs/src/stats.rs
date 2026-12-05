//! Per-hero totals, gathered by listening to events. Not part of the rules.
use crate::defs::{EffectKind, Name};
use crate::world::{Event, World};

#[derive(Clone, Debug)]
pub struct Row {
    pub id: u32,
    pub name: String,
    pub team: String,
    pub elims: u64,
    pub deaths: u64,
    pub damage: f64,
    pub healing: f64,
    pub used: Vec<(Name, u64)>,
}

#[derive(Clone, Debug, Default)]
pub struct Stats {
    /// One row per hero, in the order the heroes were created.
    pub per: Vec<Row>,
    /// Blocked effects by type, in the order each type was first seen.
    pub blocked: Vec<(EffectKind, u64)>,
}

impl Stats {
    pub fn new(world: &World) -> Stats {
        Stats {
            per: world
                .heroes()
                .map(|h| Row {
                    id: h.id,
                    name: h.name.to_string(),
                    team: h.team.map(|t| world.pack.team_name(t).to_string()).unwrap_or_default(),
                    elims: 0,
                    deaths: 0,
                    damage: 0.0,
                    healing: 0.0,
                    used: Vec::new(),
                })
                .collect(),
            blocked: Vec::new(),
        }
    }

    fn row(&mut self, id: u32) -> Option<&mut Row> {
        self.per.iter_mut().find(|r| r.id == id)
    }

    pub fn on_event(&mut self, ev: &Event) {
        match ev {
            Event::EffectApplied { kind, instigator, target, resource, amount, blocked, .. } => {
                if *blocked {
                    match self.blocked.iter_mut().find(|(k, _)| k == kind) {
                        Some(b) => b.1 += 1,
                        None => self.blocked.push((*kind, 1)),
                    }
                    return;
                }
                if target == instigator {
                    return;
                }
                let target_is_hero = self.per.iter().any(|r| r.id == *target);
                let Some(inst) = self.row(*instigator) else { return };
                if *kind == EffectKind::Damage && target_is_hero {
                    inst.damage += amount;
                } else if *kind == EffectKind::Resource && resource.as_deref() == Some("health") && *amount > 0.0 {
                    inst.healing += amount;
                }
            }
            Event::Defeated { target, instigator, .. } => {
                if let Some(r) = self.row(*target) {
                    r.deaths += 1;
                }
                if instigator != target {
                    if let Some(r) = self.row(*instigator) {
                        r.elims += 1;
                    }
                }
            }
            Event::AbilityUsed { hero, ability, .. } => {
                if let Some(r) = self.row(*hero) {
                    match r.used.iter_mut().find(|(n, _)| n == ability) {
                        Some(u) => u.1 += 1,
                        None => r.used.push((ability.clone(), 1)),
                    }
                }
            }
            _ => {}
        }
    }

    pub fn table(&self) -> String {
        let mut lines = vec![format!("{:16} {:5} {:>5} {:>6} {:>7} {:>7}", "hero", "team", "elims", "deaths", "damage", "healing")];
        let mut rows: Vec<&Row> = self.per.iter().collect();
        rows.sort_by(|a, b| a.team.cmp(&b.team).then(b.elims.cmp(&a.elims)));
        for r in rows {
            lines.push(format!("{:16} {:5} {:>5} {:>6} {:>7.0} {:>7.0}", r.name, r.team, r.elims, r.deaths, r.damage, r.healing));
        }
        lines.join("\n")
    }
}
