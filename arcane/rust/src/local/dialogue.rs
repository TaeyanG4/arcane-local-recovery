//! Guarded original NPC menu continuation. Client body requests are read-only;
//! only a current, once-issued SetEvent token can commit a quest transaction.
use super::*;
use crate::{menu, store::economy, wire};
pub(super) mod conversation;
pub(super) mod trading;

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub(super) enum State {
    Open,
    Closing,
}
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum Phase {
    WaitSelection,
    WaitIntent,
    Shop,
    Bank,
}
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum IntentState {
    Issued,
    Consumed,
    Cancelled,
    Failed,
}
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Verb {
    Accept,
    Turnin,
    Reward,
    Dagger,
    JourneyAccept,
    JourneyTurnin,
    Stiletto,
    Sword(u16),
    Weapon(u16),
    Armor(u16),
    Ammunition(u16),
    FoodMedicine(u16),
    ReturnOrb(u16),
    HigherPotion(u16),
    Buy,
    Sell,
}
#[derive(Clone, Serialize)]
struct Intent {
    token: [u32; 2],
    owner_id: u32,
    npc_key: String,
    wire_id: u32,
    map: String,
    epoch: u64,
    key: String,
    verb: Verb,
    revision: i64,
    expires: f64,
    state: IntentState,
}
#[derive(Clone, Serialize)]
pub(super) struct Context {
    pub state: State,
    phase: Phase,
    owner_id: u32,
    npc_key: String,
    wire_id: u32,
    map: String,
    config_revision: u32,
    epoch: u64,
    revision: i64,
    action_key: String,
    verb: Option<Verb>,
    notice: Option<String>,
    provided: BTreeSet<String>,
    intent: Option<Intent>,
    expires: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    close_deadline: Option<f64>,
}
pub(super) fn random_token() -> Result<[u32; 2]> {
    let mut bytes = [0; 8];
    getrandom::fill(&mut bytes).map_err(|_| Error("native token entropy unavailable"))?;
    Ok([
        u32::from_le_bytes(bytes[..4].try_into().unwrap()) & 0x7fffffff,
        u32::from_le_bytes(bytes[4..].try_into().unwrap()) & 0x7fffffff,
    ])
}
fn within(c: &Character, row: &Npc) -> bool {
    let dx = i64::from(c.x) - i64::from(row.x);
    let dy = i64::from(c.y) - i64::from(row.y);
    c.map == row.map && dx * dx + dy * dy <= 192 * 192
}
impl LocalWorld<'_> {
    /// Only configure before entry, after the transport has checked its runtime.
    pub fn configure_dialogue(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (!enabled && self.native_shop_enabled) {
            return Err(Error("invalid dialogue configuration"));
        }
        self.native_enabled = enabled;
        Ok(())
    }
    /// Dependency injection for the no-network migration diagnostic. The actual
    /// listener uses the OS entropy provider installed by LocalWorld::new.
    pub fn diagnostic_token_source(&mut self, source: fn() -> Result<[u32; 2]>) -> Result<()> {
        if self.entered {
            return Err(Error("token configuration after entry"));
        }
        self.token_source = source;
        Ok(())
    }
    fn native_current(&self, context: &Context, clock: Clock) -> bool {
        let c = &self.character.actor;
        self.native_enabled
            && self.ready
            && self.pending.is_none()
            && (self.held_item.is_none() || context.phase==Phase::Bank)
            && (context.phase!=Phase::Bank || c.hp>0 && c.bank && self.bank_enabled)
            && c.battle_mode == 0
            && c.id == context.owner_id
            && c.map == context.map
            && clock.monotonic < context.expires
            && self.population.npcs.iter().any(|row| {
                row.wire_id == context.wire_id
                    && row.npc_key == context.npc_key
                    && row.config_revision == context.config_revision
                    && within(c, row)
            })
    }
    /// Called only after expire_support committed. Carry the current native
    /// selection across exactly that effect-only revision, never a stale snapshot.
    pub(super) fn preserve_native_after_effect_expiry(
        &mut self,
        next: &SavedCharacter,
        expired: &[(u32, i64)],
        clock: Clock,
    ) -> Result<()> {
        let old = &self.character;
        if expired.is_empty() || old.revision.checked_add(1) != Some(next.revision)
            || old.inventory_origins != next.inventory_origins
        {
            return Ok(());
        }
        let Some(context) = self.native.as_ref().filter(|c| {
            c.state == State::Open && c.revision == old.revision && self.native_current(c, clock)
                && c.intent.as_ref().is_none_or(|i| {
                    i.state == IntentState::Issued && i.revision == old.revision
                        && clock.monotonic < i.expires
                })
        }) else { return Ok(()); };
        let epoch = context.epoch;
        // Compare every saved gameplay field, including inventory/XP/position.
        // Reproduce only the writes made by expire_support; added or replaced
        // effects and unrevisioned changes must still close the old selection.
        let mut expected = old.clone();
        let mut count = 0;
        for effect in &mut expected.effects {
            if effect.state != "ACTIVE" { continue; }
            if clock.epoch_ms < effect.cast_at_epoch_ms
                || clock.epoch_ms < effect.last_seen_epoch_ms
            {
                return Ok(());
            }
            if expired.contains(&(effect.ability_id, effect.generation)) {
                effect.state = "EXPIRED".into();
                count += 1;
            } else {
                effect.last_seen_epoch_ms = effect.last_seen_epoch_ms.max(clock.epoch_ms);
            }
        }
        if count != expired.len() { return Ok(()); }
        // load() exposes only ACTIVE durable effects.
        expected.effects.retain(|e| e.state == "ACTIVE");
        expected.actor.active_effects.retain(|e| !expired.iter().any(|(a, _)| *a == e.ability_id));
        expected.revision = next.revision;
        expected.updated_at.clone_from(&next.updated_at);
        if serde_json::to_value(&expected).map_err(|_| Error("effect snapshot serialization failed"))?
            != serde_json::to_value(next).map_err(|_| Error("effect snapshot serialization failed"))?
        {
            return Ok(());
        }
        let previous = old.revision;
        if !self.preserve_shop_after_effect_expiry(previous, next.revision, epoch, clock) {
            return Ok(());
        }
        let context = self.native.as_mut().expect("validated native context");
        context.revision = next.revision;
        if let Some(intent) = context.intent.as_mut() { intent.revision = next.revision; }
        // Nonces, cached menu bodies, selected items, prices and deadlines remain
        // unchanged. The store validates the current revision again at commit.
        Ok(())
    }
    pub(super) fn publish(
        &mut self,
        character: SavedCharacter,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let previous_revision = self.character.revision;
        let previous = &self.character.actor;
        let current = &character.actor;
        let mut nutrition_events = Vec::new();
        let mut ailment_notices = Vec::new();
        if let (Some(old), Some(new)) = (&previous.nutrition, &current.nutrition) {
            if old.pp != new.pp {
                nutrition_events.push(world::physical_power(current.object_id, new.pp)?);
            }
            if !old.poisoned && new.poisoned { ailment_notices.push("독에 걸렸습니다. 해독포션이나 의술의 해독을 사용하세요."); }
            if !old.typhoid && new.typhoid { ailment_notices.push("장티푸스에 걸렸습니다. 장티푸스약이나 의술의 질병치료를 사용하세요."); }
            // Remove the old category before adding a replacement. Original
            // removal clears the category, including a newly added disease.
            for definition in old.ailments() {
                if !new.ailments().contains(&definition) { nutrition_events.push(world::ailment_effect(current.object_id,0x1d,definition)?); }
            }
            for definition in new.ailments() {
                if !old.ailments().contains(&definition) { nutrition_events.push(world::ailment_effect(current.object_id,0x1c,definition)?); }
            }
        }
        if previous.map != current.map {
            self.projectiles.clear();
            self.cancel_casts();
        } else if (previous.x, previous.y, previous.z) != (current.x, current.y, current.z)
            || previous.hp != current.hp
            || previous.battle_mode != current.battle_mode
        {
            self.cancel_casts();
        }
        self.character = character;
        for notice in ailment_notices { out.push(self.say(notice)?); }
        if !nutrition_events.is_empty() {
            out.push(world::batch(
                self.character.actor.object_id,
                &nutrition_events,
                false,
            )?);
        }
        if previous_revision != self.character.revision {
            self.invalidate_chat_quote();
        }
        self.expire_interaction(clock);
        self.shop_after_character_change(previous_revision, clock, out)?;
        self.native_after_change(clock, out)
    }
    pub(in crate::local) fn native_after_change(
        &mut self,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if self.native.as_ref().is_some_and(|c| c.phase == Phase::Shop) && self.shop_processing() {
            return Ok(());
        }
        if self.native.as_ref().is_some_and(|context| {
            context.state == State::Open
                && (self.character.revision != context.revision
                    || !self.native_current(context, clock))
        }) {
            self.close_native(
                Some("상태가 바뀌어 선택이 만료됐습니다. NPC를 다시 선택하세요."),
                false,
                clock,
                out,
            )?;
        }
        Ok(())
    }
    pub(super) fn close_native(
        &mut self,
        notice: Option<&str>,
        discard: bool,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if self.native.is_some() && self.shop_active() {
            self.shop_close(notice, &[], clock, out)?;
            if discard {
                self.native = None;
            }
            return Ok(());
        }
        if self.native.as_ref().is_some_and(|c|c.phase==Phase::Bank) { self.cancel_drag(false,out)?; }
        let Some(context) = self.native.as_mut() else {
            return Ok(());
        };
        if let Some(intent) = context
            .intent
            .as_mut()
            .filter(|i| i.state == IntentState::Issued)
        {
            intent.state = IntentState::Cancelled;
        }
        if context.state == State::Open {
            context.state = State::Closing;
            context.close_deadline = Some(clock.monotonic + 5.0);
            out.push(menu::close(
                self.character.actor.object_id,
                context.wire_id,
            )?);
        }
        if let Some(notice) = notice {
            out.push(self.say(notice)?);
        }
        if discard {
            self.native = None;
        }
        Ok(())
    }
    pub(super) fn expire_native(&mut self, clock: Clock, out: &mut Frames) -> Result<bool> {
        let Some(context) = self.native.as_ref() else {
            return Ok(false);
        };
        if context.state == State::Closing {
            if context
                .close_deadline
                .is_some_and(|deadline| clock.monotonic >= deadline)
            {
                self.cancel_drag(false, out)?;
                self.native = None;
                self.close_interaction();
                let c = &self.character.actor;
                let population = Population {
                    encounters: self.store.load_encounters(c.id, &c.map)?,
                    npcs: if self.arrow_control {
                        self.store.ensure_city_npcs(c.id, &c.map)?
                    } else {
                        self.store.ensure_npcs(c.id, &c.map)?
                    },
                    corpses: self.store.load_corpses(c.id, &c.map, clock.epoch_ms)?,
                    tactics: self.load_tactics(&c.map, clock)?,
                };
                let load = world::map_change(c, 0)?;
                let frame = population.frame(&self.character)?;
                self.install_population(population, clock);
                self.pending = Some(Pending {
                    character: self.character.clone(),
                    population: self.population.clone(),
                    deadline: clock.monotonic + 60.0,
                    kind: Travel::Entry { local: false },
                    origin: None,
                    committed: true,
                });
                self.ready = false;
                self.prepare_effects(&self.character.clone(), clock);
                out.extend([load, frame]);
                return Ok(true);
            }
        } else if !self.native_current(context, clock)
            || self.character.revision != context.revision
        {
            self.close_native(
                Some("대화가 만료됐습니다. NPC를 다시 선택하세요."),
                false,
                clock,
                out,
            )?;
        }
        Ok(false)
    }
    fn native_choice(&self, row: &Npc) -> Result<(String, Option<Verb>, Option<String>)> {
        let owner = self.character.actor.id;
        let (key,verb,notice) = match row.npc_key.as_str() {
            key if self.bank_enabled && crate::store::npcs::is_banker(key) && self.character.actor.bank => (menu::BANK_KEY,None,Some("은행 보관함은 두 도시에서 공유합니다. 왼쪽 은행과 오른쪽 가방 사이로 물품을 옮기세요.".into())),
            "K07/instructor" => {
                let (quest,_,_) = self.store.quest_status(owner)?;
                match quest {
                    None => ("임무 수락",Some(Verb::Accept),None),
                    Some(q) if q.state == "active" => ("임무 납품",Some(Verb::Turnin),None),
                    _ if !self.store.equipment_reward_claimed(owner,economy::BUCKLER_GRANT)? =>
                        ("버클러 보상",Some(Verb::Reward),None),
                    _ if !self.store.equipment_reward_claimed(owner,economy::DAGGER_GRANT)? =>
                        ("대거 보상",Some(Verb::Dagger),None),
                    _ if self.arrow_control => {
                        match self.store.journey_status(owner)?.state.as_str() {
                            "unaccepted" => ("임무 수락",Some(Verb::JourneyAccept),Some("네 도시 탐험: 스피노·문트·셀리안·헬로스를 방문하고 조교에게 돌아오세요. 보상 400골드. 로컬 복원 임무입니다.".into())),
                            "active" => ("임무 납품",Some(Verb::JourneyTurnin),Some(self.journey_notice()?)),
                            _ => ("모험 안내",None,Some("네 도시 탐험을 완료했습니다. 던전 탐험을 이어가세요. journey로 기록을 확인할 수 있습니다.".into())),
                        }
                    },
                    _ => ("모험 안내",None,Some("임무와 장비 보상을 완료했습니다. !quest 로 상태를 확인하세요.".into())),
                }
            },
            "M07/yahya" if self.arrow_control && self.native_shop_enabled => ("스틸레토우 구입 (75골드)",Some(Verb::Stiletto),Some("야흐야 무구점: 분류에서 장비를 고르고 가격과 착용 조건을 확인하세요. 종류마다 하나씩 소유할 수 있습니다. 양손검과 방패, 레깅과 부츠는 함께 장착할 수 없습니다.".into())),
            "M07/yahya" => ("잡화상 안내",None,Some("야흐야의 무구점입니다. 현재 이 접속에서는 장비 거래를 이용할 수 없습니다.".into())),
            key if crate::store::npcs::is_potion_merchant(key) && self.native_shop_enabled => ("포션 구입",Some(Verb::Buy),None),
            key if crate::store::npcs::is_potion_merchant(key) => ("포션 거래 안내",None,Some(format!("talk {}와 shop {}에서 이용하세요.",row.display_name,row.display_name))),
            "K07/food" if self.native_sell_enabled => ("닭고기 판매",Some(Verb::Sell),None),
            "K07/food" => ("재료 판매 안내",None,Some("올가 거래는 !talk 올가와 !sell 닭고기에서 이용하세요.".into())),
            "K07/general_store" if self.native_loot_shop_enabled => ("전리품 판매",Some(Verb::Sell),Some(if self.infected_hunt {
                "뼈 7골드, 가죽 13골드, 오크의 귀 18골드, 핏덩어리 25골드, 고블린의 주머니 15골드, 산화액 5골드, 썩은살점 15골드. 가방에서 판매할 물건 한 개를 선택하세요."
            } else if self.frontier_hunt {
                "뼈 7골드, 가죽 13골드, 오크의 귀 18골드, 아케론의 핏덩어리 25골드, 고블린의 주머니 15골드. 가방에서 판매할 물건 한 개를 선택하세요."
            } else if self.regional_hunt {
                "뼈 1개 7골드, 가죽 1개 13골드, 아케론의 핏덩어리 1개 25골드. 가방에서 선택하세요. 제임스의 전리품 매입은 로컬 복원 설정입니다."
            } else {
                "뼈 1개 7골드, 아케론의 핏덩어리 1개 25골드. 가방에서 선택하세요. 제임스의 전리품 매입은 로컬 복원 설정입니다."
            }.into())),
            "K07/general_store" => ("잡화상 안내",None,Some("제임스 잡화상입니다. 현재 상품은 준비 중입니다. 회복약은 남쪽 켈리 약국에서 구입하세요.".into())),
            _ => return Err(Error("unsupported native NPC")),
        };
        Ok((key.into(), verb, notice))
    }
    pub(super) fn open_native(&mut self, npc: u32, clock: Clock, out: &mut Frames) -> Result<()> {
        self.cancel_casts();
        if !self.native_enabled {
            return self.open_interaction(npc, clock, out);
        }
        if let Some(context) = &self.native {
            if context.state == State::Open {
                self.close_native(
                    Some("현재 대화를 닫은 뒤 NPC를 다시 선택하세요."),
                    false,
                    clock,
                    out,
                )?;
            } else {
                out.push(self.say("대화창이 닫히면 NPC를 다시 선택하세요.")?);
            }
            return Ok(());
        }
        let row = self.population.npcs.iter().find(|n| n.wire_id == npc);
        let c = &self.character.actor;
        let valid = row.is_some_and(|r| crate::store::npcs::valid_placement(r) && within(c, r));
        if !valid
            || !self.ready
            || self.pending.is_some()
            || self.held_item.is_some()
            || c.battle_mode != 0
        {
            out.push(self.say("대상 NPC 가까이에서 빈손·평화 상태로 대화하세요.")?);
            return Ok(());
        }
        let row = row.ok_or(Error("NPC disappeared"))?;
        if crate::store::npcs::is_banker(&row.npc_key) && (!self.bank_enabled || c.hp==0) {
            out.push(self.say(if c.hp==0 {"살아 있는 상태에서 은행을 이용하세요."}
                else {"은행을 이용하려면 최신 실행기로 다시 시작하세요."})?);
            return Ok(());
        }
        let (key, verb, notice) = self.native_choice(row)?;
        let opening = if c.nutrition.is_some()
            && self.native_shop_enabled
            && crate::store::npcs::is_potion_merchant(&row.npc_key)
        {
            if self.higher_potions {
                menu::pharmacy_open(c.object_id,npc,self.store.ailments_enabled()?,self.return_orbs)?
            } else {
            let mut choices=vec![key.as_str(),menu::FOOD_MEDICINE_KEY];
            if self.store.ailments_enabled()? { choices.extend([menu::TYPHOID_MEDICINE_KEY,menu::ANTIDOTE_KEY]); }
            if self.return_orbs { choices.extend(rules::RETURN_ORBS.iter().map(|o|o.key)); }
            menu::open_actions(c.object_id, npc, &choices)?
            }
        } else if row.npc_key == "M07/yahya" && self.arrow_control && self.native_shop_enabled {
            menu::equipment_trade_open(
                c.object_id,
                npc,
                self.store.armor_enabled()?,
                self.archery_control,
                self.equipment_sale,
            )?
        } else {
            menu::open(c.object_id, npc, &key)?
        };
        let journey_notice = notice.clone().filter(|_| {
            matches!(
                verb,
                Some(Verb::JourneyAccept | Verb::JourneyTurnin | Verb::Stiletto)
            ) || (verb == Some(Verb::Sell) && row.npc_key == "K07/general_store")
        });
        self.interaction = None;
        self.native_epoch = self
            .native_epoch
            .checked_add(1)
            .ok_or(Error("native menu epoch exhausted"))?;
        self.native = Some(Context {
            state: State::Open,
            phase: Phase::WaitSelection,
            owner_id: c.id,
            npc_key: row.npc_key.clone(),
            wire_id: npc,
            map: c.map.clone(),
            config_revision: row.config_revision,
            epoch: self.native_epoch,
            revision: self.character.revision,
            action_key: key,
            verb,
            notice,
            provided: BTreeSet::from(["#init".into()]),
            intent: None,
            // Reading and revisiting a cached catalog page sends no request.
            // Give browsing five minutes; actual purchase intents stay short.
            expires: clock.monotonic
                + if crate::store::npcs::is_banker(&row.npc_key) || row.npc_key == "M07/yahya" || self.higher_potions && crate::store::npcs::is_potion_merchant(&row.npc_key) {
                    300.0
                } else {
                    30.0
                },
            close_deadline: None,
        });
        self.shop = None;
        out.push(opening);
        if let Some(text) = journey_notice {
            out.push(self.say(&text)?);
        }
        Ok(())
    }
    fn native_token(&mut self) -> Result<[u32; 2]> {
        if self.native_used_tokens.len() >= 4096 {
            return Err(Error("native menu intent limit; reconnect"));
        }
        for _ in 0..16 {
            let token = (self.token_source)()?;
            if token.iter().all(|n| (1..=0x7fffffff).contains(n))
                && self.native_used_tokens.insert(token)
            {
                return Ok(token);
            }
        }
        Err(Error("native menu token collision; reconnect"))
    }
    pub(super) fn native_body(
        &mut self,
        payload: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let mut reader = Archive::new(&payload[4..]);
        if reader.byte()? != 0 {
            return Err(Error("invalid native body flag"));
        }
        let bytes = reader.cstring_bytes()?;
        reader.finish()?;
        if bytes.is_empty() || bytes.len() > 64 || bytes.contains(&0) {
            return Err(Error("invalid native body key"));
        }
        let key = wire::decode_ansi(bytes)?;
        if wire::encode_ansi(&key)? != bytes {
            return Err(Error("noncanonical native body key"));
        }
        let player = self.character.actor.object_id;
        let npc = self.native.as_ref().map_or(player, |c| c.wire_id);
        if !self.native.as_ref().is_some_and(|c| {
            c.state == State::Open
                && self.native_current(c, clock)
                && self.character.revision == c.revision
        }) {
            if self.native.as_ref().is_some_and(|c| c.state == State::Open) {
                self.close_native(
                    Some("대화가 만료됐습니다. NPC를 다시 선택하세요."),
                    false,
                    clock,
                    out,
                )?;
            }
            out.push(menu::release(player, npc, None)?);
            return Ok(());
        }
        // The visible Close key remains available after DoBuy/DoSell moves
        // the context into Shop. Use the authoritative cleanup path so a
        // selected sale item and the native cursor are restored together.
        if key == "닫기" && (self.shop_active() || self.bank_context(clock).is_some()) {
            self.close_native(None, false, clock, out)?;
            return Ok(());
        }
        let context = self
            .native
            .as_ref()
            .ok_or(Error("native context disappeared"))?;
        if self.bank_enabled && self.character.actor.bank && crate::store::npcs::is_banker(&context.npc_key)
            && key==menu::BANK_KEY && context.phase==Phase::WaitSelection
            && !context.provided.contains(&key) {
            let context=self.native.as_mut().ok_or(Error("bank context disappeared"))?;
            context.phase=Phase::Bank;context.provided.insert(key.clone());
            out.push(menu::body(player,npc,&key,None,context.notice.as_deref(),Some(menu::BANK))?);
            return Ok(());
        }
        let armor_enabled = self.store.armor_enabled()?;
        if context.npc_key == "M07/yahya"
            && self.arrow_control
            && self.native_shop_enabled
            && menu::equipment_client_page(&key, armor_enabled, self.archery_control).is_some()
        {
            if context.phase == Phase::WaitSelection && !context.provided.contains(&key) {
                self.native
                    .as_mut()
                    .ok_or(Error("native context disappeared"))?
                    .provided
                    .insert(key.clone());
                out.push(menu::equipment_trade_navigation(
                    player,
                    npc,
                    &key,
                    armor_enabled,
                    self.archery_control,
                    self.equipment_sale,
                )?);
            } else {
                out.push(menu::release(player, npc, None)?);
            }
            return Ok(());
        }
        let pharmacy=self.higher_potions && self.native_shop_enabled
            && self.character.actor.nutrition.is_some()
            && crate::store::npcs::is_potion_merchant(&context.npc_key);
        if pharmacy && menu::pharmacy_page(&key,self.store.ailments_enabled()?,self.return_orbs).is_some() {
            if context.phase==Phase::WaitSelection && !context.provided.contains(&key) {
                self.native.as_mut().ok_or(Error("native context disappeared"))?.provided.insert(key.clone());
                out.push(menu::pharmacy_navigation(player,npc,&key,self.store.ailments_enabled()?,self.return_orbs)?);
            } else {out.push(menu::release(player,npc,None)?);}
            return Ok(());
        }
        let potion=rules::POTIONS.iter().skip(2).find(|p|p.key==key).filter(|_|pharmacy);
        let equipment_sale = key == menu::EQUIPMENT_SELL_KEY
            && self.equipment_sale
            && context.npc_key == "M07/yahya"
            && self.native_sell_enabled;
        let orb=rules::RETURN_ORBS.iter().find(|o|o.key==key).filter(|_|self.return_orbs
            && self.native_shop_enabled && crate::store::npcs::is_potion_merchant(&context.npc_key));
        let medicine_definition=menu::medicine_definition(&key);
        let food_medicine = medicine_definition.is_some()
            && (medicine_definition==Some(174) || self.store.ailments_enabled()?)
            && self.character.actor.nutrition.is_some()
            && self.native_shop_enabled
            && crate::store::npcs::is_potion_merchant(&context.npc_key);
        let sword = crate::equipment::from_key(&key)
            .filter(|_| {
                context.npc_key == "M07/yahya" && self.arrow_control && self.native_shop_enabled
            })
            .filter(|w| w.knowledge != rules::BOW_ID || self.archery_control);
        let ammunition = [70, 71]
            .into_iter()
            .find(|d| crate::equipment::ammo_key(*d) == Some(key.as_str()))
            .filter(|_| {
                context.npc_key == "M07/yahya" && self.archery_control && self.native_shop_enabled
            });
        let armor = crate::equipment::armor_from_key(&key).filter(|_| {
            armor_enabled
                && context.npc_key == "M07/yahya"
                && self.arrow_control
                && self.native_shop_enabled
        });
        if context.provided.contains(&key)
            || !food_medicine
                && !equipment_sale
                && orb.is_none()
                && potion.is_none()
                && sword.is_none()
                && armor.is_none()
                && ammunition.is_none()
                && ![context.action_key.as_str(), "닫기"].contains(&key.as_str())
            || context.phase != Phase::WaitSelection
        {
            out.push(menu::release(player, npc, None)?);
            return Ok(());
        }
        let verb = if equipment_sale {
            Some(Verb::Sell)
        } else if let Some(potion)=potion {
            Some(Verb::HigherPotion(potion.definition))
        } else if let Some(orb)=orb {
            Some(Verb::ReturnOrb(orb.definition))
        } else if food_medicine {
            Some(Verb::FoodMedicine(medicine_definition.ok_or(Error("missing medicine selection"))?))
        } else if let Some(definition) = ammunition {
            Some(Verb::Ammunition(definition))
        } else if let Some(armor) = armor {
            Some(Verb::Armor(armor.definition))
        } else if let Some(sword) = sword {
            Some(if sword.definition == 59 {
                Verb::Stiletto
            } else if sword.knowledge != rules::SWORD_ID {
                Verb::Weapon(sword.definition)
            } else {
                Verb::Sword(sword.definition)
            })
        } else {
            context.verb.filter(|_| key == context.action_key)
        };
        if matches!(verb, Some(Verb::Buy | Verb::Sell)) {
            if equipment_sale {
                let c = self
                    .native
                    .as_mut()
                    .ok_or(Error("native context disappeared"))?;
                c.action_key = key.clone();
                c.verb = Some(Verb::Sell);
                c.expires = c.expires.min(clock.monotonic + 30.0);
            }
            self.native
                .as_mut()
                .ok_or(Error("native context disappeared"))?
                .provided
                .insert(key.clone());
            self.begin_shop_quote()?;
            out.push(menu::body(
                player,
                npc,
                &key,
                None,
                None,
                Some(if verb == Some(Verb::Sell) {
                    menu::SELL
                } else {
                    menu::BUY
                }),
            )?);
            return Ok(());
        }
        let token = if verb.is_some() {
            Some(self.native_token()?)
        } else {
            None
        };
        let context = self
            .native
            .as_mut()
            .ok_or(Error("native context disappeared"))?;
        if food_medicine || orb.is_some() || potion.is_some() || sword.is_some() || armor.is_some() || ammunition.is_some() {
            context.action_key = key.clone();
            context.verb = verb;
        }
        context.provided.insert(key.clone());
        if let (Some(verb), Some(token)) = (verb, token) {
            context.intent = Some(Intent {
                token,
                owner_id: context.owner_id,
                npc_key: context.npc_key.clone(),
                wire_id: npc,
                map: context.map.clone(),
                epoch: context.epoch,
                key: key.clone(),
                verb,
                revision: context.revision,
                expires: context.expires.min(clock.monotonic + 30.0),
                state: IntentState::Issued,
            });
            context.phase = Phase::WaitIntent;
            out.push(menu::body(player, npc, &key, Some(token), None, None)?);
        } else {
            context.state = State::Closing;
            context.close_deadline = Some(clock.monotonic + 5.0);
            out.push(menu::body(
                player,
                npc,
                &key,
                None,
                if key == "닫기" {
                    None
                } else {
                    context.notice.as_deref()
                },
                None,
            )?);
        }
        Ok(())
    }
    fn native_error(&self, error: Error, verb: Verb) -> Result<String> {
        Ok(match error.0 {
            "SQLite operation failed" => return Err(error),
            "stale character revision" => "저장 상태가 변경되었습니다. 다시 접속하세요.".into(),
            "NPC target changed" | "NPC is distant or placement changed" => {
                "NPC가 멀어졌거나 대화 대상이 변경되었습니다.".into()
            }
            "quest not active" => "수락한 닭고기 임무가 없거나 이미 완료했습니다.".into(),
            "quest requires three carried meats" => "닭고기 3개를 소지품에 모으세요.".into(),
            "gold limit exceeded" => "골드 보유 한도를 넘습니다.".into(),
            "quest material changed" => "임무 재료가 변경되었습니다.".into(),
            "quest changed" => "임무 상태가 변경되었습니다.".into(),
            "quest not completed" => "닭고기 임무를 먼저 완료하세요.".into(),
            "journey requires training quest" => {
                "닭고기 임무를 먼저 완료한 뒤 탐험을 시작하세요.".into()
            }
            "journey not active" => "수락한 탐험 임무가 없거나 이미 보상을 받았습니다.".into(),
            "journey towns missing" => self.journey_notice()?,
            "bag is full" => "가방이 가득 찼습니다. 공간을 만든 뒤 다시 수령하세요.".into(),
            "insufficient gold" if matches!(verb,Verb::ReturnOrb(_)) => {
                "귀환구슬 한 개 구입에는 300골드가 필요합니다.".into()
            }
            "insufficient gold" if matches!(verb,Verb::FoodMedicine(_)) => {
                match verb { Verb::FoodMedicine(id)=>format!("{} 한 개 구입에는 {}골드가 필요합니다.",rules::medicine_name(id)?,rules::medicine_price(id)?),_=>unreachable!() }
            }
            "insufficient gold" if matches!(verb,Verb::HigherPotion(_)) => {
                let Verb::HigherPotion(id)=verb else {unreachable!()};
                let spec=rules::higher_potion(id).ok_or(Error("unsupported higher potion"))?;
                format!("{} 한 개 구입에는 {}골드가 필요합니다.",spec.name,spec.price)
            }
            "insufficient gold" => match verb {
                Verb::Ammunition(_) => "탄약 20개 구입에는 20골드가 필요합니다.".into(),
                Verb::Armor(id) => {
                    let spec =
                        crate::equipment::armor(id).ok_or(Error("unsupported armor stock"))?;
                    format!("{} 구입에는 {}골드가 필요합니다.", spec.name, spec.price)
                }
                Verb::Sword(id) | Verb::Weapon(id) => {
                    let spec =
                        crate::equipment::weapon(id).ok_or(Error("unsupported weapon stock"))?;
                    format!("{} 구입에는 {}골드가 필요합니다.", spec.name, spec.price)
                }
                _ => "스틸레토우 구입에는 75골드가 필요합니다.".into(),
            },
            "potion stacks already full" if matches!(verb,Verb::ReturnOrb(_)) => "귀환구슬 묶음이 가득 찼습니다. 한 묶음은 최대 20개입니다.".into(),
            "potion stacks already full" => "같은 종류의 포션·약 묶음이 가득 찼습니다. 한 묶음은 최대 5개입니다.".into(),
            "stiletto already owned" => "이미 스틸레토우를 소유하고 있습니다.".into(),
            "sword already owned" => "이미 같은 종류의 검을 소유하고 있습니다.".into(),
            "axe already owned" => "이미 같은 종류의 도끼를 소유하고 있습니다.".into(),
            "blunt already owned" => "이미 같은 종류의 둔기·스태프를 소유하고 있습니다.".into(),
            "spear already owned" => "이미 같은 종류의 창을 소유하고 있습니다.".into(),
            "bow already owned" => "이미 같은 종류의 활·석궁을 소유하고 있습니다.".into(),
            "armor already owned" => "이미 같은 종류의 방어구를 소유하고 있습니다.".into(),
            "equipment purchase requires peace mode" => {
                "살아 있는 캐릭터가 평화 상태에서 구입할 수 있습니다.".into()
            }
            "undefined race" => "이 부족은 대거를 사용할 수 없습니다.".into(),
            "equipment reward already owned or claimed" => {
                let (name, grant) = if verb == Verb::Dagger {
                    ("대거", economy::DAGGER_GRANT)
                } else {
                    ("버클러", economy::BUCKLER_GRANT)
                };
                if self
                    .store
                    .equipment_reward_claimed(self.character.actor.id, grant)?
                {
                    format!("{name} 보상은 이미 수령했습니다.")
                } else {
                    format!("이미 {name}를 소유하고 있습니다.")
                }
            }
            _ => error.0.into(),
        })
    }
    pub(super) fn native_intent(
        &mut self,
        payload: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let mut r = Archive::new(&payload[4..]);
        let token = [r.dword()?, r.dword()?];
        r.finish()?;
        if token.iter().any(|n| !(1..=0x7fffffff).contains(n)) {
            return Err(Error("invalid native intent values"));
        }
        let Some(context) = self
            .native
            .as_ref()
            .filter(|c| c.state == State::Open && c.phase == Phase::WaitIntent)
        else {
            return Ok(());
        };
        let Some(intent) = context
            .intent
            .as_ref()
            .filter(|i| i.state == IntentState::Issued && i.token == token)
            .cloned()
        else {
            return Ok(());
        };
        let current = self.native_current(context, clock)
            && self.character.revision == intent.revision
            && clock.monotonic < intent.expires
            && intent.owner_id == context.owner_id
            && intent.npc_key == context.npc_key
            && intent.wire_id == context.wire_id
            && intent.map == context.map
            && intent.epoch == context.epoch
            && intent.key == context.action_key
            && Some(intent.verb) == context.verb;
        let context = self
            .native
            .as_mut()
            .ok_or(Error("native context disappeared"))?;
        context.state = State::Closing;
        context.close_deadline = Some(clock.monotonic + 5.0);
        context
            .intent
            .as_mut()
            .ok_or(Error("native intent disappeared"))?
            .state = if current {
            IntentState::Consumed
        } else {
            IntentState::Cancelled
        };
        let player = self.character.actor.object_id;
        if !current {
            out.push(menu::release(
                player,
                intent.wire_id,
                Some("상태가 바뀌어 선택이 만료됐습니다. NPC를 다시 선택하세요."),
            )?);
            return Ok(());
        }
        let result = self.commit_quest(intent.verb, intent.revision, intent.wire_id);
        let (character, mut events, notice, drain) = match result {
            Ok(result) => result,
            Err(error) => {
                let text = self.native_error(error, intent.verb)?;
                self.native
                    .as_mut()
                    .and_then(|c| c.intent.as_mut())
                    .ok_or(Error("native intent disappeared"))?
                    .state = IntentState::Failed;
                out.push(menu::release(player, intent.wire_id, Some(&text))?);
                return Ok(());
            }
        };
        self.publish(character, clock, out)?;
        events.extend([
            world::event(player, 0x3c, &wire::cstring(&notice)?),
            world::event(intent.wire_id, 0x61, &[]),
        ]);
        out.push(world::batch(player, &events, false)?);
        if drain {
            self.drain_loot(clock, out)?;
        }
        Ok(())
    }
    fn commit_quest(
        &self,
        verb: Verb,
        revision: i64,
        npc: u32,
    ) -> Result<(SavedCharacter, Frames, String, bool)> {
        let owner = self.character.actor.id;
        let player = self.character.actor.object_id;
        match verb {
            Verb::Ammunition(definition) => {
                let key = trading::random_request_key()?;
                let (c, purchases) = self
                    .store
                    .buy_ammunition(owner, revision, npc, &key, definition)?;
                let mut events = vec![];
                for purchase in purchases {
                    events.push(match purchase {
                        economy::Purchase::New { item } => world::live_item_add(player, &item)?,
                        economy::Purchase::Refill { wire_id, after, .. } => world::event(
                            player,
                            0x39,
                            &[wire_id.to_le_bytes(), u32::from(after).to_le_bytes()].concat(),
                        ),
                    });
                }
                let notice = format!(
                    "{} 20개를 가방에 넣었습니다. 20골드 지불, 잔액 {}골드. 활은 화살, 석궁은 볼트를 가방에 두고 사용하세요.",
                    if definition == 70 { "화살" } else { "볼트" },
                    c.gold
                );
                Ok((c, events, notice, false))
            }
            Verb::Buy | Verb::Sell => Err(Error("shop action cannot use quest intent")),
            Verb::FoodMedicine(definition) | Verb::ReturnOrb(definition) | Verb::HigherPotion(definition) => {
                let context = self
                    .native
                    .as_ref()
                    .ok_or(Error("native context disappeared"))?;
                let mut stacks: Vec<_> = self
                    .items()?
                    .iter()
                    .filter(|i| {
                        i.definition_id == definition && matches!(i.container, 0 | 2)
                    })
                    .collect();
                stacks.sort_by_key(|i| (i.container, i.slot, i.wire_id));
                let orb=rules::return_orb(definition);
                let target_wire_id = stacks
                    .into_iter()
                    .find(|i| i.quantity < if orb.is_some() {20} else {5})
                    .map(|i| i.wire_id);
                let request = economy::BuyRequest {
                    owner,
                    revision,
                    request_key: trading::random_request_key()?,
                    quantity: 1,
                    definition_id: definition,
                    target_wire_id,
                    stock_wire_id: 0,
                    npc_wire_id: npc,
                    npc_key: context.npc_key.clone(),
                };
                let (c, purchase, _) = if orb.is_some() { self.store.buy_return_orb(&request)? } else if rules::higher_potion(definition).is_some() { if self.stack_transfers { self.store.buy_potion_stacks(&request)? } else { self.store.buy_potion(&request)? } } else { self.store.buy_food_medicine(&request)? };
                let events = match purchase {
                    Some(economy::Purchase::New { item }) => {
                        vec![world::live_item_add(player, &item)?]
                    }
                    Some(economy::Purchase::Refill { wire_id, after, .. }) => vec![world::event(
                        player,
                        0x39,
                        &[wire_id.to_le_bytes(), u32::from(after).to_le_bytes()].concat(),
                    )],
                    None => vec![],
                };
                let notice = format!(
                    "{} 한 개를 구입했습니다. {}골드 지불, 잔액 {}골드. 소지품에서 사용하세요.",
                    if let Some(o)=orb {o.name} else if let Some(p)=rules::higher_potion(definition){p.name}else{rules::medicine_name(definition)?},
                    if orb.is_some(){300}else if let Some(p)=rules::higher_potion(definition){p.price}else{rules::medicine_price(definition)?},c.gold
                );
                Ok((c, events, notice, false))
            }
            Verb::Stiletto => {
                let key = trading::random_request_key()?;
                let (c, item) = self.store.buy_stiletto(owner, revision, npc, &key)?;
                let notice = format!(
                    "스틸레토우를 가방에 넣었습니다. 75골드 지불, 잔액 {}골드. 장착 조건: 힘 15·검술 1.",
                    c.gold
                );
                Ok((c, vec![world::live_item_add(player, &item)?], notice, false))
            }
            Verb::Sword(definition) | Verb::Weapon(definition) => {
                let spec = crate::equipment::weapon(definition)
                    .ok_or(Error("unsupported weapon stock"))?;
                let key = trading::random_request_key()?;
                let (c, item) = self
                    .store
                    .buy_weapon(owner, revision, npc, &key, definition)?;
                let notice = format!(
                    "{}를 가방에 넣었습니다. {}골드 지불, 잔액 {}골드. 장착 조건: 힘 {}·{} {}.",
                    spec.name,
                    spec.price,
                    c.gold,
                    spec.strength,
                    spec.knowledge_name(),
                    spec.level
                );
                Ok((c, vec![world::live_item_add(player, &item)?], notice, false))
            }
            Verb::Armor(definition) => {
                let spec =
                    crate::equipment::armor(definition).ok_or(Error("unsupported armor stock"))?;
                let key = trading::random_request_key()?;
                let (c, item) = self
                    .store
                    .buy_armor(owner, revision, npc, &key, definition)?;
                let notice = format!(
                    "{}를 가방에 넣었습니다. {}골드 지불, 잔액 {}골드. 장착 조건: 힘 {}.",
                    spec.name, spec.price, c.gold, spec.strength
                );
                Ok((c, vec![world::live_item_add(player, &item)?], notice, false))
            }
            Verb::JourneyAccept => {
                let (c, created) = self.store.accept_journey(owner, revision, npc)?;
                Ok((c,vec![],if created {
                    "네 도시 탐험을 시작합니다. 스피노(K07)에서 출발해 문트(L12)·셀리안(I09)·헬로스(M07)를 방문한 뒤 조교에게 돌아오세요. journey로 진행 확인. 보상 400골드."
                } else { "이미 수락했거나 완료한 탐험입니다. journey로 확인하세요." }.into(),false))
            }
            Verb::JourneyTurnin => {
                let c = self.store.finish_journey(owner, revision, npc)?;
                let notice = format!(
                    "네 도시 탐험 완료. 보상 {}골드, 잔액 {}골드.",
                    crate::store::journey::REWARD,
                    c.gold
                );
                Ok((c, vec![], notice, false))
            }
            Verb::Accept => {
                let (c, created) = self.store.accept_quest(owner, revision, npc)?;
                Ok((
                    c,
                    vec![],
                    if created {
                        "닭고기 3개를 모아 다시 오세요."
                    } else {
                        "이미 수락했거나 완료한 임무입니다. !quest 로 확인하세요."
                    }
                    .into(),
                    false,
                ))
            }
            Verb::Turnin => {
                let (c, ids) = self.store.turnin_quest(owner, revision, npc)?;
                let mut events = vec![];
                for id in ids {
                    let body: Vec<u8> =
                        [world::UNASSIGNED_ID, world::UNASSIGNED_ID, 135, 1, player]
                            .into_iter()
                            .flat_map(u32::to_le_bytes)
                            .collect();
                    events.extend([
                        world::event(player, 0x20, &body),
                        world::event(player, 0x22, &id.to_le_bytes()),
                    ]);
                }
                let notice = format!(
                    "닭고기 3개 납품 완료. 보상 {}골드, 잔액 {}골드.",
                    economy::QUEST_REWARD,
                    c.gold
                );
                Ok((c, events, notice, true))
            }
            Verb::Reward | Verb::Dagger => {
                let definition = if verb == Verb::Dagger { 50 } else { 113 };
                let (c, item) = self
                    .store
                    .claim_equipment(owner, revision, npc, definition)?;
                let text = if definition == 50 {
                    "대거 보상을 가방에 지급했습니다. 장착에는 힘 10과 검술 수준 1이 필요합니다."
                } else {
                    "버클러 보상을 가방에 지급했습니다. 착용에는 힘 15가 필요합니다."
                };
                Ok((
                    c,
                    vec![world::live_item_add(player, &item)?],
                    text.into(),
                    false,
                ))
            }
        }
    }
    pub(super) fn bank_context(&self,clock:Clock)->Option<(String,u32)> {
        self.native.as_ref().filter(|c|c.state==State::Open && c.phase==Phase::Bank
            && c.revision==self.character.revision && self.native_current(c,clock)
            && crate::store::npcs::is_banker(&c.npc_key)).map(|c|(c.npc_key.clone(),c.wire_id))
    }
    pub(super) fn bank_committed(&mut self,revision:i64)->Result<()> {
        let c=self.native.as_mut().filter(|c|c.state==State::Open && c.phase==Phase::Bank)
            .ok_or(Error("bank context disappeared"))?;
        if self.character.revision.checked_add(1)!=Some(revision) {return Err(Error("bank revision gap"));}
        c.revision=revision;Ok(())
    }
    pub(super) fn native_ack(&mut self, payload: &[u8]) -> Result<()> {
        if payload.len() != 4 {
            return Err(Error("invalid native close acknowledgement"));
        }
        if self
            .native
            .as_ref()
            .is_some_and(|c| matches!(c.phase,Phase::Shop|Phase::Bank) && c.state == State::Open)
        {
            return Ok(());
        }
        self.native = None;
        Ok(())
    }

    pub(super) fn journey_notice(&self) -> Result<String> {
        let progress = self.store.journey_status(self.character.actor.id)?;
        let state = match progress.state.as_str() {
            "active" => "진행 중",
            "completed" => "보상 수령 완료",
            _ => "미수락",
        };
        let towns = crate::store::journey::TOWNS
            .iter()
            .map(|(map, name)| {
                format!(
                    "{name}({map}) {}",
                    if progress.visited.iter().any(|v| v == map) {
                        "방문"
                    } else {
                        "미방문"
                    }
                )
            })
            .collect::<Vec<_>>()
            .join(" / ");
        Ok(format!(
            "네 도시 탐험 {state}: {towns}. 모두 방문한 뒤 스피노 조교에게 돌아오세요."
        ))
    }
}
