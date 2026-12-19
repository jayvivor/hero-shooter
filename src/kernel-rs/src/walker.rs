//! The default walker: how heroes walk, jump and get pushed around.
//!
//! Movement rules live here, in the standard library, written on top of one
//! kernel primitive (`physics::collide_move`). The numbers come from each
//! hero's `movement` block and the ruleset's `movement` defaults.
use crate::contracts::{Effect, Outcome};
use crate::defs::{MoveDef, MoveKind, Slot};
use crate::forms::input_of;
use crate::physics;
use crate::ruleset;
use crate::vecm::{self, hypot, pymax, pymin};
use crate::world::{Event, Forced, Phase, World};

/// Seconds after a push during which ground friction is off.
const LAUNCH_TIME: f64 = 0.25;
/// How far above where it last stood a flying hero can rise, and a climbing one can climb,
/// unless its movement says otherwise (`fly_height`, `climb_height`).
const FLY_HEIGHT: f64 = 10.0;
const CLIMB_HEIGHT: f64 = 8.0;

/// Heroes look where their controller points, before anything else acts.
pub fn aim_system(world: &mut World) {
    let dt = world.dt;
    for id in world.hero_ids() {
        let (alive, yaw, pitch) = {
            let e = &world.entities[&id];
            let h = e.h();
            let inp = input_of(world, e);
            (h.alive && h.driving.is_none(), inp.yaw, inp.pitch)
        };
        if alive {
            let e = world.ent_mut(id).unwrap();
            // how fast the hero is turning, for abilities that ask (`when: {turning: true}`)
            e.h_mut().turn_rate = vecm::angle_diff(yaw, e.yaw) / dt;
            e.yaw = yaw;
            e.pitch = pitch;
        }
    }
}

pub fn walker_system(world: &mut World) {
    let pack = world.pack.clone();
    let rules = &pack.rules;
    let dt = world.dt;
    let g = world.gravity;
    let (accel, friction, stop_speed, step_height) = (rules.acceleration, rules.friction, rules.stop_speed, rules.step_height);
    let playing = world.m.phase == Phase::Playing;
    let mut alive = Vec::new();
    crate::rides::tick(world, dt);
    for id in world.hero_ids() {
        let mut jumped = 0;
        if !world.entities[&id].h().alive || world.entities[&id].h().riding.is_some() {
            continue; // a rider is moved by its carrier, below
        }
        let inp = input_of(world, &world.entities[&id]);
        let (vx, vy, vz, radius, height, was_grounded) = {
            let e = world.ent_mut(id).unwrap();
            alive.push(id);
            let [mut vx, mut vy, mut vz] = e.vel;
            let can_move = playing && ruleset::can_move(e, rules);
            let speed_scale = ruleset::move_speed_scale(e) * rules.speed_scale;
            let flying = ruleset::has_status(e, "flying");
            let (yaw, pitch, y) = (e.yaw, e.pitch, e.pos[1]);
            let h = e.h_mut();
            if flying || h.movement.wall_climb.is_some() {
                // how high flight and climbing may go is counted from where the hero last stood
                // (the edges of a map are walls with no top, and a flier could otherwise leave the fight)
                if h.grounded || h.stood_y.is_none() {
                    h.stood_y = Some(y);
                }
            } else {
                h.stood_y = None;
            }
            if let Some(forced) = h.forced.as_mut() {
                // a pull or similar: the hero is carried, input is ignored
                [vx, vy, vz] = forced.vel;
                forced.time -= dt;
                if forced.time <= 0.0 {
                    h.forced = None;
                    vx *= 0.2;
                    vz *= 0.2;
                    vy = pymin(vy, 2.0);
                }
            } else if flying {
                // free flight: forward is where the hero looks, jump rises, crouch sinks, no gravity
                let (mut wx, mut wy, mut wz) = (0.0, 0.0, 0.0);
                if can_move {
                    let (mut mx, mut mz) = (inp.move_x, inp.move_z);
                    let n = hypot(mx, mz);
                    if n > 1.0 {
                        mx /= n;
                        mz /= n;
                    }
                    let f = vecm::forward(yaw, pitch);
                    let (s, c) = (yaw.sin(), yaw.cos());
                    wx = mx * c + mz * f[0];
                    wy = mz * f[1];
                    wz = -mx * s + mz * f[2];
                    if inp.has(Slot::Jump) {
                        wy += 1.0;
                    }
                    if inp.has(Slot::Crouch) {
                        wy -= 1.0;
                    }
                }
                let speed = h.movement.walk_speed * h.movement.fly_speed.unwrap_or(1.0) * speed_scale;
                let k = pymin(1.0, accel * dt);
                (vx, vy, vz) = (vx + (wx * speed - vx) * k, vy + (wy * speed - vy) * k, vz + (wz * speed - vz) * k);
                if vy > 0.0 && y - h.stood_y.unwrap() >= h.movement.fly_height.unwrap_or(FLY_HEIGHT) {
                    vy = 0.0;
                }
            } else {
                let (mut wish_x, mut wish_z) = (0.0, 0.0);
                if can_move {
                    let (mut mx, mut mz) = (inp.move_x, inp.move_z);
                    let n = hypot(mx, mz);
                    if n > 1.0 {
                        mx /= n;
                        mz /= n;
                    }
                    let (s, c) = (yaw.sin(), yaw.cos());
                    wish_x = mx * c + mz * s;
                    wish_z = -mx * s + mz * c;
                }
                let speed = h.movement.walk_speed * speed_scale;
                let launch = h.launch;
                if launch > 0.0 {
                    h.launch = launch - dt;
                }
                if h.grounded {
                    if launch <= 0.0 {
                        let cur = hypot(vx, vz);
                        if cur > 1e-6 {
                            let drop = pymax(cur, stop_speed) * friction * dt;
                            let k = pymax(cur - drop, 0.0) / cur;
                            vx *= k;
                            vz *= k;
                        }
                    }
                    (vx, vz) = accelerate(vx, vz, wish_x, wish_z, speed, accel, dt);
                    if can_move && inp.has(Slot::Jump) {
                        vy = (2.0 * g * h.movement.jump_height).sqrt();
                        h.grounded = false;
                        jumped += 1;
                    }
                    if h.movement.air_jumps.is_some() {
                        h.air_jumps = 0;
                    }
                } else {
                    let air = accel * h.movement.air_control.unwrap_or(rules.air_control);
                    (vx, vz) = accelerate(vx, vz, wish_x, wish_z, speed, air, dt);
                    if let Some(allowed) = h.movement.air_jumps {
                        if can_move && inp.has(Slot::Jump) && !h.jump_held && h.air_jumps < allowed {
                            h.air_jumps += 1; // a second jump, off nothing
                            vy = (2.0 * g * h.movement.jump_height).sqrt();
                            jumped += 1;
                        }
                    }
                }
                vy -= g * dt;
                let climb = h.movement.wall_climb.unwrap_or(0.0);
                let room = climb > 0.0 && y - h.stood_y.unwrap_or(y) < h.movement.climb_height.unwrap_or(CLIMB_HEIGHT);
                if let (true, Some(wall_n)) = (room && can_move && (wish_x != 0.0 || wish_z != 0.0), h.at_wall) {
                    if wish_x * wall_n.0 + wish_z * wall_n.1 < -0.3 {
                        vy = climb; // pushing into the wall: go up it
                    }
                }
            }
            if h.movement.air_jumps.is_some() {
                h.jump_held = inp.has(Slot::Jump);
            }
            let was_grounded = h.grounded;
            let body = e.body.as_ref().unwrap();
            (vx, vy, vz, body.radius.unwrap(), body.height.unwrap(), was_grounded)
        };
        for _ in 0..jumped {
            world.emit(Event::Jumped { hero: id });
        }
        let (mut vx, mut vy, mut vz) = (vx, vy, vz);
        let (grounded, wall, ceiling) = physics::collide_move(world, id, vx * dt, vy * dt, vz * dt, radius, height, step_height);
        if grounded && vy < 0.0 {
            vy = 0.0;
        }
        if ceiling && vy > 0.0 {
            vy = 0.0;
        }
        if let Some(wall) = wall {
            let into = vx * wall[0] + vz * wall[2];
            if into < 0.0 {
                vx -= wall[0] * into;
                vz -= wall[2] * into;
            }
        }
        {
            let h = world.ent_mut(id).unwrap().h_mut();
            if h.movement.wall_climb.is_some() {
                h.at_wall = wall.map(|w| (w[0], w[2]));
            }
        }
        if grounded && !was_grounded {
            world.emit(Event::Landed { hero: id });
        }
        let e = world.ent_mut(id).unwrap();
        e.h_mut().grounded = grounded;
        e.vel = [vx, vy, vz];
        e.animation_time += dt;
    }
    if rules.enemies_block {
        separate(world, &alive, step_height);
    }
    crate::rides::follow(world);
}

/// Speed up toward the wish direction without capping existing momentum.
fn accelerate(vx: f64, vz: f64, wx: f64, wz: f64, wish_speed: f64, accel: f64, dt: f64) -> (f64, f64) {
    if wx == 0.0 && wz == 0.0 {
        return (vx, vz);
    }
    let current = vx * wx + vz * wz;
    let add = wish_speed - current;
    if add <= 0.0 {
        return (vx, vz);
    }
    let gain = pymin(accel * dt * wish_speed, add);
    (vx + wx * gain, vz + wz * gain)
}

/// Enemy heroes cannot stand inside each other.
fn separate(world: &mut World, heroes: &[u32], step_height: f64) {
    for (i, a_id) in heroes.iter().enumerate() {
        for b_id in &heroes[i + 1..] {
            let (dx, dz, d, reach, ar, ah, br, bh) = {
                let a = &world.entities[a_id];
                let b = &world.entities[b_id];
                if a.team == b.team {
                    continue;
                }
                let (ab, bb) = (a.body.as_ref().unwrap(), b.body.as_ref().unwrap());
                let (ar, ah, br, bh) = (ab.radius.unwrap(), ab.height.unwrap(), bb.radius.unwrap(), bb.height.unwrap());
                if a.pos[1] >= b.pos[1] + bh || b.pos[1] >= a.pos[1] + ah {
                    continue;
                }
                let (dx, dz) = (b.pos[0] - a.pos[0], b.pos[2] - a.pos[2]);
                let reach = ar + br;
                let d2 = dx * dx + dz * dz;
                if d2 >= reach * reach {
                    continue;
                }
                (dx, dz, d2.sqrt(), reach, ar, ah, br, bh)
            };
            let (dx, dz, d) = if d < 1e-6 { (1.0, 0.0, 1.0) } else { (dx, dz, d) };
            let push = (reach - d) / 2.0 + 1e-3;
            let (ux, uz) = (dx / d, dz / d);
            physics::collide_move(world, *a_id, ux * push * -1.0, 0.0, uz * push * -1.0, ar, ah, step_height);
            physics::collide_move(world, *b_id, ux * push * 1.0, 0.0, uz * push * 1.0, br, bh, step_height);
        }
    }
}

/// Carry out a move effect the ruleset has let through.
pub fn apply_move(world: &mut World, eff: &Effect, data: &MoveDef) -> Outcome {
    let own = eff.instigator == eff.target;
    let target = world.ent_mut(eff.target).unwrap();
    match data.kind {
        MoveKind::Push => {
            let d = match data.direction.as_deref().unwrap_or("away") {
                "aim" => eff.aim.unwrap_or([0.0, 0.0, 1.0]),
                "back" => {
                    let f = vecm::forward(target.yaw, 0.0);
                    [-f[0], 0.0, -f[2]]
                }
                "up" => [0.0, 1.0, 0.0],
                _ => {
                    // away from where the effect came from
                    let o = eff.origin.unwrap_or(target.pos);
                    let mut d = vecm::norm([target.pos[0] - o[0], 0.0, target.pos[2] - o[2]]);
                    if d == [0.0, 0.0, 0.0] {
                        let a = eff.aim.unwrap_or([0.0, 0.0, 1.0]);
                        d = vecm::norm([a[0], 0.0, a[2]]);
                    }
                    d
                }
            };
            let mut speed = data.speed.unwrap_or(0.0);
            let mut lift = data.lift.unwrap_or(0.0);
            if !own {
                let k = vecm::clamp(80.0 / pymax(target.mass, 1.0), 0.3, 1.5); // heavy heroes move less
                speed *= k;
                lift *= k;
            }
            let vy = d[1] * speed + lift;
            target.vel = [d[0] * speed, vy, d[2] * speed];
            if let Some(h) = target.hero.as_mut() {
                if vy > 0.0 {
                    h.grounded = false;
                }
                h.launch = LAUNCH_TIME;
                h.forced = None;
            }
            Outcome::amount(speed)
        }
        MoveKind::Pull => {
            let point = match data.toward.as_deref().unwrap_or("owner") {
                "centre" => eff.origin.unwrap_or(target.pos),
                "target" => eff.hit_pos.unwrap_or(target.pos),
                _ => eff.instigator_pos.unwrap_or(target.pos),
            };
            let delta = vecm::sub(point, target.pos);
            let distance = vecm::length(delta);
            let travel = distance - data.stop_distance.unwrap_or(0.0);
            let speed = data.speed.unwrap_or(10.0);
            if travel < 0.2 || speed <= 0.0 {
                return Outcome::amount(0.0);
            }
            let d = vecm::scale(delta, 1.0 / distance);
            if let Some(h) = target.hero.as_mut() {
                h.forced = Some(Forced { vel: [d[0] * speed, d[1] * speed + 1.5, d[2] * speed], time: pymin(travel / speed, 1.5) });
                h.grounded = false;
            }
            Outcome::amount(travel)
        }
        MoveKind::Teleport => {
            let Some(point) = data.to_point else { return Outcome::blocked() };
            target.pos = point;
            target.vel = [0.0, 0.0, 0.0];
            Outcome::amount(1.0)
        }
        MoveKind::Unknown => Outcome::blocked(),
    }
}
