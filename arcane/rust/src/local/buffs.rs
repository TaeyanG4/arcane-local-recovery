//! Native immediate selection or targeted self-cast; movement/hits cancel the unpaid windup.
use super::*;

pub(super) struct Windup {
    pub(super) ability: u32,
    started: Clock,
    source: [u16; 3],
    hp: u16,
}
fn notice(e: Error, ability: u32) -> &'static str {
    match e.0 {
        "self buff requires newer schema" => {
            "이 주문을 지원하는 저장 기능이 활성화되지 않은 실행 모드입니다."
        }
        "Atshu knowledge insufficient" => {
            if ability == rules::MEDITATION_ABILITY {
                "명상은 초능력 지식 21이 필요합니다."
            } else if ability == rules::TROT_ABILITY {
                "속보마법은 아슈 마법 지식 6이 필요합니다."
            } else if ability == rules::HORSE_ABILITY {
                "백마의 영혼은 영혼 지식 31이 필요합니다."
            } else if ability == rules::DAYLIGHT_ABILITY {
                "일광마법은 아슈 마법 지식 1이 필요합니다."
            } else if ability == rules::BAT_ABILITY {
                "박쥐의 영혼은 영혼 지식 11이 필요합니다."
            } else if ability == rules::DETECT_ENEMY_ABILITY {
                "적탐지는 아슈 전술 지식 21이 필요합니다."
            } else if ability == rules::POWER_BLADE_ABILITY {
                "파워블레이드는 아슈 전술 지식 61이 필요합니다."
            } else {
                "파워아머는 아슈 전술 지식 41이 필요합니다."
            }
        }
        "self buff MP insufficient" => {
            if ability == rules::TROT_ABILITY {
                "속보마법에 필요한 MP 20이 부족합니다."
            } else if ability == rules::HORSE_ABILITY {
                "백마의 영혼에 필요한 MP 45가 부족합니다."
            } else if ability == rules::DAYLIGHT_ABILITY {
                "일광마법에 필요한 MP 12가 부족합니다."
            } else if ability == rules::BAT_ABILITY {
                "박쥐의 영혼에 필요한 MP 20이 부족합니다."
            } else if ability == rules::DETECT_ENEMY_ABILITY {
                "적탐지에 필요한 MP 32가 부족합니다."
            } else if ability == rules::POWER_BLADE_ABILITY {
                "파워블레이드에 필요한 MP 60이 부족합니다."
            } else {
                "파워아머에 필요한 MP 48이 부족합니다."
            }
        }
        "self buff already active" => {
            if ability == rules::MEDITATION_ABILITY {
                "명상이 이미 적용되어 있습니다."
            } else if matches!(ability, rules::TROT_ABILITY | rules::HORSE_ABILITY) {
                "이 이동 속도 효과가 이미 적용되어 있습니다."
            } else if matches!(ability, rules::DAYLIGHT_ABILITY | rules::BAT_ABILITY) {
                "이 시야 효과가 이미 적용되어 있습니다."
            } else if ability == rules::DETECT_ENEMY_ABILITY {
                "적탐지가 이미 적용되어 있습니다."
            } else if ability == rules::POWER_BLADE_ABILITY {
                "파워블레이드가 이미 적용되어 있습니다."
            } else {
                "파워아머가 이미 적용되어 있습니다."
            }
        }
        "character is dead" => "살아 있는 동안 주문을 사용할 수 있습니다.",
        "clock moved backwards" => "시각이 뒤로 이동해 주문 사용을 보류합니다.",
        _ => "주문 상태가 바뀌었습니다. 다시 접속한 뒤 사용하세요.",
    }
}
impl LocalWorld<'_> {
    pub fn configure_mobility(&mut self, enabled: bool) -> Result<()> {
        if self.entered {
            return Err(Error("mobility configuration after entry"));
        }
        self.mobility = enabled;
        Ok(())
    }
    pub fn configure_sight(&mut self, enabled: bool) -> Result<()> {
        if self.entered {
            return Err(Error("sight configuration after entry"));
        }
        self.sight = enabled;
        Ok(())
    }

    pub(super) fn cast_self_buff(
        &mut self,
        ability: u32,
        target: u32,
        clock: Clock,
    ) -> Result<Frames> {
        clock.validate()?;
        if matches!(ability, rules::TROT_ABILITY | rules::HORSE_ABILITY) && !self.mobility {
            return Ok(vec![
                self.say("이 실행 모드에서는 이동 속도 능력을 지원하지 않습니다.")?,
            ]);
        }
        if matches!(ability, rules::DAYLIGHT_ABILITY | rules::BAT_ABILITY) && !self.sight {
            return Ok(vec![
                self.say("이 실행 모드에서는 시야 능력을 지원하지 않습니다.")?,
            ]);
        }

        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        if target != self.character.actor.object_id {
            return Ok(vec![
                self.say("파워아머를 선택한 뒤 자기 캐릭터를 클릭하세요.")?,
            ]);
        }
        if self.native.is_some() || self.held_item.is_some() {
            return Ok(vec![
                self.say("대화창을 닫고 아이템을 내려놓은 뒤 주문을 사용하세요.")?,
            ]);
        }
        let mut out = self.tick_effect(clock)?;
        self.advance_monsters(clock, &mut out)?;
        if self.windup.is_some()
            || self.medical_windup.is_some()
            || self.bow_windup.is_some()
            || self.buff_windup.is_some()
            || clock.monotonic < self.spell_ready_at
        {
            return Ok(out);
        }
        if let Err(e) = self.store.check_self_buff(
            self.character.actor.id,
            self.character.revision,
            clock.epoch_ms,
            ability,
        ) {
            if e.0 == "SQLite operation failed" {
                return Err(e);
            }
            out.push(self.say(notice(e, ability))?);
            return Ok(out);
        }
        self.close_interaction();
        self.open_corpse_id = None;
        let c = &self.character.actor;
        self.buff_windup = Some(Windup {
            ability,
            started: clock,
            source: [c.x, c.y, c.z],
            hp: c.hp,
        });
        self.spell_ready_at = clock.monotonic + rules::FIREBALL_INTERVAL;
        self.last_hit = clock.monotonic;
        Ok(out)
    }

    pub(super) fn tick_buffs(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let Some(cast) = self.buff_windup.as_ref() else {
            return Ok(());
        };
        let c = &self.character.actor;
        if clock.monotonic < cast.started.monotonic
            || clock.epoch_ms < cast.started.epoch_ms
            || [c.x, c.y, c.z] != cast.source
            || c.hp != cast.hp
            || self.native.is_some()
            || self.held_item.is_some()
        {
            self.buff_windup = None;
            return Ok(());
        }
        if clock.monotonic < cast.started.monotonic + rules::FIREBALL_WINDUP {
            return Ok(());
        }
        let ability = cast.ability;
        self.buff_windup = None;
        // Validate native serialization before the atomic store commit.
        let visual = if ability == rules::MEDITATION_ABILITY { None }
            else { Some(world::self_buff_effect(c, ability)?) };
        let knowledge = rules::self_buff(ability)?.knowledge;
        let player = c.object_id;
        let (updated, generation) =
            match self
                .store
                .cast_self_buff(c.id, self.character.revision, clock.epoch_ms, ability)
            {
                Ok(result) => result,
                Err(e) if e.0 != "SQLite operation failed" => {
                    out.push(self.say(notice(e, ability))?);
                    return Ok(());
                }
                Err(e) => return Err(e),
            };
        let mut events = vec![
            world::ability_effect(player, 0x1c, ability)?,
            world::experience(
                player,
                knowledge,
                updated
                    .actor
                    .knowledge_xp
                    .ok_or(Error("missing knowledge"))?[knowledge as usize],
            ),
            world::health(
                player,
                updated
                    .actor
                    .hp
                    .try_into()
                    .map_err(|_| Error("HP outside native update"))?,
            ),
            world::mana(
                player,
                updated
                    .actor
                    .mp
                    .try_into()
                    .map_err(|_| Error("MP outside native update"))?,
            ),
        ];
        if let Some(visual) = visual { events.push(visual); }
        self.publish(updated, clock, out)?;
        self.bind_effect(&self.character.clone(), clock);
        self.client_effects.insert(ability, generation);
        out.push(world::batch(player, &events, false)?);
        out.push(self.say(if ability == rules::MEDITATION_ABILITY {
            "명상: HP·MP 자연회복 증가, 1분."
        } else if ability == rules::TROT_ABILITY {
            "속보마법: 이동 속도 +2, 30초."
        } else if ability == rules::HORSE_ABILITY {
            "백마의 영혼: 이동 속도 +2, 2분."
        } else if ability == rules::DAYLIGHT_ABILITY {
            "일광마법: 밝은 시야, 3분."
        } else if ability == rules::BAT_ABILITY {
            "박쥐의 영혼: 밝은 시야, 2분."
        } else if ability == rules::DETECT_ENEMY_ABILITY {
            "적탐지: 나를 공격 대상으로 삼은 적 표시, 30초."
        } else if ability == rules::POWER_BLADE_ABILITY {
            "파워블레이드: 물리 공격력 +20, 30초."
        } else {
            "파워아머: 자연 방어력 +20, 30초."
        })?);
        Ok(())
    }
}
