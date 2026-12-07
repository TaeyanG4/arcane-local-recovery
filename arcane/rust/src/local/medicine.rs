//! Connection-owned Medicine casts. Unpaid windups disappear on interruption,
//! travel or disconnect; only the final store transaction changes gameplay.
use super::*;
use crate::store::medicine::MedicineUse;

pub(super) struct Windup {
    pub ability: u32,
    target: Option<u32>,
    started: Clock,
    source: [u16; 3],
    hp: u16,
}
fn notice(e: Error) -> &'static str {
    match e.0 {
        "Medicine requires schema11" => "의술 저장 기능이 활성화되지 않은 실행 모드입니다.",
        "Medicine knowledge insufficient" => {
            "의술 수준이 부족합니다. 감지 1·소독 11·응급치료 21·질병치료 31·해독 41이 필요합니다."
        }
        "Medicine cooling down" => "의술을 다시 사용할 때까지 잠시 기다리세요.",
        "clock moved backwards" => "저장된 시각보다 시간이 뒤로 이동해 의술 사용을 보류합니다.",
        "disinfection requires bag food" => "소독할 음식을 가방에 놓고 선택하세요.",
        "Medicine item not owned" => "자신의 가방에 있는 음식을 선택하세요.",
        "item is not infected" => "이미 깨끗한 음식입니다.",
        "no unexamined food" => {
            "새로 검사할 음식이 없습니다. 감지 효과는 남은 시간 동안 유지됩니다."
        }
        "first aid supports self only" => {
            "현재 응급치료는 자기 캐릭터를 대상으로 사용할 수 있습니다."
        }
        "cure supports self only" => "질병치료·해독은 자기 캐릭터를 선택하세요.",
        "not diseased" => "치료할 질병이 없습니다.",
        "not poisoned" => "해독할 독이 없습니다.",
        "ailments require schema25" => "이 실행 모드에서는 질병치료·해독을 지원하지 않습니다.",
        "HP already full" => "체력이 가득 차 있어 치료할 필요가 없습니다.",
        "stale character revision" => "저장 상태가 바뀌었습니다. 다시 접속하세요.",
        _ => "의술 처리를 완료하지 못했습니다. 상태를 확인하고 다시 시도하세요.",
    }
}
impl LocalWorld<'_> {
    pub(super) fn cancel_casts(&mut self) {
        self.windup = None;
        self.medical_windup = None;
        self.buff_windup = None;
        self.bow_windup = None;
    }
    pub(super) fn interrupt_casts(
        &mut self,
        clock: Clock,
        survived: bool,
        out: &mut Frames,
    ) -> Result<()> {
        self.interrupt_casts_with_notice(clock,survived,out,"피격으로 시전이 중단되었습니다. 거리를 벌린 뒤 다시 사용하세요.")
    }
    pub(super) fn interrupt_casts_with_notice(
        &mut self, clock:Clock, survived:bool, out:&mut Frames, notice:&str,
    )->Result<()> {
        let pending =
            self.windup.is_some() || self.medical_windup.is_some() || self.buff_windup.is_some();
        self.cancel_casts();
        // Explain only an actual unpaid interruption. Ordinary hits, fatal
        // hits and repeated attempts within three seconds add no chat noise.
        if pending
            && survived
            && self
                .cast_interrupt_notice_at
                .is_none_or(|at| clock.monotonic >= at + 3.0)
        {
            out.push(self.say(notice)?);
            self.cast_interrupt_notice_at = Some(clock.monotonic);
        }
        Ok(())
    }
    pub(super) fn cast_medicine(
        &mut self,
        ability: u32,
        target: Option<u32>,
        clock: Clock,
    ) -> Result<Frames> {
        clock.validate()?;
        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        if self.held_item.is_some() || self.native.is_some() {
            return Ok(vec![
                self.say("물건을 놓고 대화창을 닫은 뒤 의술을 사용하세요.")?,
            ]);
        }
        if self.windup.is_some()
            || self.medical_windup.is_some()
            || self.bow_windup.is_some()
            || self.buff_windup.is_some()
        {
            return Ok(vec![]);
        }
        let mut out = self.tick_effect(clock)?;
        let request = MedicineUse {
            owner: self.character.actor.id,
            revision: self.character.revision,
            ability,
            target,
            epoch_ms: clock.epoch_ms,
        };
        if let Err(e) = self.store.check_medicine(&request) {
            if e.0 == "SQLite operation failed" {
                return Err(e);
            }
            out.push(self.say(notice(e))?);
            return Ok(out);
        }
        self.close_interaction();
        self.open_corpse_id = None;
        self.medical_windup = Some(Windup {
            ability,
            target,
            started: clock,
            source: [
                self.character.actor.x,
                self.character.actor.y,
                self.character.actor.z,
            ],
            hp: self.character.actor.hp,
        });
        out.push(self.say("의술 준비 중입니다. 1초 동안 이동하거나 다른 행동을 하면 취소됩니다.")?);
        Ok(out)
    }
    pub(super) fn tick_medicine(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let Some(cast) = self.medical_windup.as_ref() else {
            return Ok(());
        };
        if clock.monotonic < cast.started.monotonic
            || clock.epoch_ms < cast.started.epoch_ms
            || [
                self.character.actor.x,
                self.character.actor.y,
                self.character.actor.z,
            ] != cast.source
            || self.character.actor.hp != cast.hp
            || self.held_item.is_some()
            || self.native.is_some()
        {
            self.medical_windup = None;
            return Ok(());
        }
        if clock.monotonic < cast.started.monotonic + 1.0 {
            return Ok(());
        }
        let cast = self
            .medical_windup
            .take()
            .ok_or(Error("Medicine cast disappeared"))?;
        let before = self.character.clone();
        let result = match self.store.use_medicine(&MedicineUse {
            owner: before.actor.id,
            revision: before.revision,
            ability: cast.ability,
            target: cast.target,
            epoch_ms: clock.epoch_ms,
        }) {
            Ok(result) => result,
            Err(e) if e.0 != "SQLite operation failed" => {
                out.push(self.say(notice(e))?);
                return Ok(());
            }
            Err(e) => return Err(e),
        };
        let player = before.actor.object_id;
        let mut events = vec![];
        if result.effect_added {
            events.push(world::ability_effect(
                player,
                0x1c,
                rules::DETECT_INFECTION_ABILITY,
            )?);
        }
        if result.experience_delta > 0 {
            events.push(world::medicine_experience(
                player,
                result
                    .character
                    .actor
                    .knowledge_xp
                    .ok_or(Error("missing knowledge"))?[rules::MEDICINE_ID as usize],
            ));
        }
        if let Some(item) = &result.changed_item {
            events.push(world::item_infection(player, item.wire_id, item.germ)?);
        }
        // Growth can reduce maximum resources. Match the committed values after
        // the original XP handler has applied its native base-stat growth.
        if result.character.actor.hp != before.actor.hp {
            events.push(world::health(
                player,
                result
                    .character
                    .actor
                    .hp
                    .try_into()
                    .map_err(|_| Error("HP outside native update"))?,
            ));
        }
        if result.character.actor.mp != before.actor.mp {
            events.push(world::mana(
                player,
                result
                    .character
                    .actor
                    .mp
                    .try_into()
                    .map_err(|_| Error("MP outside native update"))?,
            ));
        }
        self.publish(result.character, clock, out)?;
        self.bind_effect(&self.character.clone(), clock);
        if let Some(generation) = result.effect_generation {
            self.client_effects
                .insert(rules::DETECT_INFECTION_ABILITY, generation);
        }
        if !events.is_empty() {
            out.push(world::batch(player, &events, false)?);
        }
        out.push(self.say(&match cast.ability {
            rules::DETECT_INFECTION_ABILITY => format!(
                "감염 감지: 새 음식 {}개 검사, 의술 경험치 +{}.",
                u8::from(result.inspected_item.is_some()),
                result.experience_delta
            ),
            rules::DISINFECTION_ABILITY => {
                format!("소독 완료. 의술 경험치 +{}.", result.experience_delta)
            }
            rules::CURE_DISEASE_ABILITY => format!("질병치료 완료. 의술 경험치 +{}.", result.experience_delta),
            rules::CURE_POISON_ABILITY => format!("해독 완료. 의술 경험치 +{}.", result.experience_delta),
            _ => format!(
                "응급치료: 체력 +{}, 의술 경험치 +{}.",
                result.healed, result.experience_delta
            ),
        })?);
        Ok(())
    }
}
