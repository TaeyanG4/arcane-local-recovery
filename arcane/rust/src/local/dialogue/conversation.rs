//! v21 chat fallback shares the same NPC/store rules as the native windows.
//! A quote expires on revision, distance, held item, map or conversation change.
use super::*;
use economy::{BuyRequest, Purchase, SellRequest};

#[derive(Clone, Serialize)]
pub(in crate::local) struct ChatContext {
    npc_key: String,
    wire_id: u32,
    map: String,
    config_revision: u32,
    open_epoch: u64,
    expires: f64,
    quote: Option<ChatQuote>,
}
#[derive(Clone, Serialize)]
struct ChatQuote {
    token: String,
    verb: Verb,
    npc_key: String,
    npc_wire_id: u32,
    revision: i64,
    expires: f64,
    #[serde(flatten)]
    details: QuoteDetails,
}
#[derive(Clone, Serialize)]
#[serde(untagged)]
enum QuoteDetails {
    Buy {
        maximum: u16,
        target_wire_id: Option<u32>,
        stock_wire_id: u32,
    },
    Sell {
        wire_id: u32,
        quantity: u16,
    },
}
pub(in crate::local) fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}
pub(in crate::local) fn random_chat_key() -> Result<String> {
    let mut bytes = [0; 4];
    getrandom::fill(&mut bytes).map_err(|_| Error("chat quote entropy unavailable"))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
fn alias(name: &str) -> Option<&'static str> {
    match name {
        "조교" | "수련조교" | "instructor" => Some("K07/instructor"),
        "켈리" | "kelly" => Some("K07/pharmacist"),
        "올가" | "olga" => Some("K07/food"),
        "제임스" | "james" => Some("K07/general_store"),
        "제이미" | "jamie" => Some("L12/jamie"),
        "카림" | "karim" => Some("M07/karim"),
        "야흐야" | "yahya" => Some("M07/yahya"),
        "떠돌이약장수" | "떠돌이 약장수" | "약장수" | "drugseller" => {
            Some("I09/drugseller")
        }
        _ => None,
    }
}
fn merchant(key: &str) -> bool {
    crate::store::npcs::is_potion_merchant(key)
}
fn words(values: &[u32]) -> Vec<u8> {
    values.iter().flat_map(|v| v.to_le_bytes()).collect()
}
pub(in crate::local) fn decimal(s: &str, max: usize) -> Option<u32> {
    (!s.is_empty() && s.len() <= max && s.bytes().all(|b| b.is_ascii_digit()))
        .then(|| s.parse().ok())
        .flatten()
}
impl LocalWorld<'_> {
    pub fn diagnostic_chat_key_source(&mut self, source: fn() -> Result<String>) -> Result<()> {
        if self.entered {
            return Err(Error("chat key configuration after entry"));
        }
        self.chat_key_source = source;
        Ok(())
    }
    pub(in crate::local) fn close_interaction(&mut self) {
        self.interaction = None;
    }
    pub(in crate::local) fn invalidate_chat_quote(&mut self) {
        if let Some(c) = self.interaction.as_mut() {
            c.quote = None;
        }
    }
    pub(in crate::local) fn expire_interaction(&mut self, clock: Clock) {
        if self.interaction.as_ref().is_some_and(|c| {
            clock.monotonic >= c.expires
                || !self.ready
                || self.pending.is_some()
                || self.held_item.is_some()
                || self.character.actor.battle_mode != 0
                || !self.population.npcs.iter().any(|n| {
                    n.wire_id == c.wire_id
                        && n.npc_key == c.npc_key
                        && n.config_revision == c.config_revision
                        && within(&self.character.actor, n)
                })
        }) {
            self.close_interaction();
        }
    }
    fn current_npc(
        &mut self,
        key: Option<&str>,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<Option<Npc>> {
        self.expire_interaction(clock);
        let npc = self
            .interaction
            .as_ref()
            .filter(|c| key.is_none_or(|k| k == c.npc_key))
            .and_then(|c| self.population.npcs.iter().find(|n| n.wire_id == c.wire_id))
            .cloned();
        if npc.is_none() {
            out.push(
                self.say("먼저 가까운 NPC와 대화하세요. !talk 조교 / !talk 켈리 / !talk 올가")?,
            );
        }
        Ok(npc)
    }
    pub(in crate::local) fn open_interaction(
        &mut self,
        id: u32,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let row = self.population.npcs.iter().find(|n| n.wire_id == id);
        if !row.is_some_and(|n| {
            crate::store::npcs::valid_placement(n) && within(&self.character.actor, n)
        }) || !self.ready
            || self.pending.is_some()
            || self.held_item.is_some()
            || self.character.actor.battle_mode != 0
        {
            out.push(self.say("대상 NPC 가까이에서 빈손·평화 상태로 대화하세요.")?);
            return Ok(());
        }
        let n = row.ok_or(Error("NPC disappeared"))?;
        self.interaction_epoch = self
            .interaction_epoch
            .checked_add(1)
            .ok_or(Error("conversation epoch exhausted"))?;
        self.interaction = Some(ChatContext {
            npc_key: n.npc_key.clone(),
            wire_id: id,
            map: n.map.clone(),
            config_revision: n.config_revision,
            open_epoch: self.interaction_epoch,
            expires: clock.monotonic + 30.0,
            quote: None,
        });
        match n.npc_key.as_str() {
            "K07/instructor" => {
                out.push(self.say("수련 조교: 닭고기 3개 납품 임무. !quest accept / !quest turnin / 완료 뒤 !quest reward (버클러, 힘 15).")?);
                out.push(self.say(
                    "C로 전투 상태를 바꾸고 닭을 공격하세요. 시체를 열고 전리품을 가방에 놓으세요.",
                )?);
            }
            "M07/yahya" => out.push(self.say("야흐야 무구점: 평화 상태에서 NPC를 클릭하면 한손검10종·양손검3종을 구입할 수 있습니다. 가격·힘·검술을 확인하세요. 양손검은 방패와 함께 쓸 수 없으며 검술51 이상은 검술 전문 종족이 필요합니다.")?),
            key if merchant(key) => {
                out.push(self.say(&format!(
                    "{} 약국: 포션 개당 25골드. 현재 {}골드. shop {}",
                    n.display_name, self.character.gold, n.display_name
                ))?);
                out.push(self.say("포션은 I 소지품에서 우클릭하여 사용하세요.")?);
            }
            "K07/food" => out.push(self.say(&format!(
                "올가 음식점: 닭고기 개당 8골드 매입. 현재 {}골드. !sell 닭고기",
                self.character.gold
            ))?),
            "K07/general_store" if self.native_loot_shop_enabled && self.regional_hunt => out.push(self.say(
                "제임스: 뼈 7골드, 리자드맨의 가죽 13골드, 아케론의 핏덩어리 25골드 매입. sell bone / sell leather / sell blood로 확인하세요.",
            )?),
            "K07/general_store" if self.native_loot_shop_enabled => out.push(self.say(
                "제임스: 뼈 7골드, 아케론의 핏덩어리 25골드 매입. sell bone / sell blood로 확인하세요. 로컬 복원 설정입니다.",
            )?),
            "K07/general_store" => out.push(self.say(
                "제임스 잡화상: 현재는 안내만 제공합니다. 회복약은 남쪽 켈리 약국에서 구입하세요.",
            )?),
            _ => {}
        }
        Ok(())
    }
    fn talk(&mut self, name: &str, clock: Clock, out: &mut Frames) -> Result<()> {
        let name = name.to_lowercase().replace(' ', "");
        if let Some(id) = self
            .population
            .npcs
            .iter()
            .find(|n| Some(n.npc_key.as_str()) == alias(&name))
            .map(|n| n.wire_id)
        {
            self.open_interaction(id, clock, out)
        } else {
            out.push(self.say(
                "이 필드에 해당 NPC가 없습니다. 조교, 켈리, 올가, 제임스, 제이미 중 선택하세요.",
            )?);
            Ok(())
        }
    }
    fn chat_quest(&mut self, arg: &str, clock: Clock, out: &mut Frames) -> Result<()> {
        if matches!(arg, "" | "status" | "상태") {
            let (quest, meat, pending) = self.store.quest_status(self.character.actor.id)?;
            let state = match &quest {
                None => "미수락",
                Some(q) if q.state == "active" => "진행 중",
                _ => "완료",
            };
            out.push(self.say(&format!(
                "닭고기 임무 {state}. 소지품 {meat}/3개, 미수령 전리품 {pending}개. 골드 {}.",
                self.character.gold
            ))?);
            if quest.is_some_and(|q| q.state == "completed") {
                out.push(
                    self.say(
                        if self.store.equipment_reward_claimed(
                            self.character.actor.id,
                            economy::BUCKLER_GRANT,
                        )? {
                            "버클러 보상 수령 완료."
                        } else {
                            "버클러 보상 수령 가능: 조교와 대화한 뒤 !quest reward (착용 힘 15)."
                        },
                    )?,
                );
                out.push(
                    self.say(
                        if self.store.equipment_reward_claimed(
                            self.character.actor.id,
                            economy::DAGGER_GRANT,
                        )? {
                            "대거 보상 수령 완료."
                        } else {
                            "대거 보상 수령 가능: 조교와 대화한 뒤 !quest dagger (힘 10, 검술 1)."
                        },
                    )?,
                );
            }
            return Ok(());
        }
        let Some(n) = self.current_npc(Some("K07/instructor"), clock, out)? else {
            return Ok(());
        };
        let verb = match arg {
            "accept" | "수락" => Verb::Accept,
            "turnin" | "납품" | "완료" => Verb::Turnin,
            "reward" | "보상" => Verb::Reward,
            "dagger" | "대거" => Verb::Dagger,
            _ => {
                out.push(self.say("!quest accept / !quest / !quest turnin / !quest reward / !quest dagger 형식으로 입력하세요.")?);
                return Ok(());
            }
        };
        let (updated, events, mut notice, drain) =
            match self.commit_quest(verb, self.character.revision, n.wire_id) {
                Ok(v) => v,
                Err(e) => {
                    out.push(self.say(&self.native_error(e, verb)?)?);
                    return Ok(());
                }
            };
        self.publish(updated, clock, out)?;
        if verb != Verb::Accept {
            out.push(world::batch(
                self.character.actor.object_id,
                &events,
                false,
            )?);
        }
        if verb == Verb::Turnin {
            notice.push_str(" 버클러는 !quest reward (착용 힘 15).");
        }
        out.push(self.say(&notice)?);
        if drain {
            self.drain_loot(clock, out)?;
        }
        Ok(())
    }
    fn chat_shop(&mut self, arg: &str, clock: Clock, out: &mut Frames) -> Result<()> {
        let Some(n) = self.current_npc(None, clock, out)? else {
            return Ok(());
        };
        if !merchant(&n.npc_key)
            || (!arg.is_empty() && alias(&arg.to_lowercase()) != Some(n.npc_key.as_str()))
        {
            out.push(self.say(if self.arrow_control {
                "가까운 약사와 대화한 뒤 shop kelly / shop jamie / shop karim / shop drugseller를 입력하세요."
            } else {
                "가까운 약사와 대화한 뒤 shop kelly 또는 shop jamie를 입력하세요."
            })?);
            return Ok(());
        }
        let mut stacks: Vec<_> = self
            .items()?
            .iter()
            .filter(|i| i.definition_id == 191)
            .collect();
        stacks.sort_by_key(|i| (i.container, i.slot, i.wire_id));
        let partial = stacks.iter().find(|i| i.quantity < 5);
        let mut capacity =
            partial.map_or(if stacks.is_empty() { 5 } else { 0 }, |i| 5 - i.quantity);
        if stacks.is_empty()
            && (0..42).all(|s| {
                self.items()
                    .is_ok_and(|items| items.iter().any(|i| i.container == 0 && i.slot == s))
            })
        {
            capacity = 0;
        }
        let maximum = u32::from(capacity).min(self.character.gold / 25) as u16;
        if maximum == 0 {
            self.invalidate_chat_quote();
            out.push(self.say(&format!(
                "구입 가능 수량이 없습니다. 잔액 {}골드, 포션 묶음 최대 5개입니다.",
                self.character.gold
            ))?);
            return Ok(());
        }
        let target_wire_id = partial.map(|i| i.wire_id);
        let stock_wire_id = match self
            .store
            .reserve_stock_id(self.character.actor.id, self.character.revision)
        {
            Ok(id) => id,
            Err(e) => {
                out.push(self.say(self.trade_error(e)?)?);
                return Ok(());
            }
        };
        let token = (self.chat_key_source)()?;
        let quote = ChatQuote {
            token: token.clone(),
            verb: Verb::Buy,
            npc_key: n.npc_key.clone(),
            npc_wire_id: n.wire_id,
            revision: self.character.revision,
            expires: clock.monotonic + 30.0,
            details: QuoteDetails::Buy {
                maximum,
                target_wire_id,
                stock_wire_id,
            },
        };
        self.interaction
            .as_mut()
            .ok_or(Error("conversation disappeared"))?
            .quote = Some(quote);
        out.push(self.say(&format!(
            "{}: 포션 개당 25골드, 최대 {maximum}개. 구매 확인: buy {token} 수량",
            n.display_name
        ))?);
        Ok(())
    }
    fn chat_buy(&mut self, arg: &str, clock: Clock, out: &mut Frames) -> Result<()> {
        let parts: Vec<_> = arg.split(space).filter(|p| !p.is_empty()).collect();
        let quantity = if parts.len() == 2 {
            decimal(parts[1], 2)
        } else {
            None
        };
        let Some(quantity) = quantity else {
            out.push(self.say("!shop 켈리로 견적을 받은 뒤 !buy 견적번호 수량을 입력하세요.")?);
            return Ok(());
        };
        let token = parts[0];
        if self
            .store
            .trade_receipt(self.character.actor.id, token)?
            .is_some()
        {
            out.push(self.say("이미 처리된 구매 견적입니다. 새 구매는 !shop 켈리로 시작하세요.")?);
            return Ok(());
        }
        let Some(n) = self.current_npc(None, clock, out)? else {
            return Ok(());
        };
        let quote = self
            .interaction
            .as_ref()
            .and_then(|c| c.quote.as_ref())
            .filter(|q| {
                q.verb == Verb::Buy
                    && q.token == token
                    && q.npc_key == n.npc_key
                    && q.npc_wire_id == n.wire_id
                    && q.revision == self.character.revision
                    && clock.monotonic < q.expires
            })
            .cloned();
        let valid=quote.as_ref().is_some_and(|q|matches!(q.details,QuoteDetails::Buy{maximum,..} if (1..=u32::from(maximum)).contains(&quantity)));
        if !merchant(&n.npc_key) || !valid {
            out.push(self.say(
                "구매 견적이 만료되었거나 수량이 올바르지 않습니다. !shop 켈리로 다시 확인하세요.",
            )?);
            return Ok(());
        }
        let QuoteDetails::Buy {
            target_wire_id,
            stock_wire_id,
            ..
        } = quote.ok_or(Error("quote disappeared"))?.details
        else {
            return Err(Error("invalid purchase quote"));
        };
        let (updated, effect, duplicate) = match self.store.buy_potion(&BuyRequest {
            definition_id: rules::HEALTH_POTION,
            owner: self.character.actor.id,
            revision: self.character.revision,
            request_key: token.into(),
            quantity: quantity as u16,
            target_wire_id,
            stock_wire_id,
            npc_wire_id: n.wire_id,
            npc_key: n.npc_key,
        }) {
            Ok(v) => v,
            Err(e) => {
                let notice = self.trade_error(e)?;
                self.invalidate_chat_quote();
                out.push(self.say(notice)?);
                return Ok(());
            }
        };
        self.publish(updated, clock, out)?;
        if duplicate {
            out.push(self.say("이미 처리된 구매 견적입니다.")?);
            return Ok(());
        }
        let player = self.character.actor.object_id;
        let events = match effect.ok_or(Error("missing purchase result"))? {
            Purchase::Refill {
                wire_id,
                before,
                after,
            } => vec![
                world::event(
                    player,
                    0x20,
                    &words(&[
                        world::UNASSIGNED_ID,
                        world::UNASSIGNED_ID,
                        191,
                        before.into(),
                        player,
                    ]),
                ),
                world::event(player, 0x39, &words(&[wire_id, after.into()])),
            ],
            Purchase::New { mut item } => {
                if self.native_potions_enabled {
                    item.color = 0xff;
                }
                vec![world::live_item_add(player, &item)?]
            }
        };
        out.push(world::batch(player, &events, false)?);
        out.push(self.say(&format!(
            "포션 {quantity}개 구매 완료. 잔액 {}골드.",
            self.character.gold
        ))?);
        Ok(())
    }
    fn chat_sell(&mut self, arg: &str, clock: Clock, out: &mut Frames) -> Result<()> {
        if self
            .store
            .trade_receipt(self.character.actor.id, arg)?
            .is_some()
        {
            out.push(self.say("이미 처리된 판매 견적입니다. 새 판매는 NPC에게 다시 문의하세요.")?);
            return Ok(());
        }
        let Some(n) = self.current_npc(None, clock, out)? else {
            return Ok(());
        };
        let selection = match (arg, n.npc_key.as_str()) {
            ("닭고기" | "meat", "K07/food") => Some((135, 8)),
            ("포션" | "potion", "K07/pharmacist") => Some((191, 10)),
            ("뼈" | "bone", "K07/general_store") if self.native_loot_shop_enabled => {
                Some((2031, 7))
            }
            ("가죽" | "leather", "K07/general_store")
                if self.native_loot_shop_enabled && self.regional_hunt =>
            {
                Some((2033, 13))
            }
            ("핏덩어리" | "blood", "K07/general_store") if self.native_loot_shop_enabled => {
                Some((2054, 25))
            }
            _ => None,
        };
        if let Some((definition, unit)) = selection {
            let item = self
                .items()?
                .iter()
                .filter(|i| i.definition_id == definition && matches!(i.container, 0 | 2))
                .min_by_key(|i| (i.container, i.slot, i.wire_id))
                .cloned();
            let Some(item) = item else {
                out.push(self.say("판매할 아이템이 없습니다.")?);
                return Ok(());
            };
            let token = (self.chat_key_source)()?;
            self.interaction
                .as_mut()
                .ok_or(Error("conversation disappeared"))?
                .quote = Some(ChatQuote {
                token: token.clone(),
                verb: Verb::Sell,
                npc_key: n.npc_key,
                npc_wire_id: n.wire_id,
                revision: self.character.revision,
                expires: clock.monotonic + 30.0,
                details: QuoteDetails::Sell {
                    wire_id: item.wire_id,
                    quantity: item.quantity,
                },
            });
            out.push(self.say(&format!(
                "{}: {}개 묶음 전체 {}골드. 판매 확인: {}sell {token}",
                n.display_name,
                item.quantity,
                unit * u32::from(item.quantity),
                if self.native_loot_shop_enabled {
                    ""
                } else {
                    "!"
                }
            ))?);
            return Ok(());
        }
        let quote = self
            .interaction
            .as_ref()
            .and_then(|c| c.quote.as_ref())
            .filter(|q| {
                q.verb == Verb::Sell
                    && q.token == arg
                    && q.npc_key == n.npc_key
                    && q.revision == self.character.revision
                    && clock.monotonic < q.expires
            })
            .cloned();
        let Some(quote) = quote else {
            out.push(self.say(
                "판매 견적이 만료되었습니다. !sell 닭고기 또는 !sell 포션으로 다시 확인하세요.",
            )?);
            return Ok(());
        };
        let QuoteDetails::Sell { wire_id, quantity } = quote.details else {
            return Err(Error("invalid sale quote"));
        };
        let (updated, item, duplicate) = match self.store.sell_item(&SellRequest {
            owner: self.character.actor.id,
            revision: self.character.revision,
            request_key: arg.into(),
            npc_key: n.npc_key,
            wire_id,
            expected_quantity: quantity,
            expected_definition: None,
            npc_wire_id: n.wire_id,
            native_slot: None,
        }) {
            Ok(v) => v,
            Err(e) => {
                let notice = self.trade_error(e)?;
                self.invalidate_chat_quote();
                out.push(self.say(notice)?);
                return Ok(());
            }
        };
        self.publish(updated, clock, out)?;
        if duplicate {
            out.push(self.say("이미 처리된 판매 견적입니다.")?);
            return Ok(());
        }
        let item = item.ok_or(Error("missing sale result"))?.item;
        let player = self.character.actor.object_id;
        out.push(world::batch(
            player,
            &[
                world::event(
                    player,
                    0x20,
                    &words(&[
                        world::UNASSIGNED_ID,
                        world::UNASSIGNED_ID,
                        item.definition_id.into(),
                        item.quantity.into(),
                        player,
                    ]),
                ),
                world::event(player, 0x22, &item.wire_id.to_le_bytes()),
            ],
            false,
        )?);
        out.push(self.say(&format!(
            "{}개 묶음 판매 완료. 잔액 {}골드.",
            item.quantity, self.character.gold
        ))?);
        self.drain_loot(clock, out)
    }
    pub(in crate::local) fn npc_command(
        &mut self,
        cmd: &str,
        arg: &str,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<bool> {
        match cmd {
            "journey" | "탐험" if self.arrow_control => {
                let arg = arg.to_lowercase();
                if matches!(arg.as_str(), "" | "status" | "상태") {
                    out.push(self.say(&self.journey_notice()?)?);
                } else {
                    let verb = match arg.as_str() {
                        "accept" | "수락" => Verb::JourneyAccept,
                        "turnin" | "완료" => Verb::JourneyTurnin,
                        _ => {
                            out.push(self.say(
                                "journey / journey accept / journey turnin 형식으로 입력하세요.",
                            )?);
                            return Ok(true);
                        }
                    };
                    let Some(n) = self.current_npc(Some("K07/instructor"), clock, out)? else {
                        return Ok(true);
                    };
                    match self.commit_quest(verb, self.character.revision, n.wire_id) {
                        Ok((c, _, notice, _)) => {
                            self.publish(c, clock, out)?;
                            out.push(self.say(&notice)?);
                        }
                        Err(e) => out.push(self.say(&self.native_error(e, verb)?)?),
                    }
                }
            }
            "talk" | "대화" => self.talk(arg, clock, out)?,
            "quest" | "임무" => self.chat_quest(arg, clock, out)?,
            "shop" | "상점" => self.chat_shop(&arg.to_lowercase(), clock, out)?,
            "buy" | "구입" => self.chat_buy(arg, clock, out)?,
            "sell" | "판매" => self.chat_sell(&arg.to_lowercase(), clock, out)?,
            _ => return Ok(false),
        }
        Ok(true)
    }
}
