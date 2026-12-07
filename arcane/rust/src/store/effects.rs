//! Persistent Soul lifetimes and READY-bound travel transactions.
use super::inventory::{bump, check_revision};
use super::*;

fn expire_locked(
    db: &Connection,
    owner: u32,
    ability: u32,
    now_ms: i64,
    force: bool,
) -> Result<Option<i64>> {
    let effect=db.query_row("SELECT generation,state,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM ability_effects WHERE owner_id=?1 AND ability_id=?2",params![owner,ability],|r| Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?))).optional()?;
    let Some((generation, state, cast, expires, last)) = effect else {
        return Ok(None);
    };
    if state != "ACTIVE" {
        return Ok(None);
    }
    if force || now_ms >= expires || now_ms < cast || now_ms < last {
        db.execute("UPDATE ability_effects SET state='EXPIRED' WHERE owner_id=?1 AND ability_id=?3 AND generation=?2 AND state='ACTIVE'",params![owner,generation,ability])?;
        return Ok(Some(generation));
    }
    if now_ms > last {
        db.execute("UPDATE ability_effects SET last_seen_epoch_ms=?1 WHERE owner_id=?2 AND ability_id=?4 AND generation=?3 AND state='ACTIVE'",params![now_ms,owner,generation,ability])?;
    }
    Ok(None)
}
pub type ExpiredEffects = Vec<(u32, i64)>;
fn expire_all_locked(
    db: &Connection,
    owner: u32,
    now_ms: i64,
    force: &[u32],
) -> Result<ExpiredEffects> {
    let mut expired = Vec::new();
    for ability in [
        rules::CAT_ABILITY,
        rules::WOLF_ABILITY,
        rules::DETECT_INFECTION_ABILITY,
        rules::POWER_ARMOR_ABILITY,
        rules::POWER_BLADE_ABILITY,
        rules::DETECT_ENEMY_ABILITY,
        rules::DAYLIGHT_ABILITY,
        rules::BAT_ABILITY,
        rules::TROT_ABILITY,
        rules::HORSE_ABILITY,
        rules::MEDITATION_ABILITY,
    ] {
        if let Some(generation) =
            expire_locked(db, owner, ability, now_ms, force.contains(&ability))?
        {
            expired.push((ability, generation));
        }
    }
    Ok(expired)
}
impl SavedCharacter {
    /// Native attack adjustment +20; applying it to restored physical damage
    /// before nutrition is local policy, not the original server formula.
    pub fn physical_damage(&self, base: u16, now_ms: i64) -> u16 {
        let active = self.effects.iter().any(|e| e.ability_id == rules::POWER_BLADE_ABILITY
            && e.state == "ACTIVE" && e.cast_at_epoch_ms <= now_ms
            && e.last_seen_epoch_ms <= now_ms && now_ms < e.expires_at_epoch_ms);
        base.saturating_add(if active { rules::POWER_BLADE_BONUS } else { 0 })
    }
    pub fn effective_strength(&self, now_ms: i64) -> u8 {
        let wolf = self.effects.iter().any(|e| {
            e.ability_id == rules::WOLF_ABILITY
                && e.state == "ACTIVE"
                && e.cast_at_epoch_ms <= now_ms
                && e.last_seen_epoch_ms <= now_ms
                && now_ms < e.expires_at_epoch_ms
        });
        self.base_levels[0].saturating_add(if wolf { 10 } else { 0 })
    }
}
impl Store {
    pub fn expire_support(
        &self,
        owner: u32,
        revision: i64,
        now_ms: i64,
        force: &[u32],
    ) -> Result<(SavedCharacter, ExpiredEffects)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        check_revision(&tx, owner, revision)?;
        let expired = expire_all_locked(&tx, owner, now_ms, force)?;
        if !expired.is_empty() {
            bump(&tx, owner)?;
        }
        let c = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((c, expired))
    }
    pub fn expire_cat(
        &self,
        owner: u32,
        revision: i64,
        now_ms: i64,
        force: bool,
    ) -> Result<(SavedCharacter, Option<i64>)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        check_revision(&tx, owner, revision)?;
        let generation = expire_locked(&tx, owner, rules::CAT_ABILITY, now_ms, force)?;
        if generation.is_some() {
            bump(&tx, owner)?;
        }
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((result, generation))
    }
    pub fn cast_cat(
        &self,
        owner: u32,
        revision: i64,
        now_ms: i64,
    ) -> Result<(SavedCharacter, i64, bool)> {
        self.cast_soul(owner, revision, now_ms, rules::CAT_ABILITY)
    }
    pub fn cast_soul(
        &self,
        owner: u32,
        revision: i64,
        now_ms: i64,
        ability: u32,
    ) -> Result<(SavedCharacter, i64, bool)> {
        let (required, cost) = rules::soul_spell(ability)?;
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if ability == rules::WOLF_ABILITY
            && tx.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? < 10
        {
            return Err(Error("Soul support requires schema10"));
        }
        let c = check_revision(&tx, owner, revision)?;
        if c.actor.hp == 0 {
            return Err(Error("character is dead"));
        }
        let race = c.actor.appearance[10];
        let cap = rules::soul_cap(race)?;
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::SOUL_ID as usize];
        if rules::level_for_experience(xp, cap)? < required {
            return Err(Error("Soul knowledge insufficient"));
        }
        if c.actor.mp < cost {
            return Err(Error("MP insufficient"));
        }
        let effect=tx.query_row("SELECT generation,state,last_seen_epoch_ms FROM ability_effects WHERE owner_id=?1 AND ability_id=?2",params![owner,ability],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?))).optional()?;
        let generation = if let Some((generation, state, last)) = effect {
            if state == "ACTIVE" {
                return Err(Error(if ability == rules::CAT_ABILITY {
                    "Cat effect already active"
                } else {
                    "Wolf effect already active"
                }));
            }
            if now_ms < last {
                return Err(Error("clock moved backwards"));
            }
            generation
                .checked_add(1)
                .ok_or(Error("effect generation exhausted"))?
        } else {
            1
        };
        if generation >= 2_147_483_647 {
            return Err(Error("effect generation exhausted"));
        }
        let expires = now_ms
            .checked_add(30_000)
            .ok_or(Error("effect timestamp overflow"))?;
        let new_xp = xp.saturating_add(10).min(rules::TABLE[cap as usize][0]);
        let points = c.actor.base_points.ok_or(Error("missing base progress"))?;
        let new_points =
            if rules::level_for_experience(new_xp, cap)? > rules::level_for_experience(xp, cap)? {
                rules::grow_soul_once(points)?
            } else {
                points
            };
        tx.execute(
            "UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=14",
            params![new_xp, owner],
        )?;
        if new_points != points {
            tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5",params![new_points[0],new_points[1],new_points[2],new_points[3],owner])?;
        }
        let max_mp = rules::maximum_mp(new_points, race)?;
        let max_hp = c.maximum_hp_after_growth(new_points)?;
        let final_mp = max_mp.min(c.actor.mp - cost);
        let final_hp = max_hp.min(c.actor.hp);
        tx.execute("INSERT INTO ability_effects(owner_id,ability_id,generation,state,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms) VALUES(?1,?5,?2,'ACTIVE',?3,?4,?3) ON CONFLICT(owner_id,ability_id) DO UPDATE SET generation=excluded.generation,state='ACTIVE',cast_at_epoch_ms=excluded.cast_at_epoch_ms,expires_at_epoch_ms=excluded.expires_at_epoch_ms,last_seen_epoch_ms=excluded.last_seen_epoch_ms",params![owner,generation,now_ms,expires,ability])?;
        tx.execute(
            "UPDATE characters SET mp=?1,hp=?2 WHERE id=?3",
            params![final_mp, final_hp, owner],
        )?;
        bump(&tx, owner)?;
        let result = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((result, generation, final_hp != c.actor.hp))
    }
    pub fn complete_travel_with_effect(
        &self,
        update: &SaveUpdate,
        now_ms: i64,
        force: bool,
    ) -> Result<(SavedCharacter, Option<i64>)> {
        let (c, expired) = self.complete_travel_with_effects(
            update,
            now_ms,
            if force { &[rules::CAT_ABILITY] } else { &[] },
        )?;
        Ok((
            c,
            expired
                .into_iter()
                .find(|(a, _)| *a == rules::CAT_ABILITY)
                .map(|(_, g)| g),
        ))
    }
    pub fn complete_travel_with_effects(
        &self,
        update: &SaveUpdate,
        now_ms: i64,
        force: &[u32],
    ) -> Result<(SavedCharacter, ExpiredEffects)> {
        self.complete_travel_consuming_orb(update,now_ms,force,None)
    }
    pub fn complete_travel_consuming_orb(
        &self, update:&SaveUpdate, now_ms:i64, force:&[u32], orb:Option<(u32,u16)>
    )->Result<(SavedCharacter,ExpiredEffects)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c=check_revision(&tx, update.id, update.revision)?;
        if let Some((id,definition))=orb {
            let spec=rules::return_orb(definition).ok_or(Error("unknown return orb"))?;
            let item=c.actor.items.as_ref().and_then(|v|v.iter().find(|i|i.wire_id==id))
                .ok_or(Error("return orb missing"))?;
            if c.actor.hp==0 || item.definition_id!=definition || !matches!(item.container,0|2)
                || item.quantity==0 || update.map!=spec.map || [update.x,update.y,update.z]!=spec.point
            {return Err(Error("invalid return orb commit"));}
            if item.quantity==1 {
                tx.execute("DELETE FROM items WHERE wire_id=?1 AND owner_id=?2",params![id,update.id])?;
            } else {
                tx.execute("UPDATE items SET quantity=quantity-1 WHERE wire_id=?1 AND owner_id=?2",params![id,update.id])?;
            }
        }
        let expired = expire_all_locked(&tx, update.id, now_ms, force)?;
        tx.execute("UPDATE characters SET map=?1,x=?2,y=?3,z=?4,battle_mode=?5,hp=?6,experience=?7,kills=?8 WHERE id=?9",
            params![update.map,update.x,update.y,update.z,update.battle_mode,update.hp,update.experience,update.kills,update.id])?;
        bump(&tx, update.id)?;
        super::journey::record_visit(&tx, update.id, &update.map)?;
        let result = load(&tx, update.id)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((result, expired))
    }
}
