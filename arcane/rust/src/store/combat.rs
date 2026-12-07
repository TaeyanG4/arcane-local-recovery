//! v21 local hunting rules and durable manual loot. Original combat motions
//! belong to the client; damage, rewards and timers here are local policies.
use super::{
    inventory::{allocate, bump, check_revision},
    *,
};

#[derive(Clone, Debug, Serialize)]
pub struct Encounter {
    pub owner_id: u32,
    pub spawn_key: String,
    pub map: String,
    pub definition_id: u16,
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub generation: i64,
    pub wire_id: u32,
    pub hp: u16,
    pub max_hp: u16,
    pub state: String,
    pub respawn_due_epoch_ms: Option<i64>,
    pub revision: i64,
    pub config_revision: i64,
}
#[derive(Clone, Debug, Serialize)]
pub struct Corpse {
    pub wire_id: u32,
    pub owner_id: u32,
    pub spawn_key: String,
    pub generation: i64,
    pub map: String,
    pub definition_id: u16,
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub loot_wire_id: Option<u32>,
    pub visible_until_epoch_ms: i64,
    pub loot_state: String,
    #[serde(skip)]
    pub drop_definition: Option<u16>,
    #[serde(skip)]
    pub drop_quantity: u16,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub germ: Option<u16>,
    pub hp: u16,
}
#[derive(Serialize)]
pub struct CorpseItem {
    #[serde(flatten)]
    pub item: Item,
    pub corpse_id: u32,
}
impl Corpse {
    pub fn item(&self) -> Option<CorpseItem> {
        if self.loot_state != "pending"
            || self.drop_quantity != 1
            || !self.drop_definition.is_some_and(crate::creatures::is_loot)
        {
            return None;
        }
        Some(CorpseItem {
            item: Item {
                wire_id: self.loot_wire_id?,
                definition_id: self.drop_definition?,
                quantity: self.drop_quantity,
                container: 0,
                slot: 0,
                color: 0,
                germ: self.germ,
            },
            corpse_id: self.wire_id,
        })
    }
}
#[derive(Serialize)]
pub struct AttackTarget {
    #[serde(flatten)]
    pub encounter: Encounter,
    pub prior_hp: u16,
    pub counter_damage: u16,
}
pub type AttackResult = (SavedCharacter, AttackTarget, u16, Option<Item>, bool);

/// A committed MP debit authorizes one impact in this connection. It cannot be
/// cloned/deserialized; dropping it (disconnect/travel) never refunds the cost.
pub struct Fireball {
    database: PathBuf,
    owner: u32,
    pub target: Encounter,
    pub source: [u16; 3],
    damage: u16,
    pub ability: u32,
    knowledge: u8,
}
/// One committed ammunition debit authorizes one fixed-aim impact. Never cloned.
pub struct BowShot {
    database: PathBuf,
    owner: u32,
    pub target: Encounter,
    pub source: [u16; 3],
    pub weapon: u16,
    damage: u16,
}
enum RangedHit {
    Spell(Fireball),
    Bow(BowShot),
    Explosion { target: Encounter, damage: u16 },
}
impl RangedHit {
    fn target(&self) -> &Encounter {
        match self {
            Self::Spell(s) => &s.target,
            Self::Bow(s) => &s.target,
            Self::Explosion { target, .. } => target,
        }
    }
    fn damage(&self) -> u16 {
        match self {
            Self::Spell(s) => s.damage,
            Self::Bow(s) => s.damage,
            Self::Explosion { damage, .. } => *damage,
        }
    }
    fn knowledge(&self) -> u8 {
        match self {
            Self::Spell(s) => s.knowledge,
            Self::Explosion { .. } => rules::ATSHU_ID,
            Self::Bow(_) => rules::BOW_ID,
        }
    }
}

// Server-owned session position, never deserialized from a client request.
// Persistent encounter coordinates remain the original configured home.
pub(super) fn live_target(mut stored: Encounter, live: Option<&Encounter>) -> Result<Encounter> {
    if let Some(live) = live {
        if stored.owner_id != live.owner_id
            || stored.wire_id != live.wire_id
            || stored.generation != live.generation
            || stored.revision != live.revision
            || stored.spawn_key != live.spawn_key
            || stored.map != live.map
            || stored.definition_id != live.definition_id
            || live.x >= 8160
            || live.y >= 8160
            || live.z != stored.z
            || stored.x.abs_diff(live.x) > 768
            || stored.y.abs_diff(live.y) > 768
        {
            return Err(Error("combat live target changed"));
        }
        stored.x = live.x;
        stored.y = live.y;
        stored.z = live.z;
    }
    Ok(stored)
}

fn protection(db: &Connection, c: &SavedCharacter, now: i64) -> Result<u16> {
    let strength = c.effective_strength(now);
    let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
    let guarded = strength >= 15
        && items
            .iter()
            .any(|i| i.definition_id == 113 && i.quantity == 1 && i.container == 1 && i.slot == 17);
    let cat: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM ability_effects WHERE owner_id=?1 AND ability_id=1270 AND state='ACTIVE' AND cast_at_epoch_ms<=?2 AND expires_at_epoch_ms>?2 AND last_seen_epoch_ms<=?2)",params![c.actor.id,now],|r|r.get(0))?;
    let power_armor = c.effects.iter().any(|e| {
        e.ability_id == rules::POWER_ARMOR_ABILITY
            && e.state == "ACTIVE"
            && e.cast_at_epoch_ms <= now
            && e.last_seen_epoch_ms <= now
            && now < e.expires_at_epoch_ms
    });
    Ok(u16::from(guarded)
        + u16::from(cat)
        + crate::equipment::armor_reduction(items, strength)
        + if power_armor {
            rules::POWER_ARMOR_REDUCTION
        } else {
            0
        })
}

pub fn fireball_target(c: &SavedCharacter, target: &Encounter) -> bool {
    ranged_target(c, target, rules::FIREBALL_RANGE)
}
pub fn bow_target(c: &SavedCharacter, target: &Encounter) -> bool {
    c.actor.battle_mode == 1 && ranged_target(c, target, rules::BOW_RANGE)
}
fn ranged_target(c: &SavedCharacter, target: &Encounter, range: i64) -> bool {
    let dx = i64::from(c.actor.x) - i64::from(target.x);
    let dy = i64::from(c.actor.y) - i64::from(target.y);
    target.owner_id == c.actor.id
        && target.state == "alive"
        && target.hp > 0
        && target.map == c.actor.map
        && c.actor.hp > 0
        && c.actor.z.abs_diff(target.z) <= 32
        && dx * dx + dy * dy <= range * range
}

#[derive(Deserialize)]
pub struct LootRequest {
    pub owner: u32,
    pub revision: i64,
    pub corpse_id: u32,
    pub wire_id: u32,
    pub destination: u8,
    pub slot: u8,
    pub epoch_ms: i64,
}

struct Spawn {
    key: &'static str,
    map: &'static str,
    definition: u16,
    xy: [u16; 2],
    hp: u16,
}
const SPAWNS: &[Spawn] = &[
    // local_caster_hunt_v1: original species/loot; local placement, HP and pacing.
    Spawn { key: "K08/beholder/01", map: "K08", definition: 193, xy: [5552, 3376], hp: 220 },
    Spawn { key: "L11/beholder/01", map: "L11", definition: 193, xy: [5520, 4176], hp: 220 },
    // local_infected_hunt_v1: AddItem definitions are native; placement/HP are local.
    Spawn { key: "K08/slime/01", map: "K08", definition: 169, xy: [4944, 3152], hp: 80 },
    Spawn { key: "K08/zombie/01", map: "K08", definition: 167, xy: [4304, 3952], hp: 160 },
    Spawn { key: "L11/slime/01", map: "L11", definition: 169, xy: [4880, 4016], hp: 80 },
    Spawn { key: "L11/zombie/01", map: "L11", definition: 167, xy: [4240, 4816], hp: 160 },
    // local_frontier_hunt_v1: native species; local homes, damage and respawn.
    Spawn { key: "K08/orc/01", map: "K08", definition: 153, xy: [4784, 2992], hp: 240 },
    Spawn { key: "K08/orc/02", map: "K08", definition: 153, xy: [4144, 3792], hp: 240 },
    Spawn { key: "K08/goblin/01", map: "K08", definition: 196, xy: [3344, 3312], hp: 240 },
    Spawn { key: "K08/goblin/02", map: "K08", definition: 196, xy: [4624, 2288], hp: 240 },
    Spawn { key: "L11/orc/01", map: "L11", definition: 153, xy: [4720, 3856], hp: 240 },
    Spawn { key: "L11/orc/02", map: "L11", definition: 153, xy: [4080, 4656], hp: 240 },
    Spawn { key: "L11/goblin/01", map: "L11", definition: 196, xy: [3280, 4176], hp: 240 },
    Spawn { key: "L11/goblin/02", map: "L11", definition: 196, xy: [4464, 3152], hp: 240 },
    // local_selian_hunt_v1: original species, explicitly reconstructed homes,
    // health and pacing. Entry and supply anchors stay outside aggro range.
    Spawn {
        key: "I09/snake/01",
        map: "I09",
        definition: 201,
        xy: [7376, 6448],
        hp: 64,
    },
    Spawn {
        key: "I09/snake/02",
        map: "I09",
        definition: 201,
        xy: [6864, 5776],
        hp: 64,
    },
    Spawn {
        key: "I09/snake/03",
        map: "I09",
        definition: 201,
        xy: [6128, 5776],
        hp: 64,
    },
    Spawn {
        key: "I08/snake/01",
        map: "I08",
        definition: 201,
        xy: [3568, 2896],
        hp: 64,
    },
    Spawn {
        key: "I08/snake/02",
        map: "I08",
        definition: 201,
        xy: [3504, 4112],
        hp: 64,
    },
    Spawn {
        key: "I08/lizard/01",
        map: "I08",
        definition: 150,
        xy: [4624, 3792],
        hp: 150,
    },
    Spawn {
        key: "I08/lizard/02",
        map: "I08",
        definition: 150,
        xy: [5104, 4624],
        hp: 150,
    },
    Spawn {
        key: "I08/lizard/03",
        map: "I08",
        definition: 150,
        xy: [2800, 4592],
        hp: 150,
    },
    Spawn {
        key: "K07/fowl/01",
        map: "K07",
        definition: 205,
        xy: [4304, 3696],
        hp: 40,
    },
    Spawn {
        key: "K07/fowl/02",
        map: "K07",
        definition: 205,
        xy: [4208, 3792],
        hp: 40,
    },
    Spawn {
        key: "K07/rat/01",
        map: "K07",
        definition: 209,
        xy: [4304, 3792],
        hp: 32,
    },
    Spawn {
        key: "L12/fowl/01",
        map: "L12",
        definition: 205,
        xy: [4752, 3136],
        hp: 40,
    },
    Spawn {
        key: "L12/rat/01",
        map: "L12",
        definition: 209,
        xy: [4496, 3136],
        hp: 32,
    },
    // Local placements on the validated OLD progression corridors, not an
    // original spawn table. Entry/portal landing zones remain free of ambushes.
    Spawn {
        key: "OLD/sword/01",
        map: "OLD",
        definition: 161,
        xy: [1500, 1084],
        hp: 120,
    },
    Spawn {
        key: "OLD/sword/02",
        map: "OLD",
        definition: 161,
        xy: [2268, 1108],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/01",
        map: "OLD",
        definition: 162,
        xy: [2500, 1668],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/03",
        map: "OLD",
        definition: 161,
        xy: [2500, 2468],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/02",
        map: "OLD",
        definition: 162,
        xy: [2572, 3188],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/04",
        map: "OLD",
        definition: 161,
        xy: [2676, 3612],
        hp: 120,
    },
    Spawn {
        key: "OLD/sword/05",
        map: "OLD",
        definition: 161,
        xy: [6924, 3620],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/03",
        map: "OLD",
        definition: 162,
        xy: [6004, 3620],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/06",
        map: "OLD",
        definition: 161,
        xy: [5596, 3116],
        hp: 120,
    },
    Spawn {
        key: "OLD/sword/07",
        map: "OLD",
        definition: 161,
        xy: [5324, 2468],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/04",
        map: "OLD",
        definition: 162,
        xy: [5308, 1564],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/08",
        map: "OLD",
        definition: 161,
        xy: [5292, 972],
        hp: 120,
    },
    Spawn {
        key: "OLD/sword/09",
        map: "OLD",
        definition: 161,
        xy: [5932, 4796],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/05",
        map: "OLD",
        definition: 162,
        xy: [4644, 4884],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/10",
        map: "OLD",
        definition: 161,
        xy: [4556, 6740],
        hp: 120,
    },
    Spawn {
        key: "OLD/sword/11",
        map: "OLD",
        definition: 161,
        xy: [5692, 7556],
        hp: 120,
    },
    Spawn {
        key: "OLD/archer/06",
        map: "OLD",
        definition: 162,
        xy: [6300, 6284],
        hp: 140,
    },
    Spawn {
        key: "OLD/sword/12",
        map: "OLD",
        definition: 161,
        xy: [6612, 7388],
        hp: 120,
    },
    Spawn {
        key: "OLD/acheron/01",
        map: "OLD",
        definition: 181,
        xy: [1908, 6524],
        hp: 780,
    },
];

pub(crate) fn validate_dungeon_placements(catalog: &crate::fields::Catalog) -> Result<()> {
    let grid = catalog
        .navigation("OLD")?
        .ok_or(Error("missing dungeon navigation"))?;
    for spawn in SPAWNS.iter().filter(|s| s.map == "OLD") {
        if !grid.contains(spawn.xy) {
            return Err(Error("dungeon spawn outside validated ground"));
        }
    }
    Ok(())
}
pub fn frontier_map(map: &str) -> bool { matches!(map, "K08" | "L11") }
pub(crate) fn validate_frontier_placements(catalog: &crate::fields::Catalog) -> Result<()> {
    for map in ["K08", "L11"] {
        let grid = catalog.navigation(map)?.ok_or(Error("missing frontier navigation"))?;
        for spawn in SPAWNS.iter().filter(|s| s.map == map) {
            if !grid.contains(spawn.xy) {
                return Err(Error("frontier spawn outside validated ground"));
            }
        }
    }
    Ok(())
}
pub fn regional_map(map: &str) -> bool {
    matches!(map, "I08" | "I09")
}
pub(crate) fn validate_regional_placements(catalog: &crate::fields::Catalog) -> Result<()> {
    for map in ["I08", "I09"] {
        let grid = catalog
            .navigation(map)?
            .ok_or(Error("missing regional navigation"))?;
        for spawn in SPAWNS.iter().filter(|s| s.map == map) {
            if !grid.contains(spawn.xy) {
                return Err(Error("regional spawn outside validated ground"));
            }
        }
    }
    Ok(())
}
impl Store {
    /// A direct spell commits cost, damage, growth and any corpse together.
    /// The caller's target is a server-owned windup, never client-supplied data.
    pub(crate) fn cast_explosion_at(
        &self,
        owner: u32,
        revision: i64,
        target: &Encounter,
        now: i64,
        live: Option<&Encounter>,
    ) -> Result<AttackResult> {
        // Local uniform roll within the original property's 30..40 interval.
        let damage = loop {
            let mut raw = [0u8; 1];
            getrandom::fill(&mut raw).map_err(|_| Error("spell entropy unavailable"))?;
            if raw[0] < 253 {
                break 30 + u16::from(raw[0] % 11);
            }
        };
        self.resolve_hit(
            owner,
            revision,
            target.wire_id,
            target.revision,
            now,
            Some(RangedHit::Explosion {
                target: target.clone(),
                damage,
            }),
            live,
        )
    }
    pub(crate) fn launch_bow(
        &self,
        owner: u32,
        revision: i64,
        live: &Encounter,
        now: i64,
    ) -> Result<(SavedCharacter, BowShot, Item, u16)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let stored = tx
            .query_row(
                "SELECT * FROM encounters WHERE owner_id=?1 AND wire_id=?2",
                params![owner, live.wire_id],
                decode_encounter,
            )
            .optional()?
            .ok_or(Error("bow target unavailable"))?;
        let target = live_target(stored, Some(live))?;
        if !bow_target(&c, &target) {
            return Err(Error("bow target unavailable"));
        }
        let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        let weapon = items
            .iter()
            .find(|i| i.container == 1 && i.slot == 16)
            .and_then(|i| crate::equipment::weapon(i.definition_id))
            .filter(|w| w.knowledge == rules::BOW_ID)
            .ok_or(Error("bow not equipped"))?;
        let race = c.actor.appearance[10];
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::BOW_ID as usize];
        if c.effective_strength(now) < weapon.strength
            || rules::level_for_experience(xp, rules::melee_cap(race, rules::BOW_ID)?)?
                < weapon.level
        {
            return Err(Error("bow requirements not met"));
        }
        rules::advance_melee(xp, race, rules::BOW_ID)?;
        let ammo =
            crate::equipment::ammunition(weapon.definition).ok_or(Error("unsupported bow"))?;
        let item = items
            .iter()
            .filter(|i| i.container == 0 && i.definition_id == ammo)
            .min_by_key(|i| i.slot)
            .ok_or(Error("bow ammunition missing"))?
            .clone();
        let remaining = item
            .quantity
            .checked_sub(1)
            .ok_or(Error("invalid ammunition quantity"))?;
        let damage = nutrition::melee_damage(
            &tx,
            &c,
            c.physical_damage(crate::equipment::damage(c.effective_strength(now), Some(weapon.definition)), now),
        )?;
        if remaining == 0 {
            tx.execute("DELETE FROM items WHERE wire_id=?1", [item.wire_id])?;
        } else {
            tx.execute(
                "UPDATE items SET quantity=?1 WHERE wire_id=?2",
                params![remaining, item.wire_id],
            )?;
        }
        bump(&tx, owner)?;
        let shot = BowShot {
            database: self.path.clone(),
            owner,
            source: [c.actor.x, c.actor.y, c.actor.z],
            target,
            weapon: weapon.definition,
            damage,
        };
        Ok((finish(tx, owner)?, shot, item, remaining))
    }
    pub(crate) fn impact_bow(
        &self,
        owner: u32,
        revision: i64,
        shot: BowShot,
        live: &Encounter,
        now: i64,
    ) -> Result<AttackResult> {
        if shot.database != self.path || shot.owner != owner {
            return Err(Error("bow owner changed"));
        }
        let dx = i64::from(live.x) - i64::from(shot.target.x);
        let dy = i64::from(live.y) - i64::from(shot.target.y);
        if live.wire_id != shot.target.wire_id
            || live.generation != shot.target.generation
            || live.z.abs_diff(shot.target.z) > 32
            || dx * dx + dy * dy > 24 * 24
        {
            return Err(Error("bow target missed"));
        }
        self.resolve_hit(
            owner,
            revision,
            shot.target.wire_id,
            shot.target.revision,
            now,
            Some(RangedHit::Bow(shot)),
            Some(live),
        )
    }
    pub(crate) fn supports_frontier(&self) -> Result<bool> {
        let version: u32 = self.connect()?.pragma_query_value(None, "user_version", |r| r.get(0))?;
        Ok(version >= 24)
    }
    pub(crate) fn supports_regional(&self) -> Result<bool> {
        let version: u32 = self
            .connect()?
            .pragma_query_value(None, "user_version", |r| r.get(0))?;
        Ok(version >= 13)
    }
    pub(crate) fn supports_campaign(&self) -> Result<bool> {
        let version: u32 = self
            .connect()?
            .pragma_query_value(None, "user_version", |r| r.get(0))?;
        Ok(version >= 9)
    }
}
pub(super) fn decode_encounter(r: &rusqlite::Row<'_>) -> rusqlite::Result<Encounter> {
    Ok(Encounter {
        owner_id: r.get("owner_id")?,
        spawn_key: r.get("spawn_key")?,
        map: r.get("map")?,
        definition_id: r.get("definition_id")?,
        x: r.get("x")?,
        y: r.get("y")?,
        z: r.get("z")?,
        generation: r.get("generation")?,
        wire_id: r.get("wire_id")?,
        hp: r.get("hp")?,
        max_hp: r.get("max_hp")?,
        state: r.get("state")?,
        respawn_due_epoch_ms: r.get("respawn_due_epoch_ms")?,
        revision: r.get("revision")?,
        config_revision: r.get("config_revision")?,
    })
}
fn decode_corpse(r: &rusqlite::Row<'_>) -> rusqlite::Result<Corpse> {
    Ok(Corpse {
        wire_id: r.get("wire_id")?,
        owner_id: r.get("owner_id")?,
        spawn_key: r.get("spawn_key")?,
        generation: r.get("generation")?,
        map: r.get("map")?,
        definition_id: r.get("definition_id")?,
        x: r.get("x")?,
        y: r.get("y")?,
        z: r.get("z")?,
        loot_wire_id: r.get("loot_wire_id")?,
        visible_until_epoch_ms: r.get("visible_until_epoch_ms")?,
        loot_state: r.get("loot_state")?,
        drop_definition: r.get("drop_definition")?,
        drop_quantity: r.get("drop_quantity")?,
        germ: None,
        hp: 0,
    })
}
fn encounters(db: &Connection, owner: u32, map: &str) -> Result<Vec<Encounter>> {
    Ok(db
        .prepare("SELECT * FROM encounters WHERE owner_id=?1 AND map=?2 ORDER BY spawn_key")?
        .query_map(params![owner, map], decode_encounter)?
        .collect::<rusqlite::Result<_>>()?)
}
fn corpses(db: &Connection, owner: u32, map: &str, now: i64) -> Result<Vec<Corpse>> {
    let mut rows = db.prepare("SELECT c.*,k.loot_state,k.drop_definition,k.drop_quantity FROM corpses c JOIN kill_claims k USING(owner_id,spawn_key,generation) WHERE c.owner_id=?1 AND c.map=?2 AND (k.loot_state='pending' OR c.visible_until_epoch_ms>?3) ORDER BY c.wire_id")?
        .query_map(params![owner,map,now],decode_corpse)?.collect::<rusqlite::Result<Vec<_>>>()?;
    for corpse in &mut rows {
        if corpse.loot_state == "pending" {
            corpse.germ = medicine::loot_germ(db, owner, &corpse.spawn_key, corpse.generation)?;
        }
    }
    Ok(rows)
}
fn nearby(x: u16, y: u16, other_x: u16, other_y: u16) -> bool {
    let dx = i64::from(x) - i64::from(other_x);
    let dy = i64::from(y) - i64::from(other_y);
    dx * dx + dy * dy <= 192 * 192
}
fn check_corpse(db: &Connection, c: &SavedCharacter, id: u32, now: i64) -> Result<Corpse> {
    let corpse = corpses(db, c.actor.id, &c.actor.map, now)?
        .into_iter()
        .find(|r| r.wire_id == id)
        .ok_or(Error("corpse unavailable"))?;
    if c.actor.z.abs_diff(corpse.z) > 32 || !nearby(c.actor.x, c.actor.y, corpse.x, corpse.y) {
        return Err(Error("corpse is too distant"));
    }
    Ok(corpse)
}
fn free_bag_slot(db: &Connection, owner: u32) -> Result<Option<u8>> {
    let used = db
        .prepare("SELECT slot FROM items WHERE owner_id=?1 AND container=0")?
        .query_map([owner], |r| r.get::<_, u8>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok((0..42).find(|slot| !used.contains(slot)))
}
fn finish(tx: rusqlite::Transaction<'_>, owner: u32) -> Result<SavedCharacter> {
    let c = load(&tx, owner)?.ok_or(Error("missing character"))?;
    tx.commit()?;
    Ok(c)
}

impl Store {
    pub fn launch_fireball(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        generation: i64,
    ) -> Result<(SavedCharacter, Fireball)> {
        self.launch_fireball_at(owner, revision, target_id, generation, None)
    }
    pub(crate) fn launch_fireball_at(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        generation: i64,
        live: Option<&Encounter>,
    ) -> Result<(SavedCharacter, Fireball)> {
        self.launch_attack_spell_at(owner,revision,target_id,generation,live,rules::FIREBALL_ABILITY)
    }
    pub(crate) fn launch_attack_spell_at(
        &self,owner:u32,revision:i64,target_id:u32,generation:i64,
        live:Option<&Encounter>,ability:u32,
    )->Result<(SavedCharacter,Fireball)> {
        let (knowledge,minimum,maximum,_)=rules::fireball_spec(ability)?;
        let (level,mp)=rules::attack_spell_requirements(ability)?;
        let mut db = self.connect()?;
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
        let xp = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[knowledge as usize];
        if ability==rules::ICE_ARROW_ABILITY && !tactics::ability_enabled(&tx,ability)? {return Err(Error("ice schema not enabled"));}
        if rules::level_for_experience(xp, rules::attack_spell_cap(knowledge,c.actor.appearance[10])?)? < level {
            return Err(Error(if knowledge==rules::PASHAT_SPELL_ID {"Pashat knowledge insufficient"} else {"Atshu knowledge insufficient"}));
        }
        rules::advance_attack_spell(xp,c.actor.appearance[10],knowledge)?;
        if c.actor.mp < mp {
            return Err(Error(if ability==rules::ICE_ARROW_ABILITY {"Ice Arrow MP insufficient"} else {"fireball MP insufficient"}));
        }
        // Rejection sampling avoids modulo bias; the roll never comes from wire.
        let roll = loop {
            let mut raw = [0u8; 1];
            getrandom::fill(&mut raw).map_err(|_| Error("spell entropy unavailable"))?;
            let width=maximum-minimum+1;
            if u16::from(raw[0]) < 256/width*width {
                break u16::from(raw[0]) % width;
            }
        };
        tx.execute(
            "UPDATE characters SET mp=mp-?1 WHERE id=?2",
            params![mp, owner],
        )?;
        bump(&tx, owner)?;
        let permit = Fireball {
            database: self.path.clone(),
            owner,
            source: [c.actor.x, c.actor.y, c.actor.z],
            target,
            damage: minimum + roll,
            ability,
            knowledge,
        };
        Ok((finish(tx, owner)?, permit))
    }
    pub fn impact_fireball(
        &self,
        owner: u32,
        revision: i64,
        spell: Fireball,
        now: i64,
    ) -> Result<AttackResult> {
        self.impact_fireball_at(owner, revision, spell, now, None)
    }
    pub(crate) fn impact_fireball_at(
        &self,
        owner: u32,
        revision: i64,
        spell: Fireball,
        now: i64,
        live: Option<&Encounter>,
    ) -> Result<AttackResult> {
        if spell.database != self.path || spell.owner != owner {
            return Err(Error("fireball owner changed"));
        }
        self.resolve_hit(
            owner,
            revision,
            spell.target.wire_id,
            spell.target.revision,
            now,
            Some(RangedHit::Spell(spell)),
            live,
        )
    }
    pub fn load_encounters(&self, owner: u32, map: &str) -> Result<Vec<Encounter>> {
        encounters(&self.connect()?, owner, map)
    }
    pub fn load_corpses(&self, owner: u32, map: &str, now: i64) -> Result<Vec<Corpse>> {
        corpses(&self.connect()?, owner, map, now)
    }
    pub fn ensure_encounters(&self, owner: u32, map: &str) -> Result<Vec<Encounter>> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let exists: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM characters WHERE id=?1)",
            [owner],
            |r| r.get(0),
        )?;
        if !exists {
            return Err(Error("missing character"));
        }
        if map == "OLD" {
            let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
            if version < 9 {
                return Err(Error("dungeon campaign migration required"));
            }
        }
        if regional_map(map) {
            let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
            if version < 13 {
                return Err(Error("regional hunting migration required"));
            }
        }
        if frontier_map(map) {
            let version: u32 = tx.pragma_query_value(None, "user_version", |r| r.get(0))?;
            if version < 24 { return Err(Error("frontier hunting migration required")); }
        }
        let infected = ailments::combat_enabled(&tx)?;
        let casters = tactics::ability_enabled(&tx,rules::CONFUSION_ABILITY)?;
        let allowed = |s: &&Spawn| s.map == map && (infected || !matches!(s.definition,167|169)) && (casters || s.definition!=193);
        if matches!(map, "L12" | "OLD") || regional_map(map) || frontier_map(map) {
            let existing = tx
                .prepare(
                    "SELECT * FROM encounters WHERE owner_id=?1 AND (map=?2 OR spawn_key LIKE ?3)",
                )?
                .query_map(params![owner, map, format!("{map}/%")], decode_encounter)?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            if !existing.is_empty()
                && (existing.len() != SPAWNS.iter().filter(allowed).count()
                    && !(infected && existing.len()==SPAWNS.iter().filter(|s|s.map==map && !matches!(s.definition,167|169|193)).count()
                        && existing.iter().all(|row|!matches!(row.definition_id,167|169|193)))
                    && !(casters && existing.len()==SPAWNS.iter().filter(|s|s.map==map && s.definition!=193).count()
                        && existing.iter().all(|row|row.definition_id!=193))
                    || existing.iter().any(|r| {
                        !SPAWNS.iter().filter(allowed).any(|s| {
                            r.spawn_key == s.key
                                && r.map == s.map
                                && r.definition_id == s.definition
                                && [r.x, r.y] == s.xy
                                && r.z == 0
                                && r.max_hp == s.hp
                                && r.config_revision == 1
                        })
                    }))
            {
                return Err(Error(if map == "L12" {
                    "unsupported L12 hunting placement"
                } else if map == "OLD" {
                    "unsupported OLD hunting placement"
                } else {
                    "unsupported regional hunting placement"
                }));
            }
        }
        for s in SPAWNS.iter().filter(allowed) {
            let exists: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM encounters WHERE owner_id=?1 AND spawn_key=?2)",
                params![owner, s.key],
                |r| r.get(0),
            )?;
            if exists {
                continue;
            }
            let id = allocate(&tx)?;
            tx.execute("INSERT INTO encounters(owner_id,spawn_key,map,definition_id,x,y,z,generation,wire_id,hp,max_hp,state,respawn_due_epoch_ms) VALUES(?1,?2,?3,?4,?5,?6,0,1,?7,?8,?8,'alive',NULL)",
                params![owner,s.key,s.map,s.definition,s.xy[0],s.xy[1],id,s.hp])?;
        }
        let result = encounters(&tx, owner, map)?;
        tx.commit()?;
        Ok(result)
    }

    pub fn resolve_attack(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        target_revision: i64,
        now: i64,
    ) -> Result<AttackResult> {
        self.resolve_hit(owner, revision, target_id, target_revision, now, None, None)
    }
    pub(crate) fn resolve_attack_at(
        &self,
        owner: u32,
        revision: i64,
        live: &Encounter,
        now: i64,
    ) -> Result<AttackResult> {
        self.resolve_hit(
            owner,
            revision,
            live.wire_id,
            live.revision,
            now,
            None,
            Some(live),
        )
    }
    /// Current client melee: no weapon grows MartialArt; old clients use the
    /// unchanged wrapper below. The same transaction commits damage and growth.
    pub(crate) fn resolve_attack_progress(
        &self, owner: u32, revision: i64, target: &Encounter,
        now: i64, dynamic: bool,
    ) -> Result<AttackResult> {
        self.resolve_hit_progress(owner, revision, target.wire_id, target.revision,
            now, None, if dynamic { Some(target) } else { None }, true)
    }
    #[allow(clippy::too_many_arguments)]
    fn resolve_hit(
        &self, owner: u32, revision: i64, target_id: u32, target_revision: i64,
        now: i64, spell: Option<RangedHit>, live: Option<&Encounter>,
    ) -> Result<AttackResult> {
        self.resolve_hit_progress(owner, revision, target_id, target_revision, now, spell, live, false)
    }
    #[allow(clippy::too_many_arguments)]
    fn resolve_hit_progress(
        &self,
        owner: u32,
        revision: i64,
        target_id: u32,
        target_revision: i64,
        now: i64,
        spell: Option<RangedHit>,
        live: Option<&Encounter>,
        martial: bool,
    ) -> Result<AttackResult> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let target = tx
            .query_row(
                "SELECT * FROM encounters WHERE owner_id=?1 AND wire_id=?2",
                params![owner, target_id],
                decode_encounter,
            )
            .optional()?
            .ok_or(Error("target not owned"))?;
        let target = live_target(target, live)?;
        let policy = crate::creatures::combat(target.definition_id)
            .ok_or(Error("unsupported combat creature"))?;
        let valid = if let Some(spell) = &spell {
            target.generation == spell.target().generation
                && target.map == spell.target().map
                && target.state == "alive"
                && target.hp > 0
                && target.map == c.actor.map
                && c.actor.hp > 0
        } else {
            target.revision == target_revision
                && target.state == "alive"
                && c.actor.hp > 0
                && target.map == c.actor.map
                && nearby(c.actor.x, c.actor.y, target.x, target.y)
        };
        if !valid {
            return Err(Error("combat target changed or too distant"));
        }
        let direct = matches!(spell, Some(RangedHit::Explosion { .. }));
        if direct {
            if !fireball_target(&c, &target) {
                return Err(Error("combat target changed or too distant"));
            }
            let xp =
                c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?[rules::ATSHU_ID as usize];
            if rules::level_for_experience(xp, rules::atshu_cap(c.actor.appearance[10])?)?
                < rules::EXPLOSION_LEVEL
            {
                return Err(Error("Atshu knowledge insufficient"));
            }
            if c.actor.mp < rules::EXPLOSION_MP {
                return Err(Error("Explosion MP insufficient"));
            }
        }
        let points = c.actor.base_points.ok_or(Error("missing base progress"))?;
        let knowledge = c.actor.knowledge_xp.ok_or(Error("missing knowledge"))?;
        let strength = c.effective_strength(now);
        let items = c.actor.items.as_ref().ok_or(Error("missing inventory"))?;
        let weapon = items.iter().find(|i| {
            crate::equipment::weapon(i.definition_id).is_some() && i.container == 1 && i.slot == 16
        });
        let armed = spell.is_none() && weapon.is_some();
        if spell.is_none()
            && weapon.is_some_and(|i| crate::equipment::ammunition(i.definition_id).is_some())
        {
            return Err(Error("bow requires projectile"));
        }
        let (new_points, mp) = if let Some(shot) = &spell {
            let race = c.actor.appearance[10];
            let skill = shot.knowledge();
            let bow = skill == rules::BOW_ID;
            let cap = if bow {
                rules::melee_cap(race, skill)?
            } else {
                rules::attack_spell_cap(skill,race)?
            };
            let old_xp = knowledge[skill as usize];
            let new_xp = if bow {
                rules::advance_melee(old_xp, race, skill)?
            } else {
                rules::advance_attack_spell(old_xp,race,skill)?
            };
            let new_points = if rules::level_for_experience(new_xp, cap)?
                > rules::level_for_experience(old_xp, cap)?
            {
                if bow {
                    rules::grow_melee_once(points, skill)?
                } else {
                    rules::grow_attack_spell_once(points,skill)?
                }
            } else {
                points
            };
            if new_xp != old_xp {
                tx.execute("UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=?3",params![new_xp,owner,skill])?;
            }
            if new_points != points {
                tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5",params![new_points[0],new_points[1],new_points[2],new_points[3],owner])?;
            }
            (
                new_points,
                (c.actor.mp - if direct { rules::EXPLOSION_MP } else { 0 })
                    .min(rules::maximum_mp(new_points, race)?),
            )
        } else if armed || martial {
            let race = c.actor.appearance[10];
            let spec = weapon.and_then(|w| crate::equipment::weapon(w.definition_id));
            let skill = spec.map_or(rules::MARTIAL_ID, |w| w.knowledge);
            let cap = rules::melee_cap(race, skill)?;
            let old_xp = knowledge[skill as usize];
            let new_xp = rules::advance_melee(old_xp, race, skill)?;
            if let (Some(spec), Some(item)) = (spec, weapon) {
                if strength < spec.strength || rules::level_for_experience(old_xp, cap)? < spec.level {
                    return Err(Error(crate::equipment::requirement_error(item.definition_id)));
                }
            }
            let new_points = if rules::level_for_experience(new_xp, cap)?
                > rules::level_for_experience(old_xp, cap)?
            {
                rules::grow_melee_once(points, skill)?
            } else {
                points
            };
            if new_xp != old_xp {
                tx.execute("UPDATE knowledge_progress SET experience=?1 WHERE owner_id=?2 AND knowledge_id=?3",params![new_xp,owner,skill])?;
            }
            if new_points != points {
                tx.execute("UPDATE base_stat_progress SET str_points=?1,dex_points=?2,int_points=?3,sta_points=?4 WHERE owner_id=?5",params![new_points[0],new_points[1],new_points[2],new_points[3],owner])?;
            }
            (
                new_points,
                c.actor.mp.min(rules::maximum_mp(new_points, race)?),
            )
        } else {
            (points, c.actor.mp)
        };
        let damage = spell.as_ref().map_or_else(
            // Local restoration damage policy; not the original server formula.
            || c.physical_damage(crate::equipment::damage(strength, weapon.map(|i| i.definition_id)), now),
            |s| s.damage(),
        );
        let damage = if spell.is_none() {
            nutrition::melee_damage(&tx, &c, damage)?
        } else {
            damage
        };
        let target_hp = target.hp.saturating_sub(damage);
        let maximum = c.maximum_hp_after_growth(new_points)?;
        let counter_damage = if live.is_some()
            || spell.is_some()
                && (!nearby(c.actor.x, c.actor.y, target.x, target.y)
                    || c.actor.z.abs_diff(target.z) > 32)
        {
            0
        } else if target.definition_id==193 {
            policy.damage.saturating_sub(tactics::spell_reduction(&tx,owner,&target,now)?).max(1)
        } else {
            policy.damage.saturating_sub(tactics::attack_reduction(&tx,owner,&target,now)?)
                .saturating_sub(protection(&tx,&c,now)?).max(1)
        };
        let hp = if target_hp == 0 {
            i32::from(c.actor.hp)
        } else {
            i32::from(c.actor.hp) - i32::from(counter_damage)
        };
        let collapsed = hp <= 0;
        let hp = if collapsed {
            (maximum / 2).max(1)
        } else {
            (hp as u16).min(maximum)
        };
        let due = if target_hp == 0 {
            policy
                .respawn_ms
                .map(|delay| {
                    now.checked_add(delay)
                        .ok_or(Error("respawn timestamp overflow"))
                })
                .transpose()?
        } else {
            None
        };
        let changed=tx.execute("UPDATE encounters SET hp=?1,state=?2,respawn_due_epoch_ms=?3,revision=revision+1 WHERE owner_id=?4 AND spawn_key=?5 AND revision=?6",
            params![target_hp,if target_hp>0 {"alive"} else if due.is_some() {"cooldown"} else {"defeated"},due,owner,target.spawn_key,target.revision])?;
        if changed != 1 {
            return Err(Error("combat target changed"));
        }
        if target_hp == 0 {
            if tactics::enabled(&tx)? {
                tx.execute(
                    "DELETE FROM target_effects WHERE owner_id=?1 AND spawn_key=?2",
                    params![owner, target.spawn_key],
                )?;
            }
            let drop = policy.drop;
            tx.execute("INSERT INTO kill_claims(owner_id,spawn_key,generation,defeated_wire_id,claimed_at_epoch_ms,experience_delta,drop_definition,drop_quantity,loot_state) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9)",
                params![owner,target.spawn_key,target.generation,target_id,now,policy.experience,drop,u8::from(drop.is_some()),if drop.is_some() {"pending"} else {"none"}])?;
            medicine::seed_loot(&tx, owner, &target.spawn_key, target.generation, drop)?;
        }
        if target_hp>0 && matches!(&spell,Some(RangedHit::Spell(s)) if s.ability==rules::ICE_ARROW_ABILITY) {
            tactics::ice_impact(&tx,owner,&target,now)?;
        }
        let (map, x, y, z, battle) = if collapsed {
            ("K07", 4208, 3696, 0, 0)
        } else {
            (
                c.actor.map.as_str(),
                c.actor.x,
                c.actor.y,
                c.actor.z,
                c.actor.battle_mode,
            )
        };
        tx.execute("UPDATE characters SET hp=?1,map=?2,x=?3,y=?4,z=?5,battle_mode=?6,experience=experience+?7,kills=kills+?8,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?9",
            params![hp,map,x,y,z,battle,if target_hp==0 {policy.experience} else {0},u8::from(target_hp==0),owner])?;
        if target_hp == 0 {
            let loot = if policy.drop.is_some() {
                Some(allocate(&tx)?)
            } else {
                None
            };
            let visible = now
                .checked_add(30000)
                .ok_or(Error("corpse timestamp overflow"))?;
            tx.execute("INSERT INTO corpses(wire_id,owner_id,spawn_key,generation,map,definition_id,x,y,z,loot_wire_id,visible_until_epoch_ms) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)",
                params![target_id,owner,target.spawn_key,target.generation,target.map,target.definition_id,target.x,target.y,target.z,loot,visible])?;
        }
        if mp != c.actor.mp {
            tx.execute(
                "UPDATE characters SET mp=?1 WHERE id=?2",
                params![mp, owner],
            )?;
        }
        if collapsed || target_hp > 0 && counter_damage > 0 {
            ailments::impact(&tx,owner,target.definition_id,collapsed,now)?;
        }
        nutrition::clamp(&tx, owner)?;
        let updated = tx.query_row(
            "SELECT * FROM encounters WHERE owner_id=?1 AND spawn_key=?2",
            params![owner, target.spawn_key],
            decode_encounter,
        )?;
        // Return the committed HP/generation with the actual session position.
        let mut updated: Encounter = updated;
        if live.is_some() {
            updated.x = target.x;
            updated.y = target.y;
            updated.z = target.z;
        }
        Ok((
            finish(tx, owner)?,
            AttackTarget {
                encounter: updated,
                prior_hp: target.hp,
                counter_damage: if target_hp == 0 { 0 } else { counter_damage },
            },
            damage,
            None,
            collapsed,
        ))
    }

    /// A consumed AI windup authorizes one hit, rechecked against committed
    /// player position in the same transaction. No hit is queued in the DB.
    pub(crate) fn monster_strike(
        &self,
        owner: u32,
        revision: i64,
        live: &Encounter,
        now: i64,
    ) -> Result<(SavedCharacter, u16, bool)> {
        self.monster_impact(owner, revision, live, None, now)
    }
    pub(crate) fn monster_arrow_hit(
        &self,
        owner: u32,
        revision: i64,
        live: &Encounter,
        aim: [u16; 3],
        now: i64,
    ) -> Result<(SavedCharacter, u16, bool)> {
        self.monster_impact(owner, revision, live, Some(aim), now)
    }
    pub(crate) fn monster_spell_hit(&self,owner:u32,revision:i64,live:&Encounter,point:[u16;3],now:i64)->Result<(SavedCharacter,u16,bool)> {
        if live.definition_id!=193 { return Err(Error("unsupported caster")); }
        self.monster_impact(owner,revision,live,Some(point),now)
    }
    fn monster_impact(
        &self,
        owner: u32,
        revision: i64,
        live: &Encounter,
        aim: Option<[u16; 3]>,
        now: i64,
    ) -> Result<(SavedCharacter, u16, bool)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, owner, revision)?;
        let stored = tx
            .query_row(
                "SELECT * FROM encounters WHERE owner_id=?1 AND wire_id=?2",
                params![owner, live.wire_id],
                decode_encounter,
            )
            .optional()?
            .ok_or(Error("target not owned"))?;
        let target = live_target(stored, Some(live))?;
        let point = aim.unwrap_or([target.x, target.y, target.z]);
        let radius = if aim.is_some() { 24 } else { 64 };
        let dx = i64::from(c.actor.x) - i64::from(point[0]);
        let dy = i64::from(c.actor.y) - i64::from(point[1]);
        if target.state != "alive"
            || target.hp == 0
            || c.actor.hp == 0
            || target.map != c.actor.map
            || c.actor.z.abs_diff(point[2]) > 32
            || dx * dx + dy * dy > radius * radius
            || aim.is_some() && !matches!(target.definition_id,162|193)
        {
            return Err(Error("monster strike no longer in range"));
        }
        let policy = crate::creatures::combat(target.definition_id)
            .ok_or(Error("unsupported combat creature"))?;
        let damage = if target.definition_id==193 {
            policy.damage.saturating_sub(tactics::spell_reduction(&tx,owner,&target,now)?).max(1)
        } else {
            policy.damage.saturating_sub(tactics::attack_reduction(&tx,owner,&target,now)?)
                .saturating_sub(protection(&tx,&c,now)?).max(1)
        };
        let collapsed = c.actor.hp <= damage;
        let hp = if collapsed {
            (c.maximum_hp() / 2).max(1)
        } else {
            c.actor.hp - damage
        };
        let (map, x, y, z, battle) = if collapsed {
            ("K07", 4208, 3696, 0, 0)
        } else {
            (
                c.actor.map.as_str(),
                c.actor.x,
                c.actor.y,
                c.actor.z,
                c.actor.battle_mode,
            )
        };
        tx.execute(
            "UPDATE characters SET hp=?1,map=?2,x=?3,y=?4,z=?5,battle_mode=?6 WHERE id=?7",
            params![hp, map, x, y, z, battle, owner],
        )?;
        ailments::impact(&tx,owner,target.definition_id,collapsed,now)?;
        bump(&tx, owner)?;
        Ok((finish(tx, owner)?, damage, collapsed))
    }

    pub fn respawn_encounter(
        &self,
        owner: u32,
        key: &str,
        generation: i64,
        due: i64,
        now: i64,
    ) -> Result<Encounter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let target = tx
            .query_row(
                "SELECT * FROM encounters WHERE owner_id=?1 AND spawn_key=?2",
                params![owner, key],
                decode_encounter,
            )
            .optional()?
            .ok_or(Error("missing encounter"))?;
        if target.state != "cooldown"
            || target.generation != generation
            || target.respawn_due_epoch_ms != Some(due)
            || now < due
        {
            return Err(Error("respawn state changed"));
        }
        let id = allocate(&tx)?;
        let next = target
            .generation
            .checked_add(1)
            .ok_or(Error("encounter generation overflow"))?;
        tx.execute("UPDATE encounters SET generation=?1,wire_id=?2,hp=max_hp,state='alive',respawn_due_epoch_ms=NULL,revision=revision+1 WHERE owner_id=?3 AND spawn_key=?4",params![next,id,owner,key])?;
        let result = tx.query_row(
            "SELECT * FROM encounters WHERE owner_id=?1 AND spawn_key=?2",
            params![owner, key],
            decode_encounter,
        )?;
        tx.commit()?;
        Ok(result)
    }

    pub fn inspect_corpse(&self, owner: u32, revision: i64, id: u32, now: i64) -> Result<Corpse> {
        let mut db = self.connect()?;
        let tx = db.transaction()?;
        let c = check_revision(&tx, owner, revision)?;
        check_corpse(&tx, &c, id, now)
    }
    pub fn take_corpse_item(&self, r: &LootRequest) -> Result<SavedCharacter> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let c = check_revision(&tx, r.owner, r.revision)?;
        let corpse = check_corpse(&tx, &c, r.corpse_id, r.epoch_ms)?;
        let item = corpse.item().ok_or(Error("corpse already looted"))?;
        if item.item.wire_id != r.wire_id {
            return Err(Error("corpse item changed"));
        }
        let slot = match (r.destination, r.slot) {
            (0, 0) => free_bag_slot(&tx, r.owner)?.ok_or(Error("bag is full"))?,
            (2, slot) if slot < 21 => {
                let occupied:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM items WHERE owner_id=?1 AND container=2 AND slot=?2)",params![r.owner,slot],|r|r.get(0))?;
                if occupied {
                    return Err(Error("quick slot occupied"));
                }
                slot
            }
            _ => return Err(Error("invalid corpse destination")),
        };
        let origin = format!("kill:{}:{}", corpse.spawn_key, corpse.generation);
        tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,?4,?5,?6,0,?7)",params![r.wire_id,r.owner,item.item.definition_id,item.item.quantity,r.destination,slot,origin])?;
        medicine::transfer_loot(
            &tx,
            r.owner,
            &corpse.spawn_key,
            corpse.generation,
            r.wire_id,
        )?;
        if tx.execute("UPDATE kill_claims SET loot_state='materialized',item_wire_id=?1 WHERE owner_id=?2 AND spawn_key=?3 AND generation=?4 AND loot_state='pending'",params![r.wire_id,r.owner,corpse.spawn_key,corpse.generation])?!=1 { return Err(Error("loot claim changed")); }
        let visible = r
            .epoch_ms
            .checked_add(30000)
            .ok_or(Error("corpse timestamp overflow"))?;
        tx.execute(
            "UPDATE corpses SET visible_until_epoch_ms=?1 WHERE wire_id=?2",
            params![visible, r.corpse_id],
        )?;
        bump(&tx, r.owner)?;
        finish(tx, r.owner)
    }

    pub fn materialize_pending_loot(
        &self,
        owner: u32,
        revision: i64,
        max_items: u32,
    ) -> Result<(SavedCharacter, Vec<Item>)> {
        let mut db = self.connect()?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        check_revision(&tx, owner, revision)?;
        let claims=tx.prepare("SELECT spawn_key,generation,drop_definition,drop_quantity FROM kill_claims WHERE owner_id=?1 AND loot_state='pending' AND NOT EXISTS(SELECT 1 FROM corpses c WHERE c.owner_id=kill_claims.owner_id AND c.spawn_key=kill_claims.spawn_key AND c.generation=kill_claims.generation) ORDER BY claimed_at_epoch_ms,spawn_key,generation LIMIT ?2")?
            .query_map(params![owner,max_items],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,u16>(2)?,r.get::<_,u16>(3)?)))?.collect::<rusqlite::Result<Vec<_>>>()?;
        let mut grants = Vec::new();
        for (key, generation, definition, quantity) in claims {
            if !crate::creatures::is_loot(definition) || quantity != 1 {
                return Err(Error("unsupported pending loot"));
            }
            let Some(slot) = free_bag_slot(&tx, owner)? else {
                break;
            };
            let id = allocate(&tx)?;
            let origin = format!("kill:{key}:{generation}");
            tx.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?1,?2,?3,?4,0,?5,0,?6)",params![id,owner,definition,quantity,slot,origin])?;
            let germ = medicine::transfer_loot(&tx, owner, &key, generation, id)?;
            if tx.execute("UPDATE kill_claims SET loot_state='materialized',item_wire_id=?1 WHERE owner_id=?2 AND spawn_key=?3 AND generation=?4 AND loot_state='pending'",params![id,owner,key,generation])?!=1 { return Err(Error("loot claim changed")); }
            grants.push(Item {
                wire_id: id,
                definition_id: definition,
                quantity,
                container: 0,
                slot,
                color: 0,
                germ,
            });
        }
        if !grants.is_empty() {
            bump(&tx, owner)?;
        }
        Ok((finish(tx, owner)?, grants))
    }
}
