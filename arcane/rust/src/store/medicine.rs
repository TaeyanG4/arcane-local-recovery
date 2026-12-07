//! Original Medicine requirements with explicit restoration gameplay policies.
//! One newly examined food grants XP10; disinfection grants XP10; first aid
//! restores ceil(max HP / 10) and grants XP3. All outcomes commit together.
use super::{
    inventory::{bump, check_revision},
    *,
};

#[derive(Clone, Debug, Deserialize)]
pub struct MedicineUse {
    pub owner: u32,
    pub revision: i64,
    pub ability: u32,
    pub target: Option<u32>,
    pub epoch_ms: i64,
}
#[derive(Serialize)]
pub struct MedicineResult {
    pub character: SavedCharacter,
    pub effect_generation: Option<i64>,
    pub effect_added: bool,
    pub inspected_item: Option<u32>,
    pub changed_item: Option<Item>,
    pub experience_delta: u32,
    pub healed: u16,
}
pub(super) fn enabled(db: &Connection) -> Result<bool> {
    Ok(db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 11)
}
pub(super) fn loot_germ(
    db: &Connection,
    owner: u32,
    key: &str,
    generation: i64,
) -> Result<Option<u16>> {
    if !enabled(db)? {
        return Ok(None);
    }
    Ok(db.query_row("SELECT germ_definition FROM medicine_loot WHERE owner_id=?1 AND spawn_key=?2 AND generation=?3", params![owner,key,generation], |r| r.get(0)).optional()?)
}
pub(super) fn seed_loot(
    db: &Connection,
    owner: u32,
    key: &str,
    generation: i64,
    drop: Option<u16>,
) -> Result<()> {
    // Deterministic local contamination: every third chicken generation.
    // The durable claim records the choice before a corpse can be collected.
    if enabled(db)? && drop == Some(135) && generation % 3 == 0 {
        db.execute(
            "INSERT INTO medicine_loot VALUES(?1,?2,?3,492)",
            params![owner, key, generation],
        )?;
    }
    Ok(())
}
pub(super) fn transfer_loot(
    db: &Connection,
    owner: u32,
    key: &str,
    generation: i64,
    wire_id: u32,
) -> Result<Option<u16>> {
    let germ = loot_germ(db, owner, key, generation)?;
    if let Some(germ) = germ {
        db.execute(
            "INSERT INTO medicine_items(wire_id,germ_definition,examined) VALUES(?1,?2,0)",
            params![wire_id, germ],
        )?;
    }
    Ok(germ)
}
fn validate(db: &Connection, r: &MedicineUse) -> Result<SavedCharacter> {
    if !enabled(db)? {
        return Err(Error("Medicine requires schema11"));
    }
    let required = rules::medicine_requirement(r.ability)?;
    if matches!(r.ability,1203|1204) { ailments::clock(db,r.owner,r.epoch_ms)?; }
    if r.epoch_ms < 0 {
        return Err(Error("invalid Medicine clock"));
    }
    let c = check_revision(db, r.owner, r.revision)?;
    if c.actor.hp == 0 {
        return Err(Error("character is dead"));
    }
    let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::MEDICINE_ID as usize];
    if rules::level_for_experience(xp, rules::medicine_cap(c.actor.appearance[10])?)? < required {
        return Err(Error("Medicine knowledge insufficient"));
    }
    let cooldown = db.query_row("SELECT used_at_epoch_ms,ready_at_epoch_ms FROM medicine_cooldowns WHERE owner_id=?1 AND ability_id=?2", params![r.owner,r.ability], |row| Ok((row.get::<_,i64>(0)?,row.get::<_,i64>(1)?))).optional()?;
    if let Some((used, ready)) = cooldown {
        if r.epoch_ms < used {
            return Err(Error("clock moved backwards"));
        }
        if r.epoch_ms < ready {
            return Err(Error("Medicine cooling down"));
        }
    }
    match r.ability {
        rules::DETECT_INFECTION_ABILITY => {
            if r.target.is_some() {
                return Err(Error("detection does not take a target"));
            }
        }
        rules::DISINFECTION_ABILITY => {
            let item = c
                .actor
                .items
                .as_ref()
                .and_then(|items| items.iter().find(|i| Some(i.wire_id) == r.target))
                .ok_or(Error("Medicine item not owned"))?;
            if item.definition_id != 135 || item.quantity != 1 || item.container != 0 {
                return Err(Error("disinfection requires bag food"));
            }
            if item.germ.is_none() {
                return Err(Error("item is not infected"));
            }
        }
        rules::FIRST_AID_ABILITY => {
            if r.target != Some(c.actor.object_id) {
                return Err(Error("first aid supports self only"));
            }
            if c.actor.hp >= c.maximum_hp() {
                return Err(Error("HP already full"));
            }
        }
        rules::CURE_DISEASE_ABILITY | rules::CURE_POISON_ABILITY => {
            if r.target != Some(c.actor.object_id) { return Err(Error("cure supports self only")); }
            let n=c.actor.nutrition.as_ref().ok_or(Error("missing nutrition"))?;
            if r.ability==1203 && n.disease().is_none() {return Err(Error("not diseased"));}
            if r.ability==1204 && !n.poisoned {return Err(Error("not poisoned"));}
        }
        _ => unreachable!("validated Medicine ability"),
    }
    Ok(c)
}
impl Store {
    /// Read-only preflight for a connection-owned, interruptible cast.
    /// Completion must revalidate the current revision and all requirements.
    pub fn check_medicine(&self, request: &MedicineUse) -> Result<()> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        validate(&tx, request)?;
        Ok(())
    }
    pub fn use_medicine(&self, request: &MedicineUse) -> Result<MedicineResult> {
        let r = request;
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = validate(&tx, r)?;
        let mut effect_generation = None;
        let mut effect_added = false;
        let mut inspected_item = None;
        let mut changed_id = None;
        let mut hp = c.actor.hp;
        let gain = match r.ability {
            rules::DETECT_INFECTION_ABILITY => {
                let old = tx.query_row("SELECT generation,state,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM ability_effects WHERE owner_id=?1 AND ability_id=1200", [r.owner], |row| Ok((row.get::<_,i64>(0)?, row.get::<_,String>(1)?, row.get::<_,i64>(2)?, row.get::<_,i64>(3)?, row.get::<_,i64>(4)?))).optional()?;
                let mut generation = 1;
                if let Some((prior, state, cast, expires, last)) = old {
                    if r.epoch_ms < cast || r.epoch_ms < last {
                        return Err(Error("clock moved backwards"));
                    }
                    if state == "ACTIVE" && r.epoch_ms < expires {
                        generation = prior;
                    } else {
                        generation = prior
                            .checked_add(1)
                            .ok_or(Error("effect generation exhausted"))?;
                        effect_added = true;
                    }
                } else {
                    effect_added = true;
                }
                if generation >= 2_147_483_647 {
                    return Err(Error("effect generation exhausted"));
                }
                inspected_item = tx.query_row("SELECT i.wire_id FROM items i LEFT JOIN medicine_items m USING(wire_id) WHERE i.owner_id=?1 AND i.definition_id=135 AND i.container IN (0,2) AND COALESCE(m.examined,0)=0 ORDER BY i.container,i.slot,i.wire_id LIMIT 1", [r.owner], |row| row.get::<_,u32>(0)).optional()?;
                if let Some(item) = inspected_item {
                    tx.execute("INSERT INTO medicine_items(wire_id,germ_definition,examined) VALUES(?1,NULL,1) ON CONFLICT(wire_id) DO UPDATE SET examined=1", [item])?;
                } else if !effect_added {
                    return Err(Error("no unexamined food"));
                }
                if effect_added {
                    let expires = r
                        .epoch_ms
                        .checked_add(rules::DETECTION_DURATION_MS)
                        .ok_or(Error("effect timestamp overflow"))?;
                    tx.execute("INSERT INTO ability_effects VALUES(?1,1200,?2,'ACTIVE',?3,?4,?3) ON CONFLICT(owner_id,ability_id) DO UPDATE SET generation=excluded.generation,state='ACTIVE',cast_at_epoch_ms=excluded.cast_at_epoch_ms,expires_at_epoch_ms=excluded.expires_at_epoch_ms,last_seen_epoch_ms=excluded.last_seen_epoch_ms", params![r.owner,generation,r.epoch_ms,expires])?;
                } else {
                    tx.execute("UPDATE ability_effects SET last_seen_epoch_ms=?1 WHERE owner_id=?2 AND ability_id=1200", params![r.epoch_ms,r.owner])?;
                }
                effect_generation = Some(generation);
                if inspected_item.is_some() { 10 } else { 0 }
            }
            rules::DISINFECTION_ABILITY => {
                let item = r.target.ok_or(Error("missing Medicine target"))?;
                if tx.execute("UPDATE medicine_items SET germ_definition=NULL WHERE wire_id=?1 AND germ_definition IS NOT NULL", [item])? != 1 {
                    return Err(Error("item infection changed"));
                }
                changed_id = Some(item);
                10
            }
            rules::FIRST_AID_ABILITY => {
                let max_hp = c.maximum_hp();
                hp = hp.saturating_add(max_hp.div_ceil(10)).min(max_hp);
                3
            }
            rules::CURE_DISEASE_ABILITY | rules::CURE_POISON_ABILITY => {
                ailments::cure(&tx,&c,r.ability==1203,r.epoch_ms)?;
                if r.ability==1203 {4} else {5}
            }
            _ => unreachable!("validated Medicine ability"),
        };
        let race = c.actor.appearance[10];
        let xp =
            c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::MEDICINE_ID as usize];
        let new_xp = rules::advance_medicine(xp, race, gain)?;
        let points = c.actor.base_points.ok_or(Error("missing base progress"))?;
        let cap = rules::medicine_cap(race)?;
        let new_points =
            if rules::level_for_experience(new_xp, cap)? > rules::level_for_experience(xp, cap)? {
                rules::grow_medicine_once(points)?
            } else {
                points
            };
        tx.execute(
            "UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=11",
            params![new_xp, r.owner],
        )?;
        if points != new_points {
            tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5", params![new_points[0],new_points[1],new_points[2],new_points[3],r.owner])?;
        }
        let max_hp = c.maximum_hp_after_growth(new_points)?;
        hp = hp.min(max_hp);
        let mp = c.actor.mp.min(rules::maximum_mp(new_points, race)?);
        let ready = r
            .epoch_ms
            .checked_add(rules::medicine_cooldown_ms(r.ability)?)
            .ok_or(Error("Medicine timestamp overflow"))?;
        tx.execute("INSERT INTO medicine_cooldowns VALUES(?1,?2,?3,?4) ON CONFLICT(owner_id,ability_id) DO UPDATE SET used_at_epoch_ms=excluded.used_at_epoch_ms,ready_at_epoch_ms=excluded.ready_at_epoch_ms", params![r.owner,r.ability,r.epoch_ms,ready])?;
        tx.execute(
            "UPDATE characters SET hp=?1,mp=?2 WHERE id=?3",
            params![hp, mp, r.owner],
        )?;
        bump(&tx, r.owner)?;
        let character = load(&tx, r.owner)?.ok_or(Error("missing character"))?;
        let changed_item = changed_id.and_then(|id| {
            character
                .actor
                .items
                .as_ref()?
                .iter()
                .find(|i| i.wire_id == id)
                .cloned()
        });
        tx.commit()?;
        Ok(MedicineResult {
            character,
            effect_generation,
            effect_added,
            inspected_item,
            changed_item,
            experience_delta: new_xp - xp,
            healed: hp.saturating_sub(c.actor.hp),
        })
    }
}
