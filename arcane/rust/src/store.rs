//! SQLite schema7 compatibility and opt-in schema8 dungeon corpses.
//! Strict diagnostics refuse old schemas; explicit migration verifies a backup.
use crate::{
    Error, Result, rules, wire, world,
    world::{Character, Effect, Item},
};
use fs2::FileExt;
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    time::Duration,
};

pub const SCHEMA_V7: &str = include_str!("schema_v7.sql");
pub const SCHEMA_MEDICINE: &str = include_str!("schema_medicine.sql");
pub const SCHEMA_CASTERS: &str = include_str!("schema_casters.sql");
pub const SCHEMA_ICE: &str = include_str!("schema_ice.sql");
pub const SCHEMA_INFECTION: &str = include_str!("schema_infection.sql");
pub const SCHEMA_AILMENTS: &str = include_str!("schema_ailments.sql");
pub const SCHEMA_NUTRITION: &str = include_str!("schema_nutrition.sql");
pub const SCHEMA_TACTICS: &str = include_str!("schema_tactics.sql");
pub const SCHEMA_DEBUFFS: &str = include_str!("schema_debuffs.sql");
mod buffs;
pub mod combat;
pub mod economy;
mod effects;
pub mod equipment;
mod inventory;
pub mod bank;
pub mod journey;
pub mod ailments;
pub mod medicine;
pub mod migration;
pub mod npcs;
pub mod nutrition;
pub mod tactics;
const TABLES: [&str; 13] = [
    "characters",
    "items",
    "inventory_grants",
    "item_allocator",
    "encounters",
    "kill_claims",
    "npc_instances",
    "quest_progress",
    "trade_receipts",
    "knowledge_progress",
    "base_stat_progress",
    "ability_effects",
    "corpses",
];

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SavedCharacter {
    #[serde(flatten)]
    pub actor: Character,
    pub revision: i64,
    pub gold: u32,
    pub experience: u32,
    pub kills: u32,
    pub base_levels: [u8; 4],
    pub max_mp: u16,
    /// Version14 binds HP behavior to the save, preserving historical readers.
    #[serde(skip)]
    native_resources: bool,
    /// Durable lifetime metadata from the same snapshot as the actor projection.
    pub effects: Vec<SavedEffect>,
    /// Non-wire inventory metadata is needed to detect unrevisioned changes
    /// before emitting destructive native sale cleanup events.
    #[serde(skip)]
    pub(crate) inventory_origins: Vec<(u32, Option<String>)>,
    pub created_at: String,
    pub updated_at: String,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SavedEffect {
    pub owner_id: u32,
    pub ability_id: u32,
    pub generation: i64,
    pub state: String,
    pub cast_at_epoch_ms: i64,
    pub expires_at_epoch_ms: i64,
    pub last_seen_epoch_ms: i64,
}
impl SavedCharacter {
    pub fn natural_hp_recovery(&self) -> u16 {
        if !self.native_resources { return 5; }
        if self.actor.active_effects.iter().any(|e| e.ability_id == rules::MEDITATION_ABILITY) {
            return rules::meditation_hp_recovery(self.base_levels[3],
                [self.actor.appearance[8], self.actor.appearance[9]], self.actor.appearance[10]);
        }
        rules::natural_hp_recovery(self.base_levels[3],
            [self.actor.appearance[8], self.actor.appearance[9]])
    }
    fn current_physical_stats(&self) -> [u16; 2] {
        let active = |id| self.actor.active_effects.iter().any(|e| e.ability_id == id);
        [u16::from(self.base_levels[0]) + u16::from(active(1272)) * 10,
         u16::from(self.base_levels[1]) + u16::from(active(1270)) * 5]
    }
    pub fn maximum_pp(&self) -> Result<u16> {
        let [strength, dexterity] = self.current_physical_stats();
        rules::maximum_pp(strength, dexterity)
    }
    pub fn natural_pp_recovery(&self) -> Result<u16> {
        if !self.native_resources { return Ok(0); }
        let [strength, dexterity] = self.current_physical_stats();
        rules::natural_pp_recovery(strength, dexterity)
    }
    pub fn natural_mp_recovery(&self) -> u16 {
        if !self.native_resources { return 0; }
        if self.actor.active_effects.iter().any(|e| e.ability_id == rules::MEDITATION_ABILITY) {
            return rules::meditation_mp_recovery(self.base_levels[2],
                [self.actor.appearance[8], self.actor.appearance[9]],
                self.actor.hp, self.maximum_hp(), self.actor.appearance[10]);
        }
        // Currently supported player effects never modify INT.
        rules::natural_mp_recovery(self.base_levels[2],
            [self.actor.appearance[8], self.actor.appearance[9]],
            self.actor.hp, self.maximum_hp())
    }
    pub fn maximum_hp(&self) -> u16 {
        self.maximum_hp_at_level(self.base_levels[3])
    }
    pub fn maximum_hp_after_growth(&self, points: [u32; 4]) -> Result<u16> {
        Ok(self.maximum_hp_at_level(rules::stat_levels(points)?[3]))
    }
    fn maximum_hp_at_level(&self, stamina: u8) -> u16 {
        if self.native_resources {
            rules::maximum_hp(stamina, self.actor.appearance[10])
        } else {
            (u16::from(stamina) * 4).max(30)
        }
    }
}
#[derive(Deserialize)]
pub struct SaveUpdate {
    pub id: u32,
    pub revision: i64,
    pub map: String,
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub battle_mode: u8,
    pub hp: u16,
    pub experience: u32,
    pub kills: u32,
}
struct StoredItem {
    item: Item,
    origin_key: Option<String>,
}

/// The OS lease is held for the store's entire lifetime, including all sessions.
/// Whole-file locks overlap Python's first-byte lease on Windows and use the
/// same flock primitive on Unix. Tests verify cross-language exclusion.
pub struct Store {
    path: PathBuf,
    _lease: File,
    migration: migration::Report,
}
impl Store {
    pub fn open(path: &Path) -> Result<Self> {
        Self::open_policy(path, None)
    }
    pub fn open_migrating(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(7))
    }
    pub fn open_dungeon(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(8))
    }
    pub fn open_campaign(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(9))
    }
    pub fn open_support(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(10))
    }
    pub fn open_medicine(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(11))
    }
    pub fn open_nutrition(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(12))
    }
    pub fn open_regional(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(13))
    }
    pub fn open_resources(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(14))
    }
    pub fn open_wearables(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(15))
    }
    pub fn open_equipment_colors(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(16))
    }
    pub fn open_armor(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(17))
    }
    pub fn open_tactics(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(18))
    }
    pub fn open_debuffs(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(19))
    }
    pub fn open_bank(path: &Path) -> Result<Self> { Self::open_policy(path, Some(31)) }
    pub fn open_ice(path: &Path) -> Result<Self> { Self::open_policy(path, Some(30)) }
    pub fn open_power_blade(path: &Path) -> Result<Self> { Self::open_policy(path, Some(29)) }
    pub fn open_meditation(path: &Path) -> Result<Self> { Self::open_policy(path, Some(28)) }
    pub fn open_casters(path: &Path) -> Result<Self> { Self::open_policy(path, Some(27)) }
    pub fn open_infected(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(26))
    }
    pub fn open_ailments(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(25))
    }
    pub fn open_frontier(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(24))
    }
    pub fn open_mobility(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(23))
    }
    pub fn open_sight(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(22))
    }
    pub fn open_scouting(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(21))
    }
    pub fn open_buffs(path: &Path) -> Result<Self> {
        Self::open_policy(path, Some(20))
    }
    pub fn tactic_enabled(&self, ability: u32) -> Result<bool> {
        tactics::ability_enabled(&self.connect()?, ability)
    }
    pub fn tactics_enabled(&self) -> Result<bool> {
        tactics::enabled(&self.connect()?)
    }
    pub fn armor_enabled(&self) -> Result<bool> {
        let version: u32 = self
            .connect()?
            .pragma_query_value(None, "user_version", |r| r.get(0))?;
        Ok(version >= 17)
    }
    pub fn migration_report(&self) -> &migration::Report {
        &self.migration
    }
    fn open_policy(path: &Path, migrate: Option<u32>) -> Result<Self> {
        let absolute = std::path::absolute(path).map_err(|_| Error("invalid save path"))?;
        let parent = absolute.parent().ok_or(Error("invalid save path"))?;
        fs::create_dir_all(parent).map_err(|_| Error("cannot create save directory"))?;
        let path = if absolute.exists() {
            absolute.canonicalize()
        } else {
            parent
                .canonicalize()
                .map(|p| p.join(absolute.file_name().unwrap()))
        }
        .map_err(|_| Error("cannot resolve save path"))?;
        let mut lease_path = path.as_os_str().to_os_string();
        lease_path.push(".lock");
        let mut lease = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(PathBuf::from(lease_path))
            .map_err(|_| Error("cannot open save lease"))?;
        FileExt::try_lock_exclusive(&lease).map_err(|_| Error("save is already in use"))?;
        if lease
            .metadata()
            .map_err(|_| Error("cannot inspect save lease"))?
            .len()
            == 0
        {
            lease
                .write_all(&[0])
                .map_err(|_| Error("cannot initialize save lease"))?;
            lease
                .flush()
                .map_err(|_| Error("cannot initialize save lease"))?;
        }
        let mut store = Self {
            path,
            _lease: lease,
            migration: migration::Report::default(),
        };
        let mut db = Connection::open(&store.path)?;
        configure(&db)?;
        if let Some(target) = migrate {
            store.migration = migration::prepare(&mut db, &store.path, target)?;
        }
        let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
        match version {
            0 => {
                let count: u32 = db.query_row(
                    "SELECT count(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'",
                    [],
                    |r| r.get(0),
                )?;
                if count != 0 {
                    return Err(Error("unversioned nonempty save refused"));
                }
                let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
                tx.execute_batch(SCHEMA_V7)?;
                tx.execute("INSERT INTO item_allocator VALUES(1,100000000)", [])?;
                tx.pragma_update(None, "user_version", 7)?;
                tx.commit()?;
            }
            7..=31 => {}
            _ => return Err(Error("unsupported save schema; migration is not enabled")),
        }
        for table in TABLES {
            let present: bool = db.query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
                [table],
                |r| r.get(0),
            )?;
            if !present {
                return Err(Error("incomplete schema-7 save"));
            }
        }
        // Preparing these queries checks required columns without changing data.
        if version >= 8 {
            migration::validate_dungeon_schema(&db)?;
        }
        if version >= 9 {
            migration::validate_campaign_schema(&db)?;
        }
        if version == 10 {
            migration::validate_support_schema(&db)?;
        }
        if version >= 11 {
            migration::validate_medicine_schema(&db)?;
        }
        if version >= 12 {
            migration::validate_nutrition_schema(&db)?;
        }
        if version >= 18 {
            migration::validate_tactics_schema(&db)?;
        }
        if version >= 25 { migration::validate_ailments_schema(&db)?; }
        if version >= 26 { migration::validate_infection_schema(&db)?; }
        if version >= 31 { migration::validate_bank_schema(&db)?; }
        db.prepare("SELECT id,slot,name,appearance,map,x,y,z,battle_mode,hp,experience,kills,revision,gold,mp,map_container,map_slot,created_at,updated_at FROM characters")?;
        db.prepare("SELECT wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key FROM items")?;
        Ok(store)
    }
    fn connect(&self) -> Result<Connection> {
        let db = Connection::open_with_flags(&self.path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        configure(&db)?;
        Ok(db)
    }
    pub fn list(&self) -> Result<Vec<SavedCharacter>> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        let ids = tx
            .prepare("SELECT id FROM characters ORDER BY slot")?
            .query_map([], |r| r.get::<_, u32>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        ids.into_iter()
            .map(|id| load(&tx, id)?.ok_or(Error("character disappeared in snapshot")))
            .collect()
    }
    pub fn get(&self, slot: u8) -> Result<Option<SavedCharacter>> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        let id = tx
            .query_row("SELECT id FROM characters WHERE slot=?1", [slot], |r| {
                r.get::<_, u32>(0)
            })
            .optional()?;
        id.map(|id| load(&tx, id)).transpose().map(Option::flatten)
    }
    pub fn create(&self, slot: u8, name: &str, appearance: [u8; 13]) -> Result<SavedCharacter> {
        if slot >= 5 || appearance[4] > 1 {
            return Err(Error("invalid character creation"));
        }
        let encoded = wire::encode_ansi(name)?;
        if encoded.is_empty() || encoded.len() > 20 || !name.chars().all(char::is_alphanumeric) {
            return Err(Error("invalid character name"));
        }
        let points = rules::initial_points(&appearance)?;
        let levels = rules::stat_levels(points)?;
        let mp = rules::maximum_mp(points, appearance[10])?;
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let existing = tx
            .query_row("SELECT id FROM characters WHERE slot=?1", [slot], |r| {
                r.get::<_, u32>(0)
            })
            .optional()?;
        if let Some(id) = existing {
            let current = load(&tx, id)?.ok_or(Error("missing character"))?;
            if current.actor.name != name || current.actor.appearance != appearance {
                return Err(Error("character slot occupied"));
            }
            return Ok(current);
        }
        let name_exists: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM characters WHERE name=?1)",
            [name],
            |r| r.get(0),
        )?;
        if name_exists {
            return Err(Error("character name occupied"));
        }
        let appearance_json =
            serde_json::to_string(&appearance).map_err(|_| Error("invalid appearance"))?;
        let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
        let hp = if version >= 14 {
            rules::maximum_hp(levels[3], appearance[10])
        } else {
            (u16::from(levels[3]) * 4).max(30)
        };
        tx.execute(
            "INSERT INTO characters(slot,name,appearance,hp,mp) VALUES(?1,?2,?3,?4,?5)",
            params![slot, name, appearance_json, hp, mp],
        )?;
        let id =
            u32::try_from(tx.last_insert_rowid()).map_err(|_| Error("character ID overflow"))?;
        let base = item_base(id)?;
        let starter = [
            (105, appearance[11]),
            (106, appearance[12]),
            (108, if version >= 16 { 255 } else { 0 }),
            (614 + u16::from(appearance[5]), appearance[6]),
        ];
        for (index, (definition, color)) in starter.into_iter().enumerate() {
            let slot = world::equipment_slot(definition)?;
            tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,1,1,?4,?5,?6)",
                params![base+index as u32,id,definition,slot,color,format!("equipment_{index}")])?;
        }
        tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,803,1,0,0,0,'permanent_map')",params![base+4,id])?;
        tx.execute(
            "INSERT INTO inventory_grants VALUES(?1,'starter_potions_v1','pending')",
            [id],
        )?;
        tx.execute(
            "INSERT INTO base_stat_progress VALUES(?1,?2,?3,?4,?5)",
            params![id, points[0], points[1], points[2], points[3]],
        )?;
        for knowledge in 0..21 {
            tx.execute(
                "INSERT INTO knowledge_progress VALUES(?1,?2,100)",
                params![id, knowledge],
            )?;
        }
        if nutrition::enabled(&tx)? {
            nutrition::seed(&tx, id, false)?;
        }
        let result = load(&tx, id)?.ok_or(Error("missing created character"))?;
        tx.commit()?;
        Ok(result)
    }
    pub fn save(&self, update: &SaveUpdate) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let changed = tx.execute("UPDATE characters SET map=?1,x=?2,y=?3,z=?4,battle_mode=?5,hp=?6,experience=?7,kills=?8,updated_at=CURRENT_TIMESTAMP,revision=revision+1 WHERE id=?9 AND revision=?10",
            params![update.map,update.x,update.y,update.z,update.battle_mode,update.hp,update.experience,update.kills,update.id,update.revision])?;
        if changed != 1 {
            return Err(Error("stale character revision"));
        }
        let result = load(&tx, update.id)?.ok_or(Error("missing saved character"))?;
        tx.commit()?;
        Ok(result)
    }
}
fn configure(db: &Connection) -> Result<()> {
    db.busy_timeout(Duration::from_secs(10))?;
    db.pragma_update(None, "foreign_keys", true)?;
    Ok(())
}
fn item_base(owner: u32) -> Result<u32> {
    let base = owner
        .checked_mul(32)
        .and_then(|v| v.checked_add(2_000_000))
        .ok_or(Error("starter item namespace exhausted"))?;
    if base > 99_999_995 {
        return Err(Error("starter item namespace exhausted"));
    }
    Ok(base)
}
fn items(db: &Connection, owner: u32, appearance: &[u8; 13]) -> Result<Vec<Item>> {
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    let mut rows = db.prepare("SELECT wire_id,definition_id,quantity,container,slot,color,origin_key FROM items WHERE owner_id=?1 ORDER BY container,slot")?
        .query_map([owner], |r| Ok(StoredItem { item: Item { wire_id:r.get(0)?,definition_id:r.get(1)?,quantity:r.get(2)?,container:r.get(3)?,slot:r.get(4)?,color:r.get(5)?,germ:None },origin_key:r.get(6)? }))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    if medicine::enabled(db)? {
        for row in &mut rows {
            row.item.germ = db
                .query_row(
                    "SELECT germ_definition FROM medicine_items WHERE wire_id=?1",
                    [row.item.wire_id],
                    |r| r.get(0),
                )
                .optional()?
                .flatten();
            if row
                .item
                .germ
                .is_some_and(|g| !(491..=499).contains(&g) || row.item.definition_id != 135)
            {
                return Err(Error("invalid saved item infection"));
            }
        }
    }
    for row in &rows {
        let i = &row.item;
        let location = match i.container {
            0 => i.slot < 42,
            1 => i.slot < 18,
            2 => i.slot < 21,
            3 => version >= 31 && i.slot < 42,
            _ => false,
        };
        let carried_or_bank = matches!(i.container,0|2) || version>=31 && i.container==3;
        let bag_or_bank = i.container==0 || version>=31 && i.container==3;
        let valid = match i.definition_id {
            803 | 135 | 2031 | 2054 => i.quantity == 1 && carried_or_bank,
            2059 => {
                let version:u32=db.pragma_query_value(None,"user_version",|r|r.get(0))?;
                version>=27 && i.quantity==1 && carried_or_bank
            }
            2030 | 2037 => {
                ailments::combat_enabled(db)? && i.quantity == 1 && carried_or_bank
            }
            2035 | 2061 => {
                let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
                version >= 24 && i.quantity == 1 && carried_or_bank
            }
            2033 => {
                let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
                version >= 13 && i.quantity == 1 && carried_or_bank
            }
            definition if rules::is_potion(definition) => (1..=5).contains(&i.quantity) && carried_or_bank,
            473 | 482 | 485 | 486 => (1..=20).contains(&i.quantity) && carried_or_bank && i.color==0,
            70 | 71 => {
                (1..=rules::stack_limit(i.definition_id)).contains(&i.quantity)
                    && carried_or_bank
                    && i.color == 255
                    && i.wire_id >= 100_000_000
                    && crate::equipment::ammo_origin(i.definition_id).is_some_and(|base| {
                        row.origin_key.as_deref() == Some(base)
                            || row.origin_key.as_deref()
                                == Some(format!("{base}@{}", i.wire_id).as_str())
                    })
            }
            175 | 192 => { ailments::enabled(db)? && (1..=5).contains(&i.quantity) && carried_or_bank }
            174 => {
                nutrition::enabled(db)?
                    && (1..=5).contains(&i.quantity)
                    && carried_or_bank
            }
            definition if crate::equipment::starter_clothing(definition) => {
                i.quantity == 1
                    && (version >= 15 && bag_or_bank
                        || i.container == 1
                            && world::equipment_slot(definition).ok() == Some(i.slot))
            }
            definition if crate::equipment::armor(definition).is_some() => {
                let spec = crate::equipment::armor(definition).ok_or(Error("unsupported armor"))?;
                version >= 17
                    && i.quantity == 1
                    && i.color == 255
                    && (bag_or_bank || i.container == 1 && i.slot == spec.slot)
                    && i.wire_id >= 100_000_000
                    && row.origin_key.as_deref() == Some(spec.origin)
            }
            definition if crate::equipment::movable(definition) => {
                let (slot, key) = if i.definition_id == 113 {
                    (17, "local_quest_buckler_v1")
                } else {
                    (
                        16,
                        crate::equipment::weapon(i.definition_id)
                            .ok_or(Error("unsupported sword"))?
                            .origin,
                    )
                };
                i.quantity == 1
                    && i.color == if version >= 16 { 255 } else { 5 }
                    && (bag_or_bank || i.container == 1 && i.slot == slot)
                    && i.wire_id >= 100_000_000
                    && row.origin_key.as_deref() == Some(key)
            }
            definition => {
                i.container == 1
                    && i.quantity == 1
                    && world::equipment_slot(definition).ok() == Some(i.slot)
            }
        };
        if !location || !valid || i.wire_id == 0 || i.wire_id >= 0x7fff_ffff {
            return Err(Error("invalid saved item"));
        }
    }
    let base = item_base(owner)?;
    let starters = [
        (105, appearance[11]),
        (106, appearance[12]),
        (108, if version >= 16 { 255 } else { 0 }),
        (614 + u16::from(appearance[5]), appearance[6]),
    ];
    for (index, (definition, color)) in starters.into_iter().enumerate() {
        let i = rows
            .iter()
            .find(|r| r.item.wire_id == base + index as u32)
            .ok_or(Error("missing starter item"))?;
        if i.item.definition_id != definition
            || i.item.color != color
            || i.item.quantity != 1
            || i.origin_key.as_deref() != Some(format!("equipment_{index}").as_str())
            || !(i.item.container == 1 && i.item.slot == world::equipment_slot(definition)?
                || version >= 15 && index < 3 && (i.item.container == 0 || version>=31 && i.item.container==3))
        {
            return Err(Error("invalid starter item"));
        }
    }
    for definition in [113, 803]
        .into_iter()
        .chain(crate::equipment::weapons().map(|s| s.definition))
        .chain(crate::equipment::ARMORS.iter().map(|a| a.definition))
    {
        let count = rows
            .iter()
            .filter(|r| r.item.definition_id == definition)
            .count();
        if (definition == 803 && count != 1) || (definition != 803 && count > 1) {
            return Err(Error("duplicate or missing permanent item"));
        }
    }
    for row in &rows {
        let i = &row.item;
        if (i.definition_id == 803 && i.wire_id != base + 4)
            || (starters.iter().any(|(d, _)| *d == i.definition_id)
                && !(base..base + 4).contains(&i.wire_id))
            || (i.container == 1
                && !(base..base + 4).contains(&i.wire_id)
                && !crate::equipment::movable(i.definition_id))
        {
            return Err(Error("invalid permanent item identity"));
        }
    }
    let items: Vec<_> = rows.into_iter().map(|r| r.item).collect();
    if crate::equipment::incompatible(&items) {
        return Err(Error("two-handed sword excludes shield"));
    }
    if crate::equipment::armor_incompatible(&items) {
        return Err(Error("leggings exclude boots"));
    }
    Ok(items)
}
fn load(db: &Connection, id: u32) -> Result<Option<SavedCharacter>> {
    let version: u32 = db.pragma_query_value(None, "user_version", |r| r.get(0))?;
    // Collect the scalar row before fallible JSON and inventory validation.
    let mut stmt=db.prepare("SELECT slot,name,appearance,map,x,y,z,battle_mode,hp,mp,revision,gold,experience,kills,created_at,updated_at FROM characters WHERE id=?1")?;
    let mut rows = stmt.query([id])?;
    let Some(row) = rows.next()? else {
        return Ok(None);
    };
    let appearance: [u8; 13] = serde_json::from_str(&row.get::<_, String>(2)?)
        .map_err(|_| Error("invalid saved appearance"))?;
    let points:[u32;4]=db.query_row("SELECT str_points,dex_points,int_points,sta_points FROM base_stat_progress WHERE owner_id=?1",[id],|r| Ok([r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?]))?;
    let base_levels = rules::stat_levels(points)?;
    let hp: u16 = row.get(8)?;
    if version >= 14 && hp > rules::maximum_hp(base_levels[3], appearance[10]) {
        return Err(Error("saved HP exceeds native maximum"));
    }
    let knowledge=db.prepare("SELECT knowledge_id,experience FROM knowledge_progress WHERE owner_id=?1 ORDER BY knowledge_id")?
        .query_map([id],|r| Ok((r.get::<_,usize>(0)?,r.get::<_,u32>(1)?)))?.collect::<rusqlite::Result<Vec<_>>>()?;
    if knowledge.len() != 21 || knowledge.iter().enumerate().any(|(i, (k, _))| i != *k) {
        return Err(Error("invalid saved knowledge"));
    }
    let mut knowledge_xp = [0; 21];
    for (i, xp) in knowledge {
        knowledge_xp[i] = xp;
    }
    let max_mp = rules::maximum_mp(points, appearance[10])?;
    let mp: u16 = row.get(9)?;
    if mp > max_mp {
        return Err(Error("saved MP exceeds maximum"));
    }
    let inventory = items(db, id, &appearance)?;
    let inventory_origins = db
        .prepare("SELECT wire_id,origin_key FROM items WHERE owner_id=?1 ORDER BY wire_id")?
        .query_map([id], |r| Ok((r.get(0)?, r.get(1)?)))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let map = inventory
        .iter()
        .find(|i| i.definition_id == 803)
        .ok_or(Error("missing permanent map"))?;
    let (map_container, map_slot) = (map.container, map.slot);
    let effects=db.prepare("SELECT * FROM ability_effects WHERE owner_id=?1 AND state='ACTIVE' ORDER BY ability_id")?
        .query_map([id],|r| Ok(SavedEffect { owner_id:r.get("owner_id")?,ability_id:r.get("ability_id")?,generation:r.get("generation")?,state:r.get("state")?,cast_at_epoch_ms:r.get("cast_at_epoch_ms")?,expires_at_epoch_ms:r.get("expires_at_epoch_ms")?,last_seen_epoch_ms:r.get("last_seen_epoch_ms")? }))?.collect::<rusqlite::Result<Vec<_>>>()?;
    if effects.len() > 11
        || effects.iter().any(|e| {
            rules::support_duration_ms(e.ability_id).is_err()
                || (matches!(
                    e.ability_id,
                    rules::DAYLIGHT_ABILITY
                        | rules::BAT_ABILITY
                        | rules::TROT_ABILITY
                        | rules::HORSE_ABILITY
                        | rules::MEDITATION_ABILITY
                        | rules::POWER_BLADE_ABILITY
                ) && (version
                    < rules::self_buff(e.ability_id)
                        .map(|s| s.schema)
                        .unwrap_or(u32::MAX)
                    || e.cast_at_epoch_ms < 0
                    || e.expires_at_epoch_ms.checked_sub(e.cast_at_epoch_ms)
                        != rules::support_duration_ms(e.ability_id).ok()
                    || e.last_seen_epoch_ms < e.cast_at_epoch_ms
                    || e.last_seen_epoch_ms >= e.expires_at_epoch_ms))
                || (e.ability_id == rules::DETECT_ENEMY_ABILITY && version < 21)
                || (matches!(
                    e.ability_id,
                    rules::POWER_ARMOR_ABILITY | rules::DETECT_ENEMY_ABILITY
                ) && (version < 20
                    || e.cast_at_epoch_ms < 0
                    || e.expires_at_epoch_ms.checked_sub(e.cast_at_epoch_ms)
                        != Some(rules::POWER_ARMOR_DURATION_MS)
                    || e.last_seen_epoch_ms < e.cast_at_epoch_ms
                    || e.last_seen_epoch_ms >= e.expires_at_epoch_ms))
        })
    {
        return Err(Error("unsupported saved ability effect"));
    }
    let active_effects = effects
        .iter()
        .map(|e| Effect {
            ability_id: e.ability_id,
            state: e.state.clone(),
        })
        .collect();
    let actor = Character {
        id,
        slot: row.get(0)?,
        object_id: id
            .checked_add(1_000_000)
            .ok_or(Error("actor ID overflow"))?,
        appearance,
        name: row.get(1)?,
        map: row.get(3)?,
        x: row.get(4)?,
        y: row.get(5)?,
        z: row.get(6)?,
        battle_mode: row.get(7)?,
        hp,
        mp,
        nutrition: nutrition::load(db, id)?,
        npc: false,
        creature: None,
        base_points: Some(points),
        knowledge_xp: Some(knowledge_xp),
        items: Some(inventory),
        active_effects,
        map_container,
        map_slot,
        bank: version>=31,
    };
    Ok(Some(SavedCharacter {
        actor,
        revision: row.get(10)?,
        gold: row.get(11)?,
        experience: row.get(12)?,
        kills: row.get(13)?,
        base_levels,
        max_mp,
        native_resources: version >= 14,
        effects,
        inventory_origins,
        created_at: row.get(14)?,
        updated_at: row.get(15)?,
    }))
}
