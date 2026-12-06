//! Shared object identities and atomic inventory operations from v21.
use super::*;

pub(super) fn check_revision(db: &Connection, owner: u32, revision: i64) -> Result<SavedCharacter> {
    let character = load(db, owner)?.ok_or(Error("missing character"))?;
    if character.revision != revision {
        return Err(Error("stale character revision"));
    }
    Ok(character)
}
pub(super) fn allocate(db: &Connection) -> Result<u32> {
    let mut id: u32 = db.query_row(
        "SELECT next_item_id FROM item_allocator WHERE singleton=1",
        [],
        |r| r.get(0),
    )?;
    if !(100_000_000..=2_147_483_646).contains(&id) {
        return Err(Error("invalid object allocator"));
    }
    loop {
        let occupied:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM items WHERE wire_id=?1 UNION ALL SELECT 1 FROM encounters WHERE wire_id=?1 UNION ALL SELECT 1 FROM npc_instances WHERE wire_id=?1 UNION ALL SELECT 1 FROM corpses WHERE wire_id=?1 OR loot_wire_id=?1)",[id],|r| r.get(0))?;
        if !occupied {
            break;
        }
        id += 1;
        if id > 2_147_483_646 {
            return Err(Error("object namespace exhausted"));
        }
    }
    db.execute(
        "UPDATE item_allocator SET next_item_id=?1 WHERE singleton=1",
        [id + 1],
    )?;
    Ok(id)
}
pub(super) fn bump(db: &Connection, owner: u32) -> Result<()> {
    nutrition::clamp(db, owner)?;
    db.execute(
        "UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?1",
        [owner],
    )?;
    Ok(())
}
impl Store {
    pub fn claim_grant(&self, owner: u32) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current = load(&tx, owner)?.ok_or(Error("missing character"))?;
        let state:Option<String>=tx.query_row("SELECT state FROM inventory_grants WHERE owner_id=?1 AND grant_key='starter_potions_v1'",[owner],|r|r.get(0)).optional()?;
        if state.as_deref() != Some("pending") {
            return Ok(current);
        }
        let inventory = current
            .actor
            .items
            .as_ref()
            .ok_or(Error("missing inventory"))?;
        let Some(slot) = (0u8..42).find(|slot| {
            !inventory
                .iter()
                .any(|i| i.container == 0 && i.slot == *slot)
        }) else {
            return Ok(current);
        };
        let id = allocate(&tx)?;
        tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,191,5,0,?3,0,'starter_potions_v1')",params![id,owner,slot])?;
        tx.execute("UPDATE inventory_grants SET state='claimed' WHERE owner_id=?1 AND grant_key='starter_potions_v1'",[owner])?;
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
    }
    pub fn move_item(
        &self,
        owner: u32,
        revision: i64,
        wire_id: u32,
        source: [u8; 2],
        destination: [u8; 2],
    ) -> Result<SavedCharacter> {
        self.move_item_timed(owner, revision, wire_id, [source, destination], None)
    }
    pub fn move_item_at(
        &self,
        owner: u32,
        revision: i64,
        wire_id: u32,
        locations: [[u8; 2]; 2],
        now_ms: i64,
    ) -> Result<SavedCharacter> {
        self.move_item_timed(owner, revision, wire_id, locations, Some(now_ms))
    }
    fn move_item_timed(
        &self,
        owner: u32,
        revision: i64,
        wire_id: u32,
        locations: [[u8; 2]; 2],
        now_ms: Option<i64>,
    ) -> Result<SavedCharacter> {
        let [source, destination] = locations;
        let [container, slot] = destination;
        if !match container {
            0 => slot < 42,
            2 => slot < 21,
            1 => matches!(slot, 1 | 2 | 3 | 4 | 8 | 9 | 15 | 16 | 17),
            _ => false,
        } {
            return Err(Error("invalid destination slot"));
        }
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let strength = now_ms.map_or(c.base_levels[0], |now| c.effective_strength(now));
        let inventory = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        let item = inventory
            .iter()
            .find(|i| i.wire_id == wire_id)
            .ok_or(Error("item not owned"))?;
        if [item.container, item.slot] != source {
            return Err(Error("stale item location"));
        }
        if crate::equipment::movable(item.definition_id) {
            if crate::equipment::starter_clothing(item.definition_id) {
                let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
                if version < 15 {
                    return Err(Error("starter clothing requires schema15"));
                }
            }
            let equipment_slot = world::equipment_slot(item.definition_id)?;
            if !matches!(source[0], 0 | 1)
                || !matches!(container, 0 | 1)
                || source[0] == 1 && source[1] != equipment_slot
                || container == 1 && slot != equipment_slot
                || source[0] == container && source != destination
            {
                return Err(Error("unsupported equipment move"));
            }
            if container == 1 {
                if (slot == 3 && inventory.iter().any(|i| i.container == 1 && i.slot == 9))
                    || (slot == 9 && inventory.iter().any(|i| i.container == 1 && i.slot == 3))
                {
                    return Err(Error("leggings exclude boots"));
                }
                let shield = inventory.iter().any(|i| i.container == 1 && i.slot == 17);
                let two_handed = inventory.iter().any(|i| {
                    i.container == 1
                        && i.slot == 16
                        && crate::equipment::two_handed(i.definition_id)
                });
                if crate::equipment::two_handed(item.definition_id) && shield
                    || item.definition_id == 113 && two_handed
                {
                    return Err(Error("two-handed sword excludes shield"));
                }
                if let Some(spec) = crate::equipment::weapon(item.definition_id) {
                    let race = c.actor.appearance[10];
                    let cap = rules::melee_cap(race, spec.knowledge)?;
                    let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?
                        [spec.knowledge as usize];
                    rules::advance_melee(xp, race, spec.knowledge)?;
                    if strength < spec.strength
                        || rules::level_for_experience(xp, cap)? < spec.level
                    {
                        return Err(Error(crate::equipment::requirement_error(
                            item.definition_id,
                        )));
                    }
                } else if let Some(armor) = crate::equipment::armor(item.definition_id) {
                    if strength < armor.strength {
                        return Err(Error("armor requirements not met"));
                    }
                } else if crate::equipment::starter_clothing(item.definition_id) {
                    if strength < 10 {
                        return Err(Error("starter clothing requirements not met"));
                    }
                } else if strength < 15 {
                    return Err(Error("buckler requirements not met"));
                }
            }
        } else if source[0] == 1
            || container == 1
            || !(matches!(item.definition_id, 803 | 174 | 191 | 193)
                || crate::creatures::is_loot(item.definition_id))
        {
            return Err(Error("unsupported inventory item"));
        }
        if source != destination {
            if inventory
                .iter()
                .any(|i| i.container == container && i.slot == slot)
            {
                return Err(Error("destination occupied"));
            }
            tx.execute(
                "UPDATE items SET container=?1,slot=?2 WHERE wire_id=?3",
                params![container, slot, wire_id],
            )?;
            bump(&tx, owner)?;
        }
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
    }
    pub fn consume_potion(
        &self,
        owner: u32,
        revision: i64,
        wire_id: u32,
    ) -> Result<(SavedCharacter, u16)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let item = c
            .actor
            .items
            .as_ref()
            .and_then(|items| items.iter().find(|i| i.wire_id == wire_id))
            .ok_or(Error("item not owned"))?;
        if !rules::is_potion(item.definition_id)
            || !matches!(item.container, 0 | 2)
            || !(1..=5).contains(&item.quantity)
        {
            return Err(Error("not a usable potion"));
        }
        let magic = item.definition_id == rules::MAGIC_POTION;
        let (current, maximum, recovery) = if magic {
            (c.actor.mp, c.max_mp, 56)
        } else {
            (c.actor.hp, c.maximum_hp(), 64)
        };
        if current >= maximum {
            return Err(Error(if magic {
                "MP already full"
            } else {
                "HP already full"
            }));
        }
        let restored = maximum.min(current.saturating_add(recovery));
        let remaining = item.quantity - 1;
        if remaining == 0 {
            tx.execute("DELETE FROM items WHERE wire_id=?1", [wire_id])?;
        } else {
            tx.execute(
                "UPDATE items SET quantity=?1 WHERE wire_id=?2",
                params![remaining, wire_id],
            )?;
        }
        tx.execute(
            if magic {
                "UPDATE characters SET mp=?1 WHERE id=?2"
            } else {
                "UPDATE characters SET hp=?1 WHERE id=?2"
            },
            params![restored, owner],
        )?;
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((result, remaining))
    }
    pub fn heal_resources(&self, owner: u32, revision: i64) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let hp = c.maximum_hp();
        tx.execute(
            "UPDATE characters SET hp=?1,mp=?2 WHERE id=?3",
            params![hp, c.max_mp, owner],
        )?;
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
    }
}
