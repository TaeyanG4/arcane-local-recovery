//! Native drag/use and manual corpse-loot lifecycle. NPC/menu integration is
//! added separately; the migration listener is not enabled until both agree.
use super::*;
use crate::{shop, store::combat::LootRequest, world::UNASSIGNED_ID};

fn words(values: &[u32]) -> Vec<u8> {
    values.iter().flat_map(|v| v.to_le_bytes()).collect()
}
fn equipment(definition: u16) -> bool {
    crate::equipment::movable(definition)
}
fn equipment_slot(definition: u16) -> u8 {
    world::equipment_slot(definition).unwrap_or(u8::MAX)
}
fn notice(error: Error, fallback: &str) -> &str {
    match error.0 {
        "SQLite operation failed" => fallback,
        "stale character revision" => "저장 상태가 변경되었습니다. 다시 접속하세요.",
        "Cat effect already active" => "고양이의 영혼 효과가 활성 중이거나 만료 정리 중입니다.",
        "Wolf effect already active" => "늑대의 영혼 효과가 활성 중이거나 만료 정리 중입니다.",
        "Soul support requires schema10" => {
            "늑대의 영혼은 최신 기본 실행 모드에서 사용할 수 있습니다."
        }
        "Soul knowledge insufficient" => "영혼 지식 수준이 부족합니다.",
        "MP insufficient" => {
            "MP가 부족합니다. 현재 최대 MP가 15 미만이면 스킬을 사용할 수 없습니다."
        }
        "clock moved backwards" => {
            "시계가 이전 효과 기록보다 뒤로 이동했습니다. 시간을 확인하세요."
        }
        "effect generation exhausted" => "효과 세대 한도에 도달했습니다.",
        "stale item location" => "아이템 위치가 변경되었습니다.",
        "unsupported equipment move" => "지원하지 않는 장비 이동입니다.",
        "buckler requirements not met" => "버클러 착용에는 힘 15가 필요합니다.",
        "starter clothing requirements not met" => "시작 의상 착용에는 현재 힘 10이 필요합니다.",
        "starter clothing requires schema15" => "의상 교체는 업데이트 후 이용할 수 있습니다.",
        "armor requirements not met" => "이 방어구를 착용하기에는 현재 힘이 부족합니다.",
        "leggings exclude boots" => {
            "레더 레깅과 신발은 함께 착용할 수 없습니다. 먼저 기존 장비를 가방에 넣으세요."
        }
        "dagger requirements not met" => "대거 사용에는 현재 힘 10과 검술 수준 1이 필요합니다.",
        "stiletto requirements not met" => {
            "스틸레토우 사용에는 현재 힘 15와 검술 수준 1이 필요합니다."
        }
        "sword requirements not met" => "이 검의 현재 힘·검술 수준 조건을 충족하지 못했습니다.",
        "axe requirements not met" => "이 도끼의 현재 힘·도끼술 수준 조건을 충족하지 못했습니다.",
        "blunt requirements not met" => "이 무기의 현재 힘·둔기술 수준 조건을 충족하지 못했습니다.",
        "spear requirements not met" => "이 창의 현재 힘·창술 수준 조건을 충족하지 못했습니다.",
        "bow requirements not met" => "이 활·석궁의 현재 힘·양궁 수준 조건을 충족하지 못했습니다.",
        "two-handed sword excludes shield" => {
            "양손 무기와 방패는 함께 장착할 수 없습니다. 기존 장비를 먼저 가방에 옮기세요."
        }
        "destination occupied" => "이미 아이템이 있는 칸입니다.",
        "corpse unavailable" | "corpse is too distant" => "시체 가까이 이동한 뒤 다시 여세요.",
        "corpse already looted" | "corpse item changed" => "시체의 아이템이 이미 옮겨졌습니다.",
        "bag is full" => "가방에 빈 칸이 없습니다.",
        "quick slot occupied" => "단축칸이 비어 있지 않습니다.",
        "invalid corpse destination" => "전리품은 가방 또는 빈 단축칸으로 옮기세요.",
        "loot claim changed" => "전리품 상태가 변경되었습니다.",
        _ => error.0,
    }
}
impl LocalWorld<'_> {
    pub(super) fn items(&self) -> Result<&[Item]> {
        self.character
            .actor
            .items
            .as_deref()
            .ok_or(Error("missing inventory"))
    }
    pub(super) fn holding_equipment(&self) -> bool {
        self.held_item
            .as_ref()
            .is_some_and(|h| equipment(h.item.definition_id))
    }
    pub(super) fn drain_loot(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if !self.ready || self.pending.is_some() || self.held_item.is_some() {
            return Ok(());
        }
        let (c, items) = self.store.materialize_pending_loot(
            self.character.actor.id,
            self.character.revision,
            1,
        )?;
        self.publish(c, clock, out)?;
        for item in items {
            let mut events = vec![world::live_item_add(self.character.actor.object_id, &item)?];
            if item.germ.is_some() {
                events.push(world::item_infection(
                    self.character.actor.object_id,
                    item.wire_id,
                    item.germ,
                )?);
            }
            out.push(world::batch(
                self.character.actor.object_id,
                &events,
                false,
            )?);
        }
        Ok(())
    }
    pub fn configure_stack_transfers(&mut self, enabled: bool) -> Result<()> {
        if self.entered || enabled && !self.native_potions_enabled {
            return Err(Error("invalid stack transfer configuration"));
        }
        self.stack_transfers = enabled;
        Ok(())
    }
    fn place_stack(
        &mut self,
        held: &HeldItem,
        p: &Placement,
        body: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let source = held.original.as_ref().unwrap_or(&held.item);
        let partial = held.original.is_some();
        let expected_other = if partial {
            source.wire_id
        } else {
            UNASSIGNED_ID
        };
        let expected_kind = if partial {
            0
        } else if source.container == 0 {
            1
        } else {
            2
        };
        if p.id != held.item.wire_id
            || p.other != expected_other
            || p.source != expected_kind
            || !(p.operation == 0 || p.operation == source.container)
            || !(p.destination == 0 || p.destination == 2 && p.slot < 21)
        {
            self.cancel_drag(false, out)?;
            out.push(self.say("아이템 위치가 맞지 않아 이동을 취소했습니다.")?);
            return Ok(());
        }
        let result = self.store.transfer_stack(
            self.character.actor.id,
            self.character.revision,
            source,
            &held.item,
            [p.destination, p.slot],
        );
        let c = match result {
            Ok(c) => c,
            Err(e) if matches!(e.0, "bag is full" | "destination occupied") => {
                self.cancel_drag(false, out)?;
                out.push(self.say("소지품이 가득 찼거나 선택한 단축칸에 다른 아이템이 있습니다.")?);
                return Ok(());
            }
            Err(e) => return Err(e),
        };
        self.publish(c, clock, out)?;
        self.held_item = None;
        out.push(world::batch(
            self.character.actor.object_id,
            &[world::event(self.character.actor.object_id, 0x0e, body)],
            false,
        )?);
        self.drain_loot(clock, out)?;
        Ok(())
    }
    pub(super) fn cancel_drag(&mut self, force: bool, out: &mut Frames) -> Result<()> {
        let held = match self.held_item.clone() {
            Some(h) => h,
            None if force => {
                let Some(item) = self
                    .items()?
                    .iter()
                    .find(|i| i.definition_id == 803)
                    .cloned()
                else {
                    return Ok(());
                };
                HeldItem {
                    item,
                    corpse_id: None,
                    original: None,
                }
            }
            None => return Ok(()),
        };
        let item = held.original.as_ref().unwrap_or(&held.item);
        let equipped = equipment(item.definition_id) && item.container == 1;
        if equipped {
            let fresh = self
                .store
                .get(self.character.actor.slot)?
                .ok_or(Error("held equipment owner disappeared; reconnect"))?;
            let current = fresh
                .actor
                .items
                .as_ref()
                .and_then(|items| items.iter().find(|i| i.wire_id == item.wire_id));
            if fresh.actor.id != self.character.actor.id
                || fresh.revision != self.character.revision
                || !current.is_some_and(|i| {
                    i.definition_id == item.definition_id
                        && (i.container, i.slot) == (1, equipment_slot(item.definition_id))
                })
            {
                return Err(Error("held equipment changed; reconnect to recover"));
            }
        }
        let player = self.character.actor.object_id;
        let mut events = vec![
            world::event(player, 0x39, &words(&[item.wire_id, item.quantity.into()])),
            world::event(
                player,
                0x20,
                &words(&[
                    UNASSIGNED_ID,
                    UNASSIGNED_ID,
                    item.definition_id.into(),
                    item.quantity.into(),
                    held.corpse_id.unwrap_or(player),
                ]),
            ),
        ];
        if held.original.is_some() {
            events.push(world::event(player, 0x22, &held.item.wire_id.to_le_bytes()));
        }
        if equipped {
            let mut body = words(&[item.wire_id, UNASSIGNED_ID]);
            body.extend([0, 1, item.slot, 3]);
            events.push(world::event(player, 0x0e, &body));
            self.last_edge = None;
        }
        out.push(world::batch(player, &events, false)?);
        self.held_item = None;
        Ok(())
    }
    pub fn show_map(&mut self, clock: Clock) -> Result<Frames> {
        self.cancel_casts();
        if self.pending.is_some() || !self.ready {
            return Ok(vec![]);
        }
        if self.holding_equipment() {
            return Ok(vec![self.say("장비를 먼저 놓거나 취소하세요.")?]);
        }
        let mut out = vec![];
        self.cancel_drag(false, &mut out)?;
        self.close_native(None, true, clock, &mut out)?;
        self.close_interaction();
        out.push(world::open_map(self.character.actor.object_id)?);
        Ok(out)
    }
    pub fn use_potion(&mut self, id: u32, clock: Clock) -> Result<Frames> {
        self.cancel_casts();
        let mut out = vec![];
        if self.held_item.is_some() {
            if !self.holding_equipment() {
                self.cancel_drag(false, &mut out)?;
            }
            out.push(self.say("아이템을 놓은 뒤 포션을 다시 사용하세요.")?);
            return Ok(out);
        }
        if self.pending.is_some() || !self.ready {
            return Ok(vec![self.say("아이템을 놓은 뒤 포션을 사용하세요.")?]);
        }
        let Some(item) = self
            .items()?
            .iter()
            .find(|i| {
                i.wire_id == id && rules::is_potion(i.definition_id) && matches!(i.container, 0 | 2)
            })
            .cloned()
        else {
            return Ok(vec![self.say("소유한 포션만 사용할 수 있습니다.")?]);
        };
        let (c, remaining) =
            match self
                .store
                .consume_potion(self.character.actor.id, self.character.revision, id)
            {
                Ok(result) => result,
                Err(Error("character is dead")) => {
                    out.push(self.say("사망 상태에서는 포션을 사용할 수 없습니다. 귀환 후 다시 사용하세요.")?);
                    return Ok(out);
                }
                Err(Error("HP already full")) => {
                    out.push(self.say("HP가 가득 차 있어 힐링포션을 사용하지 않았습니다.")?);
                    return Ok(out);
                }
                Err(Error("MP already full")) => {
                    out.push(self.say("MP가 가득 차 있어 매직포션을 사용하지 않았습니다.")?);
                    return Ok(out);
                }
                Err(e) => return Err(e),
            };
        self.publish(c, clock, &mut out)?;
        let player = self.character.actor.object_id;
        let mut events = vec![world::event(
            player,
            0x20,
            &words(&[
                UNASSIGNED_ID,
                UNASSIGNED_ID,
                item.definition_id.into(),
                item.quantity.into(),
                player,
            ]),
        )];
        events.push(if remaining == 0 {
            world::event(player, 0x22, &id.to_le_bytes())
        } else {
            world::event(player, 0x39, &words(&[id, remaining.into()]))
        });
        events.push(if rules::potion(item.definition_id).is_some_and(|p|p.magic) {
            world::mana(
                player,
                self.character
                    .actor
                    .mp
                    .try_into()
                    .map_err(|_| Error("MP outside native update"))?,
            )
        } else {
            world::health(
                player,
                self.character
                    .actor
                    .hp
                    .try_into()
                    .map_err(|_| Error("HP outside native update"))?,
            )
        });
        out.push(world::batch(player, &events, false)?);
        if remaining == 0 {
            self.drain_loot(clock, &mut out)?;
        }
        Ok(out)
    }
    fn eat_food(&mut self, id: u32, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        self.cancel_casts();
        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        if self.held_item.is_some() || self.native.is_some() || self.shop_active() {
            return Ok(vec![
                self.say("물건을 놓고 대화창을 닫은 뒤 음식이나 약을 사용하세요.")?,
            ]);
        }
        let mut out = self.tick_effect(clock)?;
        let item = self
            .items()?
            .iter()
            .find(|i| i.wire_id == id)
            .cloned()
            .ok_or(Error("item not owned"))?;
        let r = crate::store::nutrition::FoodUse {
            owner: self.character.actor.id,
            revision: self.character.revision,
            wire_id: id,
            epoch_ms: clock.epoch_ms,
        };
        let consumed = if item.definition_id == rules::FOOD_MEDICINE {
            self.store.consume_food_medicine(&r)
        } else if matches!(item.definition_id,175|192) {
            self.store.consume_ailment_medicine(&r)
        } else {
            self.store.consume_food(&r)
        };
        let c = match consumed {
            Ok(c) => c,
            Err(e) => {
                let text = match e.0 {
                    "food requires schema12" => {
                        "음식 섭취는 아직 기본 실행에 활성화되지 않았습니다."
                    }
                    "PP already full" => "PP가 가득 차 있어 음식을 먹지 않았습니다.",
                    "food cooling down" => "음식을 다시 먹기 전에 잠시 기다리세요.",
                    "not typhoid" => "장티푸스 상태가 아니므로 약을 사용하지 않았습니다.",
                    "not poisoned" => "중독 상태가 아니므로 해독포션을 사용하지 않았습니다.",
                    "ailments require schema25" | "not usable ailment medicine" => "이 실행 모드에서는 사용할 수 없는 약입니다.",
                    "not food poisoned" => "식중독 상태가 아니므로 약을 사용하지 않았습니다.",
                    "not usable food medicine" => "사용할 수 없는 식중독약입니다.",
                    "clock moved backwards" => {
                        "저장된 시각보다 시간이 뒤로 이동해 섭취를 보류합니다."
                    }
                    "not usable food" | "unsupported food infection" => {
                        "현재 사용할 수 없는 음식입니다."
                    }
                    _ => return Err(e),
                };
                out.push(self.say(text)?);
                return Ok(out);
            }
        };
        // The transaction succeeded before any destructive UI event is sent.
        // Clear cursor and item first; publish then sends PP/disease changes.
        let player = c.actor.object_id;
        out.push(world::batch(
            player,
            &[
                world::event(
                    player,
                    0x20,
                    &words(&[
                        UNASSIGNED_ID,
                        UNASSIGNED_ID,
                        item.definition_id.into(),
                        item.quantity.into(),
                        player,
                    ]),
                ),
                if item.quantity == 1 {
                    world::event(player, 0x22, &id.to_le_bytes())
                } else {
                    world::event(player, 0x39, &words(&[id, u32::from(item.quantity - 1)]))
                },
            ],
            false,
        )?);
        self.publish(c, clock, &mut out)?;
        self.drain_loot(clock, &mut out)?;
        Ok(out)
    }
    pub fn cast_cat(&mut self, clock: Clock) -> Result<Frames> {
        self.cast_soul(CAT_ABILITY, clock)
    }
    pub fn cast_soul(&mut self, ability: u32, clock: Clock) -> Result<Frames> {
        crate::rules::soul_spell(ability)?;
        self.cancel_casts();
        clock.validate()?;
        if self.pending.is_some()
            || !self.ready
            || self.held_item.is_some()
            || self.native.is_some()
        {
            return Ok(vec![
                self.say("스킬은 입장 완료 후 빈손으로 대화창을 닫고 사용하세요.")?,
            ]);
        }
        let had_effect = self
            .character
            .effects
            .iter()
            .any(|e| e.ability_id == ability);
        let mut out = self.tick_effect(clock)?;
        if had_effect
            && !self
                .character
                .effects
                .iter()
                .any(|e| e.ability_id == ability)
        {
            out.push(self.say("이전 효과가 만료됐습니다. 다시 사용하세요.")?);
            return Ok(out);
        }
        let (c, generation, clamped) = match self.store.cast_soul(
            self.character.actor.id,
            self.character.revision,
            clock.epoch_ms,
            ability,
        ) {
            Ok(result) => result,
            Err(e) if e.0 != "SQLite operation failed" => {
                out.push(self.say(notice(e, e.0))?);
                return Ok(out);
            }
            Err(e) => return Err(e),
        };
        self.publish(c, clock, &mut out)?;
        self.bind_effect(&self.character.clone(), clock);
        let player = self.character.actor.object_id;
        let mut events = vec![
            world::soul_effect(player, 0x1c, ability)?,
            world::soul_experience(
                player,
                self.character
                    .actor
                    .knowledge_xp
                    .ok_or(Error("missing knowledge"))?[14],
            ),
            world::mana(
                player,
                self.character
                    .actor
                    .mp
                    .try_into()
                    .map_err(|_| Error("MP outside native update"))?,
            ),
        ];
        if clamped {
            events.push(world::health(
                player,
                self.character
                    .actor
                    .hp
                    .try_into()
                    .map_err(|_| Error("HP outside native update"))?,
            ));
        }
        out.push(world::batch(player, &events, false)?);
        self.client_effects.insert(ability, generation);
        out.push(self.say(if ability==CAT_ABILITY {
            "고양이의 영혼: MP 15, 30초, 영혼 경험치 +10. 훈련 반격 감소는 로컬 규칙입니다."
        } else {
            "늑대의 영혼: 힘 +10, MP 35, 30초, 영혼 경험치 +10. 지속시간·경험치·피해식은 로컬 규칙입니다."
        })?);
        Ok(out)
    }
    pub(super) fn use_action(&mut self, a: &world::Action, clock: Clock) -> Result<Frames> {
        if matches!(&a.args[..], [world::Argument::Short(id)] if matches!(u32::from(*id),rules::DETECT_ENEMY_ABILITY|rules::DAYLIGHT_ABILITY|rules::BAT_ABILITY|rules::TROT_ABILITY|rules::HORSE_ABILITY|rules::MEDITATION_ABILITY))
        {
            if !a.path.is_empty()
                || a.motion_mode != 0
                || (a.x, a.y) != (self.character.actor.x, self.character.actor.y)
            {
                self.cancel_casts();
                return Ok(vec![self.say("멈춘 자리에서 능력을 다시 선택하세요.")?]);
            }
            return self.cast_self_buff(
                match a.args[0] {
                    world::Argument::Short(id) => u32::from(id),
                    _ => unreachable!(),
                },
                self.character.actor.object_id,
                clock,
            );
        }
        if let [world::Argument::Short(id), target] = &a.args[..] {
            if matches!(u32::from(*id), rules::POWER_ARMOR_ABILITY | rules::POWER_BLADE_ABILITY) {
                if !a.path.is_empty()
                    || a.motion_mode != 0
                    || (a.x, a.y) != (self.character.actor.x, self.character.actor.y)
                {
                    self.cancel_casts();
                    return Ok(vec![
                        self.say("멈춘 자리에서 자기 캐릭터를 다시 선택하세요.")?,
                    ]);
                }
                let target = match target {
                    world::Argument::Object(target) => *target,
                    _ => 0,
                };
                return self.cast_self_buff(u32::from(*id), target, clock);
            }
        }
        let medical = match &a.args[..] {
            [world::Argument::Short(id)] if u32::from(*id) == rules::DETECT_INFECTION_ABILITY => {
                Some((u32::from(*id), None))
            }
            [world::Argument::Short(id), world::Argument::Object(target)]
                if matches!(
                    u32::from(*id),
                    rules::DISINFECTION_ABILITY | rules::FIRST_AID_ABILITY | rules::CURE_DISEASE_ABILITY | rules::CURE_POISON_ABILITY
                ) =>
            {
                Some((u32::from(*id), Some(*target)))
            }
            _ => None,
        };
        if let Some((ability, target)) = medical {
            if !a.path.is_empty()
                || a.motion_mode != 0
                || (a.x, a.y) != (self.character.actor.x, self.character.actor.y)
            {
                self.cancel_casts();
                return Ok(vec![
                    self.say("멈춘 자리에서 의술 대상을 다시 선택하세요.")?,
                ]);
            }
            return self.cast_medicine(ability, target, clock);
        }
        if let [world::Argument::Short(id), world::Argument::Object(target)] = &a.args[..] {
            if matches!(
                u32::from(*id),
                crate::rules::FIREBALL_ABILITY
                    | crate::rules::PASHAT_FIREBALL_ABILITY
                    | crate::rules::ICE_ARROW_ABILITY
                    | crate::rules::EXPLOSION_ABILITY
                    | crate::rules::LEGLOCK_ABILITY
                    | crate::rules::CONFUSION_ABILITY
                    | crate::rules::ENERVATION_ABILITY
            ) {
                if !a.path.is_empty()
                    || a.motion_mode != 0
                    || a.x != self.character.actor.x
                    || a.y != self.character.actor.y
                {
                    self.cancel_casts();
                    return Ok(vec![self.say("멈춘 자리에서 대상을 다시 선택하세요.")?]);
                }
                return self.cast_target_spell(u32::from(*id), *target, clock);
            }
        }
        self.cancel_casts();
        if let [world::Argument::Short(id)] = &a.args[..] {
            if crate::rules::soul_spell(u32::from(*id)).is_ok()
                && a.path.is_empty()
                && a.motion_mode == 0
            {
                return self.cast_soul(u32::from(*id), clock);
            }
        }
        if let [world::Argument::Object(id)] = &a.args[..] {
            if let Some(item) = self.items()?.iter().find(|i| i.wire_id == *id) {
                if item.container==3 { return Ok(vec![self.say("은행 물품은 먼저 가방으로 꺼내세요.")?]); }
                match item.definition_id {
                    803 => return self.show_map(clock),
                    d if rules::is_potion(d) => {
                        if rules::higher_potion(d).is_some() && !self.higher_potions {
                            return Ok(vec![self.say("상위 포션은 최신 실행 모드에서 사용할 수 있습니다.")?]);
                        }
                        return self.use_potion(*id, clock);
                    },
                    473 | 482 | 485 | 486 => {
                        if !self.return_orbs { return Ok(vec![self.say("귀환구슬은 최신 실행 모드에서 사용할 수 있습니다.")?]); }
                        if !a.path.is_empty() || a.motion_mode!=0
                            || (a.x,a.y)!=(self.character.actor.x,self.character.actor.y)
                        { return Ok(vec![self.say("멈춘 자리에서 귀환구슬을 다시 사용하세요.")?]); }
                        if self.held_item.is_some() || self.character.actor.hp==0
                            || !matches!(item.container,0|2)
                        { return Ok(vec![self.say("아이템 조작을 마친 뒤 살아 있는 상태에서 귀환구슬을 사용하세요.")?]); }
                        let spec=rules::return_orb(item.definition_id).ok_or(Error("unknown return orb"))?;
                        return self.travel(spec.map,0,Travel::ReturnOrb(*id,item.definition_id),clock);
                    }
                    135 | 174 | 175 | 192 => {
                        if self.character.actor.nutrition.is_none() {
                            return Ok(vec![self.say("닭고기 사용 효과는 아직 복원되지 않았습니다. 소지품에 보관할 수 있습니다.")?]);
                        }
                        if !a.path.is_empty()
                            || a.motion_mode != 0
                            || (a.x, a.y) != (self.character.actor.x, self.character.actor.y)
                        {
                            return Ok(vec![self.say("멈춘 자리에서 음식을 다시 사용하세요.")?]);
                        }
                        return self.eat_food(*id, clock);
                    }
                    _ => {}
                }
            }
        }
        Ok(vec![self.say(
            "이 아이템의 사용은 아직 복원되지 않았습니다. 소지품의 지도를 우클릭하세요.",
        )?])
    }
    pub(super) fn corpse_stock(&mut self, id: u32, clock: Clock) -> Result<Frames> {
        self.cancel_casts();
        if !self.ready || !self.population.corpses.iter().any(|c| c.wire_id == id) {
            return Ok(vec![]);
        }
        if self.holding_equipment() {
            return Ok(vec![self.say("장비를 먼저 놓거나 취소하세요.")?]);
        }
        let mut out = vec![];
        self.cancel_drag(false, &mut out)?;
        self.close_native(None, true, clock, &mut out)?;
        let corpse = match self.store.inspect_corpse(
            self.character.actor.id,
            self.character.revision,
            id,
            clock.epoch_ms,
        ) {
            Ok(c) => c,
            Err(e) if e.0 != "SQLite operation failed" => {
                self.open_corpse_id = None;
                out.push(self.say(notice(e, e.0))?);
                return Ok(out);
            }
            Err(e) => return Err(e),
        };
        let item = corpse.item();
        let mut body = shop::stock_body(
            id,
            item.as_ref().map(|i| i.item.wire_id),
            u16::from(item.is_some()),
            item.as_ref().map_or(135, |i| i.item.definition_id),
        )?;
        if item.is_some() {
            // event46 copies its color array directly into item+0x9e.
            // All four supported loot types use0xff in the original full
            // player reader. Preserve that undyed palette before reconnect.
            body[257] = 0xff;
        }
        out.push(world::batch(
            self.character.actor.object_id,
            &[world::event(id, 0x46, &body[1..])],
            false,
        )?);
        self.open_corpse_id = Some(id);
        self.close_interaction();
        if let Some(row) = self.population.corpses.iter_mut().find(|c| c.wire_id == id) {
            *row = corpse;
        }
        Ok(out)
    }
    pub(super) fn drag_packet(
        &mut self,
        opcode: u32,
        payload: &[u8],
        clock: Clock,
    ) -> Result<Frames> {
        let expected = match opcode {
            0x23e => 25,
            0x232 => 17,
            0x230 => 13,
            _ => return Err(Error("invalid drag opcode")),
        };
        if payload.len() != expected || payload[4] != 0 {
            return Err(Error("invalid map drag packet"));
        }
        if !self.ready {
            return Ok(vec![]);
        }
        self.cancel_casts();
        let mut out = self.tick_effect(clock)?;
        let player = self.character.actor.object_id;
        if self.bank_context(clock).is_some() {
            return self.bank_drag(opcode,payload,clock,out);
        }
        let mut r = Archive::new(&payload[5..]);
        match opcode {
            0x23e => {
                if self.holding_equipment() {
                    return Ok(vec![self.say("장비를 먼저 놓거나 취소하세요.")?]);
                }
                let (source, held, definition, count, owner) =
                    (r.dword()?, r.dword()?, r.dword()?, r.dword()?, r.dword()?);
                if owner != player && self.open_corpse_id == Some(owner) && self.held_item.is_none()
                {
                    let corpse = match self.store.inspect_corpse(
                        self.character.actor.id,
                        self.character.revision,
                        owner,
                        clock.epoch_ms,
                    ) {
                        Ok(c) => c,
                        Err(e) if e.0 != "SQLite operation failed" => {
                            return Ok(vec![self.say(notice(e, e.0))?]);
                        }
                        Err(e) => return Err(e),
                    };
                    if let Some(item) = corpse.item() {
                        if source == held
                            && held == item.item.wire_id
                            && definition == u32::from(item.item.definition_id)
                            && count <= 1
                        {
                            out.push(world::batch(
                                player,
                                &[world::event(
                                    player,
                                    0x20,
                                    &words(&[source, held, definition, 1, owner]),
                                )],
                                false,
                            )?);
                            self.held_item = Some(HeldItem {
                                item: item.item,
                                corpse_id: Some(owner),
                                original: None,
                            });
                            return Ok(out);
                        }
                    }
                }
                if let Some(item) = self.items()?.iter().find(|i| i.wire_id == source).cloned() {
                    let valid_container = if equipment(item.definition_id) {
                        item.container == 0
                            || (item.container, item.slot)
                                == (1, equipment_slot(item.definition_id))
                    } else {
                        matches!(item.container, 0 | 2)
                    };
                    if source == held
                        && definition == u32::from(item.definition_id)
                        && (rules::is_potion(item.definition_id) || matches!(
                            definition,
                            70 | 71 | 803 | 174 | 175 | 192 | 473 | 482 | 485 | 486 | 135 | 2030 | 2031 | 2033 | 2035 | 2037 | 2054 | 2061
                        ) || crate::equipment::movable(item.definition_id))
                        && (count == 0
                            || count == u32::from(item.quantity)
                            || self.stack_transfers
                                && count < u32::from(item.quantity)
                                && rules::stack_limit(item.definition_id) > 1
                                && item.germ.is_none())
                        && valid_container
                        && owner == player
                        && self.held_item.is_none()
                    {
                        self.close_native(None, true, clock, &mut out)?;
                        self.close_interaction();
                        let partial = count > 0 && count < u32::from(item.quantity);
                        let original = partial.then(|| item.clone());
                        let mut cursor = item;
                        if partial {
                            cursor.wire_id = self.store.reserve_stack(
                                self.character.actor.id,
                                self.character.revision,
                                &cursor,
                                count as u16,
                            )?;
                            cursor.quantity = count as u16;
                        }
                        out.push(world::batch(
                            player,
                            &[world::event(
                                player,
                                0x20,
                                &words(&[
                                    source,
                                    cursor.wire_id,
                                    definition,
                                    if self.stack_transfers {
                                        u32::from(cursor.quantity)
                                    } else {
                                        count
                                    },
                                    owner,
                                ]),
                            )],
                            false,
                        )?);
                        self.held_item = Some(HeldItem {
                            item: cursor,
                            corpse_id: None,
                            original,
                        });
                        return Ok(out);
                    }
                }
            }
            0x232 => {
                let placement = Placement {
                    id: r.dword()?,
                    other: r.dword()?,
                    operation: r.byte()?,
                    destination: r.byte()?,
                    slot: r.byte()?,
                    source: r.byte()?,
                };
                if let Some(held) = self.held_item.clone() {
                    if held.corpse_id.is_some() {
                        self.place_corpse(&held, &placement, &payload[5..], clock, &mut out)?;
                        return Ok(out);
                    }
                    if self.stack_transfers && rules::stack_limit(held.item.definition_id) > 1 {
                        self.place_stack(&held, &placement, &payload[5..], clock, &mut out)?;
                        return Ok(out);
                    }
                    if equipment(held.item.definition_id) {
                        self.place_equipment(
                            &held.item,
                            &placement,
                            &payload[5..],
                            clock,
                            &mut out,
                        )?;
                        return Ok(out);
                    }
                    let i = &held.item;
                    let p = &placement;
                    let source = if i.container == 0 { 1 } else { 2 };
                    if p.id == i.wire_id
                        && (p.other == UNASSIGNED_ID || p.other == p.id)
                        // Native429d10 stores the source container in UI+f4.
                        // Quantity is validated at pickup23e, independently.
                        // Preserve zero for established whole-object callers.
                        && (if self.native_potions_enabled {
                            p.operation == 0 || p.operation == i.container
                        } else {
                            p.operation <= 1
                        })
                        && p.source == source
                        && (p.destination == 0 || p.destination == 2 && p.slot < 21)
                    {
                        let target_slot = if p.destination == 0 {
                            let items = self.items()?;
                            (0..42).find(|s| {
                                !items.iter().any(|other| {
                                    other.container == 0
                                        && other.slot == *s
                                        && other.wire_id != p.id
                                })
                            })
                        } else {
                            Some(p.slot)
                        };
                        let Some(slot) = target_slot else {
                            self.cancel_drag(false, &mut out)?;
                            return Ok(out);
                        };
                        if (i.container, i.slot) == (p.destination, slot)
                            || p.other != UNASSIGNED_ID
                            || p.destination == 0
                                && rules::stack_limit(i.definition_id) > 1
                                && self.items()?.iter().any(|other| {
                                    other.definition_id == i.definition_id
                                        && other.container == 0
                                        && other.wire_id != p.id
                                })
                        {
                            self.cancel_drag(false, &mut out)?;
                            return Ok(out);
                        }
                        let updated = self.store.move_item_at(
                            self.character.actor.id,
                            self.character.revision,
                            p.id,
                            [[i.container, i.slot], [p.destination, slot]],
                            clock.epoch_ms,
                        )?;
                        self.publish(updated, clock, &mut out)?;
                        self.held_item = None;
                        out.push(world::batch(
                            player,
                            &[world::event(player, 0x0e, &payload[5..])],
                            false,
                        )?);
                        if i.container == 0 && p.destination == 2 {
                            self.drain_loot(clock, &mut out)?;
                        }
                        return Ok(out);
                    }
                }
            }
            _ => {
                let item = r.dword()?;
                let other = r.dword()?;
                // Original fully merged Add emits this empty cursor ack.
                // It is never an instruction to remove another held object.
                if item == UNASSIGNED_ID && other == 0 {
                    return Ok(out);
                }
                if self.items()?.iter().any(|i| i.wire_id == item)
                    || self
                        .held_item
                        .as_ref()
                        .is_some_and(|h| h.item.wire_id == item)
                {
                    self.cancel_drag(true, &mut out)?;
                    return Ok(out);
                }
            }
        }
        self.cancel_drag(true, &mut out)?;
        out.push(self.say(if self.stack_transfers {
            "수량과 아이템 위치를 확인한 뒤 빈 단축칸 또는 소지품에 다시 놓으세요."
        } else if self.native_potions_enabled {
            "아이템을 옮기지 못했습니다. 묶음 전체를 선택해 빈 소지품·단축칸에 놓으세요."
        } else {
            "현재는 지도 아이템을 소지품과 단축칸 사이에서만 옮길 수 있습니다."
        })?);
        Ok(out)
    }
    fn place_equipment(
        &mut self,
        item: &Item,
        p: &Placement,
        body: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let eq_slot = equipment_slot(item.definition_id);
        let source = if item.container == 0 { 1 } else { 3 };
        if p.id != item.wire_id
            || p.other != UNASSIGNED_ID
            || p.operation > 1
            || p.source != source
            || !matches!(p.destination, 0 | 1)
            || p.destination == 0 && p.slot >= 42
            || p.destination == 1 && p.slot != eq_slot
        {
            self.cancel_drag(false, out)?;
            out.push(self.say("장비는 가방과 해당 빈 장비 칸 사이에서만 옮길 수 있습니다.")?);
            return Ok(());
        }
        if item.container == p.destination {
            self.cancel_drag(false, out)?;
            return Ok(());
        }
        let slot = if p.destination == 0 {
            let items = self.items()?;
            let Some(slot) =
                (0..42).find(|slot| !items.iter().any(|i| i.container == 0 && i.slot == *slot))
            else {
                self.cancel_drag(false, out)?;
                out.push(self.say("가방이 가득 찼습니다. 공간을 만든 뒤 다시 해제하세요.")?);
                return Ok(());
            };
            slot
        } else {
            eq_slot
        };
        match self.store.move_item_at(
            self.character.actor.id,
            self.character.revision,
            p.id,
            [[item.container, item.slot], [p.destination, slot]],
            clock.epoch_ms,
        ) {
            Ok(c) => self.publish(c, clock, out)?,
            Err(e) => {
                self.cancel_drag(false, out)?;
                out.push(self.say(notice(e, "장비 저장에 실패했습니다. 다시 시도하세요."))?);
                return Ok(());
            }
        }
        self.held_item = None;
        self.last_edge = None;
        let player = self.character.actor.object_id;
        // Native232 carries the selected quantity and hovered bag cell. The
        // equipment14 reply accepts0/1 for this single object and inserts into
        // the first free bag slot. Keep the canonical whole-object response
        // (0/0), regardless of the hovered UI cell, as in the legacy path.
        let mut accepted = body.to_vec();
        accepted[8] = 0;
        if p.destination == 0 {
            accepted[10] = 0;
        }
        out.push(world::batch(
            player,
            &[world::event(player, 0x0e, &accepted)],
            false,
        )?);
        if p.destination == 1 {
            self.drain_loot(clock, out)?;
        }
        Ok(())
    }
    pub(super) fn cancel_item_packet(&mut self, payload: &[u8]) -> Result<Frames> {
        // Original UI cleanup (429f20/429f90) clears its cursor and sends229.
        // Keep the server's held state in sync; a stale cancel must not release
        // a different item picked up since that request was sent.
        if payload.len() != 9 || payload[4] != 0 {
            return Err(Error("invalid item cancellation packet"));
        }
        let id = Archive::new(&payload[5..]).dword()?;
        let mut out = vec![];
        if self.held_item.as_ref().is_some_and(|h| {
            h.item.wire_id == id
                || h.original
                    .as_ref()
                    .is_some_and(|source| source.wire_id == id)
        }) {
            self.cancel_drag(false, &mut out)?;
        }
        Ok(out)
    }
    pub(super) fn transfer_corpse_packet(
        &mut self,
        payload: &[u8],
        clock: Clock,
    ) -> Result<Frames> {
        // The original two-pane corpse UI sends 224, not the generic232
        // placement used by the quick bar. Its writer has no prefix flag byte.
        if payload.len() != 21 {
            return Err(Error("invalid corpse transfer packet"));
        }
        let mut r = Archive::new(&payload[4..]);
        let (id, other, player, corpse) = (r.dword()?, r.dword()?, r.dword()?, r.dword()?);
        let direction = r.byte()?;
        r.finish()?;
        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        self.cancel_casts();
        let mut out = self.tick_effect(clock)?;
        let held = self.held_item.clone().filter(|h| {
            h.item.wire_id == id
                && h.corpse_id == Some(corpse)
                && self.open_corpse_id == Some(corpse)
                && player == self.character.actor.object_id
                && other == UNASSIGNED_ID
                && direction == 0
        });
        let Some(held) = held else {
            self.cancel_drag(false, &mut out)?;
            out.push(self.say("시체의 물건을 집어 오른쪽 가방의 빈 곳에 놓으세요.")?);
            return Ok(out);
        };
        // Reuse the durable corpse claim, distance/capacity/revision checks and
        // proven native move acknowledgement. Never trust a destination owner
        // or inventory position supplied by the client.
        let p = Placement {
            id,
            other,
            operation: 0,
            destination: 0,
            slot: 0,
            source: 1,
        };
        let mut body = words(&[id, other]);
        body.extend([0, 0, 0, 1]);
        self.place_corpse(&held, &p, &body, clock, &mut out)?;
        Ok(out)
    }
    fn place_corpse(
        &mut self,
        held: &HeldItem,
        p: &Placement,
        body: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if p.id != held.item.wire_id
            || p.other != UNASSIGNED_ID
            || p.operation != 0
            || p.source != 1
            || !matches!(p.destination, 0 | 2)
            || p.destination == 0 && p.slot != 0
            || p.destination == 2 && p.slot >= 21
        {
            self.cancel_drag(false, out)?;
            out.push(self.say("전리품은 가방 또는 빈 단축칸으로 옮기세요.")?);
            return Ok(());
        }
        let request = LootRequest {
            owner: self.character.actor.id,
            revision: self.character.revision,
            corpse_id: held.corpse_id.ok_or(Error("held loot lacks corpse"))?,
            wire_id: p.id,
            destination: p.destination,
            slot: p.slot,
            epoch_ms: clock.epoch_ms,
        };
        match self.store.take_corpse_item(&request) {
            Ok(c) => self.publish(c, clock, out)?,
            Err(e) => {
                self.cancel_drag(false, out)?;
                out.push(self.say(notice(
                    e,
                    "전리품 저장에 실패했습니다. 시체에 그대로 남아 있습니다.",
                ))?);
                return Ok(());
            }
        }
        self.held_item = None;
        let player = self.character.actor.object_id;
        let mut events = vec![world::event(player, 0x0e, body)];
        if let Some(item) = self.items()?.iter().find(|i| i.wire_id == p.id) {
            if item.germ.is_some() {
                events.push(world::item_infection(player, item.wire_id, item.germ)?);
            }
        }
        out.push(world::batch(player, &events, false)?);
        Ok(())
    }
}
struct Placement {
    id: u32,
    other: u32,
    operation: u8,
    destination: u8,
    slot: u8,
    source: u8,
}
