//! Native fixed aim; local 66ms pacing, hit radius24, range288 and damage6.
//! A shot is consumed before storage. Travel/reconnect never replays it.
use super::*;

pub(super) struct Flight {
    token: u32,
    source: u32,
    generation: i64,
    map: String,
    aim: [u16; 3],
    point: [f64; 2],
    last: f64,
    progress: f64,
    started: bool,
    expires: f64,
}
#[derive(Debug, PartialEq)]
enum Step {
    Flying,
    Arrived,
    Blocked,
    Expired,
}
impl Flight {
    fn advance(&mut self, now: f64, clear: impl Fn([u16; 2], [u16; 2]) -> bool) -> Step {
        if now >= self.expires {
            return Step::Expired;
        }
        self.progress += (now - self.last).clamp(0.0, 0.25);
        self.last = self.last.max(now);
        while self.progress + 1e-9 >= 0.066 {
            self.progress -= 0.066;
            // The original constructor/update sequence has an initial tick.
            if !self.started {
                self.started = true;
                continue;
            }
            let dx = f64::from(self.aim[0]) - self.point[0];
            let dy = f64::from(self.aim[1]) - self.point[1];
            let length = dx.hypot(dy);
            let arrived = length <= 25.0 + 1e-9;
            let to = if arrived {
                [self.aim[0].into(), self.aim[1].into()]
            } else {
                [
                    self.point[0] + dx / length * 25.0,
                    self.point[1] + dy / length * 25.0,
                ]
            };
            if !clear(
                self.point.map(|v| v.round() as u16),
                to.map(|v| v.round() as u16),
            ) {
                return Step::Blocked;
            }
            self.point = to;
            if arrived {
                return Step::Arrived;
            }
        }
        Step::Flying
    }
}
fn at_aim(player: &Character, aim: [u16; 3]) -> bool {
    let dx = i64::from(player.x) - i64::from(aim[0]);
    let dy = i64::from(player.y) - i64::from(aim[1]);
    player.z.abs_diff(aim[2]) <= 32 && dx * dx + dy * dy <= 24 * 24
}
impl LocalWorld<'_> {
    pub fn configure_arrows(&mut self, enabled: bool) -> Result<()> {
        if self.entered || enabled && !self.projectile_control {
            return Err(Error("invalid arrow configuration"));
        }
        if enabled {
            crate::store::combat::validate_dungeon_placements(self.catalog)?;
            if !self.store.supports_campaign()? {
                return Err(Error("dungeon campaign migration required"));
            }
        }
        self.arrow_control = enabled;
        Ok(())
    }
    pub(super) fn launch_arrow(
        &mut self,
        row: &Encounter,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if !self.arrow_control || self.arrows.len() >= 16 {
            return Ok(());
        }
        let player = &self.character.actor;
        let effect = world::arrow_effect(&combat::actor(row), player)?;
        let token = self.next_arrow_token;
        let arm = world::arrow_control(self.session_id, player.object_id, token, row.wire_id, 1)?;
        let batch = world::batch(player.object_id, &[effect], false)?;
        self.next_arrow_token += 1;
        self.arrows.push(Flight {
            token,
            source: row.wire_id,
            generation: row.generation,
            map: row.map.clone(),
            aim: [player.x, player.y, player.z],
            point: [row.x.into(), row.y.into()],
            last: clock.monotonic,
            progress: 0.0,
            started: false,
            expires: clock.monotonic + 6.0,
        });
        out.extend([arm, batch]);
        Ok(())
    }
    fn end_arrow(&self, flight: &Flight, op: u8, out: &mut Frames) -> Result<()> {
        out.push(world::arrow_control(
            self.session_id,
            self.character.actor.object_id,
            flight.token,
            flight.source,
            op,
        )?);
        Ok(())
    }
    pub(super) fn cancel_arrows(&mut self, out: &mut Frames) -> Result<()> {
        for flight in std::mem::take(&mut self.arrows) {
            self.end_arrow(&flight, 2, out)?;
        }
        Ok(())
    }
    pub(super) fn tick_arrows(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let mut index = 0;
        while index < self.arrows.len() {
            let flight = &self.arrows[index];
            let source = self
                .population
                .encounters
                .iter()
                .find(|row| {
                    row.wire_id == flight.source
                        && row.generation == flight.generation
                        && row.map == flight.map
                        && row.map == self.character.actor.map
                        && row.state == "alive"
                        && row.hp > 0
                })
                .cloned();
            // Local policy: lost/dead shooter cancels its unresolved arrows.
            let result = if source.is_none() {
                Step::Expired
            } else {
                let grid = self
                    .catalog
                    .navigation(&flight.map)?
                    .ok_or(Error("missing arrow navigation"))?;
                self.arrows[index].advance(clock.monotonic, |from, to| grid.line_clear(from, to))
            };
            if result == Step::Flying {
                index += 1;
                continue;
            }
            let flight = self.arrows.remove(index);
            if result != Step::Arrived {
                self.end_arrow(&flight, 2, out)?;
                continue;
            }
            if !at_aim(&self.character.actor, flight.aim) {
                // A dodge keeps the native flight endpoint and deals no damage.
                self.end_arrow(&flight, 3, out)?;
                continue;
            }
            let previous_hp = self.character.actor.hp;
            let (updated, damage, collapsed) = self.store.monster_arrow_hit(
                self.character.actor.id,
                self.character.revision,
                &source.unwrap(),
                flight.aim,
                clock.epoch_ms,
            )?;
            self.end_arrow(&flight, 3, out)?;
            self.interrupt_casts(clock, !collapsed, out)?;
            self.publish(updated, clock, out)?;
            self.last_hit = clock.monotonic;
            if collapsed {
                self.rescue(clock, out)?;
                return Ok(());
            }
            out.push(world::batch(
                self.character.actor.object_id,
                &[world::combat_hit(
                    &self.character.actor,
                    flight.source,
                    previous_hp,
                    damage,
                    true,
                )],
                false,
            )?);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn shot(distance: u16) -> Flight {
        Flight {
            token: 1,
            source: 50_000_001,
            generation: 1,
            map: "K07".into(),
            aim: [1000, 1000, 0],
            point: [f64::from(1000 + distance), 1000.0],
            last: 0.0,
            progress: 0.0,
            started: false,
            expires: 6.0,
        }
    }
    #[test]
    fn sampled_native_arrival_counts_and_fixed_endpoint() {
        for (distance, ticks) in [(32, 3), (64, 4), (128, 7), (288, 13), (512, 22)] {
            let mut flight = shot(distance);
            for tick in 1..=ticks {
                let step = flight.advance(f64::from(tick) * 0.066, |_, _| true);
                assert_eq!(
                    step,
                    if tick == ticks {
                        Step::Arrived
                    } else {
                        Step::Flying
                    }
                );
            }
            assert_eq!(flight.point, [1000.0, 1000.0]);
        }
    }
    #[test]
    fn wall_expiration_stall_and_reverse_clock_do_not_replay_flight() {
        let mut flight = shot(288);
        assert_eq!(flight.advance(0.066, |_, _| true), Step::Flying);
        assert_eq!(flight.advance(0.0, |_, _| true), Step::Flying);
        assert_eq!(flight.point, [1288.0, 1000.0]);
        assert_eq!(flight.advance(1.0, |_, _| true), Step::Flying);
        assert_eq!(flight.point, [1213.0, 1000.0]); // .25s cap: three steps
        assert_eq!(flight.advance(1.066, |_, to| to[0] >= 1200), Step::Blocked);
        assert_eq!(flight.point, [1213.0, 1000.0]);
        assert_eq!(flight.advance(6.0, |_, _| true), Step::Expired);
    }
}
