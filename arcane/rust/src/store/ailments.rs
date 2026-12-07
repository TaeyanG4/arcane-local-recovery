//! One native disease category and one poison category. Never stack disease
//! modifiers: original removal clears the whole category even if another remains.
//! schema26 adds bounded poison ticks and a local collapse cleanup policy.
//! Disease persists until matching treatment; original server timing is unknown.
use super::{inventory::{bump, check_revision}, *};

pub(super) fn combat_enabled(db: &Connection) -> Result<bool> {
    Ok(db.pragma_query_value(None,"user_version",|r|r.get::<_,u32>(0))? >= 26)
}
pub(super) fn enabled(db: &Connection) -> Result<bool> {
    Ok(db.pragma_query_value(None, "user_version", |r| r.get::<_,u32>(0))? >= 25)
}
pub(super) fn flags(db: &Connection, owner: u32) -> Result<(bool,bool)> {
    if !enabled(db)? { return Ok((false,false)); }
    Ok(db.query_row("SELECT typhoid,poisoned FROM character_ailments WHERE owner_id=?1",
       [owner], |r| Ok((r.get(0)?,r.get(1)?))).optional()?.unwrap_or((false,false)))
}
pub(super) fn clock(db: &Connection, owner: u32, epoch: i64) -> Result<()> {
    if !enabled(db)? { return Err(Error("ailments require schema25")); }
    if epoch < 0 { return Err(Error("invalid ailment clock")); }
    let last:Option<i64>=db.query_row("SELECT last_changed_epoch_ms FROM character_ailments WHERE owner_id=?1",
        [owner], |r|r.get(0)).optional()?;
    if last.is_some_and(|v|epoch<v) { return Err(Error("clock moved backwards")); }
    Ok(())
}
pub(super) fn change(db: &Connection, owner: u32, definition: u32, active: bool, epoch: i64) -> Result<()> {
    clock(db,owner,epoch)?;
    let (mut typhoid,mut poisoned)=flags(db,owner)?;
    match definition {
        492 => {
            db.execute("UPDATE character_nutrition SET food_poisoned=?1 WHERE owner_id=?2",params![active,owner])?;
            if active { typhoid=false; }
        },
        493 => {
            typhoid=active;
            if active { db.execute("UPDATE character_nutrition SET food_poisoned=0 WHERE owner_id=?1",[owner])?; }
        },
        509 => poisoned=active,
        _ => return Err(Error("unsupported ailment")),
    }
    db.execute("INSERT INTO character_ailments VALUES(?1,?2,?3,?4) ON CONFLICT(owner_id) DO UPDATE SET typhoid=excluded.typhoid,poisoned=excluded.poisoned,last_changed_epoch_ms=excluded.last_changed_epoch_ms",
        params![owner,typhoid,poisoned,epoch])?;
    if definition == 509 && combat_enabled(db)? {
        if active {
            // Repeat hits do not postpone the first tick or extend one episode.
            let end=epoch.checked_add(30_000).ok_or(Error("poison timestamp overflow"))?;
            let next=epoch.checked_add(3_000).ok_or(Error("poison timestamp overflow"))?;
            db.execute("INSERT INTO poison_timers VALUES(?1,?2,?3) ON CONFLICT(owner_id) DO UPDATE SET expires_epoch_ms=excluded.expires_epoch_ms,next_tick_epoch_ms=excluded.next_tick_epoch_ms WHERE poison_timers.expires_epoch_ms<=?4",
                params![owner,end,next,epoch])?;
        } else { db.execute("DELETE FROM poison_timers WHERE owner_id=?1",[owner])?; }
    }
    Ok(())
}
/// Called only in the transaction that commits a confirmed monster hit.
pub(super) fn impact(db:&Connection,owner:u32,creature:u16,collapsed:bool,epoch:i64)->Result<()> {
    if !combat_enabled(db)? { return Ok(()); }
    if collapsed {
        for definition in [492,493,509] { change(db,owner,definition,false,epoch)?; }
    } else if let Some(definition)=match creature {169=>Some(509),167=>Some(493),_=>None} {
        change(db,owner,definition,true,epoch)?;
    }
    Ok(())
}
pub(super) fn cure(db: &Connection, c: &SavedCharacter, disease: bool, epoch: i64) -> Result<()> {
    let n=c.actor.nutrition.as_ref().ok_or(Error("missing nutrition"))?;
    let definition=if disease { n.disease().ok_or(Error("not diseased"))? }
        else if n.poisoned {509} else {return Err(Error("not poisoned"));};
    change(db,c.actor.id,definition,false,epoch)
}
impl Store {
    pub fn infection_enabled(&self)->Result<bool> { combat_enabled(&self.connect()?) }
    /// One nonlethal HP per three seconds, at most one debit per call. Missed
    /// ticks are never replayed after disconnect or a stalled session.
    pub fn tick_ailments(&self,owner:u32,revision:i64,epoch:i64)->Result<Option<SavedCharacter>> {
        let mut db=self.connect()?;
        if !combat_enabled(&db)? {return Ok(None);}
        let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c=check_revision(&tx,owner,revision)?;
        clock(&tx,owner,epoch)?;
        if !flags(&tx,owner)?.1 {return Ok(None);}
        let timer:Option<(i64,i64)>=tx.query_row("SELECT expires_epoch_ms,next_tick_epoch_ms FROM poison_timers WHERE owner_id=?1",[owner],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
        if let Some((end,next))=timer {
            if epoch>=end { change(&tx,owner,509,false,epoch)?; }
            else if epoch>=next {
                tx.execute("UPDATE characters SET hp=max(1,hp-1) WHERE id=?1 AND hp>0",[owner])?;
                let next=epoch.checked_add(3_000).ok_or(Error("poison timestamp overflow"))?.min(end);
                tx.execute("UPDATE poison_timers SET next_tick_epoch_ms=?1 WHERE owner_id=?2",params![next,owner])?;
                tx.execute("UPDATE character_ailments SET last_changed_epoch_ms=?1 WHERE owner_id=?2",params![epoch,owner])?;
            } else { return Ok(None); }
        } else {
            // A schema25 poison has no timestamp. Start its bounded lifetime
            // on the first new-runtime tick; do not fabricate offline damage.
            change(&tx,owner,509,true,epoch)?;
        }
        bump(&tx,owner)?;
        let c=load(&tx,c.actor.id)?.ok_or(Error("missing character"))?;
        tx.commit()?;Ok(Some(c))
    }
    pub fn ailments_enabled(&self) -> Result<bool> { enabled(&self.connect()?) }
    /// Disposable diagnostic and server combat primitive, never a chat command.
    pub fn apply_ailment(&self, owner:u32, revision:i64, definition:u32, epoch:i64) -> Result<SavedCharacter> {
        let mut db=self.connect()?;let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c=check_revision(&tx,owner,revision)?;
        if c.actor.hp==0 { return Err(Error("character is dead")); }
        change(&tx,owner,definition,true,epoch)?;bump(&tx,owner)?;
        let result=load(&tx,owner)?.ok_or(Error("missing character"))?;tx.commit()?;Ok(result)
    }
    pub fn consume_ailment_medicine(&self,r:&nutrition::FoodUse)->Result<SavedCharacter> {
        let mut db=self.connect()?;let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        clock(&tx,r.owner,r.epoch_ms)?;
        let c=check_revision(&tx,r.owner,r.revision)?;
        if c.actor.hp==0 {return Err(Error("character is dead"));}
        let item=c.actor.items.as_ref().and_then(|v|v.iter().find(|i|i.wire_id==r.wire_id)).ok_or(Error("item not owned"))?;
        if !matches!(item.definition_id,175|192) || !(1..=5).contains(&item.quantity) || !matches!(item.container,0|2) {
            return Err(Error("not usable ailment medicine"));
        }
        let n=c.actor.nutrition.as_ref().ok_or(Error("missing nutrition"))?;
        if item.definition_id==175 && !n.typhoid {return Err(Error("not typhoid"));}
        cure(&tx,&c,item.definition_id==175,r.epoch_ms)?;
        if item.quantity==1 {tx.execute("DELETE FROM items WHERE wire_id=?1",[r.wire_id])?;}
        else {tx.execute("UPDATE items SET quantity=quantity-1 WHERE wire_id=?1",[r.wire_id])?;}
        bump(&tx,r.owner)?;let result=load(&tx,r.owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;Ok(result)
    }
}
