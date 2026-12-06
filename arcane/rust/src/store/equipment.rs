//! One-handed sword purchases. Stock, prices and one copy per definition are
//! local policy. Every item, debit and receipt commits in the same transaction.
use super::{
    inventory::{allocate, check_revision},
    npcs::check_npc,
    *,
};

pub const STILETTO_ORIGIN: &str = "local_yahya_stiletto_v1";
pub const STILETTO_PRICE: u32 = 75;

struct PurchaseSpec {
    definition: u16,
    price: u32,
    origin: &'static str,
    armor: bool,
}

pub(super) fn granted_color(db: &Connection) -> Result<u8> {
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    Ok(if version >= 16 { 255 } else { 5 })
}

impl Store {
    pub fn buy_stiletto(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        request: &str,
    ) -> Result<(SavedCharacter, Item)> {
        self.buy_sword(owner, revision, npc, request, 59)
    }
    pub fn buy_sword(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        request: &str,
        definition: u16,
    ) -> Result<(SavedCharacter, Item)> {
        if crate::equipment::sword(definition).is_none() {
            return Err(Error("unsupported sword stock"));
        }
        self.buy_weapon(owner, revision, npc, request, definition)
    }
    pub fn buy_weapon(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        request: &str,
        definition: u16,
    ) -> Result<(SavedCharacter, Item)> {
        let spec = crate::equipment::weapon(definition)
            .filter(|s| s.price > 0)
            .ok_or(Error("unsupported sword stock"))?;
        self.purchase_equipment(
            owner,
            revision,
            npc,
            request,
            PurchaseSpec {
                definition,
                price: spec.price,
                origin: spec.origin,
                armor: false,
            },
        )
    }
    pub fn buy_armor(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        request: &str,
        definition: u16,
    ) -> Result<(SavedCharacter, Item)> {
        let spec = crate::equipment::armor(definition).ok_or(Error("unsupported armor stock"))?;
        self.purchase_equipment(
            owner,
            revision,
            npc,
            request,
            PurchaseSpec {
                definition,
                price: spec.price,
                origin: spec.origin,
                armor: true,
            },
        )
    }
    fn purchase_equipment(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
        request: &str,
        spec: PurchaseSpec,
    ) -> Result<(SavedCharacter, Item)> {
        let definition = spec.definition;
        if request.len() != 32 || !request.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(Error("invalid equipment receipt key"));
        }
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
        if spec.armor && version < 17 {
            return Err(Error("armor requires schema17"));
        }
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "M07/yahya", npc)?;
        if c.actor.battle_mode != 0 || c.actor.hp == 0 {
            return Err(Error("equipment purchase requires peace mode"));
        }
        if !spec.armor {
            rules::sword_cap(c.actor.appearance[10])?;
        }
        let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        if items.iter().any(|i| i.definition_id == definition) {
            return Err(Error(if spec.armor {
                "armor already owned"
            } else if definition == 59 {
                "stiletto already owned"
            } else if crate::equipment::weapon(definition)
                .is_some_and(|w| w.knowledge == rules::AXE_ID)
            {
                "axe already owned"
            } else {
                "sword already owned"
            }));
        }
        if c.gold < spec.price {
            return Err(Error("insufficient gold"));
        }
        let slot = (0u8..42)
            .find(|s| !items.iter().any(|i| i.container == 0 && i.slot == *s))
            .ok_or(Error("bag is full"))?;
        let id = allocate(&tx)?;
        let color = granted_color(&tx)?;
        tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,1,0,?4,?5,?6)",params![id,owner,definition,slot,color,spec.origin])?;
        tx.execute("INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,definition_id,quantity,unit_price,gold_delta,input_item_ids,output_item_ids) VALUES(?1,?2,'M07/yahya','buy',?3,1,?4,?5,'[]',?6)",params![request,owner,definition,spec.price,-i64::from(spec.price),format!("[{id}]")])?;
        tx.execute("UPDATE characters SET gold=gold-?1,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",params![spec.price,owner])?;
        let saved = load(&tx, owner)?.ok_or(Error("missing character"))?;
        let item = saved
            .actor
            .items
            .as_ref()
            .and_then(|items| items.iter().find(|i| i.wire_id == id))
            .ok_or(Error("missing purchased equipment"))?
            .clone();
        tx.commit()?;
        Ok((saved, item))
    }
}
