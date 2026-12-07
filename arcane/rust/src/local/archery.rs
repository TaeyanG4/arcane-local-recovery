//! Original bow inputs/fixed aim, with explicit local range and combat policy.
//! Windup cancellation is free; a committed arrow is never refunded or replayed.
use super::*;
use crate::store::combat::BowShot;

pub(super) struct Windup {
    pub target: Encounter,
    source: [u16; 3],
    weapon: u16,
    deadline: f64,
}
pub(super) struct Flight {
    shot: BowShot,
    token: u32,
    travel: arrows::Travel,
}
fn notice(e: Error) -> Option<&'static str> {
    match e.0 {
        "bow ammunition missing" => {
            Some("활은 화살, 석궁은 볼트를 가방에 넣어야 발사할 수 있습니다.")
        }
        "bow requirements not met" => {
            Some("현재 힘이나 양궁 수준이 이 무기의 사용 조건보다 낮습니다.")
        }
        "bow target unavailable"
        | "bow target missed"
        | "combat target changed or too distant"
        | "target not owned" => Some("대상이 사라졌거나 화살을 피했습니다."),
        "bow not equipped" => Some("활·석궁을 장착한 뒤 다시 공격하세요."),
        _ => None,
    }
}
impl LocalWorld<'_> {
    pub fn configure_archery(&mut self, enabled: bool) -> Result<()> {
        if self.entered || enabled && !self.arrow_control {
            return Err(Error("invalid archery configuration"));
        }
        self.archery_control = enabled;
        Ok(())
    }
    pub(super) fn equipped_bow(&self) -> Option<u16> {
        self.character
            .actor
            .items
            .as_ref()?
            .iter()
            .find(|i| {
                i.container == 1
                    && i.slot == 16
                    && crate::equipment::ammunition(i.definition_id).is_some()
            })
            .map(|i| i.definition_id)
    }
    pub(super) fn begin_bow(&mut self, target_id: Option<u32>, clock: Clock) -> Result<Frames> {
        if !self.archery_control {
            return Ok(vec![
                self.say("양궁을 사용하려면 최신 실행 파일로 다시 접속하세요.")?,
            ]);
        }
        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        if self.character.actor.battle_mode != 1 {
            return Ok(vec![self.say("C 키로 전투 모드를 켠 뒤 공격하세요.")?]);
        }
        if self.native.is_some() || self.held_item.is_some() {
            return Ok(vec![
                self.say("대화창을 닫고 아이템을 내려놓은 뒤 공격하세요.")?,
            ]);
        }
        let mut out = self.tick_effect(clock)?;
        self.tick_tactics(clock, &mut out)?;
        self.advance_monsters(clock, &mut out)?;
        if self.bow_windup.is_some()
            || self.bow_flights.len() >= 4
            || clock.monotonic - self.last_melee < rules::BOW_INTERVAL
        {
            return Ok(out);
        }
        let c = &self.character;
        let target = self
            .population
            .encounters
            .iter()
            .filter(|e| e.state == "alive" && e.hp > 0)
            .filter(|e| target_id.is_none_or(|id| e.wire_id == id))
            .min_by_key(|e| {
                let dx = i64::from(c.actor.x) - i64::from(e.x);
                let dy = i64::from(c.actor.y) - i64::from(e.y);
                dx * dx + dy * dy
            })
            .cloned();
        let Some(target) = target else {
            out.push(self.say("공격할 수 있는 대상을 선택하세요.")?);
            return Ok(out);
        };
        if !crate::store::combat::bow_target(c, &target)
            || !self.visible(
                [c.actor.x, c.actor.y, c.actor.z],
                [target.x, target.y, target.z],
            )?
        {
            out.push(self.say("대상과 같은 높이에서 더 가까이 이동하세요.")?);
            return Ok(out);
        }
        let weapon = self.equipped_bow().ok_or(Error("bow not equipped"))?;
        let spec = crate::equipment::weapon(weapon).ok_or(Error("unsupported bow"))?;
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::BOW_ID as usize];
        if c.effective_strength(clock.epoch_ms) < spec.strength
            || rules::level_for_experience(
                xp,
                rules::melee_cap(c.actor.appearance[10], rules::BOW_ID)?,
            )? < spec.level
        {
            out.push(self.say(notice(Error("bow requirements not met")).unwrap())?);
            return Ok(out);
        }
        let ammo = crate::equipment::ammunition(weapon).unwrap();
        if !self
            .items()?
            .iter()
            .any(|i| i.container == 0 && i.definition_id == ammo && i.quantity > 0)
        {
            out.push(self.say(notice(Error("bow ammunition missing")).unwrap())?);
            return Ok(out);
        }
        self.close_interaction();
        self.open_corpse_id = None;
        self.bow_windup = Some(Windup {
            target,
            source: [
                self.character.actor.x,
                self.character.actor.y,
                self.character.actor.z,
            ],
            weapon,
            deadline: clock.monotonic + rules::BOW_WINDUP,
        });
        self.last_melee = clock.monotonic;
        self.last_hit = clock.monotonic;
        Ok(out)
    }
    fn end_bow(&self, flight: &Flight, op: u8, out: &mut Frames) -> Result<()> {
        out.push(world::bow_control(
            self.session_id,
            self.character.actor.object_id,
            flight.token,
            flight.shot.target.wire_id,
            flight.shot.weapon,
            op,
        )?);
        Ok(())
    }
    pub(super) fn cancel_bows(&mut self, out: &mut Frames) -> Result<()> {
        self.bow_windup = None;
        for f in std::mem::take(&mut self.bow_flights) {
            self.end_bow(&f, 2, out)?;
        }
        Ok(())
    }
    pub(super) fn tick_bows(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if self
            .bow_windup
            .as_ref()
            .is_some_and(|w| clock.monotonic >= w.deadline)
        {
            let w = self.bow_windup.take().unwrap();
            let c = &self.character.actor;
            let live = self
                .population
                .encounters
                .iter()
                .find(|e| {
                    e.wire_id == w.target.wire_id
                        && e.generation == w.target.generation
                        && e.state == "alive"
                        && e.map == w.target.map
                })
                .cloned();
            if self.native.is_none()
                && self.held_item.is_none()
                && c.map == w.target.map
                && [c.x, c.y, c.z] == w.source
                && self.equipped_bow() == Some(w.weapon)
            {
                if let Some(live) =
                    live.filter(|e| crate::store::combat::bow_target(&self.character, e))
                {
                    if self.visible(w.source, [live.x, live.y, live.z])? {
                        // Validate native/control serialization before committing the debit.
                        world::bow_effect(c, &combat::actor(&live), w.weapon)?;
                        let token = self.next_bow_token;
                        let arm = world::bow_control(
                            self.session_id,
                            c.object_id,
                            token,
                            live.wire_id,
                            w.weapon,
                            1,
                        )?;
                        match self.store.launch_bow(
                            c.id,
                            self.character.revision,
                            &live,
                            clock.epoch_ms,
                        ) {
                            Ok((updated, shot, item, remaining)) => {
                                let player = updated.actor.object_id;
                                let effect = world::bow_effect(
                                    &updated.actor,
                                    &combat::actor(&shot.target),
                                    shot.weapon,
                                )?;
                                let quantity = if remaining == 0 {
                                    world::event(player, 0x22, &item.wire_id.to_le_bytes())
                                } else {
                                    world::event(
                                        player,
                                        0x39,
                                        &[
                                            item.wire_id.to_le_bytes(),
                                            u32::from(remaining).to_le_bytes(),
                                        ]
                                        .concat(),
                                    )
                                };
                                let travel = arrows::Travel::new(
                                    shot.source,
                                    [shot.target.x, shot.target.y, shot.target.z],
                                    clock.monotonic,
                                    true,
                                );
                                self.publish(updated, clock, out)?;
                                self.next_bow_token += 1;
                                out.push(arm);
                                out.push(world::batch(player, &[quantity, effect], false)?);
                                // A launch alerts the target; hit recovery belongs to impact.
                                self.provoke_tactic(&live, clock);
                                self.bow_flights.push(Flight {
                                    shot,
                                    token,
                                    travel,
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
            }
        }
        let mut index = 0;
        while index < self.bow_flights.len() {
            let f = &self.bow_flights[index];
            let target = self
                .population
                .encounters
                .iter()
                .find(|e| {
                    e.wire_id == f.shot.target.wire_id
                        && e.generation == f.shot.target.generation
                        && e.state == "alive"
                        && e.hp > 0
                        && e.map == f.shot.target.map
                        && e.map == self.character.actor.map
                })
                .cloned();
            let step = if target.is_none() || self.character.actor.hp == 0 {
                arrows::Step::Expired
            } else {
                let grid = self
                    .catalog
                    .navigation(&f.shot.target.map)?
                    .ok_or(Error("missing bow navigation"))?;
                self.bow_flights[index]
                    .travel
                    .advance(clock.monotonic, |a, b| grid.line_clear(a, b))
            };
            if step == arrows::Step::Flying {
                index += 1;
                continue;
            }
            let f = self.bow_flights.remove(index);
            self.end_bow(&f, if step == arrows::Step::Arrived { 3 } else { 2 }, out)?;
            if step != arrows::Step::Arrived {
                continue;
            }
            let target = target.unwrap();
            let dx = i64::from(target.x) - i64::from(f.travel.aim[0]);
            let dy = i64::from(target.y) - i64::from(f.travel.aim[1]);
            if target.z.abs_diff(f.travel.aim[2]) > 32 || dx * dx + dy * dy > 24 * 24 {
                continue;
            }
            match self.store.impact_bow(
                self.character.actor.id,
                self.character.revision,
                f.shot,
                &target,
                clock.epoch_ms,
            ) {
                Ok(result) => {
                    out.extend(self.finish_attack(target, result, clock, vec![])?);
                }
                Err(e) => {
                    if notice(e).is_none() {
                        return Err(e);
                    }
                }
            }
            if !self.ready || self.pending.is_some() {
                break;
            }
        }
        Ok(())
    }
}
