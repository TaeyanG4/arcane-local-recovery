//! Targeted effects bind to an encounter generation, never to a reused name.
//! Native speed -3 and mental state5; durations, XP and damage are local policies.
use super::combat::{Encounter, decode_encounter, fireball_target, live_target};
use super::inventory::{bump, check_revision};
use super::*;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TargetEffect {
    pub owner_id: u32,
    pub spawn_key: String,
    pub ability_id: u32,
    pub target_wire_id: u32,
    pub target_generation: i64,
    pub generation: i64,
    pub cast_at_epoch_ms: i64,
    pub expires_at_epoch_ms: i64,
    pub last_seen_epoch_ms: i64,
}
pub(super) fn enabled(db: &Connection) -> Result<bool> {
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    Ok(version >= 18)
}
pub(super) fn ability_enabled(db: &Connection, ability: u32) -> Result<bool> {
    let spec = rules::targeted_tactic(ability).ok_or(Error("unsupported targeted tactic"))?;
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    Ok(version >= spec.schema)
}
/// Query the committed generation at impact, including clock rollback. A
/// projectile already in flight uses current target status, a local policy.
pub(super) fn attack_reduction(
    db: &Connection,
    owner: u32,
    target: &Encounter,
    now: i64,
) -> Result<u16> {
    if !ability_enabled(db, rules::ENERVATION_ABILITY)? {
        return Ok(0);
    }
    let active: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM target_effects WHERE owner_id=?1 AND spawn_key=?2 AND ability_id=1043 AND target_wire_id=?3 AND target_generation=?4 AND last_seen_epoch_ms<=?5 AND expires_at_epoch_ms>?5)", params![owner,target.spawn_key,target.wire_id,target.generation,now], |r|r.get(0))?;
    Ok(if active {
        rules::ENERVATION_DAMAGE_REDUCTION
    } else {
        0
    })
}
pub(super) fn spell_reduction(db:&Connection,owner:u32,target:&Encounter,now:i64)->Result<u16> {
    if !ability_enabled(db,rules::CONFUSION_ABILITY)? {return Ok(0);}
    let active:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM target_effects WHERE owner_id=?1 AND spawn_key=?2 AND ability_id=1042 AND target_wire_id=?3 AND target_generation=?4 AND last_seen_epoch_ms<=?5 AND expires_at_epoch_ms>?5)",params![owner,target.spawn_key,target.wire_id,target.generation,now],|r|r.get(0))?;
    Ok(if active {rules::CONFUSION_DAMAGE_REDUCTION} else {0})
}
fn rows(db: &Connection, owner: u32) -> Result<Vec<TargetEffect>> {
    Ok(db.prepare("SELECT owner_id,spawn_key,ability_id,target_wire_id,target_generation,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM target_effects WHERE owner_id=?1 ORDER BY target_wire_id")?
        .query_map([owner], |r| Ok(TargetEffect {
            owner_id:r.get(0)?,spawn_key:r.get(1)?,ability_id:r.get(2)?,target_wire_id:r.get(3)?,
            target_generation:r.get(4)?,generation:r.get(5)?,cast_at_epoch_ms:r.get(6)?,
            expires_at_epoch_ms:r.get(7)?,last_seen_epoch_ms:r.get(8)?,
        }))?.collect::<rusqlite::Result<_>>()?)
}
fn expire(db: &Connection, owner: u32, now: i64, forced: &[(u32, u32, i64)]) -> Result<()> {
    if now < 0 {
        return Err(Error("invalid target effect clock"));
    }
    db.execute("DELETE FROM target_effects WHERE owner_id=?1 AND (expires_at_epoch_ms<=?2 OR last_seen_epoch_ms>?2 OR NOT EXISTS(SELECT 1 FROM encounters e WHERE e.owner_id=target_effects.owner_id AND e.spawn_key=target_effects.spawn_key AND e.wire_id=target_effects.target_wire_id AND e.generation=target_effects.target_generation AND e.state='alive' AND e.hp>0))", params![owner,now])?;
    for &(wire, ability, generation) in forced {
        db.execute(
            "DELETE FROM target_effects WHERE owner_id=?1 AND target_wire_id=?2 AND ability_id=?3 AND generation=?4",
            params![owner, wire, ability, generation],
        )?;
    }
    db.execute("UPDATE target_effects SET last_seen_epoch_ms=?1 WHERE owner_id=?2 AND last_seen_epoch_ms<>?1", params![now,owner])?;
    Ok(())
}
/// Called inside the damage/XP transaction. Repeated hits do damage but do not
/// stack or renew the current modifier; a later expired generation can reapply.
pub(super) fn ice_impact(db:&Connection,owner:u32,target:&Encounter,now:i64)->Result<()> {
    if !ability_enabled(db,rules::ICE_ARROW_ABILITY)? {return Err(Error("ice schema not enabled"));}
    let expires=now.checked_add(rules::ICE_DURATION_MS).filter(|_|now>=0).ok_or(Error("invalid ice effect clock"))?;
    let old:Option<TargetEffect>=rows(db,owner)?.into_iter().find(|e|e.spawn_key==target.spawn_key && e.ability_id==rules::ICE_ARROW_ABILITY);
    if old.as_ref().is_some_and(|e|e.target_wire_id==target.wire_id && e.target_generation==target.generation && e.last_seen_epoch_ms<=now && now<e.expires_at_epoch_ms) {return Ok(());}
    let generation=old.map_or(Ok(1),|e|e.generation.checked_add(1).ok_or(Error("ice effect generation exhausted")))?;
    db.execute("INSERT INTO target_effects(owner_id,spawn_key,ability_id,target_wire_id,target_generation,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms) VALUES(?1,?2,1241,?3,?4,?5,?6,?7,?6) ON CONFLICT(owner_id,spawn_key,ability_id) DO UPDATE SET target_wire_id=excluded.target_wire_id,target_generation=excluded.target_generation,generation=excluded.generation,cast_at_epoch_ms=excluded.cast_at_epoch_ms,expires_at_epoch_ms=excluded.expires_at_epoch_ms,last_seen_epoch_ms=excluded.last_seen_epoch_ms",params![owner,target.spawn_key,target.wire_id,target.generation,generation,now,expires])?;
    Ok(())
}
impl Store {
    /// Only target state changes here; the character revision is unaffected.
    pub fn active_tactics(
        &self,
        owner: u32,
        now: i64,
        forced: &[(u32, u32, i64)],
    ) -> Result<Vec<TargetEffect>> {
        let mut db = self.connect()?;
        if !enabled(&db)? {
            return Ok(vec![]);
        }
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        expire(&tx, owner, now, forced)?;
        let active = rows(&tx, owner)?;
        tx.commit()?;
        Ok(active)
    }
    pub fn cast_leglock(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        generation: i64,
        now: i64,
    ) -> Result<(SavedCharacter, TargetEffect)> {
        self.cast_tactic_at(
            owner,
            revision,
            target_id,
            generation,
            rules::LEGLOCK_ABILITY,
            now,
            None,
        )
    }
    pub fn cast_tactic(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        generation: i64,
        ability: u32,
        now: i64,
    ) -> Result<(SavedCharacter, TargetEffect)> {
        self.cast_tactic_at(owner, revision, target_id, generation, ability, now, None)
    }
    pub(crate) fn cast_tactic_at(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        generation: i64,
        ability: u32,
        now: i64,
        live: Option<&Encounter>,
    ) -> Result<(SavedCharacter, TargetEffect)> {
        if ability==rules::ICE_ARROW_ABILITY {return Err(Error("ice requires projectile impact"));}
        let mut db = self.connect()?;
        let spec = rules::targeted_tactic(ability).ok_or(Error("unsupported targeted tactic"))?;
        if !ability_enabled(&db, ability)? {
            return Err(Error("targeted tactic schema not enabled"));
        }
        let expires = now
            .checked_add(spec.duration_ms)
            .filter(|_| now >= 0)
            .ok_or(Error("invalid target effect clock"))?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let target = tx
            .query_row(
                "SELECT * FROM encounters WHERE owner_id=?1 AND wire_id=?2",
                params![owner, target_id],
                decode_encounter,
            )
            .optional()?
            .ok_or(Error("fireball target unavailable"))?;
        let target = live_target(target, live)?;
        if target.generation != generation || !fireball_target(&c, &target) {
            return Err(Error("fireball target unavailable"));
        }
        let race = c.actor.appearance[10];
        let cap = rules::atshu_cap(race)?;
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::ATSHU_ID as usize];
        if rules::level_for_experience(xp, cap)? < spec.level {
            return Err(Error("Atshu knowledge insufficient"));
        }
        if c.actor.mp < spec.mp {
            return Err(Error(spec.mana_error));
        }
        expire(&tx, owner, now, &[])?;
        if rows(&tx, owner)?
            .iter()
            .any(|e| e.spawn_key == target.spawn_key && e.ability_id == ability)
        {
            return Err(Error(spec.active_error));
        }
        // One native mind-condition category: replacement is atomic with costs.
        if matches!(ability,1042|1043) {
            tx.execute("DELETE FROM target_effects WHERE owner_id=?1 AND spawn_key=?2 AND ability_id IN (1042,1043)",params![owner,target.spawn_key])?;
        }
        let new_xp = rules::advance_atshu(xp, race)?;
        let points = c.actor.base_points.ok_or(Error("missing base progress"))?;
        let new_points =
            if rules::level_for_experience(new_xp, cap)? > rules::level_for_experience(xp, cap)? {
                rules::grow_atshu_once(points)?
            } else {
                points
            };
        tx.execute(
            "UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=3",
            params![new_xp, owner],
        )?;
        tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5",params![new_points[0],new_points[1],new_points[2],new_points[3],owner])?;
        tx.execute(
            "UPDATE characters SET mp=?1,hp=?2 WHERE id=?3",
            params![
                (c.actor.mp - spec.mp).min(rules::maximum_mp(new_points, race)?),
                c.actor.hp.min(c.maximum_hp_after_growth(new_points)?),
                owner
            ],
        )?;
        let effect = TargetEffect {
            owner_id: owner,
            spawn_key: target.spawn_key,
            ability_id: ability,
            target_wire_id: target.wire_id,
            target_generation: target.generation,
            generation: revision.checked_add(1).ok_or(Error("revision overflow"))?,
            cast_at_epoch_ms: now,
            expires_at_epoch_ms: expires,
            last_seen_epoch_ms: now,
        };
        tx.execute(
            "INSERT INTO target_effects VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9)",
            params![
                effect.owner_id,
                effect.spawn_key,
                effect.ability_id,
                effect.target_wire_id,
                effect.target_generation,
                effect.generation,
                now,
                expires,
                now
            ],
        )?;
        bump(&tx, owner)?;
        let updated = load(&tx, owner)?.ok_or(Error("missing character after targeted spell"))?;
        tx.commit()?;
        Ok((updated, effect))
    }
}
