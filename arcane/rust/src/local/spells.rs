//! Local Fireball policy. Original input/effect/frame evidence: D-A-045/046.
//! Windup is free to cancel; launch commits MP; impact atomically changes combat
//! and growth. Connection/map loss drops flights without refund or later hits.
use super::*;
use crate::{
    rules,
    store::combat::{Fireball, fireball_target},
};

pub(super) struct Windup {
    pub target: Encounter,
    source: [u16; 3],
    deadline: f64,
}
pub(super) struct Flight {
    spell: Fireball,
    token: Option<u32>,
    deadline: f64,
    homing: Option<Homing>,
}
struct Homing {
    point: [f64; 2],
    last: f64,
    progress: f64,
    ticks: u32,
    expires: f64,
}
fn notice(error: Error) -> Option<&'static str> {
    match error.0 {
        "fireball target unavailable"
        | "target not owned"
        | "combat target changed or too distant" => {
            Some("주문의 대상이 사라졌거나 공격할 수 없습니다.")
        }
        "fireball MP insufficient" => Some("파이어볼에 필요한 MP 10이 부족합니다."),
        "Atshu knowledge insufficient" => Some("아슈 전술 지식 수준이 부족합니다."),
        _ => None,
    }
}
impl LocalWorld<'_> {
    pub fn configure_projectiles(&mut self, enabled: bool) -> Result<()> {
        if self.entered || enabled && !self.monster_ai {
            return Err(Error("invalid projectile configuration"));
        }
        self.projectile_control = enabled;
        Ok(())
    }
    fn projectile_end(
        &self,
        token: Option<u32>,
        target: u32,
        op: u8,
        out: &mut Frames,
    ) -> Result<()> {
        if let Some(token) = token {
            out.push(world::projectile_control(
                self.session_id,
                self.character.actor.object_id,
                token,
                target,
                op,
            )?);
        }
        Ok(())
    }
    pub(super) fn cancel_projectiles(&mut self, out: &mut Frames) -> Result<()> {
        self.cancel_arrows(out)?;
        for flight in self.projectiles.drain(..) {
            if let Some(token) = flight.token {
                out.push(world::projectile_control(
                    self.session_id,
                    self.character.actor.object_id,
                    token,
                    flight.spell.target.wire_id,
                    2,
                )?);
            }
        }
        Ok(())
    }
    pub(super) fn cast_fireball(&mut self, target_id: u32, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        if self.pending.is_some() || !self.ready {
            return Ok(vec![]);
        }
        if self.native.is_some() || self.held_item.is_some() {
            return Ok(vec![
                self.say("대화창과 아이템 조작을 마친 뒤 주문을 사용하세요.")?,
            ]);
        }
        let mut out = self.tick_effect(clock)?;
        self.advance_monsters(clock, &mut out)?;
        if self.windup.is_some()
            || self.medical_windup.is_some()
            || clock.monotonic < self.spell_ready_at
        {
            return Ok(out);
        }
        let Some(target) = self
            .population
            .encounters
            .iter()
            .find(|e| e.wire_id == target_id)
            .cloned()
        else {
            out.push(self.say("공격할 수 있는 대상을 선택하세요.")?);
            return Ok(out);
        };
        if !fireball_target(&self.character, &target)
            || self.monster_active()
                && !self.visible(
                    [
                        self.character.actor.x,
                        self.character.actor.y,
                        self.character.actor.z,
                    ],
                    [target.x, target.y, target.z],
                )?
        {
            out.push(self.say("대상과 같은 높이에서 더 가까이 이동하세요.")?);
            return Ok(out);
        }
        let xp = self
            .character
            .actor
            .knowledge_xp
            .ok_or(Error("missing knowledge"))?[rules::ATSHU_ID as usize];
        if rules::level_for_experience(xp, rules::atshu_cap(self.character.actor.appearance[10])?)?
            < 1
        {
            out.push(self.say("아슈 전술 지식 수준이 부족합니다.")?);
            return Ok(out);
        }
        if self.character.actor.mp < rules::FIREBALL_MP {
            out.push(self.say("파이어볼에 필요한 MP 10이 부족합니다.")?);
            return Ok(out);
        }
        // A bounded number of flights follows from range, interval and lifetime.
        if self.projectiles.len() >= 4 {
            return Ok(out);
        }
        self.close_interaction();
        self.open_corpse_id = None;
        self.windup = Some(Windup {
            target,
            source: [
                self.character.actor.x,
                self.character.actor.y,
                self.character.actor.z,
            ],
            deadline: clock.monotonic + rules::FIREBALL_WINDUP,
        });
        self.spell_ready_at = clock.monotonic + rules::FIREBALL_INTERVAL;
        self.last_hit = clock.monotonic;
        Ok(out)
    }
    fn launch_ready_fireball(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if self
            .windup
            .as_ref()
            .is_some_and(|s| clock.monotonic >= s.deadline)
        {
            let windup = self.windup.take().unwrap();
            let c = &self.character.actor;
            if self.native.is_none()
                && self.held_item.is_none()
                && c.map == windup.target.map
                && [c.x, c.y, c.z] == windup.source
            {
                let live = if self.monster_active() {
                    self.population
                        .encounters
                        .iter()
                        .find(|e| {
                            e.wire_id == windup.target.wire_id
                                && e.generation == windup.target.generation
                                && e.state == "alive"
                        })
                        .cloned()
                } else {
                    None
                };
                if self.monster_active()
                    && (live.is_none()
                        || !self.visible(
                            [c.x, c.y, c.z],
                            live.as_ref().map(|e| [e.x, e.y, e.z]).unwrap(),
                        )?)
                {
                    return Ok(());
                }
                // Validate serialization before the irreversible MP debit.
                world::fireball_effect(c, &combat::actor(&windup.target))?;
                let token = self
                    .projectile_control
                    .then_some(self.next_projectile_token);
                let arm = token
                    .map(|token| {
                        world::projectile_control(
                            self.session_id,
                            c.object_id,
                            token,
                            windup.target.wire_id,
                            1,
                        )
                    })
                    .transpose()?;
                match self.store.launch_fireball_at(
                    c.id,
                    self.character.revision,
                    windup.target.wire_id,
                    windup.target.generation,
                    live.as_ref(),
                ) {
                    Ok((updated, spell)) => {
                        let effect =
                            world::fireball_effect(&updated.actor, &combat::actor(&spell.target))?;
                        let mana = world::mana(
                            updated.actor.object_id,
                            updated
                                .actor
                                .mp
                                .try_into()
                                .map_err(|_| Error("MP outside native update"))?,
                        );
                        let lifetime = rules::fireball_flight_seconds(
                            spell.source,
                            [spell.target.x, spell.target.y, spell.target.z],
                        );
                        self.publish(updated, clock, out)?;
                        if let Some(arm) = arm {
                            self.next_projectile_token += 1;
                            out.push(arm);
                        }
                        out.push(world::batch(
                            self.character.actor.object_id,
                            &[mana, effect],
                            false,
                        )?);
                        let homing = self.monster_active().then(|| Homing {
                            point: [spell.source[0].into(), spell.source[1].into()],
                            last: clock.monotonic,
                            progress: 0.0,
                            ticks: 0,
                            expires: clock.monotonic + 6.0,
                        });
                        self.projectiles.push(Flight {
                            spell,
                            token,
                            deadline: clock.monotonic + lifetime,
                            homing,
                        });
                    }
                    Err(e) => {
                        if let Some(text) = notice(e) {
                            out.push(self.say(text)?);
                        } else {
                            return Err(e);
                        }
                    }
                }
            }
        }
        Ok(())
    }
    pub(super) fn tick_spells(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if self.monster_active() {
            return self.tick_homing(clock, out);
        }
        // Preserve deadline order after a delayed poll: an earlier lethal hit
        // can invalidate a later windup before it spends MP. A newly sent
        // projectile always gets its full flight interval from actual send time.
        loop {
            let due_flight = self
                .projectiles
                .iter()
                .enumerate()
                .filter(|(_, s)| s.deadline <= clock.monotonic)
                .min_by(|(_, a), (_, b)| a.deadline.total_cmp(&b.deadline))
                .map(|(i, s)| (i, s.deadline));
            let due_windup = self
                .windup
                .as_ref()
                .filter(|s| s.deadline <= clock.monotonic);
            if due_windup
                .is_some_and(|w| due_flight.is_none_or(|(_, deadline)| w.deadline < deadline))
            {
                self.launch_ready_fireball(clock, out)?;
                continue;
            }
            let Some((index, _)) = due_flight else {
                break;
            };
            // Remove a due permit before resolving it. A failure must not replay the
            // impact; the production transport closes on unexpected storage errors.
            let flight = self.projectiles.remove(index);
            let target = flight.spell.target.clone();
            match self.store.impact_fireball(
                self.character.actor.id,
                self.character.revision,
                flight.spell,
                clock.epoch_ms,
            ) {
                Ok(result) => {
                    out.extend(self.finish_attack(target, result, clock, vec![])?);
                    if self.pending.is_some() || !self.ready {
                        break;
                    }
                }
                Err(e) => {
                    if let Some(text) = notice(e) {
                        out.push(self.say(text)?);
                    } else {
                        return Err(e);
                    }
                }
            }
        }
        Ok(())
    }
    fn tick_homing(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let mut index = 0;
        while index < self.projectiles.len() {
            let flight = &self.projectiles[index];
            let target = self
                .population
                .encounters
                .iter()
                .find(|e| {
                    e.wire_id == flight.spell.target.wire_id
                        && e.generation == flight.spell.target.generation
                        && e.map == self.character.actor.map
                        && e.state == "alive"
                        && e.hp > 0
                })
                .cloned();
            let expired = flight
                .homing
                .as_ref()
                .is_none_or(|h| clock.monotonic >= h.expires);
            if expired || target.is_none() {
                let flight = self.projectiles.remove(index);
                self.projectile_end(flight.token, flight.spell.target.wire_id, 2, out)?;
                continue;
            }
            let target = target.unwrap();
            let grid = self
                .catalog
                .navigation(&target.map)?
                .ok_or(Error("missing projectile navigation"))?;
            let h = self.projectiles[index].homing.as_mut().unwrap();
            h.progress += (clock.monotonic - h.last).clamp(0.0, 0.25);
            h.last = h.last.max(clock.monotonic);
            let mut hit = false;
            let mut blocked = false;
            while h.progress + 1e-9 >= 0.066 {
                h.progress -= 0.066;
                h.ticks += 1;
                let speed = f64::from((1 + h.ticks * 2).min(16));
                let dx = f64::from(target.x) - h.point[0];
                let dy = f64::from(target.y) - h.point[1];
                let length = dx.hypot(dy);
                let to = if length <= speed {
                    hit = true;
                    [target.x.into(), target.y.into()]
                } else {
                    [
                        h.point[0] + dx / length * speed,
                        h.point[1] + dy / length * speed,
                    ]
                };
                if !grid.line_clear(
                    h.point.map(|x| x.round() as u16),
                    to.map(|x| x.round() as u16),
                ) {
                    blocked = true;
                    break;
                }
                h.point = to;
                if hit {
                    break;
                }
            }
            if blocked {
                let flight = self.projectiles.remove(index);
                self.projectile_end(flight.token, flight.spell.target.wire_id, 2, out)?;
                continue;
            }
            if !hit {
                index += 1;
                continue;
            }
            let flight = self.projectiles.remove(index);
            let token = flight.token;
            let target_id = flight.spell.target.wire_id;
            match self.store.impact_fireball_at(
                self.character.actor.id,
                self.character.revision,
                flight.spell,
                clock.epoch_ms,
                Some(&target),
            ) {
                Ok(result) => {
                    self.projectile_end(token, target_id, 3, out)?;
                    out.extend(self.finish_attack(target, result, clock, vec![])?);
                }
                Err(e) => {
                    self.projectile_end(token, target_id, 2, out)?;
                    if let Some(text) = notice(e) {
                        out.push(self.say(text)?)
                    } else {
                        return Err(e);
                    }
                }
            }
            if self.pending.is_some() || !self.ready {
                return Ok(());
            }
        }
        self.launch_ready_fireball(clock, out)
    }
}
