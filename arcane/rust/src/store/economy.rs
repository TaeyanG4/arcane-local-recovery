//! v21's local quest and economy policy, not recovered original prices/rewards.
//! The world layer must additionally bind native UI intents to session/epoch.
use super::{
    inventory::{allocate, bump, check_revision},
    npcs::check_npc,
    *,
};

pub const QUEST_KEY: &str = "local_chickenmeat_v1";
pub const QUEST_REWARD: u32 = 750;
pub const GOLD_LIMIT: u32 = 2_147_483_647;
pub const BUCKLER_GRANT: &str = "local_quest_buckler_v1";
pub const DAGGER_GRANT: &str = "local_quest_dagger_v1";

#[derive(Debug, Serialize)]
pub struct Quest {
    pub owner_id: u32,
    pub quest_key: String,
    pub state: String,
    pub accepted_at: String,
    pub completed_at: Option<String>,
    pub reward_gold: u32,
    pub completion_receipt: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct TradeReceipt {
    pub request_key: String,
    pub owner_id: u32,
    pub npc_key: String,
    pub verb: String,
    pub definition_id: u16,
    pub quantity: u16,
    pub unit_price: u32,
    pub gold_delta: i64,
    pub stock_wire_id: Option<u32>,
    pub input_item_ids: String,
    pub output_item_ids: String,
    pub created_at: String,
}

#[derive(Deserialize)]
pub struct BuyRequest {
    pub owner: u32,
    pub revision: i64,
    pub request_key: String,
    pub quantity: u16,
    #[serde(default = "health_potion")]
    pub definition_id: u16,
    pub target_wire_id: Option<u32>,
    pub stock_wire_id: u32,
    pub npc_wire_id: u32,
    #[serde(default = "kelly")]
    pub npc_key: String,
}
fn health_potion() -> u16 {
    rules::HEALTH_POTION
}
fn kelly() -> String {
    "K07/pharmacist".into()
}

#[derive(Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Purchase {
    Refill {
        wire_id: u32,
        before: u16,
        after: u16,
    },
    New {
        #[serde(flatten)]
        item: Item,
    },
}

#[derive(Deserialize)]
pub struct SellRequest {
    pub owner: u32,
    pub revision: i64,
    pub request_key: String,
    pub npc_key: String,
    pub wire_id: u32,
    pub expected_quantity: u16,
    pub expected_definition: Option<u16>,
    pub npc_wire_id: u32,
    pub native_slot: Option<u8>,
}

#[derive(Serialize)]
pub struct SoldItem {
    #[serde(flatten)]
    pub item: Item,
    pub owner_id: u32,
    pub origin_key: Option<String>,
}

fn valid_request(key: &str) -> bool {
    use unicode_general_category::{GeneralCategory as C, get_general_category};
    // Python 3.12 str.isalnum uses Unicode 15 letter/number categories.
    // Rust is_alphanumeric also accepts Other_Alphabetic combining marks.
    !key.is_empty()
        && key.chars().count() <= 32
        && key.chars().all(|ch| {
            matches!(
                get_general_category(ch),
                C::UppercaseLetter
                    | C::LowercaseLetter
                    | C::TitlecaseLetter
                    | C::ModifierLetter
                    | C::OtherLetter
                    | C::DecimalNumber
                    | C::LetterNumber
                    | C::OtherNumber
            )
        })
}
fn first_bag_slot(c: &SavedCharacter) -> Result<u8> {
    let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
    (0..42)
        .find(|slot| !items.iter().any(|i| i.container == 0 && i.slot == *slot))
        .ok_or(Error("bag is full"))
}
fn quest_state(db: &Connection, owner: u32) -> Result<Option<String>> {
    Ok(db
        .query_row(
            "SELECT state FROM quest_progress WHERE owner_id=?1 AND quest_key=?2",
            params![owner, QUEST_KEY],
            |r| r.get(0),
        )
        .optional()?)
}
fn prior_receipt(db: &Connection, owner: u32, key: &str) -> Result<bool> {
    Ok(db.query_row(
        "SELECT EXISTS(SELECT 1 FROM trade_receipts WHERE owner_id=?1 AND request_key=?2)",
        params![owner, key],
        |r| r.get(0),
    )?)
}
fn finish(tx: rusqlite::Transaction<'_>, owner: u32) -> Result<SavedCharacter> {
    let c = load(&tx, owner)?.ok_or(Error("missing character"))?;
    tx.commit()?;
    Ok(c)
}

impl Store {
    pub fn quest_status(&self, owner: u32) -> Result<(Option<Quest>, u32, u32)> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        let quest = tx
            .query_row(
                "SELECT * FROM quest_progress WHERE owner_id=?1 AND quest_key=?2",
                params![owner, QUEST_KEY],
                |r| {
                    Ok(Quest {
                        owner_id: r.get("owner_id")?,
                        quest_key: r.get("quest_key")?,
                        state: r.get("state")?,
                        accepted_at: r.get("accepted_at")?,
                        completed_at: r.get("completed_at")?,
                        reward_gold: r.get("reward_gold")?,
                        completion_receipt: r.get("completion_receipt")?,
                    })
                },
            )
            .optional()?;
        let meat = tx.query_row("SELECT COUNT(*) FROM items WHERE owner_id=?1 AND definition_id=135 AND container IN (0,2)",[owner],|r|r.get(0))?;
        let pending = tx.query_row("SELECT COUNT(*) FROM kill_claims WHERE owner_id=?1 AND loot_state='pending' AND drop_definition=135",[owner],|r|r.get(0))?;
        Ok((quest, meat, pending))
    }

    pub fn equipment_reward_claimed(&self, owner: u32, grant: &str) -> Result<bool> {
        Ok(self.connect()?.query_row("SELECT EXISTS(SELECT 1 FROM inventory_grants WHERE owner_id=?1 AND grant_key=?2 AND state='claimed')",params![owner,grant],|r|r.get(0))?)
    }

    pub fn accept_quest(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
    ) -> Result<(SavedCharacter, bool)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "K07/instructor", npc)?;
        let created = quest_state(&tx, owner)?.is_none();
        if created {
            tx.execute(
                "INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?1,?2,'active')",
                params![owner, QUEST_KEY],
            )?;
            bump(&tx, owner)?;
        }
        Ok((finish(tx, owner)?, created))
    }

    pub fn turnin_quest(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
    ) -> Result<(SavedCharacter, Vec<u32>)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "K07/instructor", npc)?;
        if quest_state(&tx, owner)?.as_deref() != Some("active") {
            return Err(Error("quest not active"));
        }
        let ids = tx.prepare("SELECT wire_id FROM items WHERE owner_id=?1 AND definition_id=135 AND quantity=1 AND container IN (0,2) ORDER BY container,slot,wire_id LIMIT 3")?
            .query_map([owner],|r|r.get::<_,u32>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
        if ids.len() != 3 {
            return Err(Error("quest requires three carried meats"));
        }
        if c.gold > GOLD_LIMIT - QUEST_REWARD {
            return Err(Error("gold limit exceeded"));
        }
        for id in &ids {
            if tx.execute(
                "DELETE FROM items WHERE owner_id=?1 AND wire_id=?2",
                params![owner, id],
            )? != 1
            {
                return Err(Error("quest material changed"));
            }
        }
        if tx.execute("UPDATE quest_progress SET state='completed',completed_at=CURRENT_TIMESTAMP,reward_gold=?1,completion_receipt=lower(hex(randomblob(12))) WHERE owner_id=?2 AND quest_key=?3 AND state='active'",
            params![QUEST_REWARD,owner,QUEST_KEY])? != 1 { return Err(Error("quest changed")); }
        tx.execute("UPDATE characters SET gold=gold+?1,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",params![QUEST_REWARD,owner])?;
        Ok((finish(tx, owner)?, ids))
    }

    pub fn claim_equipment(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        definition: u16,
    ) -> Result<(SavedCharacter, Item)> {
        let grant = match definition {
            113 => BUCKLER_GRANT,
            50 => DAGGER_GRANT,
            _ => return Err(Error("unsupported equipment reward")),
        };
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "K07/instructor", npc)?;
        if definition == 50 {
            rules::sword_cap(c.actor.appearance[10])?;
        }
        if quest_state(&tx, owner)?.as_deref() != Some("completed") {
            return Err(Error("quest not completed"));
        }
        let claimed: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM inventory_grants WHERE owner_id=?1 AND grant_key=?2)",
            params![owner, grant],
            |r| r.get(0),
        )?;
        if claimed
            || c.actor
                .items
                .as_ref()
                .is_some_and(|items| items.iter().any(|i| i.definition_id == definition))
        {
            return Err(Error("equipment reward already owned or claimed"));
        }
        let slot = first_bag_slot(&c)?;
        let id = allocate(&tx)?;
        let color = equipment::granted_color(&tx)?;
        tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,1,0,?4,?5,?6)",params![id,owner,definition,slot,color,grant])?;
        tx.execute(
            "INSERT INTO inventory_grants(owner_id,grant_key,state) VALUES(?1,?2,'claimed')",
            params![owner, grant],
        )?;
        bump(&tx, owner)?;
        let item = Item {
            wire_id: id,
            definition_id: definition,
            quantity: 1,
            container: 0,
            slot,
            color,
            germ: None,
        };
        Ok((finish(tx, owner)?, item))
    }

    pub fn reserve_stock_id(&self, owner: u32, revision: i64) -> Result<u32> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        check_revision(&tx, owner, revision)?;
        let id = allocate(&tx)?;
        tx.commit()?;
        Ok(id)
    }

    pub fn trade_receipt(&self, owner: u32, key: &str) -> Result<Option<TradeReceipt>> {
        Ok(self
            .connect()?
            .query_row(
                "SELECT * FROM trade_receipts WHERE owner_id=?1 AND request_key=?2",
                params![owner, key],
                |r| {
                    Ok(TradeReceipt {
                        request_key: r.get("request_key")?,
                        owner_id: r.get("owner_id")?,
                        npc_key: r.get("npc_key")?,
                        verb: r.get("verb")?,
                        definition_id: r.get("definition_id")?,
                        quantity: r.get("quantity")?,
                        unit_price: r.get("unit_price")?,
                        gold_delta: r.get("gold_delta")?,
                        stock_wire_id: r.get("stock_wire_id")?,
                        input_item_ids: r.get("input_item_ids")?,
                        output_item_ids: r.get("output_item_ids")?,
                        created_at: r.get("created_at")?,
                    })
                },
            )
            .optional()?)
    }

    pub fn buy_potion(
        &self,
        request: &BuyRequest,
    ) -> Result<(SavedCharacter, Option<Purchase>, bool)> {
        self.buy_supply(request, 0)
    }
    pub fn buy_potion_stacks(&self, request: &BuyRequest)
        -> Result<(SavedCharacter, Option<Purchase>, bool)> {
        self.buy_supply(request, 3)
    }
    pub fn buy_food_medicine(
        &self,
        request: &BuyRequest,
    ) -> Result<(SavedCharacter, Option<Purchase>, bool)> {
        self.buy_supply(request, 1)
    }
    pub fn buy_return_orb(&self,request:&BuyRequest)->Result<(SavedCharacter,Option<Purchase>,bool)> {
        self.buy_supply(request,2)
    }
    fn buy_supply(
        &self,
        request: &BuyRequest,
        supply_kind: u8,
    ) -> Result<(SavedCharacter, Option<Purchase>, bool)> {
        let r = request;
        let food_medicine=supply_kind==1;
        let return_orb=supply_kind==2;
        let extra_potion_stacks=supply_kind==3;
        let limit=if return_orb {20} else {5};
        if !valid_request(&r.request_key)
            || !(1..=limit).contains(&r.quantity)
            || if return_orb {
                rules::return_orb(r.definition_id).is_none()
            } else if food_medicine {
                rules::medicine_price(r.definition_id).is_err()
            } else {
                !rules::is_potion(r.definition_id)
            }
            || !super::npcs::is_potion_merchant(&r.npc_key)
        {
            return Err(Error("invalid purchase request"));
        }
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if food_medicine && !nutrition::enabled(&tx)? {
            return Err(Error("food requires schema12"));
        }
        if food_medicine && r.definition_id!=174 && !ailments::enabled(&tx)? {return Err(Error("ailments require schema25"));}
        // A committed receipt precedes revision/distance checks: a lost response
        // must never debit again, even after reconnecting or moving elsewhere.
        if prior_receipt(&tx, r.owner, &r.request_key)? {
            return Ok((finish(tx, r.owner)?, None, true));
        }
        let c = check_revision(&tx, r.owner, r.revision)?;
        check_npc(&tx, &c, &r.npc_key, r.npc_wire_id)?;
        if (food_medicine || return_orb || rules::higher_potion(r.definition_id).is_some()) && (c.actor.battle_mode != 0 || c.actor.hp == 0) {
            return Err(Error("medicine purchase requires peace mode"));
        }
        let price = if return_orb {300} else if food_medicine {
            rules::medicine_price(r.definition_id)?
        } else {
            rules::potion_price(r.definition_id)?
        };
        let cost = u32::from(r.quantity) * price;
        if c.gold < cost {
            return Err(Error("insufficient gold"));
        }
        let mut stacks: Vec<_> = c
            .actor
            .items
            .as_ref()
            .ok_or(Error("missing inventory"))?
            .iter()
            .filter(|i| i.definition_id == r.definition_id && matches!(i.container, 0 | 2))
            .collect();
        stacks.sort_by_key(|i| (i.container, i.slot, i.wire_id));
        let partial = stacks.iter().find(|i| i.quantity < limit);
        let (effect, id) = if let Some(partial) = partial {
            if r.target_wire_id != Some(partial.wire_id) || r.quantity > limit - partial.quantity {
                return Err(Error("potion quote expired"));
            }
            tx.execute(
                "UPDATE items SET quantity=quantity+?1 WHERE wire_id=?2",
                params![r.quantity, partial.wire_id],
            )?;
            (
                Purchase::Refill {
                    wire_id: partial.wire_id,
                    before: partial.quantity,
                    after: partial.quantity + r.quantity,
                },
                partial.wire_id,
            )
        } else {
            // Modern potion trading may start another bounded stack. The
            // legacy potion, medicine and orb contracts retain their policy.
            if !stacks.is_empty() && !extra_potion_stacks {
                return Err(Error("potion stacks already full"));
            }
            if r.target_wire_id.is_some() {
                return Err(Error("potion quote expired"));
            }
            let slot = first_bag_slot(&c)?;
            let id = allocate(&tx)?;
            tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?1,?2,?3,?4,0,?5,0)",params![id,r.owner,r.definition_id,r.quantity,slot])?;
            (
                Purchase::New {
                    item: Item {
                        wire_id: id,
                        definition_id: r.definition_id,
                        quantity: r.quantity,
                        container: 0,
                        slot,
                        color: 0,
                        germ: None,
                    },
                },
                id,
            )
        };
        tx.execute("UPDATE characters SET gold=gold-?1,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",params![cost,r.owner])?;
        tx.execute("INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,definition_id,quantity,unit_price,gold_delta,stock_wire_id,input_item_ids,output_item_ids) VALUES(?1,?2,?3,'buy',?4,?5,?6,?7,?8,'[]',?9)",
            params![r.request_key,r.owner,r.npc_key,r.definition_id,r.quantity,price,-i64::from(cost),r.stock_wire_id,format!("[{id}]")])?;
        Ok((finish(tx, r.owner)?, Some(effect), false))
    }

    pub fn sell_item(
        &self,
        request: &SellRequest,
    ) -> Result<(SavedCharacter, Option<SoldItem>, bool)> {
        let r = request;
        if !valid_request(&r.request_key) || r.native_slot.is_some_and(|s| s >= 42) {
            return Err(Error("invalid sale request"));
        }
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if prior_receipt(&tx, r.owner, &r.request_key)? {
            return Ok((finish(tx, r.owner)?, None, true));
        }
        let c = check_revision(&tx, r.owner, r.revision)?;
        check_npc(&tx, &c, &r.npc_key, r.npc_wire_id)?;
        let item = c
            .actor
            .items
            .as_ref()
            .and_then(|items| items.iter().find(|i| i.wire_id == r.wire_id))
            .ok_or(Error("item not owned"))?;
        if !matches!(item.container, 0 | 2)
            || item.quantity != r.expected_quantity
            || r.expected_definition
                .is_some_and(|d| d != item.definition_id)
        {
            return Err(Error("sale item changed"));
        }
        let equipment_sale =
            r.npc_key == "M07/yahya" && crate::equipment::sale_price(item.definition_id).is_some();
        if equipment_sale && (c.actor.battle_mode != 0 || c.actor.hp == 0) {
            return Err(Error("native sale selection changed"));
        }
        if equipment_sale && (r.native_slot.is_none() || item.color != 255 || item.quantity != 1) {
            return Err(Error("native sale selection changed"));
        }
        if let Some(slot) = r.native_slot {
            let allowed = equipment_sale
                || matches!(
                    (r.npc_key.as_str(), item.definition_id),
                    ("K07/food", 135) | ("K07/general_store", 2030 | 2031 | 2033 | 2035 | 2037 | 2054 | 2059 | 2061)
                );
            if !allowed
                || (item.container, item.slot, item.quantity, item.color)
                    != (0, slot, 1, if equipment_sale { 255 } else { 0 })
            {
                return Err(Error("native sale selection changed"));
            }
        }
        let unit: u32 = match (r.npc_key.as_str(), item.definition_id, item.quantity) {
            ("K07/food", 135, 1) => 8,
            ("K07/pharmacist", 191, _) => 10,
            ("K07/general_store", 2031, 1) if item.color == 0 => 7,
            ("K07/general_store", 2033, 1) if item.color == 0 => 13,
            ("K07/general_store", 2054, 1) if item.color == 0 => 25,
            ("K07/general_store", 2030, 1) if item.color == 0 => 5,
            ("K07/general_store", 2059, 1) if item.color == 0 => 17,
            ("K07/general_store", 2037, 1) if item.color == 0 => 15,
            ("K07/general_store", 2035, 1) if item.color == 0 => 18,
            ("K07/general_store", 2061, 1) if item.color == 0 => 15,
            ("M07/yahya", definition, 1) if equipment_sale => {
                crate::equipment::sale_price(definition)
                    .ok_or(Error("merchant does not buy this item"))?
            }
            _ => return Err(Error("merchant does not buy this item")),
        };
        let proceeds = unit * u32::from(item.quantity);
        if c.gold > GOLD_LIMIT - proceeds {
            return Err(Error("gold limit exceeded"));
        }
        let origin_key = tx.query_row(
            "SELECT origin_key FROM items WHERE owner_id=?1 AND wire_id=?2",
            params![r.owner, r.wire_id],
            |row| row.get(0),
        )?;
        let sold = SoldItem {
            item: item.clone(),
            owner_id: r.owner,
            origin_key,
        };
        tx.execute(
            "DELETE FROM items WHERE owner_id=?1 AND wire_id=?2",
            params![r.owner, r.wire_id],
        )?;
        tx.execute("UPDATE characters SET gold=gold+?1,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",params![proceeds,r.owner])?;
        tx.execute("INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,definition_id,quantity,unit_price,gold_delta,input_item_ids,output_item_ids) VALUES(?1,?2,?3,'sell',?4,?5,?6,?7,?8,'[]')",
            params![r.request_key,r.owner,r.npc_key,item.definition_id,item.quantity,unit,proceeds,format!("[{}]",r.wire_id)])?;
        Ok((finish(tx, r.owner)?, Some(sold), false))
    }
}
