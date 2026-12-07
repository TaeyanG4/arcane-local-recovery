//! Offline migration under the process lease and one SQLite write reservation.
//! Backups use a separate read connection BEFORE any migration writes. That
//! avoids SQLite's same-connection backup/write-transaction deadlock, while
//! BEGIN IMMEDIATE prevents an outside writer from changing the snapshot.
use super::*;
use rusqlite::{
    backup::{Backup, StepResult},
    types::ValueRef,
};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    time::{Instant, SystemTime, UNIX_EPOCH},
};

#[derive(Clone, Debug, Default, Serialize)]
pub struct Report {
    pub from_version: u32,
    pub to_version: u32,
    pub backup: Option<PathBuf>,
    pub npc_owners: Vec<u32>,
}

fn names(db: &Connection) -> Result<BTreeSet<String>> {
    Ok(db
        .prepare("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")?
        .query_map([], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?)
}
fn quote(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}
fn columns(db: &Connection, table: &str) -> Result<BTreeSet<String>> {
    Ok(db
        .prepare(&format!("PRAGMA table_info({})", quote(table)))?
        .query_map([], |r| r.get(1))?
        .collect::<rusqlite::Result<_>>()?)
}
fn integrity(db: &Connection) -> Result<()> {
    let checks = db
        .prepare("PRAGMA integrity_check")?
        .query_map([], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    if checks != ["ok"] {
        return Err(Error("save integrity check failed"));
    }
    if db
        .prepare("PRAGMA foreign_key_check")?
        .query([])?
        .next()?
        .is_some()
    {
        return Err(Error("save foreign key check failed"));
    }
    Ok(())
}
pub(super) fn validate_dungeon_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let query = "SELECT sql FROM sqlite_schema WHERE type='table' AND name='corpses'";
    let expected: String = reference.query_row(query, [], |r| r.get(0))?;
    let actual: String = db.query_row(query, [], |r| r.get(0))?;
    let normalize = |s: &str| {
        s.chars()
            .filter(|c| !c.is_whitespace() && *c != '"')
            .collect::<String>()
            .to_lowercase()
    };
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    let allowed = if version >= 27 {
        "IN (150,153,161,162,167,169,181,193,196,201,205,209)"
    } else if version >= 26 {
        "IN (150,153,161,162,167,169,181,196,201,205,209)"
    } else if version >= 24 {
        "IN (150,153,161,162,181,196,201,205,209)"
    } else if version >= 13 {
        "IN (150,161,162,181,201,205,209)"
    } else {
        "IN (161,162,181,205,209)"
    };
    if normalize(&actual) != normalize(&expected.replace("IN (205,209)", allowed)) {
        return Err(Error("invalid schema-8 corpse table"));
    }
    Ok(())
}
fn schema_preflight(db: &Connection, version: u32) -> Result<()> {
    if version >= 8 {
        validate_dungeon_schema(db)?;
    }
    if version >= 9 {
        validate_campaign_schema(db)?;
    }
    if version == 10 {
        validate_support_schema(db)?;
    }
    if version >= 11 {
        validate_medicine_schema(db)?;
    }
    if version >= 12 {
        validate_nutrition_schema(db)?;
    }
    if version >= 18 {
        validate_tactics_schema(db)?;
    }
    if version >= 25 { validate_ailments_schema(db)?; }
    if version >= 26 { validate_infection_schema(db)?; }
    if version >= 31 { validate_bank_schema(db)?; }
    let present = names(db)?;
    let mut required = vec!["characters"];
    if version >= 3 {
        required.extend(["items", "inventory_grants", "item_allocator"]);
    }
    if version >= 4 {
        required.extend(["encounters", "kill_claims"]);
    }
    if version >= 5 {
        required.extend(["npc_instances", "quest_progress", "trade_receipts"]);
    }
    if version >= 6 {
        required.extend([
            "knowledge_progress",
            "base_stat_progress",
            "ability_effects",
        ]);
    }
    if version >= 7 {
        required.push("corpses");
    }
    if required.iter().any(|t| !present.contains(*t)) {
        return Err(Error("incomplete legacy save schema"));
    }
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    for table in TABLES.into_iter().filter(|t| present.contains(*t)) {
        let actual = columns(db, table)?;
        let mut expected = columns(&reference, table)?;
        if table == "characters" {
            if version < 2 {
                expected.remove("map_container");
                expected.remove("map_slot");
            }
            if version < 3 {
                expected.remove("revision");
            }
            if version < 5 {
                expected.remove("gold");
            }
            if version < 6 {
                expected.remove("mp");
            }
            if actual.contains("map_container") != actual.contains("map_slot") {
                return Err(Error("incomplete legacy map location"));
            }
        }
        if !expected.is_subset(&actual) {
            return Err(Error("incomplete legacy table columns"));
        }
    }
    integrity(db)
}
fn hash_query(db: &Connection, sql: &str, hash: &mut Sha256) -> Result<()> {
    let mut statement = db.prepare(sql)?;
    let columns = statement.column_count();
    hash.update((columns as u64).to_le_bytes());
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        hash.update([0xfe]);
        for column in 0..columns {
            match row.get_ref(column)? {
                ValueRef::Null => hash.update([0]),
                ValueRef::Integer(n) => {
                    hash.update([1]);
                    hash.update(n.to_le_bytes());
                }
                ValueRef::Real(n) => {
                    hash.update([2]);
                    hash.update(n.to_bits().to_le_bytes());
                }
                ValueRef::Text(b) | ValueRef::Blob(b) => {
                    hash.update([if matches!(row.get_ref(column)?, ValueRef::Text(_)) {
                        3
                    } else {
                        4
                    }]);
                    hash.update((b.len() as u64).to_le_bytes());
                    hash.update(b);
                }
            }
        }
    }
    hash.update([0xff]);
    Ok(())
}
fn snapshot(db: &Connection) -> Result<[u8; 32]> {
    let mut hash = Sha256::new();
    hash_query(db, "PRAGMA user_version", &mut hash)?;
    hash_query(db, "PRAGMA application_id", &mut hash)?;
    hash_query(db, "PRAGMA encoding", &mut hash)?;
    hash_query(
        db,
        "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name",
        &mut hash,
    )?;
    let tables = db
        .prepare("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")?
        .query_map([], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for table in tables {
        // Supported save tables, including sqlite_sequence, all have rowids.
        hash_query(
            db,
            &format!("SELECT * FROM {} ORDER BY rowid", quote(&table)),
            &mut hash,
        )?;
    }
    Ok(hash.finalize().into())
}

/// Caller holds BEGIN IMMEDIATE and has not written anything in that transaction.
fn verified_backup(path: &Path, expected: [u8; 32]) -> Result<PathBuf> {
    let folder = path
        .parent()
        .ok_or(Error("missing save parent"))?
        .join("backups");
    fs::create_dir_all(&folder).map_err(|_| Error("cannot create backup directory"))?;
    let mut random = [0; 16];
    getrandom::fill(&mut random).map_err(|_| Error("backup entropy unavailable"))?;
    let token: String = random.iter().map(|b| format!("{b:02x}")).collect();
    let epoch = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| Error("invalid backup clock"))?
        .as_millis();
    let stem = format!("{epoch}-{token}");
    let partial = folder.join(format!("{stem}.partial"));
    let final_path = folder.join(format!("{stem}.sqlite3"));
    let reserved = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&partial)
        .map_err(|_| Error("cannot reserve backup file"))?;
    drop(reserved);
    let result = (|| {
        let source = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        let mut target = Connection::open_with_flags(&partial, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        // Always use a single-file backup, even when the live source uses WAL.
        target.pragma_update(None, "journal_mode", "DELETE")?;
        target.pragma_update(None, "synchronous", "FULL")?;
        {
            let copier = Backup::new(&source, &mut target)?;
            let started = Instant::now();
            loop {
                match copier.step(256)? {
                    StepResult::Done => break,
                    StepResult::Busy | StepResult::Locked => {
                        std::thread::sleep(Duration::from_millis(10))
                    }
                    StepResult::More => {}
                    _ => return Err(Error("unknown backup state")),
                }
                if started.elapsed() > Duration::from_secs(30) {
                    return Err(Error("backup timed out"));
                }
            }
        }
        integrity(&target)?;
        if snapshot(&target)? != expected {
            return Err(Error("backup snapshot mismatch"));
        }
        target
            .close()
            .map_err(|_| Error("cannot close verified backup"))?;
        OpenOptions::new()
            .read(true)
            .write(true)
            .open(&partial)
            .and_then(|f| f.sync_all())
            .map_err(|_| Error("cannot sync verified backup"))?;
        // Atomic publication without replacing an existing backup. Both names
        // are on the same volume; an unsupported link operation fails closed.
        fs::hard_link(&partial, &final_path)
            .map_err(|_| Error("cannot publish verified backup"))?;
        Ok(final_path)
    })();
    // Only the freshly reserved partial path is removed. A failed migration
    // retains a successfully published, validated pre-migration backup.
    let _ = fs::remove_file(&partial);
    result
}
fn seed_legacy(db: &Connection, version: u32) -> Result<()> {
    let mut present = columns(db, "characters")?;
    for (name, ddl) in [
        (
            "map_container",
            "INTEGER NOT NULL DEFAULT 0 CHECK(map_container IN (0,2))",
        ),
        (
            "map_slot",
            "INTEGER NOT NULL DEFAULT 0 CHECK(map_slot BETWEEN 0 AND 20)",
        ),
        ("revision", "INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0)"),
        (
            "gold",
            "INTEGER NOT NULL DEFAULT 0 CHECK(gold>=0 AND gold<=2147483647)",
        ),
        (
            "mp",
            "INTEGER NOT NULL DEFAULT 0 CHECK(typeof(mp)='integer' AND mp BETWEEN 0 AND 500)",
        ),
    ] {
        if present.insert(name.into()) {
            db.execute_batch(&format!("ALTER TABLE characters ADD COLUMN {name} {ddl}"))?;
        }
    }
    db.execute_batch(&SCHEMA_V7.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))?;
    db.execute(
        "INSERT OR IGNORE INTO item_allocator VALUES(1,100000000)",
        [],
    )?;
    let characters = db
        .prepare("SELECT id,appearance,map_container,map_slot FROM characters ORDER BY id")?
        .query_map([], |r| {
            Ok((
                r.get::<_, u32>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, u8>(2)?,
                r.get::<_, u8>(3)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for (id, raw, container, slot) in characters {
        let a: [u8; 13] =
            serde_json::from_str(&raw).map_err(|_| Error("invalid legacy appearance"))?;
        if version < 3 {
            let base = item_base(id)?;
            if !matches!(container, 0 | 2) || slot >= if container == 0 { 42 } else { 21 } {
                return Err(Error("invalid legacy map location"));
            }
            for (index, (definition, color)) in [
                (105, a[11]),
                (106, a[12]),
                (108, 0),
                (614 + u16::from(a[5]), a[6]),
            ]
            .into_iter()
            .enumerate()
            {
                let equipment_slot = world::equipment_slot(definition)?;
                db.execute(
                    "INSERT INTO items VALUES(?1,?2,?3,1,1,?4,?5,?6)",
                    params![
                        base + index as u32,
                        id,
                        definition,
                        equipment_slot,
                        color,
                        format!("equipment_{index}")
                    ],
                )?;
            }
            db.execute(
                "INSERT INTO items VALUES(?1,?2,803,1,?3,?4,0,'permanent_map')",
                params![base + 4, id, container, slot],
            )?;
            db.execute(
                "INSERT INTO inventory_grants VALUES(?1,'starter_potions_v1','pending')",
                [id],
            )?;
        }
        if version < 6 {
            let seeded: bool = db.query_row(
                "SELECT EXISTS(SELECT 1 FROM base_stat_progress WHERE owner_id=?1)",
                [id],
                |r| r.get(0),
            )?;
            if !seeded {
                let points = rules::initial_points(&a)?;
                db.execute(
                    "INSERT INTO base_stat_progress VALUES(?1,?2,?3,?4,?5)",
                    params![id, points[0], points[1], points[2], points[3]],
                )?;
                for knowledge in 0..21 {
                    db.execute(
                        "INSERT INTO knowledge_progress VALUES(?1,?2,100)",
                        params![id, knowledge],
                    )?;
                }
                db.execute(
                    "UPDATE characters SET mp=?1 WHERE id=?2",
                    params![rules::maximum_mp(points, a[10])?, id],
                )?;
            }
        }
    }
    Ok(())
}
fn dungeon_corpses(db: &Connection) -> Result<()> {
    // Rebuild only the known table: never silently discard custom columns,
    // triggers or indexes. No other table, corpse identity or reward changes.
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let sql = "SELECT sql FROM sqlite_schema WHERE type='table' AND name='corpses'";
    let expected: String = reference.query_row(sql, [], |r| r.get(0))?;
    let actual: String = db.query_row(sql, [], |r| r.get(0))?;
    let normalize = |s: &str| {
        s.chars()
            .filter(|c| !c.is_whitespace())
            .collect::<String>()
            .to_lowercase()
    };
    let custom: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='corpses' AND type IN ('index','trigger') AND sql IS NOT NULL)", [], |r| r.get(0))?;
    if normalize(&actual) != normalize(&expected) || custom {
        return Err(Error("unsupported custom corpse schema"));
    }
    let next = expected
        .replace("CREATE TABLE corpses", "CREATE TABLE corpses_v8")
        .replace("IN (205,209)", "IN (161,162,181,205,209)");
    db.execute_batch(&next)?;
    db.execute("INSERT INTO corpses_v8 SELECT * FROM corpses", [])?;
    db.execute_batch("DROP TABLE corpses; ALTER TABLE corpses_v8 RENAME TO corpses;")?;
    Ok(())
}
fn table_sql(db: &Connection, name: &str) -> Result<String> {
    Ok(db.query_row(
        "SELECT sql FROM sqlite_schema WHERE type='table' AND name=?1",
        [name],
        |r| r.get(0),
    )?)
}
fn normalized(sql: &str) -> String {
    sql.chars()
        .filter(|c| !c.is_whitespace() && *c != '"')
        .collect::<String>()
        .to_lowercase()
}
fn campaign_sql(name: &str, original: &str) -> String {
    match name {
        "encounters" => original
            .replace("('alive','cooldown')", "('alive','cooldown','defeated')")
            .replace("(state='cooldown' AND hp=0 AND respawn_due_epoch_ms IS NOT NULL)",
                     "(state='cooldown' AND hp=0 AND respawn_due_epoch_ms IS NOT NULL) OR (state='defeated' AND hp=0 AND respawn_due_epoch_ms IS NULL)"),
        "kill_claims" => original.replace("drop_definition=135", "drop_definition IN (135,2031,2054)"),
        _ => original.to_owned(),
    }
}
pub(super) fn validate_campaign_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    for name in ["encounters", "kill_claims"] {
        let mut expected = campaign_sql(name, &table_sql(&reference, name)?);
        if version >= 13 && name == "kill_claims" {
            expected = expected.replace("IN (135,2031,2054)", "IN (135,2031,2033,2054)");
        }
        if version >= 24 && name == "kill_claims" {
            expected = expected.replace("IN (135,2031,2033,2054)", "IN (135,2031,2033,2035,2054,2061)");
        }
        if version >= 26 && name == "kill_claims" {
            expected = expected.replace("IN (135,2031,2033,2035,2054,2061)", "IN (135,2030,2031,2033,2035,2037,2054,2061)");
        }
        if version >= 27 && name == "kill_claims" {
            expected = expected.replace("IN (135,2030,2031,2033,2035,2037,2054,2061)", "IN (135,2030,2031,2033,2035,2037,2054,2059,2061)");
        }
        if normalized(&table_sql(db, name)?) != normalized(&expected) {
            return Err(Error("invalid schema-9 campaign table"));
        }
    }
    Ok(())
}
fn campaign_tables(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    validate_dungeon_schema(db)?;
    for name in ["encounters", "kill_claims", "corpses"] {
        let expected = table_sql(&reference, name)?;
        let expected = if name == "corpses" {
            expected.replace("IN (205,209)", "IN (161,162,181,205,209)")
        } else {
            expected
        };
        let custom: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name=?1 AND type IN ('index','trigger') AND sql IS NOT NULL)", [name], |r| r.get(0))?;
        if normalized(&table_sql(db, name)?) != normalized(&expected) || custom {
            return Err(Error("unsupported custom campaign schema"));
        }
    }
    // Child rows are copied without FK metadata before rebuilding their parent.
    // Everything, including the copy, lives in the enclosing write transaction.
    db.execute_batch(
        "CREATE TEMP TABLE campaign_corpses_copy AS SELECT * FROM corpses; DROP TABLE corpses;",
    )?;
    for name in ["encounters", "kill_claims"] {
        let original = table_sql(&reference, name)?;
        let candidate = format!("{name}_v9");
        let sql = campaign_sql(name, &original).replacen(
            &format!("CREATE TABLE {name}"),
            &format!("CREATE TABLE {candidate}"),
            1,
        );
        db.execute_batch(&sql)?;
        db.execute_batch(&format!("INSERT INTO {candidate} SELECT * FROM {name}; DROP TABLE {name}; ALTER TABLE {candidate} RENAME TO {name};"))?;
    }
    db.execute_batch(
        &table_sql(&reference, "corpses")?.replace("IN (205,209)", "IN (161,162,181,205,209)"),
    )?;
    db.execute_batch("INSERT INTO corpses SELECT * FROM campaign_corpses_copy; DROP TABLE campaign_corpses_copy;")?;
    Ok(())
}
pub(super) fn validate_support_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let expected = table_sql(&reference, "ability_effects")?
        .replace("ability_id=1270", "ability_id IN (1270,1272)");
    if normalized(&table_sql(db, "ability_effects")?) != normalized(&expected) {
        return Err(Error("invalid schema-10 ability table"));
    }
    Ok(())
}
fn support_table(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let expected = table_sql(&reference, "ability_effects")?;
    let custom: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='ability_effects' AND type IN ('index','trigger') AND sql IS NOT NULL)", [], |r| r.get(0))?;
    if normalized(&table_sql(db, "ability_effects")?) != normalized(&expected) || custom {
        return Err(Error("unsupported custom ability schema"));
    }
    let next = expected
        .replace(
            "CREATE TABLE ability_effects",
            "CREATE TABLE ability_effects_v10",
        )
        .replace("ability_id=1270", "ability_id IN (1270,1272)");
    db.execute_batch(&next)?;
    db.execute_batch("INSERT INTO ability_effects_v10 SELECT * FROM ability_effects; DROP TABLE ability_effects; ALTER TABLE ability_effects_v10 RENAME TO ability_effects;")?;
    validate_support_schema(db)
}
pub(super) fn validate_medicine_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    reference.execute_batch(SCHEMA_MEDICINE)?;
    let expected = table_sql(&reference, "ability_effects")?.replace(
        "ability_id=1270",
        if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 29 {
            "ability_id IN (1020,1021,1044,1046,1049,1200,1270,1271,1272,1273,1332)"
        } else if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 28 {
            "ability_id IN (1020,1021,1044,1046,1200,1270,1271,1272,1273,1332)"
        } else if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 23 {
            "ability_id IN (1020,1021,1044,1046,1200,1270,1271,1272,1273)"
        } else if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 22 {
            "ability_id IN (1020,1044,1046,1200,1270,1271,1272)"
        } else if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 21 {
            "ability_id IN (1044,1046,1200,1270,1272)"
        } else if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 20 {
            "ability_id IN (1046,1200,1270,1272)"
        } else {
            "ability_id IN (1200,1270,1272)"
        },
    );
    if normalized(&table_sql(db, "ability_effects")?) != normalized(&expected) {
        return Err(Error("invalid schema-11 ability table"));
    }
    if db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))? >= 20 {
        let invalid:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM ability_effects e LEFT JOIN characters c ON c.id=e.owner_id WHERE e.ability_id IN (1020,1021,1044,1046,1049,1271,1273,1332) AND (c.id IS NULL OR typeof(e.generation)<>'integer' OR e.generation<1 OR e.generation>=2147483647 OR e.state NOT IN ('ACTIVE','EXPIRED') OR typeof(e.cast_at_epoch_ms)<>'integer' OR typeof(e.expires_at_epoch_ms)<>'integer' OR typeof(e.last_seen_epoch_ms)<>'integer' OR e.cast_at_epoch_ms<0 OR e.expires_at_epoch_ms-e.cast_at_epoch_ms<>CASE e.ability_id WHEN 1020 THEN 180000 WHEN 1271 THEN 120000 WHEN 1273 THEN 120000 WHEN 1332 THEN 60000 ELSE 30000 END OR e.last_seen_epoch_ms<e.cast_at_epoch_ms OR e.last_seen_epoch_ms>=e.expires_at_epoch_ms))",[],|r|r.get(0))?;
        if invalid {
            return Err(Error("invalid Power Armor lifetime"));
        }
    }
    for name in ["medicine_items", "medicine_loot", "medicine_cooldowns"] {
        let expected=table_sql(&reference,name)?;
        let expected=if name=="medicine_cooldowns" && db.pragma_query_value(None,"user_version",|r|r.get::<_,u32>(0))?>=25 {
            expected.replace("IN (1200,1201,1202)","IN (1200,1201,1202,1203,1204)")
        } else {expected};
        if normalized(&table_sql(db, name)?) != normalized(&expected) {
            return Err(Error("invalid schema-11 Medicine table"));
        }
    }
    let invalid: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM medicine_items m LEFT JOIN items i USING(wire_id) WHERE i.wire_id IS NULL OR i.definition_id<>135 OR i.quantity<>1 OR (i.container NOT IN (0,2) AND NOT (?1>=31 AND i.container=3))) OR EXISTS(SELECT 1 FROM medicine_loot m LEFT JOIN kill_claims k USING(owner_id,spawn_key,generation) WHERE k.owner_id IS NULL OR k.drop_definition IS NOT 135 OR k.drop_quantity<>1 OR k.loot_state='none')", [db.pragma_query_value(None,"user_version",|r|r.get::<_,u32>(0))?], |r| r.get(0))?;
    if invalid {
        return Err(Error("invalid Medicine item ownership"));
    }
    Ok(())
}
fn buff_table(db: &Connection, target: u32) -> Result<()> {
    validate_medicine_schema(db)?;
    let custom:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='ability_effects' AND type IN ('index','trigger') AND sql IS NOT NULL)",[],|r|r.get(0))?;
    if custom {
        return Err(Error("unsupported custom ability schema"));
    }
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    let next = table_sql(&reference, "ability_effects")?
        .replace(
            "CREATE TABLE ability_effects",
            "CREATE TABLE ability_effects_v20",
        )
        .replace(
            "ability_id=1270",
            if target >= 29 {
                "ability_id IN (1020,1021,1044,1046,1049,1200,1270,1271,1272,1273,1332)"
            } else if target >= 28 {
                "ability_id IN (1020,1021,1044,1046,1200,1270,1271,1272,1273,1332)"
            } else if target >= 23 {
                "ability_id IN (1020,1021,1044,1046,1200,1270,1271,1272,1273)"
            } else if target >= 22 {
                "ability_id IN (1020,1044,1046,1200,1270,1271,1272)"
            } else if target >= 21 {
                "ability_id IN (1044,1046,1200,1270,1272)"
            } else {
                "ability_id IN (1046,1200,1270,1272)"
            },
        );
    db.execute_batch(&next)?;
    db.execute_batch("INSERT INTO ability_effects_v20 SELECT * FROM ability_effects; DROP TABLE ability_effects; ALTER TABLE ability_effects_v20 RENAME TO ability_effects;")?;
    Ok(())
}
fn medicine_tables(db: &Connection) -> Result<()> {
    validate_support_schema(db)?;
    let custom: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='ability_effects' AND type IN ('index','trigger') AND sql IS NOT NULL)", [], |r| r.get(0))?;
    if custom {
        return Err(Error("unsupported custom ability schema"));
    }
    let next = table_sql(db, "ability_effects")?
        .replace(
            "CREATE TABLE ability_effects",
            "CREATE TABLE ability_effects_v11",
        )
        .replace(
            "CREATE TABLE \"ability_effects\"",
            "CREATE TABLE ability_effects_v11",
        )
        .replace(
            "ability_id IN (1270,1272)",
            "ability_id IN (1200,1270,1272)",
        );
    db.execute_batch(&next)?;
    db.execute_batch("INSERT INTO ability_effects_v11 SELECT * FROM ability_effects; DROP TABLE ability_effects; ALTER TABLE ability_effects_v11 RENAME TO ability_effects;")?;
    // Old food and pending loot remain clean. Infection is assigned only to
    // future kills, never recomputed from an old generation during migration.
    db.execute_batch(SCHEMA_MEDICINE)?;
    validate_medicine_schema(db)
}
pub(super) fn validate_nutrition_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_NUTRITION)?;
    if normalized(&table_sql(db, "character_nutrition")?)
        != normalized(&table_sql(&reference, "character_nutrition")?)
    {
        return Err(Error("invalid schema-12 nutrition table"));
    }
    let invalid: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM characters c LEFT JOIN character_nutrition n ON n.owner_id=c.id WHERE n.owner_id IS NULL) OR EXISTS(SELECT 1 FROM character_nutrition n LEFT JOIN characters c ON c.id=n.owner_id WHERE c.id IS NULL)", [], |r| r.get(0))?;
    if invalid {
        return Err(Error("invalid nutrition ownership"));
    }
    let owners = db
        .prepare("SELECT owner_id FROM character_nutrition ORDER BY owner_id")?
        .query_map([], |r| r.get::<_, u32>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for owner in owners {
        nutrition::load(db, owner)?;
    }
    Ok(())
}
fn nutrition_table(db: &Connection) -> Result<()> {
    db.execute_batch(SCHEMA_NUTRITION)?;
    let owners = db
        .prepare("SELECT id FROM characters ORDER BY id")?
        .query_map([], |r| r.get::<_, u32>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for owner in owners {
        nutrition::seed(db, owner, true)?;
    }
    Ok(())
}
fn regional_tables(db: &Connection, stage: u32) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    reference.execute_batch(SCHEMA_V7)?;
    reference.execute_batch(SCHEMA_MEDICINE)?;
    if stage >= 24 {
        // Earlier migrations in this same transaction may already have built
        // schema 13 while user_version still describes the original save.
        let corpses = table_sql(&reference, "corpses")?
            .replace("IN (205,209)", if stage >= 27 { "IN (150,153,161,162,167,169,181,196,201,205,209)" } else if stage >= 26 { "IN (150,153,161,162,181,196,201,205,209)" } else { "IN (150,161,162,181,201,205,209)" });
        let claims = campaign_sql("kill_claims", &table_sql(&reference, "kill_claims")?)
            .replace("IN (135,2031,2054)", if stage >= 27 { "IN (135,2030,2031,2033,2035,2037,2054,2061)" } else if stage >= 26 { "IN (135,2031,2033,2035,2054,2061)" } else { "IN (135,2031,2033,2054)" });
        for (name, expected) in [("corpses", corpses), ("kill_claims", claims), ("medicine_loot", table_sql(&reference, "medicine_loot")?)] {
            if normalized(&table_sql(db, name)?) != normalized(&expected) {
                return Err(Error("unsupported pre-frontier hunting schema"));
            }
        }
    } else {
        validate_dungeon_schema(db)?;
        validate_campaign_schema(db)?;
        validate_medicine_schema(db)?;
    }
    // Both children must be preserved before rebuilding kill_claims. In
    // particular medicine_loot has ON DELETE CASCADE: dropping the parent
    // without this copy would silently erase saved food infection metadata.
    for name in ["corpses", "kill_claims", "medicine_loot"] {
        let custom: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name=?1 AND type IN ('index','trigger') AND sql IS NOT NULL)", [name], |r| r.get(0))?;
        if custom {
            return Err(Error("unsupported custom regional schema"));
        }
    }
    db.execute_batch(
        "CREATE TEMP TABLE regional_corpses_copy AS SELECT * FROM corpses;
        CREATE TEMP TABLE regional_medicine_copy AS SELECT * FROM medicine_loot;
        DROP TABLE corpses; DROP TABLE medicine_loot;",
    )?;
    let claims = campaign_sql("kill_claims", &table_sql(&reference, "kill_claims")?)
        .replace("IN (135,2031,2054)", if stage >= 27 { "IN (135,2030,2031,2033,2035,2037,2054,2059,2061)" } else if stage >= 26 { "IN (135,2030,2031,2033,2035,2037,2054,2061)" } else if stage >= 24 { "IN (135,2031,2033,2035,2054,2061)" } else { "IN (135,2031,2033,2054)" })
        .replacen(
            "CREATE TABLE kill_claims",
            "CREATE TABLE kill_claims_v13",
            1,
        );
    db.execute_batch(&claims)?;
    db.execute_batch(
        "INSERT INTO kill_claims_v13 SELECT * FROM kill_claims;
        DROP TABLE kill_claims; ALTER TABLE kill_claims_v13 RENAME TO kill_claims;",
    )?;
    db.execute_batch(
        &table_sql(&reference, "corpses")?
            .replace("IN (205,209)", if stage >= 27 { "IN (150,153,161,162,167,169,181,193,196,201,205,209)" } else if stage >= 26 { "IN (150,153,161,162,167,169,181,196,201,205,209)" } else if stage >= 24 { "IN (150,153,161,162,181,196,201,205,209)" } else { "IN (150,161,162,181,201,205,209)" }),
    )?;
    db.execute_batch(&table_sql(&reference, "medicine_loot")?)?;
    db.execute_batch(
        "INSERT INTO corpses SELECT * FROM regional_corpses_copy;
        INSERT INTO medicine_loot SELECT * FROM regional_medicine_copy;
        DROP TABLE regional_corpses_copy; DROP TABLE regional_medicine_copy;",
    )?;
    integrity(db)
}
/// The verified backup and write reservation are owned by prepare(). Preserve
/// absolute current HP when the native cap rises; never grant a free heal.
fn native_resource_limits(db: &Connection) -> Result<()> {
    let ids = db
        .prepare("SELECT id FROM characters ORDER BY id")?
        .query_map([], |r| r.get::<_, u32>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for id in ids {
        let c = load(db, id)?.ok_or(Error("resource migration character missing"))?;
        let maximum = rules::maximum_hp(c.base_levels[3], c.actor.appearance[10]);
        if c.actor.hp > maximum {
            db.execute(
                "UPDATE characters SET hp=?1,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
                params![maximum, id],
            )?;
        }
    }
    Ok(())
}
fn native_equipment_colors(db: &Connection) -> Result<()> {
    let ids = db
        .prepare("SELECT id FROM characters ORDER BY id")?
        .query_map([], |r| r.get::<_, u32>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    // Validate every old owner and origin before touching any item. Only the
    // local fixed-color sword/buckler grants and undyed starter boots change;
    // player-selected hair, shirt and trouser dyes stay intact.
    let mut equipment = Vec::new();
    for id in ids {
        let c = load(db, id)?.ok_or(Error("equipment migration character missing"))?;
        let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        let selected: Vec<_> = items
            .iter()
            .filter(|i| {
                matches!(i.definition_id, 108 | 113)
                    || crate::equipment::weapon(i.definition_id).is_some()
            })
            .map(|i| (i.wire_id, i.color))
            .collect();
        if !selected.is_empty() {
            equipment.push((id, selected));
        }
    }
    for (owner, items) in equipment {
        for (item, color) in items {
            if db.execute(
                "UPDATE items SET color=255 WHERE wire_id=?1 AND owner_id=?2 AND color=?3",
                params![item, owner, color],
            )? != 1
            {
                return Err(Error("equipment migration item changed"));
            }
        }
        db.execute(
            "UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?1",
            [owner],
        )?;
    }
    Ok(())
}
pub(super) fn validate_tactics_schema(db: &Connection) -> Result<()> {
    let reference = Connection::open_in_memory()?;
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    reference.execute_batch(if version >= 30 { SCHEMA_ICE } else if version >= 27 { SCHEMA_CASTERS } else if version >= 19 {
        SCHEMA_DEBUFFS
    } else {
        SCHEMA_TACTICS
    })?;
    if normalized(&table_sql(db, "target_effects")?)
        != normalized(&table_sql(&reference, "target_effects")?)
    {
        return Err(Error("invalid schema-18 target effect table"));
    }
    // Expired/dead/old-generation rows are valid historical state until the
    // next world tick. Malformed rows and orphan ownership are never valid.
    let invalid: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM target_effects t LEFT JOIN encounters e ON e.owner_id=t.owner_id AND e.spawn_key=t.spawn_key LEFT JOIN characters c ON c.id=t.owner_id WHERE e.owner_id IS NULL OR c.id IS NULL OR NOT(t.ability_id=1041 OR (?1>=19 AND t.ability_id=1043) OR (?1>=27 AND t.ability_id=1042) OR (?1>=30 AND t.ability_id=1241)) OR t.target_wire_id<100000000 OR t.target_wire_id>=2147483647 OR t.target_generation<1 OR t.generation<1 OR t.cast_at_epoch_ms<0 OR t.expires_at_epoch_ms-t.cast_at_epoch_ms<>CASE t.ability_id WHEN 1041 THEN 8000 WHEN 1042 THEN 12000 WHEN 1043 THEN 12000 WHEN 1241 THEN 8000 END OR t.last_seen_epoch_ms<t.cast_at_epoch_ms OR t.last_seen_epoch_ms>=t.expires_at_epoch_ms)", [version], |r| r.get(0))?;
    if invalid { return Err(Error("invalid target effect state")); }
    if version >= 27 {
        let expected:String=reference.query_row("SELECT sql FROM sqlite_schema WHERE name='one_mental_effect'",[],|r|r.get(0))?;
        let actual:String=db.query_row("SELECT sql FROM sqlite_schema WHERE name='one_mental_effect'",[],|r|r.get(0))?;
        if normalized(&actual)!=normalized(&expected) { return Err(Error("invalid mental effect index")); }
        let duplicate:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM target_effects WHERE ability_id IN (1042,1043) GROUP BY owner_id,spawn_key HAVING count(*)>1)",[],|r|r.get(0))?;
        if duplicate { return Err(Error("duplicate mental effect")); }
    }
    Ok(())
}
pub(super) fn validate_ailments_schema(db:&Connection)->Result<()> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_AILMENTS)?;
    if normalized(&table_sql(db,"character_ailments")?)!=normalized(&table_sql(&reference,"character_ailments")?) {
        return Err(Error("invalid ailment schema"));
    }
    let invalid:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM character_ailments a LEFT JOIN characters c ON c.id=a.owner_id LEFT JOIN character_nutrition n ON n.owner_id=a.owner_id WHERE c.id IS NULL OR n.owner_id IS NULL OR typeof(a.typhoid)<>'integer' OR a.typhoid NOT IN (0,1) OR typeof(a.poisoned)<>'integer' OR a.poisoned NOT IN (0,1) OR typeof(a.last_changed_epoch_ms)<>'integer' OR a.last_changed_epoch_ms<0 OR (a.typhoid=1 AND n.food_poisoned=1))",[],|r|r.get(0))?;
    if invalid {return Err(Error("invalid saved ailments"));}
    Ok(())
}
pub(super) fn validate_infection_schema(db: &Connection) -> Result<()> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_INFECTION)?;
    if normalized(&table_sql(db,"poison_timers")?)!=normalized(&table_sql(&reference,"poison_timers")?) {
        return Err(Error("invalid poison timer schema"));
    }
    let invalid:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM poison_timers p LEFT JOIN character_ailments a USING(owner_id) WHERE a.owner_id IS NULL OR a.poisoned<>1 OR typeof(p.expires_epoch_ms)<>'integer' OR typeof(p.next_tick_epoch_ms)<>'integer' OR p.expires_epoch_ms<30000 OR p.next_tick_epoch_ms<3000 OR p.next_tick_epoch_ms>p.expires_epoch_ms)",[],|r|r.get(0))?;
    if invalid {return Err(Error("invalid poison timer ownership"));}
    Ok(())
}
fn ailment_tables(db:&Connection)->Result<()> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_MEDICINE)?;
    let old=table_sql(&reference,"medicine_cooldowns")?;
    if normalized(&table_sql(db,"medicine_cooldowns")?)!=normalized(&old) {return Err(Error("unsupported pre-ailment medicine schema"));}
    let custom:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='medicine_cooldowns' AND type IN ('trigger','index') AND sql IS NOT NULL)",[],|r|r.get(0))?;
    if custom {return Err(Error("unsupported custom medicine schema"));}
    db.execute_batch(&old.replace("CREATE TABLE medicine_cooldowns","CREATE TABLE medicine_cooldowns_v25")
        .replace("IN (1200,1201,1202)","IN (1200,1201,1202,1203,1204)"))?;
    db.execute_batch("INSERT INTO medicine_cooldowns_v25 SELECT * FROM medicine_cooldowns; DROP TABLE medicine_cooldowns; ALTER TABLE medicine_cooldowns_v25 RENAME TO medicine_cooldowns;")?;
    db.execute_batch(SCHEMA_AILMENTS)?;
    Ok(())
}
fn caster_tables(db:&Connection)->Result<()> {
    let reference=Connection::open_in_memory()?; reference.execute_batch(SCHEMA_DEBUFFS)?;
    if normalized(&table_sql(db,"target_effects")?)!=normalized(&table_sql(&reference,"target_effects")?) { return Err(Error("unsupported pre-caster tactics schema")); }
    let custom:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='target_effects' AND type IN ('index','trigger') AND sql IS NOT NULL)",[],|r|r.get(0))?;
    if custom { return Err(Error("unsupported custom target effect schema")); }
    db.execute_batch("ALTER TABLE target_effects RENAME TO old_caster_effects;")?;
    db.execute_batch(SCHEMA_CASTERS)?;
    db.execute_batch("INSERT INTO target_effects SELECT * FROM old_caster_effects; DROP TABLE old_caster_effects;")?;
    regional_tables(db,27)
}
fn ice_tables(db:&Connection)->Result<()> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_CASTERS)?;
    if normalized(&table_sql(db,"target_effects")?)!=normalized(&table_sql(&reference,"target_effects")?) {
        return Err(Error("unsupported pre-ice target effect schema"));
    }
    let custom:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name='target_effects' AND type IN ('index','trigger') AND sql IS NOT NULL AND name<>'one_mental_effect')",[],|r|r.get(0))?;
    if custom {return Err(Error("unsupported custom target effect schema"));}
    let expected:String=reference.query_row("SELECT sql FROM sqlite_schema WHERE name='one_mental_effect'",[],|r|r.get(0))?;
    let actual:String=db.query_row("SELECT sql FROM sqlite_schema WHERE name='one_mental_effect'",[],|r|r.get(0))?;
    if normalized(&actual)!=normalized(&expected) {return Err(Error("invalid pre-ice mental effect index"));}
    db.execute_batch("DROP INDEX one_mental_effect; ALTER TABLE target_effects RENAME TO old_ice_effects;")?;
    db.execute_batch(SCHEMA_ICE)?;
    db.execute_batch("INSERT INTO target_effects SELECT * FROM old_ice_effects; DROP TABLE old_ice_effects;")?;
    Ok(())
}
fn bank_items_sql() -> Result<String> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_V7)?;
    Ok(table_sql(&reference,"items")?.replace(
        "(container=2 AND slot BETWEEN 0 AND 20)",
        "(container=2 AND slot BETWEEN 0 AND 20) OR (container=3 AND slot BETWEEN 0 AND 41)"))
}
pub(super) fn validate_bank_schema(db:&Connection)->Result<()> {
    if normalized(&table_sql(db,"items")?) != normalized(&bank_items_sql()?) {
        return Err(Error("invalid bank inventory schema"));
    }
    Ok(())
}
fn bank_tables(db:&Connection)->Result<()> {
    let reference=Connection::open_in_memory()?;reference.execute_batch(SCHEMA_V7)?;
    if normalized(&table_sql(db,"items")?) != normalized(&table_sql(&reference,"items")?) {
        return Err(Error("unsupported pre-bank inventory schema"));
    }
    let custom:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE tbl_name IN ('items','medicine_items') AND type IN ('index','trigger') AND sql IS NOT NULL)",[],|r|r.get(0))?;
    if custom {return Err(Error("unsupported custom bank inventory schema"));}
    let foreign:bool=db.query_row(r#"SELECT EXISTS(
        SELECT 1 FROM sqlite_schema s JOIN pragma_foreign_key_list(s.name) f
        WHERE s.type='table' AND lower(f."table") IN ('items','medicine_items')
        AND NOT (s.name='medicine_items' AND lower(f."table")='items'))"#,[],|r|r.get(0))?;
    if foreign {return Err(Error("unsupported custom bank foreign key"));}
    // Preserve the only built-in item foreign-key child before replacing its
    // parent. Do not let DROP TABLE's ON DELETE CASCADE erase germ/examined.
    let medicine=table_sql(db,"medicine_items")?;
    db.execute_batch("CREATE TEMP TABLE bank_medicine_copy AS SELECT * FROM medicine_items; DROP TABLE medicine_items;")?;
    db.execute_batch(&bank_items_sql()?.replace("CREATE TABLE items","CREATE TABLE bank_items_new"))?;
    db.execute_batch("INSERT INTO bank_items_new SELECT * FROM items; DROP TABLE items; ALTER TABLE bank_items_new RENAME TO items;")?;
    db.execute_batch(&medicine)?;
    db.execute_batch("INSERT INTO medicine_items SELECT * FROM bank_medicine_copy; DROP TABLE bank_medicine_copy;")?;
    validate_bank_schema(db)?;
    integrity(db)
}
pub(super) fn prepare(db: &mut Connection, path: &Path, target: u32) -> Result<Report> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
    let mut report = Report {
        from_version: version,
        to_version: target.max(version),
        ..Report::default()
    };
    if version == 0 {
        let count: u32 = tx.query_row(
            "SELECT count(*) FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'",
            [],
            |r| r.get(0),
        )?;
        if count != 0 {
            return Err(Error("unversioned nonempty save refused"));
        }
        tx.execute_batch(SCHEMA_V7)?;
        tx.execute("INSERT INTO item_allocator VALUES(1,100000000)", [])?;
        if target >= 8 {
            dungeon_corpses(&tx)?;
        }
        if target >= 9 {
            campaign_tables(&tx)?;
        }
        if target >= 10 {
            support_table(&tx)?;
        }
        if target >= 11 {
            medicine_tables(&tx)?;
        }
        if target >= 12 {
            nutrition_table(&tx)?;
        }
        if target >= 13 {
            regional_tables(&tx, 13)?;
        }
        if target >= 18 {
            tx.execute_batch(if target >= 19 {
                SCHEMA_DEBUFFS
            } else {
                SCHEMA_TACTICS
            })?;
        }
        if target >= 20 {
            buff_table(&tx, target)?;
        }
        if target >= 24 { regional_tables(&tx, 24)?; }
        if target >= 25 { ailment_tables(&tx)?; }
        if target >= 26 { regional_tables(&tx, 26)?; tx.execute_batch(SCHEMA_INFECTION)?; }
        if target >= 27 { caster_tables(&tx)?; }
        if target >= 30 { ice_tables(&tx)?; }
        if target >= 31 { bank_tables(&tx)?; }
        tx.pragma_update(None, "user_version", target)?;
        tx.commit()?;
        return Ok(report);
    }
    if !(1..=31).contains(&version) {
        return Err(Error("unsupported save schema"));
    }
    schema_preflight(&tx, version)?;
    // Earlier versions are validated by the color conversion before writes.
    // A v16 save must also pass its old item rules before v17 can admit armor.
    if version == 16 && target >= 17 {
        let ids = tx
            .prepare("SELECT id FROM characters ORDER BY id")?
            .query_map([], |r| r.get::<_, u32>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        for id in ids {
            load(&tx, id)?.ok_or(Error("missing character before armor migration"))?;
        }
    }
    report.npc_owners = if names(&tx)?.contains("npc_instances") {
        npcs::migration_preflight(&tx)?
    } else {
        vec![]
    };
    let changed = version < target || !report.npc_owners.is_empty();
    if changed {
        report.backup = Some(verified_backup(path, snapshot(&tx)?)?);
        if version < 7 {
            seed_legacy(&tx, version)?;
        }
        npcs::migrate_placements(&tx, &report.npc_owners)?;
        if version < 8 && target >= 8 {
            dungeon_corpses(&tx)?;
        }
        if version < 9 && target >= 9 {
            campaign_tables(&tx)?;
        }
        if version < 10 && target >= 10 {
            support_table(&tx)?;
        }
        if version < 11 && target >= 11 {
            medicine_tables(&tx)?;
        }
        if version < 12 && target >= 12 {
            nutrition_table(&tx)?;
        }
        if version < 13 && target >= 13 {
            regional_tables(&tx, 13)?;
        }
        if version < 14 && target >= 14 {
            native_resource_limits(&tx)?;
        }
        if version < 16 && target >= 16 {
            native_equipment_colors(&tx)?;
        }
        if version < 18 && target >= 18 {
            tx.execute_batch(if target >= 19 {
                SCHEMA_DEBUFFS
            } else {
                SCHEMA_TACTICS
            })?;
        } else if version == 18 && target >= 19 {
            tx.execute_batch("ALTER TABLE target_effects RENAME TO old_target_effects;")?;
            tx.execute_batch(SCHEMA_DEBUFFS)?;
            tx.execute_batch("INSERT INTO target_effects SELECT * FROM old_target_effects; DROP TABLE old_target_effects;")?;
        }
        if (version < target.min(23) && target >= 20) || (version < 28 && target >= 28) || (version < 29 && target >= 29) {
            buff_table(&tx, target)?;
        }
        if version < 24 && target >= 24 { regional_tables(&tx, 24)?; }
        if version < 25 && target >= 25 { ailment_tables(&tx)?; }
        if version < 26 && target >= 26 { regional_tables(&tx, 26)?; tx.execute_batch(SCHEMA_INFECTION)?; }
        if version < 27 && target >= 27 { caster_tables(&tx)?; }
        if version < 30 && target >= 30 { ice_tables(&tx)?; }
        if version < 31 && target >= 31 { bank_tables(&tx)?; }
        tx.pragma_update(None, "user_version", report.to_version)?;
    }
    schema_preflight(&tx, report.to_version)?;
    let ids = tx
        .prepare("SELECT id FROM characters ORDER BY id")?
        .query_map([], |r| r.get::<_, u32>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for id in ids {
        load(&tx, id)?.ok_or(Error("migrated character missing"))?;
    }
    if !npcs::migration_preflight(&tx)?.is_empty() {
        return Err(Error("NPC migration incomplete"));
    }
    tx.commit()?;
    Ok(report)
}
impl Store {
    pub fn backup(&self) -> Result<PathBuf> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        integrity(&tx)?;
        let path = verified_backup(&self.path, snapshot(&tx)?)?;
        tx.commit()?;
        Ok(path)
    }
}
