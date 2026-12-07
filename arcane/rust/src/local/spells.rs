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
    pub ability: u32,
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
    warmup: u32,
    expires: f64,
}
fn notice(error: Error) -> Option<&'static str> {
    match error.0 {
        "fireball target unavailable"
        | "target not owned"
        | "combat target changed or too distant" => {
            Some("주문의 대상이 사라졌거나 공격할 수 없습니다.")
        }
        "Ice Arrow MP insufficient" => Some("아이스애로우에 필요한 MP 14가 부족합니다."),
        "fireball MP insufficient" => Some("파이어볼에 필요한 MP 10이 부족합니다."),
        "Explosion MP insufficient" => Some("익스플로전에 필요한 MP 28이 부족합니다."),
        "Leglock MP insufficient" => Some("발목잡기에 필요한 MP 16이 부족합니다."),
        "Leglock already active" => Some("이 대상은 이미 발목잡기에 걸려 있습니다."),
        "Pashat knowledge insufficient" => Some("파샤트 마법 지식 수준이 부족합니다."),
        "Atshu knowledge insufficient" => Some("아슈 전술 지식 수준이 부족합니다."),
        _ => None,
    }
}
impl LocalWorld<'_> {
    pub fn configure_ice(&mut self,enabled:bool)->Result<()> {
        if self.entered || enabled && (!self.pashat_spells || !self.store.tactic_enabled(rules::ICE_ARROW_ABILITY)?) {
            return Err(Error("Ice Arrow requires Pashat runtime and schema30"));
        }
        self.ice_arrow=enabled;Ok(())
    }
    pub fn configure_pashat(&mut self,enabled:bool)->Result<()> {
        if self.entered || enabled && !self.projectile_control {return Err(Error("Pashat requires projectile runtime"));}
        self.pashat_spells=enabled;Ok(())
    }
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
        ability: u32,
        op: u8,
        out: &mut Frames,
    ) -> Result<()> {
        if let Some(token) = token {
            out.push(world::attack_spell_control(
                self.session_id,
                self.character.actor.object_id,
                token,
                target,
                op,
                ability,
            )?);
        }
        Ok(())
    }
    pub(super) fn cancel_projectiles(&mut self, out: &mut Frames) -> Result<()> {
        self.cancel_monster_spells(out)?;
        self.cancel_bows(out)?;
        self.cancel_arrows(out)?;
        for flight in self.projectiles.drain(..) {
            if let Some(token) = flight.token {
                out.push(world::attack_spell_control(
                    self.session_id,
                    self.character.actor.object_id,
                    token,
                    flight.spell.target.wire_id,
                    2,
                    flight.spell.ability,
                )?);
            }
        }
        Ok(())
    }
    pub(super) fn cast_target_spell(
        &mut self,
        ability: u32,
        target_id: u32,
        clock: Clock,
    ) -> Result<Frames> {
        clock.validate()?;
        let ice=ability==rules::ICE_ARROW_ABILITY;
        let tactic = if ice {None} else {rules::targeted_tactic(ability)};
        let direct = ability == rules::EXPLOSION_ABILITY;
        if rules::fireball_spec(ability).is_err() && !direct && tactic.is_none() {
            return Err(Error("unsupported targeted spell"));
        }
        let pashat=matches!(ability,rules::PASHAT_FIREBALL_ABILITY|rules::ICE_ARROW_ABILITY);
        if ice && !self.ice_arrow {return Ok(vec![self.say("아이스애로우를 지원하는 실행 파일이 필요합니다.")?]);}
        if pashat && !self.pashat_spells {
            return Ok(vec![self.say("파샤트 파이어볼을 지원하는 실행 파일이 필요합니다.")?]);
        }
        if tactic.is_some() && (!self.store.tactic_enabled(ability)? || ability==rules::CONFUSION_ABILITY && !self.caster_hunt) {
            return Ok(vec![
                self.say("이 주문의 저장 기능이 활성화되지 않은 실행 모드입니다.")?,
            ]);
        }
        if self.pending.is_some() || !self.ready {
            return Ok(vec![]);
        }
        if self.native.is_some() || self.held_item.is_some() {
            return Ok(vec![
                self.say("대화창과 아이템 조작을 마친 뒤 주문을 사용하세요.")?,
            ]);
        }
        let mut out = self.tick_effect(clock)?;
        self.tick_tactics(clock, &mut out)?;
        self.advance_monsters(clock, &mut out)?;
        if self.windup.is_some()
            || self.medical_windup.is_some()
            || self.buff_windup.is_some()
            || self.bow_windup.is_some()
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
        let knowledge=if pashat {rules::PASHAT_SPELL_ID} else {rules::ATSHU_ID};
        let xp = self
            .character
            .actor
            .knowledge_xp
            .ok_or(Error("missing knowledge"))?[knowledge as usize];
        if rules::level_for_experience(xp, rules::attack_spell_cap(knowledge,self.character.actor.appearance[10])?)?
            < tactic.map_or(if direct { rules::EXPLOSION_LEVEL } else if ice {rules::ICE_ARROW_LEVEL} else { 1 }, |s| s.level)
        {
            out.push(self.say(if pashat {"파샤트 마법 지식 수준이 부족합니다."} else {"아슈 전술 지식 수준이 부족합니다."})?);
            return Ok(out);
        }
        if self.character.actor.mp
            < tactic.map_or(
                if direct {
                    rules::EXPLOSION_MP
                } else {
                    if ice {rules::ICE_ARROW_MP} else {rules::FIREBALL_MP}
                },
                |s| s.mp,
            )
        {
            out.push(self.say(tactic.map_or(
                if direct {
                    "익스플로전에 필요한 MP 28이 부족합니다."
                } else {
                    if ice {"아이스애로우에 필요한 MP 14가 부족합니다."} else {"파이어볼에 필요한 MP 10이 부족합니다."}
                },
                |s| s.mana_notice,
            ))?);
            return Ok(out);
        }
        if tactic.is_some()
            && self
                .population
                .tactics
                .get(&target_id)
                .is_some_and(|effects| effects.iter().any(|e| e.ability_id == ability))
        {
            out.push(self.say(tactic.unwrap().active_notice)?);
            return Ok(out);
        }
        // A bounded number of flights follows from range, interval and lifetime.
        if !direct && tactic.is_none() && self.projectiles.len() >= 4 {
            return Ok(out);
        }
        self.close_interaction();
        self.open_corpse_id = None;
        self.windup = Some(Windup {
            target,
            ability,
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
                if windup.ability == rules::EXPLOSION_ABILITY {
                    let target = live.as_ref().unwrap_or(&windup.target);
                    let visual = world::explosion_effect(c, &combat::actor(target))?;
                    match self.store.cast_explosion_at(
                        c.id,
                        self.character.revision,
                        &windup.target,
                        clock.epoch_ms,
                        live.as_ref(),
                    ) {
                        Ok(result) => {
                            let effect = world::batch(c.object_id, &[visual], false)?;
                            out.extend(self.finish_attack(
                                target.clone(),
                                result,
                                clock,
                                vec![effect],
                            )?);
                        }
                        Err(e) => {
                            if let Some(text) = notice(e) {
                                out.push(self.say(text)?);
                            } else {
                                return Err(e);
                            }
                        }
                    }
                    return Ok(());
                }
                if windup.ability!=rules::ICE_ARROW_ABILITY && rules::targeted_tactic(windup.ability).is_some() {
                    return self.finish_tactic(
                        &windup.target,
                        live.as_ref(),
                        windup.ability,
                        clock,
                        out,
                    );
                }
                world::attack_spell_effect(c, &combat::actor(&windup.target),windup.ability)?;
                let token = self
                    .projectile_control
                    .then_some(self.next_projectile_token);
                let arm = token
                    .map(|token| {
                        world::attack_spell_control(
                            self.session_id,
                            c.object_id,
                            token,
                            windup.target.wire_id,
                            1,
                            windup.ability,
                        )
                    })
                    .transpose()?;
                match self.store.launch_attack_spell_at(
                    c.id,
                    self.character.revision,
                    windup.target.wire_id,
                    windup.target.generation,
                    live.as_ref(),
                    windup.ability,
                ) {
                    Ok((updated, spell)) => {
                        let effect =
                            world::attack_spell_effect(&updated.actor, &combat::actor(&spell.target),spell.ability)?;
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
                        let warmup=if spell.ability==rules::ICE_ARROW_ABILITY {rules::ICE_WARMUP_TICKS} else {0};
                        let delay=f64::from(warmup)*0.066;
                        let homing = self.monster_active().then(|| Homing {
                            point: [spell.source[0].into(), spell.source[1].into()],
                            last: clock.monotonic,
                            progress: 0.0,
                            ticks: 0,
                            warmup,
                            expires: clock.monotonic + 6.0 + delay,
                        });
                        self.projectiles.push(Flight {
                            spell,
                            token,
                            deadline: clock.monotonic + lifetime + delay,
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
            let ability=flight.spell.ability;
            match self.store.impact_fireball(
                self.character.actor.id,
                self.character.revision,
                flight.spell,
                clock.epoch_ms,
            ) {
                Ok(result) => {
                    let target_id=target.wire_id;
                    out.extend(self.finish_attack(target, result, clock, vec![])?);
                    if ability==rules::ICE_ARROW_ABILITY {self.attach_ice(target_id,clock,out)?;}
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
                self.projectile_end(flight.token, flight.spell.target.wire_id, flight.spell.ability, 2, out)?;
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
                if h.warmup>0 {h.warmup-=1;continue;}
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
                self.projectile_end(flight.token, flight.spell.target.wire_id, flight.spell.ability, 2, out)?;
                continue;
            }
            if !hit {
                index += 1;
                continue;
            }
            let flight = self.projectiles.remove(index);
            let token = flight.token;
            let target_id = flight.spell.target.wire_id;
            let ability = flight.spell.ability;
            match self.store.impact_fireball_at(
                self.character.actor.id,
                self.character.revision,
                flight.spell,
                clock.epoch_ms,
                Some(&target),
            ) {
                Ok(result) => {
                    self.projectile_end(token, target_id, ability, 3, out)?;
                    let target_id=target.wire_id;
                    out.extend(self.finish_attack(target, result, clock, vec![])?);
                    if ability==rules::ICE_ARROW_ABILITY {self.attach_ice(target_id,clock,out)?;}
                }
                Err(e) => {
                    self.projectile_end(token, target_id, ability, 2, out)?;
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
