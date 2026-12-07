//! Version 1.0.0: local cross-city item storage through original BANK27.
//! Every operation rechecks the saved owner, revision and nearby banker.
use super::*;

fn current(db:&Connection, owner:u32, revision:i64, key:&str, npc:u32)->Result<SavedCharacter> {
    let c=inventory::check_revision(db,owner,revision)?;
    if !c.actor.bank || c.actor.hp==0 || c.actor.battle_mode!=0 || !npcs::is_banker(key) {
        return Err(Error("bank unavailable"));
    }
    npcs::check_npc(db,&c,key,npc)?;
    Ok(c)
}

impl Store {
    pub fn reserve_bank_stack(&self,owner:u32,revision:i64,key:&str,npc:u32,source:&Item,count:u16)->Result<u32> {
        let mut db=self.connect()?;
        let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c=current(&tx,owner,revision,key,npc)?;
        if !c.actor.items.as_ref().is_some_and(|items|items.contains(source))
            || !matches!(source.container,0|3) || source.germ.is_some()
            || count==0 || count>=source.quantity || rules::stack_limit(source.definition_id)<=1 {
            return Err(Error("invalid bank stack reservation"));
        }
        let id=inventory::allocate(&tx)?;tx.commit()?;Ok(id)
    }

    pub fn transfer_bank_item(&self,owner:u32,revision:i64,key:&str,npc:u32,
        source:&Item,held:&Item,destination:u8)->Result<SavedCharacter> {
        let mut db=self.connect()?;
        let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c=current(&tx,owner,revision,key,npc)?;
        let mut items=c.actor.items.clone().ok_or(Error("missing inventory"))?;
        let partial=held.quantity<source.quantity;
        if !items.contains(source) || !matches!(source.container,0|3)
            || !matches!(destination,0|3) || source.container==destination
            || held.definition_id!=source.definition_id || held.color!=source.color
            || held.germ!=source.germ || held.container!=source.container || held.slot!=source.slot
            || held.quantity==0 || held.quantity>source.quantity
            || held.quantity>rules::stack_limit(held.definition_id)
            || (held.wire_id!=source.wire_id)!=partial
            || partial && (source.germ.is_some() || rules::stack_limit(source.definition_id)<=1) {
            return Err(Error("invalid bank transfer"));
        }
        if partial {
            let next:u32=tx.query_row("SELECT next_item_id FROM item_allocator WHERE singleton=1",[],|r|r.get(0))?;
            let used:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM items WHERE wire_id=?1 UNION ALL SELECT 1 FROM encounters WHERE wire_id=?1 UNION ALL SELECT 1 FROM npc_instances WHERE wire_id=?1 UNION ALL SELECT 1 FROM corpses WHERE wire_id=?1 OR loot_wire_id=?1)",[held.wire_id],|r|r.get(0))?;
            if held.wire_id<100_000_000 || held.wire_id>=next || used {return Err(Error("invalid reserved bank identity"));}
            items.iter_mut().find(|i|i.wire_id==source.wire_id).unwrap().quantity-=held.quantity;
        } else {items.retain(|i|i.wire_id!=source.wire_id);}
        // Reuse the original CInventory::Add ordering without treating the
        // bank as carried stock. No UI-selected slot can overwrite an item.
        let projected:Vec<_>=items.iter().filter(|i|i.container==destination)
            .cloned().map(|mut i|{i.container=0;i}).collect();
        let (updates,remainder)=inventory::deposit_stack(&projected,held)
            .map_err(|e|if e.0=="bag is full" && destination==3 {Error("bank is full")} else {e})?;
        if partial {
            let origin:Option<String>=tx.query_row("SELECT origin_key FROM items WHERE wire_id=?1",[source.wire_id],|r|r.get(0))?;
            let origin=origin.map(|s|format!("{}@{}",s.split('@').next().unwrap_or(&s),held.wire_id));
            tx.execute("UPDATE items SET quantity=?1 WHERE wire_id=?2",params![source.quantity-held.quantity,source.wire_id])?;
            if let Some((slot,quantity))=remainder {
                tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",params![held.wire_id,owner,held.definition_id,quantity,destination,slot,held.color,origin])?;
            }
        } else if let Some((slot,quantity))=remainder {
            // UPDATE preserves medicine_items and permanent-item provenance.
            tx.execute("UPDATE items SET quantity=?1,container=?2,slot=?3 WHERE wire_id=?4",params![quantity,destination,slot,source.wire_id])?;
        } else {
            tx.execute("DELETE FROM items WHERE wire_id=?1",[source.wire_id])?;
        }
        for (id,quantity) in updates {tx.execute("UPDATE items SET quantity=?1 WHERE wire_id=?2",params![quantity,id])?;}
        inventory::bump(&tx,owner)?;
        let result=load(&tx,owner)?.ok_or(Error("missing bank owner"))?;
        tx.commit()?;Ok(result)
    }
}
