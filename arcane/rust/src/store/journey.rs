//! Local reconstruction of the four-town marathon theme in definequest.h.
//! Town identities/flag names are original; admission, order-free visits and
//! the one-time gold reward are local policy. Visits commit with travel READY.
use super::{
    economy,
    inventory::{bump, check_revision},
    npcs::check_npc,
    *,
};

pub const KEY: &str = "local_marathon_v1";
pub const REWARD: u32 = 400;
pub const TOWNS: [(&str, &str); 4] = [
    ("K07", "스피노"),
    ("L12", "문트"),
    ("I09", "셀리안"),
    ("M07", "헬로스"),
];

#[derive(Serialize)]
pub struct Journey {
    pub state: String,
    pub visited: Vec<String>,
    pub reward_gold: u32,
}
fn state(db: &Connection, owner: u32) -> Result<Option<String>> {
    Ok(db
        .query_row(
            "SELECT state FROM quest_progress WHERE owner_id=?1 AND quest_key=?2",
            params![owner, KEY],
            |r| r.get(0),
        )
        .optional()?)
}
fn visit_key(map: &str) -> String {
    format!("{KEY}/visit/{map}")
}
fn status(db: &Connection, owner: u32) -> Result<Journey> {
    let state = state(db, owner)?.unwrap_or_else(|| "unaccepted".into());
    let mut visited = vec![];
    for (map, _) in TOWNS {
        let complete: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM quest_progress WHERE owner_id=?1 AND quest_key=?2 AND state='completed')",
            params![owner,visit_key(map)], |r|r.get(0))?;
        if complete {
            visited.push(map.into());
        }
    }
    if state == "unaccepted" && !visited.is_empty()
        || state == "completed" && visited.len() != TOWNS.len()
    {
        return Err(Error("invalid journey progress"));
    }
    Ok(Journey {
        state,
        visited,
        reward_gold: REWARD,
    })
}
pub(super) fn record_visit(db: &Connection, owner: u32, map: &str) -> Result<()> {
    if !TOWNS.iter().any(|(id, _)| *id == map) || state(db, owner)?.as_deref() != Some("active") {
        return Ok(());
    }
    db.execute("INSERT INTO quest_progress(owner_id,quest_key,state,completed_at) VALUES(?1,?2,'completed',CURRENT_TIMESTAMP) ON CONFLICT(owner_id,quest_key) DO NOTHING",
        params![owner,visit_key(map)])?;
    Ok(())
}
impl Store {
    pub fn journey_status(&self, owner: u32) -> Result<Journey> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        status(&tx, owner)
    }
    pub fn accept_journey(
        &self,
        owner: u32,
        revision: i64,
        npc: u32,
    ) -> Result<(SavedCharacter, bool)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "K07/instructor", npc)?;
        let training: bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM quest_progress WHERE owner_id=?1 AND quest_key=?2 AND state='completed')",
            params![owner,economy::QUEST_KEY], |r|r.get(0))?;
        if !training {
            return Err(Error("journey requires training quest"));
        }
        let created = status(&tx, owner)?.state == "unaccepted";
        if created {
            tx.execute(
                "INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?1,?2,'active')",
                params![owner, KEY],
            )?;
            record_visit(&tx, owner, &c.actor.map)?;
            bump(&tx, owner)?;
        }
        let c = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok((c, created))
    }
    pub fn finish_journey(&self, owner: u32, revision: i64, npc: u32) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        check_npc(&tx, &c, "K07/instructor", npc)?;
        let progress = status(&tx, owner)?;
        if progress.state != "active" {
            return Err(Error("journey not active"));
        }
        if progress.visited.len() != TOWNS.len() {
            return Err(Error("journey towns missing"));
        }
        if c.gold > economy::GOLD_LIMIT - REWARD {
            return Err(Error("gold limit exceeded"));
        }
        if tx.execute("UPDATE quest_progress SET state='completed',completed_at=CURRENT_TIMESTAMP,reward_gold=?1,completion_receipt=lower(hex(randomblob(12))) WHERE owner_id=?2 AND quest_key=?3 AND state='active'",
            params![REWARD,owner,KEY])?!=1 { return Err(Error("journey changed")); }
        tx.execute(
            "UPDATE characters SET gold=gold+?1 WHERE id=?2",
            params![REWARD, owner],
        )?;
        bump(&tx, owner)?;
        let c = load(&tx, owner)?.ok_or(Error("missing character"))?;
        tx.commit()?;
        Ok(c)
    }
}
