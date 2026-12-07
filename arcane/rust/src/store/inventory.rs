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

/// Mirror original CInventory::Add: each occupied matching slot may absorb
/// quantity, but the first empty cell immediately receives the remainder.
pub(super) fn deposit_stack(
    items: &[Item],
    incoming: &Item,
) -> Result<(Vec<(u32, u16)>, Option<(u8, u16)>)> {
    let limit = rules::stack_limit(incoming.definition_id);
    let mut remaining = incoming.quantity;
    let mut updates = vec![];
    for slot in 0..42 {
        let Some(item) = items.iter().find(|i| i.container == 0 && i.slot == slot) else {
            return Ok((updates, Some((slot, remaining))));
        };
        if item.definition_id == incoming.definition_id && item.quantity < limit {
            let amount = remaining.min(limit - item.quantity);
            updates.push((item.wire_id, item.quantity + amount));
            remaining -= amount;
            if remaining == 0 {
                return Ok((updates, None));
            }
        }
    }
    Err(Error("bag is full"))
}

impl Store {
    /// Reserve an identity only. A dropped connection never subtracts items.
    pub fn reserve_stack(
        &self,
        owner: u32,
        revision: i64,
        source: &Item,
        count: u16,
    ) -> Result<u32> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        if !items.contains(source)
            || !matches!(source.container, 0 | 2)
            || rules::stack_limit(source.definition_id) <= 1
            || source.germ.is_some()
            || count == 0
            || count >= source.quantity
        {
            return Err(Error("invalid stack reservation"));
        }
        let id = allocate(&tx)?;
        tx.commit()?;
        Ok(id)
    }

    pub fn transfer_stack(
        &self,
        owner: u32,
        revision: i64,
        source: &Item,
        held: &Item,
        destination: [u8; 2],
    ) -> Result<SavedCharacter> {
        let [container, slot] = destination;
        if !matches!(source.container, 0 | 2)
            || rules::stack_limit(source.definition_id) <= 1
            || source.germ.is_some()
            || held.germ != source.germ
            || held.color != source.color
            || held.definition_id != source.definition_id
            || held.quantity == 0
            || held.quantity > source.quantity
            || held.quantity > rules::stack_limit(source.definition_id)
            || (held.container, held.slot) != (source.container, source.slot)
            || !(container == 0 || container == 2 && slot < 21)
        {
            return Err(Error("invalid stack transfer"));
        }
        let partial = held.quantity < source.quantity;
        if (held.wire_id != source.wire_id) != partial {
            return Err(Error("invalid stack identity"));
        }
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let mut items = c.actor.items.clone().ok_or(Error("missing inventory"))?;
        if !items.contains(source) {
            return Err(Error("stale item location"));
        }
        if partial {
            let next: u32 = tx.query_row(
                "SELECT next_item_id FROM item_allocator WHERE singleton=1",
                [],
                |r| r.get(0),
            )?;
            let exists: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM items WHERE wire_id=?1)",
                [held.wire_id],
                |r| r.get(0),
            )?;
            if held.wire_id < 100_000_000 || held.wire_id >= next || exists {
                return Err(Error("invalid reserved stack identity"));
            }
            items
                .iter_mut()
                .find(|i| i.wire_id == source.wire_id)
                .unwrap()
                .quantity -= held.quantity;
        } else {
            items.retain(|i| i.wire_id != source.wire_id);
        }
        let (updates, remainder) = if container == 0 {
            deposit_stack(&items, held)?
        } else {
            if items.iter().any(|i| i.container == 2 && i.slot == slot) {
                return Err(Error("destination occupied"));
            }
            (vec![], Some((slot, held.quantity)))
        };
        // Save provenance before deleting the whole source. All quantity and
        // identity changes commit together, including an entirely merged item.
        let mut origin: Option<String> = tx.query_row(
            "SELECT origin_key FROM items WHERE wire_id=?1",
            [source.wire_id],
            |r| r.get(0),
        )?;
        if partial {
            // origin_key is unique per owner. Keep its provenance family while
            // assigning the reserved wire identity to the additional stack.
            origin = origin
                .map(|key| format!("{}@{}", key.split('@').next().unwrap_or(&key), held.wire_id));
        }
        if partial {
            tx.execute(
                "UPDATE items SET quantity=?1 WHERE wire_id=?2",
                params![source.quantity - held.quantity, source.wire_id],
            )?;
        } else {
            tx.execute("DELETE FROM items WHERE wire_id=?1", [source.wire_id])?;
        }
        for (id, quantity) in updates {
            tx.execute(
                "UPDATE items SET quantity=?1 WHERE wire_id=?2",
                params![quantity, id],
            )?;
        }
        if let Some((slot, quantity)) = remainder {
            tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",params![held.wire_id,owner,held.definition_id,quantity,container,slot,held.color,origin])?;
        }
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
    }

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
            || !(crate::rules::is_potion(item.definition_id) || matches!(item.definition_id, 70 | 71 | 803 | 174 | 175 | 192 | 473 | 482 | 485 | 486)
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
        if c.actor.hp == 0 {
            return Err(Error("character is dead"));
        }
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
        let spec=rules::potion(item.definition_id).ok_or(Error("not a usable potion"))?;
        let magic=spec.magic;
        let (current, maximum) = if magic {
            (c.actor.mp, c.max_mp)
        } else {
            (c.actor.hp, c.maximum_hp())
        };
        let recovery=spec.recovery;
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
    /// One passive tick, committed as one revision. No missed-tick replay.
    pub fn recover_resources(&self, owner: u32, revision: i64) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        if c.actor.hp == 0 { tx.commit()?; return Ok(c); }
        let hp = c.maximum_hp().min(c.actor.hp.saturating_add(c.natural_hp_recovery()));
        let mp = c.max_mp.min(c.actor.mp.saturating_add(c.natural_mp_recovery()));
        let pp = if let Some(n) = &c.actor.nutrition {
            Some(c.maximum_pp()?.min(n.pp.saturating_add(c.natural_pp_recovery()?)))
        } else { None };
        let pp_changed = pp != c.actor.nutrition.as_ref().map(|n| n.pp);
        if hp == c.actor.hp && mp == c.actor.mp && !pp_changed { tx.commit()?; return Ok(c); }
        if pp_changed {
            tx.execute("UPDATE character_nutrition SET pp=?1 WHERE owner_id=?2", params![pp,owner])?;
        }
        tx.execute("UPDATE characters SET hp=?1,mp=?2 WHERE id=?3", params![hp,mp,owner])?;
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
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
