//! Native shop lifetimes over the v21 local economy. UI packets authorize a
//! single quote; only the atomic store changes the inventory or wallet.
use super::*;
use crate::shop::{self, Control, PotionControl, SellControl, Wallet};
use economy::{BuyRequest, Purchase, SellRequest, SoldItem};
use serde::{Serializer, ser::SerializeMap};

#[derive(Clone, Copy, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum QuoteState {
    OpenPending,
    Issued,
    Processing,
    Committed,
    Closing,
    Closed,
}

// Preserve bag order for count restoration, while matching Python's JSON map.
#[derive(Clone)]
struct Eligible(Vec<(u32, (u8, u16))>);
impl Serialize for Eligible {
    fn serialize<S: Serializer>(&self, serializer: S) -> std::result::Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (id, location) in &self.0 {
            map.serialize_entry(id, location)?;
        }
        map.end()
    }
}
#[derive(Clone, Serialize)]
struct PotionOffer {
    stock_wire_id: u32,
    maximum: u16,
    target_wire_id: Option<u32>,
}
#[derive(Clone, Serialize)]
pub(in crate::local) struct Quote {
    state: QuoteState,
    epoch: u32,
    owner_id: u32,
    revision: i64,
    menu_epoch: u64,
    npc_wire_id: u32,
    npc_key: String,
    map: String,
    verb: Verb,
    stock_wire_id: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    magic_offer: Option<PotionOffer>,
    expires: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    maximum: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    target_wire_id: Option<Option<u32>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    request_key: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    eligible: Option<Eligible>,
    #[serde(skip)]
    eligible_definitions: Vec<(u32, u16)>,
}
pub(in crate::local) fn random_request_key() -> Result<String> {
    let mut bytes = [0; 16];
    getrandom::fill(&mut bytes).map_err(|_| Error("shop entropy unavailable"))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
fn sell_items(c: &SavedCharacter, loot: bool, regional: bool, frontier: bool, infected: bool, casters: bool, equipment: bool) -> Eligible {
    Eligible(
        c.actor
            .items
            .iter()
            .flatten()
            .filter(|i| {
                (i.container, i.quantity, i.color) == (0, 1, if equipment { 255 } else { 0 })
                    && if equipment {
                        crate::equipment::sale_price(i.definition_id).is_some()
                    } else if loot {
                        matches!(i.definition_id, 2031 | 2054)
                            || regional && i.definition_id == 2033
                            || frontier && matches!(i.definition_id, 2035 | 2061)
                            || infected && matches!(i.definition_id, 2030 | 2037)
                            || casters && i.definition_id==2059
                    } else {
                        i.definition_id == 135
                    }
            })
            .map(|i| (i.wire_id, (i.slot, i.quantity)))
            .collect(),
    )
}
fn potion_capacity(
    items: &[world::Item],
    definition: u16,
    gold: u32,
    price: u32,
    extra_stacks: bool,
) -> (u16, Option<u32>) {
    let mut stacks: Vec<_> = items
        .iter()
        .filter(|i| i.definition_id == definition && matches!(i.container, 0 | 2))
        .collect();
    stacks.sort_by_key(|i| (i.container, i.slot, i.wire_id));
    let partial = stacks.iter().find(|i| i.quantity < 5);
    let free_slot = (0..42).any(|s| !items.iter().any(|i| i.container == 0 && i.slot == s));
    let capacity = partial.map_or(
        if (stacks.is_empty() || extra_stacks) && free_slot { 5 } else { 0 },
        |i| 5 - i.quantity,
    );
    (
        u32::from(capacity).min(gold / price) as u16,
        partial.map(|i| i.wire_id),
    )
}
impl LocalWorld<'_> {
    pub fn configure_equipment_sale(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (enabled && (!self.native_loot_shop_enabled || !self.stack_transfers)) {
            return Err(Error("equipment sale requires modern guarded runtime"));
        }
        self.equipment_sale = enabled;
        Ok(())
    }

    pub fn configure_loot_shop(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (enabled && (!self.native_potions_enabled || !self.arrow_control)) {
            return Err(Error("loot shop requires guarded potion and arrow runtime"));
        }
        self.native_loot_shop_enabled = enabled;
        Ok(())
    }
    /// The transport must validate the corresponding runtime patches first.
    pub fn configure_shop(
        &mut self,
        enabled: bool,
        sell: bool,
        potions: bool,
        session: u32,
    ) -> Result<()> {
        if self.entered
            || (enabled && !self.native_enabled)
            || (sell && !enabled)
            || (potions && !sell)
            || session == 0
        {
            return Err(Error("invalid shop configuration"));
        }
        self.native_shop_enabled = enabled;
        self.native_sell_enabled = sell;
        self.native_potions_enabled = potions;
        self.session_id = session;
        Ok(())
    }
    pub fn diagnostic_request_key_source(&mut self, source: fn() -> Result<String>) -> Result<()> {
        if self.entered {
            return Err(Error("shop key configuration after entry"));
        }
        self.request_key_source = source;
        Ok(())
    }
    fn wallet(&self) -> Wallet {
        Wallet {
            session: self.session_id,
            owner: self.character.actor.object_id,
            revision: self.character.revision as u64,
            gold: self.character.gold,
        }
    }
    pub(in crate::local) fn shop_active(&self) -> bool {
        self.shop
            .as_ref()
            .is_some_and(|q| q.state != QuoteState::Closed)
    }
    pub(in crate::local) fn shop_processing(&self) -> bool {
        self.shop
            .as_ref()
            .is_some_and(|q| q.state == QuoteState::Processing)
    }
    pub(in crate::local) fn shop_wallet(&self, out: &mut Frames) -> Result<()> {
        if self.native_shop_enabled && self.ready && self.pending.is_none() && !self.shop_active() {
            out.push(shop::control(&Control {
                wallet: self.wallet(),
                kind: 1,
                epoch: 0,
                npc: 0,
                stock: 0,
                maximum: 0,
            })?);
        }
        Ok(())
    }
    fn append_menu_close(&mut self, clock: Clock, wire: &mut Vec<u8>) -> Result<()> {
        if let Some(c) = self.native.as_mut().filter(|c| c.state == State::Open) {
            c.state = State::Closing;
            c.close_deadline = Some(clock.monotonic + 5.0);
            wire.extend(menu::close(self.character.actor.object_id, c.wire_id)?);
        }
        Ok(())
    }
    pub(in crate::local) fn shop_close(
        &mut self,
        notice: Option<&str>,
        after: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let Some(q) = self.shop.as_ref().filter(|q| q.state != QuoteState::Closed) else {
            return Ok(());
        };
        if q.verb == Verb::Sell {
            return self.sell_close(notice, None, clock, out);
        }
        let stock = match q.stock_wire_id {
            Some(id) => id,
            None => self
                .store
                .reserve_stock_id(self.character.actor.id, self.character.revision)?,
        };
        let magic_stock = if self.native_potions_enabled {
            Some(match q.magic_offer.as_ref() {
                Some(offer) => offer.stock_wire_id,
                None => self
                    .store
                    .reserve_stock_id(self.character.actor.id, self.character.revision)?,
            })
        } else {
            None
        };
        let q = self.shop.as_mut().ok_or(Error("shop disappeared"))?;
        q.stock_wire_id = Some(stock);
        if let Some(magic_stock) = magic_stock {
            q.magic_offer.get_or_insert(PotionOffer {
                stock_wire_id: magic_stock,
                maximum: 0,
                target_wire_id: None,
            });
        }
        q.state = QuoteState::Closed;
        let (epoch, npc) = (q.epoch, q.npc_wire_id);
        let mut wire = if let Some(magic_stock) = magic_stock {
            shop::potion_control(&PotionControl {
                wallet: self.wallet(),
                kind: 2,
                epoch,
                npc,
                health_stock: stock,
                health_maximum: 0,
                magic_stock,
                magic_maximum: 0,
            })?
        } else {
            shop::control(&Control {
                wallet: self.wallet(),
                kind: 2,
                epoch,
                npc,
                stock,
                maximum: 0,
            })?
        };
        wire.extend(shop::clear_stock(self.character.actor.object_id, npc)?);
        self.append_menu_close(clock, &mut wire)?;
        if let Some(text) = notice {
            wire.extend(self.say(text)?);
        }
        wire.extend(after);
        out.push(wire);
        Ok(())
    }
    pub(in crate::local) fn preserve_shop_after_effect_expiry(
        &mut self, previous: i64, next: i64, menu_epoch: u64, clock: Clock,
    ) -> bool {
        let Some(q) = self.shop.as_mut() else { return true; };
        if q.state == QuoteState::Closed { return true; }
        if !matches!(q.state, QuoteState::OpenPending | QuoteState::Issued)
            || q.revision != previous || q.menu_epoch != menu_epoch
            || clock.monotonic >= q.expires
        {
            return false;
        }
        q.revision = next;
        true
    }
    pub(in crate::local) fn shop_after_character_change(
        &mut self,
        previous_revision: i64,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if !self.native_shop_enabled || !self.ready || self.shop_processing() {
            return Ok(());
        }
        if let Some(q) = self.shop.as_ref().filter(|q| q.state != QuoteState::Closed) {
            if self.character.revision != q.revision
                || !self
                    .native
                    .as_ref()
                    .is_some_and(|c| self.native_current(c, clock))
            {
                self.shop_close(
                    Some("상태가 바뀌어 거래 견적이 종료됐습니다. 다시 선택하세요."),
                    &[],
                    clock,
                    out,
                )?;
            }
        } else if self.character.revision != previous_revision {
            self.shop_wallet(out)?;
        }
        Ok(())
    }
    fn shop_context(&self, clock: Clock) -> bool {
        self.native.as_ref().is_some_and(|c| {
            c.state == State::Open
                && c.phase == Phase::Shop
                && matches!(c.verb, Some(Verb::Buy | Verb::Sell))
                && self.native_current(c, clock)
                && self.character.revision == c.revision
        })
    }
    pub(super) fn begin_shop_quote(&mut self) -> Result<()> {
        if self.shop_active() {
            return Err(Error("another shop is still active"));
        }
        if self.shop_epoch
            >= if self.native_potions_enabled {
                0x7ffffffe
            } else {
                0x7fffffff
            }
        {
            return Err(Error("shop epoch exhausted; reconnect"));
        }
        let c = self.native.as_mut().ok_or(Error("missing shop menu"))?;
        let verb = c
            .verb
            .filter(|v| matches!(v, Verb::Buy | Verb::Sell))
            .ok_or(Error("invalid shop verb"))?;
        self.shop_epoch += 1;
        self.shop = Some(Quote {
            state: QuoteState::OpenPending,
            epoch: self.shop_epoch,
            owner_id: c.owner_id,
            revision: c.revision,
            menu_epoch: c.epoch,
            npc_wire_id: c.wire_id,
            npc_key: c.npc_key.clone(),
            map: c.map.clone(),
            verb,
            stock_wire_id: None,
            magic_offer: None,
            expires: c.expires,
            maximum: None,
            target_wire_id: None,
            request_key: None,
            eligible: None,
            eligible_definitions: vec![],
        });
        c.phase = Phase::Shop;
        Ok(())
    }
    fn sell_offer(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let loot = self.native_loot_shop_enabled
            && self
                .shop
                .as_ref()
                .is_some_and(|q| q.npc_key == "K07/general_store");
        let equipment =
            self.equipment_sale && self.shop.as_ref().is_some_and(|q| q.npc_key == "M07/yahya");
        if !self.native_sell_enabled
            || !self.shop_context(clock)
            || (!equipment && !loot && !self.shop.as_ref().is_some_and(|q| q.npc_key == "K07/food"))
        {
            return Err(Error("sale requires a current Olga menu"));
        }
        let eligible = sell_items(&self.character, loot, self.regional_hunt, self.frontier_hunt, self.infected_hunt, self.caster_hunt, equipment);
        let empty = eligible.0.is_empty();
        let q = self.shop.as_mut().ok_or(Error("shop disappeared"))?;
        q.eligible_definitions = self
            .character
            .actor
            .items
            .iter()
            .flatten()
            .filter(|i| eligible.0.iter().any(|(id, _)| *id == i.wire_id))
            .map(|i| (i.wire_id, i.definition_id))
            .collect();
        q.eligible = Some(eligible);
        if empty {
            return self.sell_close(
                Some(if equipment {
                    "가방에 판매할 일반 무기·방어구가 없습니다. 착용 중인 장비는 벗어서 가방에 넣으세요."
                } else if loot && self.caster_hunt {
                    "가방의 전리품과 비홀더의 촉수를 삽니다."
                } else if loot && self.infected_hunt {
                    "가방의 뼈·가죽·오크의 귀·핏덩어리·고블린의 주머니·산화액·썩은살점을 삽니다."
                } else if loot && self.frontier_hunt {
                    "판매할 전리품을 가방에서 선택하세요. 뼈, 가죽, 오크의 귀, 핏덩어리, 고블린의 주머니를 삽니다."
                } else if loot && self.regional_hunt {
                    "현재 가방에서 뼈, 가죽 또는 핏덩어리 한 개를 새로 선택하세요."
                } else if loot {
                    "가방에 판매할 뼈나 핏덩어리가 없습니다. 단축칸 물건은 가방으로 옮기세요."
                } else {
                    "가방에 판매할 닭고기가 없습니다. 단축칸 물건은 가방으로 옮기세요."
                }),
                None,
                clock,
                out,
            );
        }
        let key = (self.request_key_source)()?;
        let q = self.shop.as_mut().ok_or(Error("shop disappeared"))?;
        q.state = QuoteState::Issued;
        q.request_key = Some(key);
        let (epoch, npc) = (q.epoch, q.npc_wire_id);
        let control = if equipment {
            shop::equipment_sell_control
        } else if loot {
            shop::loot_sell_control
        } else {
            shop::sell_control
        };
        out.push(control(&SellControl {
            wallet: self.wallet(),
            kind: 1,
            epoch,
            npc,
        })?);
        Ok(())
    }
    fn sell_close(
        &mut self,
        notice: Option<&str>,
        sold: Option<&SoldItem>,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let Some(q) = self
            .shop
            .as_ref()
            .filter(|q| !matches!(q.state, QuoteState::Closing | QuoteState::Closed))
        else {
            return Ok(());
        };
        let c = &self.character;
        let fresh = self.store.get(c.actor.slot)?;
        if !fresh.as_ref().is_some_and(|f| {
            f.actor.id == c.actor.id
                && f.revision == c.revision
                && f.actor.items == c.actor.items
                && f.inventory_origins == c.inventory_origins
                && f.gold == c.gold
        }) || q.owner_id != c.actor.id
            || q.map != c.actor.map
        {
            return Err(Error("sale cleanup snapshot changed; reconnect"));
        }
        let loot = q.npc_key == "K07/general_store";
        let equipment = q.npc_key == "M07/yahya";
        let current = sell_items(c, loot, self.regional_hunt, self.frontier_hunt, self.infected_hunt, self.caster_hunt, equipment);
        let eligible = q.eligible.as_ref().unwrap_or(&current);
        let removed = sold.map(|s| s.item.wire_id);
        if eligible
            .0
            .iter()
            .any(|(id, location)| Some(*id) != removed && !current.0.contains(&(*id, *location)))
        {
            return Err(Error("sale selection changed before cleanup; reconnect"));
        }
        if removed.is_some_and(|id| {
            !eligible.0.iter().any(|(wire, _)| *wire == id)
                || c.actor.items.iter().flatten().any(|i| i.wire_id == id)
        }) {
            return Err(Error("sale result is not a committed removal"));
        }
        if q.eligible_definitions.iter().any(|(id, definition)| {
            Some(*id) != removed
                && !c
                    .actor
                    .items
                    .iter()
                    .flatten()
                    .any(|i| i.wire_id == *id && i.definition_id == *definition)
        }) {
            return Err(Error("sale definition changed before cleanup; reconnect"));
        }
        let player = c.actor.object_id;
        let mut events = vec![];
        if sold.is_none() {
            for (id, _) in &eligible.0 {
                let body: Vec<u8> = [*id, 1].into_iter().flat_map(u32::to_le_bytes).collect();
                events.push(world::event(player, 0x39, &body));
            }
        }
        let equipment_definitions: Vec<u32> = crate::equipment::stock()
            .map(|s| u32::from(s.definition))
            .chain(
                crate::equipment::ARMORS
                    .iter()
                    .map(|s| u32::from(s.definition)),
            )
            .collect();
        for definition in if equipment {
            &equipment_definitions[..]
        } else if loot && self.caster_hunt {
            &[2030,2031,2033,2035,2037,2054,2059,2061][..]
        } else if loot && self.infected_hunt {
            &[2030, 2031, 2033, 2035, 2037, 2054, 2061][..]
        } else if loot && self.frontier_hunt {
            &[2031, 2033, 2035, 2054, 2061][..]
        } else if loot && self.regional_hunt {
            &[2031, 2033, 2054][..]
        } else if loot {
            &[2031, 2054][..]
        } else {
            &[135][..]
        } {
            let body: Vec<u8> = [
                world::UNASSIGNED_ID,
                world::UNASSIGNED_ID,
                *definition,
                1,
                player,
            ]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
            events.push(world::event(player, 0x20, &body));
        }
        if let Some(id) = removed {
            events.push(world::event(player, 0x22, &id.to_le_bytes()));
        }
        let (epoch, npc) = (q.epoch, q.npc_wire_id);
        let control = if equipment {
            shop::equipment_sell_control
        } else if loot {
            shop::loot_sell_control
        } else {
            shop::sell_control
        };
        let mut wire = control(&SellControl {
            wallet: self.wallet(),
            kind: 2,
            epoch,
            npc,
        })?;
        wire.extend(world::batch(player, &events, false)?);
        wire.extend(control(&SellControl {
            wallet: self.wallet(),
            kind: 3,
            epoch,
            npc,
        })?);
        self.append_menu_close(clock, &mut wire)?;
        if let Some(text) = notice {
            wire.extend(self.say(text)?);
        }
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Closing;
        out.push(wire);
        // The future transport must terminate on partial sends, never replay
        // this unscoped count/cursor/removal plan against a newer selection.
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Closed;
        Ok(())
    }
    pub(super) fn trade_error(&self, error: Error) -> Result<&'static str> {
        Ok(match error.0 {
            "SQLite operation failed" => return Err(error),
            "stale character revision" => "저장 상태가 변경되었습니다. 다시 접속하세요.",
            "NPC target changed" | "NPC is distant or placement changed" => {
                "NPC가 멀어졌거나 대화 대상이 변경되었습니다."
            }
            "insufficient gold" => "골드가 부족합니다.",
            "potion stacks already full" => "포션 묶음이 이미 가득 찼습니다.",
            "potion quote expired" => {
                let fresh = self.store.get(self.character.actor.slot)?;
                if fresh
                    .iter()
                    .flat_map(|c| c.actor.items.iter().flatten())
                    .any(|i| i.definition_id == 191 && matches!(i.container, 0 | 2))
                {
                    "포션 견적이 현재 소지품과 맞지 않습니다."
                } else {
                    "포션 견적이 만료되었습니다."
                }
            }
            "bag is full" => "소지품에 빈 칸이 없습니다.",
            "item not owned" | "sale item changed" => "판매할 아이템이 변경되었습니다.",
            "native sale selection changed" => "판매창에서 선택한 닭고기와 현재 가방이 다릅니다.",
            "merchant does not buy this item" => "이 상점에서 판매할 수 없는 아이템입니다.",
            "gold limit exceeded" => "골드 보유 한도를 넘습니다.",
            _ => error.0,
        })
    }
    pub(in crate::local) fn native_sell(
        &mut self,
        payload: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if !self.native_sell_enabled {
            return Err(Error("native sale is not enabled"));
        }
        let intent = shop::parse_sell_intent(payload)?;
        let Some(q) = self
            .shop
            .as_ref()
            .filter(|q| {
                q.verb == Verb::Sell && q.epoch == intent.epoch && q.state == QuoteState::Issued
            })
            .cloned()
        else {
            return Ok(());
        };
        let current = self.shop_context(clock)
            && self.native.as_ref().is_some_and(|c| {
                c.verb == Some(Verb::Sell)
                    && q.owner_id == self.character.actor.id
                    && q.menu_epoch == c.epoch
                    && q.map == self.character.actor.map
                    && (q.npc_key == "K07/food"
                        || (self.native_loot_shop_enabled && q.npc_key == "K07/general_store")
                        || (self.equipment_sale && q.npc_key == "M07/yahya"))
            })
            && q.revision == self.character.revision
            && clock.monotonic < q.expires
            && intent.npc == q.npc_wire_id;
        if !current {
            return self.sell_close(
                Some("판매 견적이 만료되었거나 NPC가 변경되었습니다."),
                None,
                clock,
                out,
            );
        }
        if intent.flag == 2 {
            return self.sell_close(Some("판매를 취소했습니다."), None, clock, out);
        }
        let selection = q
            .eligible
            .as_ref()
            .and_then(|e| e.0.iter().find(|(id, _)| *id == intent.item));
        let loot = q.npc_key == "K07/general_store";
        let definition_matches = q.eligible_definitions.iter().any(|(id, definition)| {
            *id == intent.item && u32::from(*definition) == intent.definition
        });
        if intent.quantity != 1 || !definition_matches || selection.is_none() {
            return self.sell_close(
                Some(if q.npc_key == "M07/yahya" {
                    "현재 가방에서 판매할 일반 무기·방어구 한 개를 새로 선택하세요."
                } else if loot {
                    "현재 가방에서 뼈나 핏덩어리 한 개를 새로 선택하세요."
                } else {
                    "현재 가방에서 닭고기 한 개를 새로 선택하세요."
                }),
                None,
                clock,
                out,
            );
        }
        let (_, (slot, count)) = selection.ok_or(Error("sale selection disappeared"))?;
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Processing;
        let result = self.store.sell_item(&SellRequest {
            owner: self.character.actor.id,
            revision: q.revision,
            request_key: q.request_key.ok_or(Error("missing sale key"))?,
            npc_key: q.npc_key.clone(),
            wire_id: intent.item,
            expected_quantity: *count,
            expected_definition: Some(intent.definition as u16),
            npc_wire_id: intent.npc,
            native_slot: Some(*slot),
        });
        let (updated, sold, duplicate) = match result {
            Ok(result) => result,
            Err(e) => {
                let notice = self.trade_error(e)?;
                self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Issued;
                return self.sell_close(Some(notice), None, clock, out);
            }
        };
        self.publish(updated, clock, out)?;
        if duplicate {
            return Err(Error(
                "sale receipt already committed; reconnect for its snapshot",
            ));
        }
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Committed;
        self.sell_close(
            Some(&format!(
                "{} 1개 판매 완료. 잔액 {}골드.",
                match intent.definition {
                    2031 => "뼈",
                    2033 => "리자드맨의 가죽",
                    2030 => "산화액",
                    2059 => "비홀더의 촉수",
                    2037 => "썩은살점",
                    2035 => "오크의 귀",
                    2061 => "고블린의 주머니",
                    2054 => "아케론의 핏덩어리",
                    d => crate::equipment::sale_name(d as u16).unwrap_or("닭고기"),
                },
                self.character.gold
            )),
            sold.as_ref(),
            clock,
            out,
        )
    }
    pub(in crate::local) fn native_stock(
        &mut self,
        npc: u32,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if self.native_sell_enabled
            && self.native.as_ref().is_some_and(|c| {
                c.state == State::Open
                    && c.phase == Phase::WaitSelection
                    && c.verb == Some(Verb::Sell)
                    && c.wire_id == npc
                    && self.native_current(c, clock)
                    && c.revision == self.character.revision
            })
        {
            self.begin_shop_quote()?;
        }
        if !self.shop_context(clock) || !self.shop.as_ref().is_some_and(|q| q.npc_wire_id == npc) {
            return Err(Error("shop request without current authorized menu"));
        }
        let q = self.shop.as_ref().ok_or(Error("shop disappeared"))?;
        if q.state == QuoteState::Issued {
            return self.shop_close(
                Some("기존 거래 창을 닫았습니다. NPC를 다시 선택하세요."),
                &[],
                clock,
                out,
            );
        }
        if q.state != QuoteState::OpenPending {
            return Ok(());
        }
        if q.verb == Verb::Sell {
            return self.sell_offer(clock, out);
        }
        if !self.population.npcs.iter().any(|n| {
            n.wire_id == npc
                && crate::store::npcs::is_potion_merchant(&n.npc_key)
                && n.npc_key == q.npc_key
        }) {
            return Err(Error("shop NPC was replaced"));
        }
        let stock = self
            .store
            .reserve_stock_id(self.character.actor.id, self.character.revision)?;
        self.shop
            .as_mut()
            .ok_or(Error("shop disappeared"))?
            .stock_wire_id = Some(stock);
        let items = self
            .character
            .actor
            .items
            .as_ref()
            .ok_or(Error("missing inventory"))?;
        let (maximum, target) = potion_capacity(
            items,
            rules::HEALTH_POTION,
            self.character.gold,
            shop::BUY_PRICE,
            self.stack_transfers,
        );
        let magic = if self.native_potions_enabled {
            let stock_wire_id = self
                .store
                .reserve_stock_id(self.character.actor.id, self.character.revision)?;
            let (maximum, target_wire_id) = potion_capacity(
                items,
                rules::MAGIC_POTION,
                self.character.gold,
                shop::MAGIC_BUY_PRICE,
                self.stack_transfers,
            );
            Some(PotionOffer {
                stock_wire_id,
                maximum,
                target_wire_id,
            })
        } else {
            None
        };
        self.shop
            .as_mut()
            .ok_or(Error("shop disappeared"))?
            .magic_offer = magic.clone();
        if maximum == 0 && magic.as_ref().is_none_or(|m| m.maximum == 0) {
            return self.shop_close(
                Some("구입 가능 수량이 없습니다. 잔액·가방·포션 묶음을 확인하세요."),
                &[],
                clock,
                out,
            );
        }
        let key = (self.request_key_source)()?;
        let q = self.shop.as_mut().ok_or(Error("shop disappeared"))?;
        q.state = QuoteState::Issued;
        q.maximum = Some(maximum);
        q.target_wire_id = Some(target);
        q.request_key = Some(key);
        let epoch = q.epoch;
        if let Some(magic) = magic {
            let mut wire = shop::potion_control(&PotionControl {
                wallet: self.wallet(),
                kind: 1,
                epoch,
                npc,
                health_stock: stock,
                health_maximum: maximum,
                magic_stock: magic.stock_wire_id,
                magic_maximum: magic.maximum,
            })?;
            wire.extend(shop::potion_stock_snapshot(
                self.character.actor.object_id,
                npc,
                (maximum > 0).then_some((stock, maximum)),
                (magic.maximum > 0).then_some((magic.stock_wire_id, magic.maximum)),
            )?);
            out.push(wire);
            return Ok(());
        }
        let mut wire = shop::control(&Control {
            wallet: self.wallet(),
            kind: 1,
            epoch,
            npc,
            stock,
            maximum: u32::from(maximum),
        })?;
        wire.extend(shop::stock_snapshot(
            self.character.actor.object_id,
            npc,
            Some(stock),
            maximum,
        )?);
        out.push(wire);
        Ok(())
    }
    pub(in crate::local) fn native_buy(
        &mut self,
        payload: &[u8],
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        if payload.len() != 29 {
            return Err(Error("invalid native buy length"));
        }
        let mut r = Archive::new(&payload[4..]);
        let (flag, stock, reserved, definition, quantity, npc, color) = (
            r.byte()?,
            r.dword()?,
            r.dword()?,
            r.dword()?,
            r.dword()?,
            r.dword()?,
            r.dword()?,
        );
        r.finish()?;
        let Some(q) = self
            .shop
            .as_ref()
            .filter(|q| {
                q.verb == Verb::Buy
                    && q.state == QuoteState::Issued
                    && (q.stock_wire_id == Some(stock)
                        || q.magic_offer
                            .as_ref()
                            .is_some_and(|m| m.stock_wire_id == stock))
            })
            .cloned()
        else {
            return Ok(());
        };
        let (expected_definition, maximum, target_wire_id) =
            if let Some(magic) = q.magic_offer.as_ref().filter(|m| m.stock_wire_id == stock) {
                (rules::MAGIC_POTION, magic.maximum, magic.target_wire_id)
            } else {
                (
                    rules::HEALTH_POTION,
                    q.maximum.unwrap_or(0),
                    q.target_wire_id.ok_or(Error("missing purchase target"))?,
                )
            };
        if !self.shop_context(clock)
            || clock.monotonic >= q.expires
            || q.revision != self.character.revision
            || (flag, reserved, definition, npc)
                != (0, 0, u32::from(expected_definition), q.npc_wire_id)
            // Original 221 sign-extends the undyed byte 0xff to DWORD -1.
            || !(color == 0 || self.native_potions_enabled && color == u32::MAX)
            || !(1..=u32::from(maximum)).contains(&quantity)
        {
            return self.shop_close(
                Some("구매 견적이 만료되었거나 선택 수량이 올바르지 않습니다."),
                &[],
                clock,
                out,
            );
        }
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Processing;
        let request = BuyRequest {
            definition_id: expected_definition,
            owner: self.character.actor.id,
            revision: q.revision,
            request_key: q.request_key.ok_or(Error("missing purchase key"))?,
            quantity: quantity as u16,
            target_wire_id,
            stock_wire_id: stock,
            npc_wire_id: npc,
            npc_key: q.npc_key,
        };
        let result = if self.stack_transfers {
            self.store.buy_potion_stacks(&request)
        } else { self.store.buy_potion(&request) };
        let (updated, effect, duplicate) = match result {
            Ok(result) => result,
            Err(e) => {
                let notice = self.trade_error(e)?;
                self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Issued;
                return self.shop_close(Some(notice), &[], clock, out);
            }
        };
        self.publish(updated, clock, out)?;
        if duplicate {
            return self.shop_close(Some("이미 처리된 구매 견적입니다."), &[], clock, out);
        }
        let player = self.character.actor.object_id;
        let mut events = match effect.ok_or(Error("missing purchase result"))? {
            Purchase::Refill {
                wire_id,
                before,
                after,
            } => {
                let cancel: Vec<u8> = [
                    world::UNASSIGNED_ID,
                    world::UNASSIGNED_ID,
                    u32::from(expected_definition),
                    u32::from(before),
                    player,
                ]
                .into_iter()
                .flat_map(u32::to_le_bytes)
                .collect();
                let count: Vec<u8> = [wire_id, u32::from(after)]
                    .into_iter()
                    .flat_map(u32::to_le_bytes)
                    .collect();
                vec![
                    world::event(player, 0x20, &cancel),
                    world::event(player, 0x39, &count),
                ]
            }
            Purchase::New { mut item } => {
                if self.native_potions_enabled {
                    item.color = 0xff;
                }
                vec![world::live_item_add(player, &item)?]
            }
        };
        events.push(world::event(
            player,
            0x3c,
            &wire::cstring(&format!(
                "포션 {quantity}개 구매 완료. 잔액 {}골드.",
                self.character.gold
            ))?,
        ));
        self.shop.as_mut().ok_or(Error("shop disappeared"))?.state = QuoteState::Committed;
        self.shop_close(None, &world::batch(player, &events, false)?, clock, out)
    }
}
