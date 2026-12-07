//! Persistent PP and food poisoning, separate from expiring Soul effects.
//! Local policy: food restores PP28; confirmed melee hits spend PP1. Empty PP
//! or food poisoning halves melee damage (once, minimum1). Meals require 1s.
//! No passive HP damage or cure-on-reconnect is inferred from this disease.
use super::{
    inventory::{bump, check_revision},
    *,
};

#[derive(Clone, Debug, Deserialize)]
pub struct FoodUse {
    pub owner: u32,
    pub revision: i64,
    pub wire_id: u32,
    pub epoch_ms: i64,
}

pub(super) fn enabled(db: &Connection) -> Result<bool> {
    Ok(db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 12)
}

/// Match the actor projection's attached effects; expiration first removes the
/// effect and then clamps PP in that same transaction. Reading never refills PP.
pub(super) fn maximum(db: &Connection, owner: u32) -> Result<u16> {
    let points = db.query_row("SELECT str_points,dex_points,int_points,sta_points FROM base_stat_progress WHERE owner_id=?1", [owner], |r| Ok([r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?]))?;
    let levels = rules::stat_levels(points)?;
    let (cat,wolf): (bool,bool) = db.query_row("SELECT EXISTS(SELECT 1 FROM ability_effects WHERE owner_id=?1 AND ability_id=1270 AND state='ACTIVE'),EXISTS(SELECT 1 FROM ability_effects WHERE owner_id=?1 AND ability_id=1272 AND state='ACTIVE')", [owner], |r| Ok((r.get(0)?,r.get(1)?)))?;
    rules::maximum_pp(
        u16::from(levels[0]) + u16::from(wolf) * 10,
        u16::from(levels[1]) + u16::from(cat) * 5,
    )
}

pub(super) fn seed(db: &Connection, owner: u32, legacy: bool) -> Result<()> {
    let maximum = maximum(db, owner)?;
    db.execute(
        "INSERT INTO character_nutrition VALUES(?1,?2,0,NULL)",
        params![owner, if legacy { maximum.min(100) } else { maximum }],
    )?;
    Ok(())
}

pub(super) fn load(db: &Connection, owner: u32) -> Result<Option<world::Nutrition>> {
    if !enabled(db)? {
        return Ok(None);
    }
    let (typhoid,poisoned)=ailments::flags(db,owner)?;
    let n = db.query_row(
        "SELECT pp,food_poisoned FROM character_nutrition WHERE owner_id=?1",
        [owner],
        |r| {
            Ok(world::Nutrition {
                pp: r.get(0)?,
                food_poisoned: r.get(1)?,
                typhoid, poisoned,
            })
        },
    )?;
    if n.food_poisoned && n.typhoid {return Err(Error("conflicting saved diseases"));}
    if n.pp > maximum(db, owner)? {
        return Err(Error("saved PP exceeds maximum"));
    }
    Ok(Some(n))
}

pub(super) fn clamp(db: &Connection, owner: u32) -> Result<()> {
    if enabled(db)? {
        db.execute(
            "UPDATE character_nutrition SET pp=MIN(pp,?1) WHERE owner_id=?2",
            params![maximum(db, owner)?, owner],
        )?;
    }
    Ok(())
}

/// Runs inside the hit transaction after target/weapon checks. Failure later
/// rolls the PP cost back together with damage, growth, loot and revisions.
pub(super) fn melee_damage(db: &Connection, c: &SavedCharacter, damage: u16) -> Result<u16> {
    let Some(n) = &c.actor.nutrition else {
        return Ok(damage);
    };
    db.execute(
        "UPDATE character_nutrition SET pp=MAX(0,pp-1) WHERE owner_id=?1",
        [c.actor.id],
    )?;
    Ok(if n.pp == 0 || n.disease().is_some() {
        (damage / 2).max(1)
    } else {
        damage
    })
}

impl Store {
    pub fn consume_food_medicine(&self, r: &FoodUse) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if !enabled(&tx)? {
            return Err(Error("food requires schema12"));
        }
        if r.epoch_ms < 0 {
            return Err(Error("invalid meal clock"));
        }
        let c = check_revision(&tx, r.owner, r.revision)?;
        if c.actor.hp == 0 {
            return Err(Error("character is dead"));
        }
        let item = c
            .actor
            .items
            .as_ref()
            .and_then(|items| items.iter().find(|i| i.wire_id == r.wire_id))
            .ok_or(Error("item not owned"))?;
        if item.definition_id != rules::FOOD_MEDICINE
            || !(1..=5).contains(&item.quantity)
            || !matches!(item.container, 0 | 2)
        {
            return Err(Error("not usable food medicine"));
        }
        if !c
            .actor
            .nutrition
            .as_ref()
            .ok_or(Error("missing nutrition"))?
            .food_poisoned
        {
            return Err(Error("not food poisoned"));
        }
        let last: Option<i64> = tx.query_row(
            "SELECT last_meal_epoch_ms FROM character_nutrition WHERE owner_id=?1",
            [r.owner],
            |row| row.get(0),
        )?;
        if last.is_some_and(|last| r.epoch_ms < last) {
            return Err(Error("clock moved backwards"));
        }
        if item.quantity == 1 {
            tx.execute("DELETE FROM items WHERE wire_id=?1", [r.wire_id])?;
        } else {
            tx.execute(
                "UPDATE items SET quantity=quantity-1 WHERE wire_id=?1",
                [r.wire_id],
            )?;
        }
        if ailments::enabled(&tx)? { ailments::change(&tx,r.owner,492,false,r.epoch_ms)?; }
        else { tx.execute("UPDATE character_nutrition SET food_poisoned=0 WHERE owner_id=?1",[r.owner])?; }
        bump(&tx, r.owner)?;
        let c = super::load(&tx, r.owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(c)
    }
    pub fn consume_food(&self, r: &FoodUse) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if !enabled(&tx)? {
            return Err(Error("food requires schema12"));
        }
        if r.epoch_ms < 0 {
            return Err(Error("invalid meal clock"));
        }
        let c = check_revision(&tx, r.owner, r.revision)?;
        if c.actor.hp == 0 {
            return Err(Error("character is dead"));
        }
        let item = c
            .actor
            .items
            .as_ref()
            .and_then(|items| items.iter().find(|i| i.wire_id == r.wire_id))
            .ok_or(Error("item not owned"))?;
        if item.definition_id != 135 || item.quantity != 1 || !matches!(item.container, 0 | 2) {
            return Err(Error("not usable food"));
        }
        if item
            .germ
            .is_some_and(|g| u32::from(g) != rules::FOOD_POISON_GERM)
        {
            return Err(Error("unsupported food infection"));
        }
        let n = c
            .actor
            .nutrition
            .as_ref()
            .ok_or(Error("missing nutrition"))?;
        let maximum = maximum(&tx, r.owner)?;
        if n.pp >= maximum {
            return Err(Error("PP already full"));
        }
        let last: Option<i64> = tx.query_row(
            "SELECT last_meal_epoch_ms FROM character_nutrition WHERE owner_id=?1",
            [r.owner],
            |row| row.get(0),
        )?;
        if let Some(last) = last {
            if r.epoch_ms < last {
                return Err(Error("clock moved backwards"));
            }
            if r.epoch_ms - last < 1000 {
                return Err(Error("food cooling down"));
            }
        }
        tx.execute(
            "DELETE FROM items WHERE wire_id=?1 AND owner_id=?2",
            params![r.wire_id, r.owner],
        )?;
        tx.execute("UPDATE character_nutrition SET pp=?1,food_poisoned=?2,last_meal_epoch_ms=?3 WHERE owner_id=?4", params![n.pp.saturating_add(28).min(maximum),n.food_poisoned || item.germ.is_some(),r.epoch_ms,r.owner])?;
        if item.germ.is_some() && ailments::enabled(&tx)? { ailments::change(&tx,r.owner,492,true,r.epoch_ms)?; }
        bump(&tx, r.owner)?;
        let result = super::load(&tx, r.owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(result)
    }
}
