//! Session movement and combat. Fowl neutrality/rat hostility are native data;
//! all radii, pacing, leash and reconnect-home behavior are local policies.
use super::*;
use crate::navigation::Barrier;
use std::collections::VecDeque;

const REACH: i64 = 64;
const LEASH: i64 = 512;
// A local center-to-center separation, independent of the static terrain's
// conservative 32px half-footprint. No original actor radius is claimed.
const SEPARATION: u16 = 32;

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Mode {
    Idle,
    Chase,
    Windup,
    Recover,
    Return,
}

#[derive(Serialize)]
pub(super) struct Brain {
    pub home: [u16; 3],
    pub mode: Mode,
    position: [f64; 2],
    route: VecDeque<[u16; 2]>,
    goal: Option<[u16; 2]>,
    last: f64,
    repath: f64,
    deadline: f64,
    aggro_until: f64,
    generation: i64,
    waiting_since: Option<f64>,
    yielding: bool,
    yield_until: f64,
}
impl Brain {
    pub fn new(row: &Encounter, now: f64) -> Self {
        Self {
            home: [row.x, row.y, row.z],
            position: [row.x.into(), row.y.into()],
            mode: Mode::Idle,
            route: VecDeque::new(),
            goal: None,
            last: now,
            repath: now,
            deadline: now,
            aggro_until: now,
            generation: row.generation,
            waiting_since: None,
            yielding: false,
            yield_until: now,
        }
    }
    fn advance(&mut self, row: &mut Encounter, now: f64, slow: u8) -> Result<bool> {
        // A stalled server must not teleport or replay seconds of attacks.
        let profile = crate::creatures::profile(row.definition_id)
            .ok_or(Error("unsupported moving creature"))?;
        let speed = f64::from(profile.walk_step.saturating_sub(slow)) / 0.066;
        let mut distance = (now - self.last).clamp(0.0, 0.25) * speed;
        self.last = self.last.max(now);
        let moving = !self.route.is_empty();
        while let Some(next) = self.route.front().copied() {
            let dx = f64::from(next[0]) - self.position[0];
            let dy = f64::from(next[1]) - self.position[1];
            let length = dx.hypot(dy);
            // Repeated 66ms deltas can leave a sub-nanopixel residual at the
            // endpoint. Finish on that tick instead of delaying the stop event.
            if length <= distance + 1e-9 {
                self.position = next.map(f64::from);
                self.route.pop_front();
                distance = (distance - length).max(0.0);
            } else {
                if distance > 0.0 {
                    self.position[0] += dx / length * distance;
                    self.position[1] += dy / length * distance;
                }
                break;
            }
        }
        row.x = self.position[0].round() as u16;
        row.y = self.position[1].round() as u16;
        Ok(moving && self.route.is_empty())
    }
}
fn squared(a: [u16; 2], b: [u16; 2]) -> i64 {
    let dx = i64::from(a[0]) - i64::from(b[0]);
    let dy = i64::from(a[1]) - i64::from(b[1]);
    dx * dx + dy * dy
}

impl LocalWorld<'_> {
    fn monster_barriers(&self, row: &Encounter, reserve_paths: bool) -> Vec<Barrier> {
        let mut barriers = Vec::new();
        let player = &self.character.actor;
        if player.z.abs_diff(row.z) <= 32 {
            barriers.push(Barrier::body([player.x, player.y], SEPARATION));
        }
        for npc in &self.population.npcs {
            if npc.map == row.map && npc.z.abs_diff(row.z) <= 32 {
                barriers.push(Barrier::body([npc.x, npc.y], SEPARATION));
            }
        }
        for other in &self.population.encounters {
            if other.wire_id == row.wire_id
                || other.map != row.map
                || other.state != "alive"
                || other.hp == 0
                || other.z.abs_diff(row.z) > 32
            {
                continue;
            }
            let mut from = [other.x, other.y];
            barriers.push(Barrier::body(from, SEPARATION));
            if reserve_paths && let Some(brain) = self.monsters.get(&other.wire_id) {
                for &to in &brain.route {
                    barriers.push(Barrier {
                        from,
                        to,
                        clearance: SEPARATION,
                    });
                    from = to;
                }
            }
        }
        barriers
    }
    pub fn configure_monsters(&mut self, enabled: bool) -> Result<()> {
        if self.entered {
            return Err(Error("monster configuration after entry"));
        }
        if enabled {
            self.catalog.navigation("K07")?;
            self.catalog.navigation("L12")?;
        }
        self.monster_ai = enabled;
        Ok(())
    }
    pub(super) fn monster_active(&self) -> bool {
        self.monster_ai
            && (matches!(self.character.actor.map.as_str(), "K07" | "L12")
                || self.character.actor.map == "OLD" && self.arrow_control
                || store::combat::regional_map(&self.character.actor.map) && self.regional_hunt
                || store::combat::frontier_map(&self.character.actor.map) && self.frontier_hunt)
    }
    /// Opt-in until the native leather sale runtime is validated and installed.
    pub fn configure_casters(&mut self,enabled:bool)->Result<()> {
        if self.entered || enabled && (!self.infected_hunt || !self.store.tactic_enabled(rules::CONFUSION_ABILITY)?) { return Err(Error("casters require infected runtime and schema27")); }
        self.caster_hunt=enabled;Ok(())
    }
    pub fn configure_infected(&mut self, enabled:bool)->Result<()> {
        if self.entered || enabled && (!self.frontier_hunt || !self.store.infection_enabled()?) {
            return Err(Error("infected hunting requires frontier runtime and schema26"));
        }
        self.infected_hunt=enabled;Ok(())
    }
    pub fn configure_frontier(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (enabled && (!self.arrow_control || !self.monster_ai || !self.regional_hunt)) {
            return Err(Error("frontier hunting requires regional, arrow and monster runtime"));
        }
        if enabled {
            if !self.store.supports_frontier()? { return Err(Error("frontier hunting requires schema24")); }
            store::combat::validate_frontier_placements(self.catalog)?;
        }
        self.frontier_hunt = enabled;
        Ok(())
    }
    pub fn configure_regional(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (enabled && (!self.arrow_control || !self.monster_ai)) {
            return Err(Error("regional hunting requires arrow and monster runtime"));
        }
        if enabled {
            if !self.store.supports_regional()? {
                return Err(Error("regional hunting requires schema13"));
            }
            store::combat::validate_regional_placements(self.catalog)?;
        }
        self.regional_hunt = enabled;
        Ok(())
    }
    pub(super) fn advance_monsters(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if !self.monster_active() || !self.ready || self.pending.is_some() {
            return Ok(());
        }
        let field = self.catalog.get(&self.character.actor.map)?;
        let grid = self
            .catalog
            .navigation(&self.character.actor.map)?
            .ok_or(Error("missing monster navigation"))?;
        let extent = [field.width as u16, field.height as u16];
        let owner = self.character.actor.object_id;
        for index in 0..self.population.encounters.len() {
            let row = &self.population.encounters[index];
            if row.state != "alive" {
                self.monsters.remove(&row.wire_id);
                continue;
            }
            let barriers = self.monster_barriers(row, true);
            let row = &mut self.population.encounters[index];
            let b = self
                .monsters
                .entry(row.wire_id)
                .or_insert_with(|| Brain::new(row, clock.monotonic));
            if b.generation != row.generation {
                *b = Brain::new(row, clock.monotonic);
            }
            let before = [row.x, row.y];
            let planned: Vec<_> = std::iter::once(before)
                .chain(b.route.iter().copied())
                .collect();
            let valid = planned
                .windows(2)
                .all(|s| grid.crowd_clear(s[0], s[1], &barriers));
            let ended = if valid {
                let slow = if self
                    .population
                    .tactics
                    .get(&row.wire_id)
                    .is_some_and(|effects| {
                        effects.iter().any(|e| {
                            e.target_generation == row.generation
                                && e.ability_id == rules::LEGLOCK_ABILITY
                        })
                    }) {
                    rules::LEGLOCK_SLOW
                } else {
                    0
                };
                b.advance(row, clock.monotonic, slow)?
            } else {
                b.last = b.last.max(clock.monotonic);
                false
            };
            let after = [row.x, row.y];
            // The reserved route is continuous, but native positions are whole
            // pixels. Rounding a safe tangent can put the committed body inside
            // a neighbour. Validate that actual swept segment before publishing
            // it. A stationary overlap must still be allowed to wait/escape.
            let clear = valid
                && if before == after {
                    grid.line_clear(before, after)
                } else {
                    grid.crowd_clear(before, after, &barriers)
                };
            if !clear {
                row.x = before[0];
                row.y = before[1];
                b.position = before.map(f64::from);
                b.route.clear();
                b.goal = None;
                b.repath = clock.monotonic;
                b.yielding = false;
                b.waiting_since.get_or_insert(clock.monotonic);
            }
            if ended && b.yielding {
                b.yield_until = clock.monotonic + 1.0;
            }
            if ended || !clear {
                out.push(world::batch(
                    owner,
                    &world::creature_stop(&combat::actor(row), extent)?,
                    false,
                )?);
            }
        }
        Ok(())
    }
    pub(super) fn provoke(&mut self, row: &Encounter, clock: Clock) {
        if !self.monster_active() {
            return;
        }
        if row.state != "alive" {
            self.monsters.remove(&row.wire_id);
            return;
        }
        if let Some(b) = self.monsters.get_mut(&row.wire_id) {
            // Native hit animation cancels walking. Resume from this exact pose.
            b.route.clear();
            b.goal = None;
            b.position = [row.x.into(), row.y.into()];
            b.mode = Mode::Recover;
            b.deadline = clock.monotonic + 0.35;
            b.aggro_until = clock.monotonic + 20.0;
            b.repath = clock.monotonic;
            b.waiting_since = None;
            b.yielding = false;
        }
    }
    pub(super) fn provoke_tactic(&mut self, row: &Encounter, clock: Clock) {
        if self.monster_active()
            && let Some(b) = self.monsters.get_mut(&row.wire_id)
        {
            b.aggro_until = clock.monotonic + 20.0;
            if matches!(b.mode, Mode::Idle | Mode::Return) {
                b.mode = Mode::Chase;
                b.repath = clock.monotonic;
            }
        }
    }
    pub(super) fn visible(&self, from: [u16; 3], to: [u16; 3]) -> Result<bool> {
        if from[2].abs_diff(to[2]) > 32 {
            return Ok(false);
        }
        Ok(self
            .catalog
            .navigation(&self.character.actor.map)?
            .is_some_and(|g| g.line_clear([from[0], from[1]], [to[0], to[1]])))
    }
    fn monster_stop(&self, row: &Encounter, b: &mut Brain, out: &mut Frames) -> Result<()> {
        if !b.route.is_empty() {
            let f = self.catalog.get(&row.map)?;
            out.push(world::batch(
                self.character.actor.object_id,
                &world::creature_stop(&combat::actor(row), [f.width as u16, f.height as u16])?,
                false,
            )?);
        }
        b.route.clear();
        b.goal = None;
        b.position = [row.x.into(), row.y.into()];
        Ok(())
    }
    fn monster_route(
        &self,
        row: &Encounter,
        b: &mut Brain,
        goals: &[[u16; 2]],
        now: f64,
        out: &mut Frames,
    ) -> Result<()> {
        if now < b.repath || (b.goal.is_some_and(|p| goals.contains(&p)) && !b.route.is_empty()) {
            return Ok(());
        }
        b.repath = now + 0.75;
        let Some(grid) = self.catalog.navigation(&row.map)? else {
            return Ok(());
        };
        let barriers = self.monster_barriers(row, true);
        let mut path = grid.route_avoiding([row.x, row.y], goals, &barriers, 4096)?;
        self.monster_stop(row, b, out)?;
        if path.is_none() {
            let since = *b.waiting_since.get_or_insert(now);
            // An occupied home or a full attack ring calls for waiting, not
            // endless sideways wandering. Yield only to unblock a corridor,
            // or to separate from an overlap introduced by spawning/teleport.
            let open_goal = goals
                .iter()
                .any(|&p| grid.contains(p) && !barriers.iter().any(|x| x.contains(p)));
            let overlap = barriers.iter().any(|x| x.contains([row.x, row.y]));
            if now - since >= 1.0
                && (open_goal || overlap)
                && let Some(&toward) = goals.first()
            {
                path = grid.refuge([row.x, row.y], toward, &barriers)?;
                b.yielding = path.is_some();
            }
        } else {
            b.waiting_since = None;
            b.yielding = false;
        }
        let Some(path) = path else {
            return Ok(());
        };
        if path.is_empty() || path.len() > 50 {
            return Ok(());
        }
        let f = self.catalog.get(&row.map)?;
        let route: Vec<_> = path.iter().map(|p| (p[0], p[1])).collect();
        out.push(world::batch(
            self.character.actor.object_id,
            &[world::creature_move(
                &combat::actor(row),
                &route,
                [f.width as u16, f.height as u16],
            )?],
            false,
        )?);
        b.goal = path.last().copied();
        b.route = path.into();
        Ok(())
    }
    pub(super) fn tick_monsters(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if !self.monster_active() || !self.ready || self.pending.is_some() {
            return Ok(());
        }
        let ids: Vec<_> = self.monsters.keys().copied().collect();
        for id in ids {
            let Some(row) = self
                .population
                .encounters
                .iter()
                .find(|e| e.wire_id == id && e.state == "alive")
                .cloned()
            else {
                continue;
            };
            let mut b = self.monsters.remove(&id).unwrap();
            let result = self.monster_step(&row, &mut b, clock, out);
            if self.pending.is_none() {
                self.monsters.insert(id, b);
            }
            result?;
            if self.pending.is_some() {
                break;
            }
        }
        Ok(())
    }
    fn monster_step(
        &mut self,
        row: &Encounter,
        b: &mut Brain,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let now = clock.monotonic;
        let player = &self.character.actor;
        let point = [player.x, player.y];
        if row.definition_id == 162 && !self.arrow_control {
            return Ok(());
        }
        let caster = row.definition_id == 193;
        if caster && !self.caster_hunt { return Ok(()); }
        let ranged = row.definition_id == 162 || caster;
        let reach = if ranged { 288 } else { REACH };
        let here = [row.x, row.y];
        let visible = self.visible([row.x, row.y, row.z], [player.x, player.y, player.z])?;
        let distance = squared(here, point);
        if b.yielding {
            if !b.route.is_empty() || now < b.yield_until {
                return Ok(());
            }
            b.yielding = false;
            b.waiting_since = None;
            b.repath = now;
        }
        let overlapping = self
            .monster_barriers(row, false)
            .iter()
            .any(|x| x.contains(here));
        if b.mode == Mode::Idle {
            let hostile = matches!(row.definition_id, 150 | 153 | 161 | 162 | 167 | 169 | 181 | 193 | 196 | 201 | 209);
            let detection = if ranged { 256 } else { 128 };
            if !hostile || distance > detection * detection || !visible {
                if overlapping {
                    b.mode = Mode::Return;
                    let home = [b.home[0], b.home[1]];
                    return self.monster_route(row, b, &[home], now, out);
                }
                return Ok(());
            }
            b.mode = Mode::Chase;
            b.aggro_until = now + 20.0;
        }
        if b.mode != Mode::Return
            && (squared([b.home[0], b.home[1]], point) > LEASH * LEASH || now > b.aggro_until)
        {
            self.monster_stop(row, b, out)?;
            b.mode = Mode::Return;
            b.repath = now;
        }
        if b.mode == Mode::Return {
            let home = [b.home[0], b.home[1]];
            if here == home && !overlapping {
                self.monster_stop(row, b, out)?;
                b.mode = Mode::Idle;
                return Ok(());
            }
            return self.monster_route(row, b, &[home], now, out);
        }
        if b.mode == Mode::Windup {
            if now < b.deadline {
                return Ok(());
            }
            // Consume before storage: an error or reconnect cannot replay a hit.
            b.mode = Mode::Recover;
            let chilled=self.population.tactics.get(&row.wire_id).is_some_and(|effects|
                effects.iter().any(|e|e.target_generation==row.generation && e.ability_id==rules::ICE_ARROW_ABILITY));
            b.deadline = now + (if caster { 2.34 } else if ranged { 1.2 } else { 0.9 })
                + if chilled {rules::ICE_ATTACK_DELAY} else {0.0};
            if distance > reach * reach || !visible {
                return Ok(());
            }
            if ranged {
                b.aggro_until = now + 20.0;
                return if caster { self.launch_monster_spell(row,clock,out) } else { self.launch_arrow(row, clock, out) };
            }
            let previous_hp = player.hp;
            let (updated, damage, collapsed) = self.store.monster_strike(
                player.id,
                self.character.revision,
                row,
                clock.epoch_ms,
            )?;
            // Local interruption policy: a hit cancels an unpaid windup.
            // Already launched projectiles keep their paid permit.
            // Observe it before publish invalidates casts for the HP change.
            self.interrupt_casts(clock, !collapsed, out)?;
            self.publish(updated, clock, out)?;
            self.last_hit = now;
            b.aggro_until = now + 20.0;
            if collapsed {
                self.rescue(clock, out)?;
                return Ok(());
            }
            out.push(world::batch(
                self.character.actor.object_id,
                &[world::combat_hit(
                    &self.character.actor,
                    row.wire_id,
                    previous_hp,
                    damage,
                    true,
                )],
                false,
            )?);
            return Ok(());
        }
        if b.mode == Mode::Recover {
            if now < b.deadline {
                return Ok(());
            }
            b.mode = Mode::Chase;
        }
        if distance <= reach * reach && visible && !overlapping {
            self.monster_stop(row, b, out)?;
            b.waiting_since = None;
            out.push(world::batch(
                player.object_id,
                &[world::creature_attack(
                    &combat::actor(row),
                    player.object_id,
                )?],
                false,
            )?);
            b.mode = Mode::Windup;
            b.deadline = now + if caster { 0.66 } else { 0.35 };
        } else {
            let angle = (f64::from(row.y) - f64::from(player.y))
                .atan2(f64::from(row.x) - f64::from(player.x));
            let mut goals = Vec::new();
            for offset in [0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7, 8] {
                let a = angle + f64::from(offset) * std::f64::consts::TAU / 16.0;
                let radius = if ranged { 224.0 } else { 48.0 };
                let x = f64::from(player.x) + a.cos() * radius;
                let y = f64::from(player.y) + a.sin() * radius;
                if (0.0..=65535.0).contains(&x) && (0.0..=65535.0).contains(&y) {
                    goals.push([x.round() as u16, y.round() as u16]);
                }
            }
            self.monster_route(row, b, &goals, now, out)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    include!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../tests/rust_crowd.rs"
    ));

    fn actor(kind: u16) -> Encounter {
        Encounter {
            owner_id: 7,
            spawn_key: "probe".into(),
            map: "OLD".into(),
            definition_id: kind,
            x: 1000,
            y: 1000,
            z: 0,
            generation: 1,
            wire_id: 50_000_001,
            hp: 33,
            max_hp: 33,
            state: "alive".into(),
            respawn_due_epoch_ms: None,
            revision: 0,
            config_revision: 1,
        }
    }

    #[test]
    fn native_horizontal_steps_and_arrival_with_local_tick_pacing() {
        // Native 64px probe arrivals, independent of the production profiles.
        // Real-time 66ms pacing is local policy; these are actor update counts.
        for (kind, step, ticks) in [
            (161, 4, 16),
            (162, 3, 22),
            (181, 5, 13),
            (205, 2, 32),
            (209, 2, 32),
        ] {
            let mut row = actor(kind);
            let mut brain = Brain::new(&row, 0.0);
            brain.route.push_back([1064, 1000]);
            for tick in 1..=ticks {
                let ended = brain.advance(&mut row, f64::from(tick) * 0.066, 0).unwrap();
                assert_eq!(
                    row.x,
                    1000 + (step * tick).min(64) as u16,
                    "kind {kind}, tick {tick}"
                );
                assert_eq!(row.y, 1000);
                assert_eq!(ended, tick == ticks, "kind {kind}, tick {tick}");
            }
            assert!(!brain.advance(&mut row, 10.0, 0).unwrap());
        }
    }

    #[test]
    fn stalls_reversed_clocks_and_corners_preserve_distance_budget() {
        let mut row = actor(181);
        let mut brain = Brain::new(&row, 10.0);
        brain.route.extend([[1005, 1000], [1005, 1100]]);
        assert!(!brain.advance(&mut row, 9.0, 0).unwrap());
        assert_eq!([row.x, row.y], [1000, 1000]);
        assert!(!brain.advance(&mut row, 11.0, 0).unwrap());
        // A 1s stall is capped at .25s: 18.939px, including the first leg.
        assert_eq!([row.x, row.y], [1005, 1014]);
        assert!(!brain.advance(&mut row, 11.0, 0).unwrap());
        assert_eq!([row.x, row.y], [1005, 1014]);
        brain.route.clear();
        brain.route.push_back([1005, 1016]);
        assert!(brain.advance(&mut row, 11.066, 0).unwrap());
        assert_eq!([row.x, row.y], [1005, 1016]);
    }
    #[test]
    fn native_leglock_slows_seven_creatures_and_resumes_without_catchup() {
        for (kind, normal, slow) in [
            (150, 3, 0),
            (161, 4, 1),
            (162, 3, 0),
            (181, 5, 2),
            (201, 3, 0),
            (205, 2, 0),
            (209, 2, 0),
        ] {
            let mut row = actor(kind);
            let mut brain = Brain::new(&row, 0.0);
            brain.route.push_back([1200, 1000]);
            for tick in 1..=10 {
                brain.advance(&mut row, f64::from(tick) * 0.066, 3).unwrap();
                assert_eq!(row.x, 1000 + slow * tick, "kind {kind}");
            }
            brain.advance(&mut row, 0.726, 0).unwrap();
            assert_eq!(row.x, 1000 + slow * 10 + normal, "kind {kind}");
        }
    }
}
