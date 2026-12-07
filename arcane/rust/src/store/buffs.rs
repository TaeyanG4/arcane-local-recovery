//! Self buffs: original requirements and effects; bounded local lifetimes.
use super::inventory::{bump, check_revision};
use super::*;

fn check(
    db: &Connection,
    owner: u32,
    revision: i64,
    now: i64,
    ability: u32,
) -> Result<SavedCharacter> {
    let spec = rules::self_buff(ability)?;
    let duration = rules::support_duration_ms(ability)?;
    if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? < spec.schema {
        return Err(Error("self buff requires newer schema"));
    }
    if now < 0 || now.checked_add(duration).is_none() {
        return Err(Error("invalid effect timestamp"));
    }
    let c = check_revision(db, owner, revision)?;
    if c.actor.hp == 0 {
        return Err(Error("character is dead"));
    }
    let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[spec.knowledge as usize];
    if rules::level_for_experience(
        xp,
        rules::self_buff_cap(spec.knowledge, c.actor.appearance[10])?,
    )? < spec.level
    {
        return Err(Error("Atshu knowledge insufficient"));
    }
    let previous = db.query_row("SELECT state,last_seen_epoch_ms FROM ability_effects WHERE owner_id=?1 AND ability_id=?2", params![owner,ability], |r| Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))).optional()?;
    if let Some((state, last)) = previous {
        if now < last {
            return Err(Error("clock moved backwards"));
        }
        if state == "ACTIVE" {
            return Err(Error("self buff already active"));
        }
    }
    if c.actor.mp < spec.mp {
        return Err(Error("self buff MP insufficient"));
    }
    Ok(c)
}

impl Store {
    pub fn check_self_buff(&self, owner: u32, revision: i64, now: i64, ability: u32) -> Result<()> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        check(&tx, owner, revision, now, ability)?;
        tx.commit()?;
        Ok(())
    }

    pub fn cast_self_buff(
        &self,
        owner: u32,
        revision: i64,
        now: i64,
        ability: u32,
    ) -> Result<(SavedCharacter, i64)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check(&tx, owner, revision, now, ability)?;
        let spec = rules::self_buff(ability)?;
        let duration = rules::support_duration_ms(ability)?;
        let previous: Option<i64> = tx
            .query_row(
                "SELECT generation FROM ability_effects WHERE owner_id=?1 AND ability_id=?2",
                params![owner, ability],
                |r| r.get(0),
            )
            .optional()?;
        let generation = previous
            .unwrap_or(0)
            .checked_add(1)
            .filter(|g| *g > 0 && *g < i32::MAX as i64)
            .ok_or(Error("effect generation exhausted"))?;
        let race = c.actor.appearance[10];
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[spec.knowledge as usize];
        let new_xp = rules::advance_self_buff(xp, race, &spec)?;
        let cap = rules::self_buff_cap(spec.knowledge, race)?;
        let points = c.actor.base_points.ok_or(Error("missing base progress"))?;
        let new_points =
            if rules::level_for_experience(new_xp, cap)? > rules::level_for_experience(xp, cap)? {
                rules::grow_self_buff_once(points, spec.knowledge)?
            } else {
                points
            };
        tx.execute(
            "UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=?3",
            params![new_xp, owner, spec.knowledge],
        )?;
        tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5", params![new_points[0],new_points[1],new_points[2],new_points[3],owner])?;
        tx.execute(
            "UPDATE characters SET mp=?1,hp=?2 WHERE id=?3",
            params![
                (c.actor.mp - spec.mp).min(rules::maximum_mp(new_points, race)?),
                c.actor.hp.min(c.maximum_hp_after_growth(new_points)?),
                owner
            ],
        )?;
        tx.execute("INSERT INTO ability_effects VALUES(?1,?5,?2,'ACTIVE',?3,?4,?3) ON CONFLICT(owner_id,ability_id) DO UPDATE SET generation=excluded.generation,state='ACTIVE',cast_at_epoch_ms=excluded.cast_at_epoch_ms,expires_at_epoch_ms=excluded.expires_at_epoch_ms,last_seen_epoch_ms=excluded.last_seen_epoch_ms",params![owner,generation,now,now+duration,ability])?;
        bump(&tx, owner)?;
        let updated = load(&tx, owner)?.ok_or(Error("missing character after self buff"))?;
        tx.commit()?;
        Ok((updated, generation))
    }
}
