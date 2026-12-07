//! Preserved named placements adopted by v21; not a complete original NPC catalog.
use super::{inventory::allocate, *};

#[derive(Clone, Debug, Serialize)]
pub struct Npc {
    pub owner_id: u32,
    pub npc_key: String,
    pub map: String,
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub definition_id: u16,
    pub display_name: String,
    pub wire_id: u32,
    pub config_revision: u32,
}

struct Placement {
    key: &'static str,
    map: &'static str,
    definition: u16,
    xy: [u16; 2],
    name: &'static str,
    revision: u32,
}
const PLACEMENTS: [Placement; 5] = [
    Placement {
        key: "K07/instructor",
        map: "K07",
        definition: 61,
        xy: [4176, 3696],
        name: "수련 조교",
        revision: 1,
    },
    Placement {
        key: "K07/pharmacist",
        map: "K07",
        definition: 49,
        xy: [2683, 4701],
        name: "켈리",
        revision: 2,
    },
    Placement {
        key: "K07/food",
        map: "K07",
        definition: 71,
        xy: [2956, 1426],
        name: "올가",
        revision: 2,
    },
    Placement {
        key: "K07/general_store",
        map: "K07",
        definition: 61,
        xy: [2683, 4317],
        name: "제임스",
        revision: 2,
    },
    Placement {
        key: "L12/jamie",
        map: "L12",
        definition: 63,
        xy: [3440, 1872],
        name: "제이미",
        revision: 1,
    },
];

// Preserved field name/position anchors; HP/MP stock and prices are local policy.
// Kept separate so the v21 comparison runtime does not create new city content.
const CITY_SUPPLY: [Placement; 3] = [
    Placement {
        key: "M07/karim",
        map: "M07",
        definition: 61,
        xy: [6887, 7031],
        name: "카림",
        revision: 1,
    },
    Placement {
        key: "I09/drugseller",
        map: "I09",
        definition: 61,
        xy: [5360, 7120],
        name: "떠돌이 약장수",
        revision: 1,
    },
    Placement {
        key: "M07/yahya",
        map: "M07",
        definition: 115,
        xy: [6323, 6935],
        name: "야흐야",
        revision: 1,
    },
];

// Exact preserved field/name associations; capacity/fees remain local policy.
const BANKS: [Placement;2] = [
    Placement {key:"K07/chris",map:"K07",definition:61,xy:[1680,2672],name:"크리스",revision:1},
    Placement {key:"I09/farhad",map:"I09",definition:61,xy:[4783,6768],name:"팔하드",revision:1},
];
pub(crate) fn is_banker(key:&str)->bool { BANKS.iter().any(|p|p.key==key) }

pub(crate) fn is_potion_merchant(key: &str) -> bool {
    matches!(
        key,
        "K07/pharmacist" | "L12/jamie" | "M07/karim" | "I09/drugseller"
    )
}

pub(crate) fn valid_placement(npc: &Npc) -> bool {
    PLACEMENTS
        .iter()
        .chain(CITY_SUPPLY.iter()).chain(BANKS.iter())
        .any(|p| matches(npc, p))
}

fn decode(row: &rusqlite::Row<'_>) -> rusqlite::Result<Npc> {
    Ok(Npc {
        owner_id: row.get("owner_id")?,
        npc_key: row.get("npc_key")?,
        map: row.get("map")?,
        x: row.get("x")?,
        y: row.get("y")?,
        z: row.get("z")?,
        definition_id: row.get("definition_id")?,
        display_name: row.get("display_name")?,
        wire_id: row.get("wire_id")?,
        config_revision: row.get("config_revision")?,
    })
}
fn matches(npc: &Npc, placement: &Placement) -> bool {
    npc.npc_key == placement.key
        && npc.map == placement.map
        && npc.definition_id == placement.definition
        && [npc.x, npc.y] == placement.xy
        && npc.z == 0
        && npc.display_name == placement.name
        && npc.config_revision == placement.revision
}

pub(super) fn migration_preflight(db: &Connection) -> Result<Vec<u32>> {
    use std::collections::{BTreeMap, BTreeSet};
    let rows = db.prepare("SELECT * FROM npc_instances WHERE map='K07' OR npc_key LIKE 'K07/%' ORDER BY owner_id,npc_key")?
        .query_map([],decode)?.collect::<rusqlite::Result<Vec<_>>>()?;
    let mut owners: BTreeMap<u32, Vec<Npc>> = BTreeMap::new();
    for row in rows {
        owners.entry(row.owner_id).or_default().push(row);
    }
    let mut legacy = vec![];
    for (owner, mut rows) in owners {
        let version:u32=db.pragma_query_value(None,"user_version",|r|r.get(0))?;
        for n in rows.iter().filter(|n|is_banker(&n.npc_key)) {
            if version<31 || !BANKS.iter().any(|p|matches(n,p)) {
                return Err(Error("invalid bank NPC placement"));
            }
        }
        rows.retain(|n|!is_banker(&n.npc_key));
        let exists: bool = db.query_row(
            "SELECT EXISTS(SELECT 1 FROM characters WHERE id=?1)",
            [owner],
            |r| r.get(0),
        )?;
        if !exists
            || rows
                .iter()
                .any(|n| !(100_000_000..=2_147_483_646).contains(&n.wire_id))
        {
            return Err(Error("invalid NPC migration owner or identity"));
        }
        let old = [
            Placement {
                key: "K07/instructor",
                map: "K07",
                definition: 61,
                xy: [4176, 3696],
                name: "수련 조교",
                revision: 1,
            },
            Placement {
                key: "K07/pharmacist",
                map: "K07",
                definition: 71,
                xy: [4240, 3696],
                name: "켈리",
                revision: 1,
            },
            Placement {
                key: "K07/food",
                map: "K07",
                definition: 71,
                xy: [4208, 3664],
                name: "올가",
                revision: 1,
            },
        ];
        if rows.len() == old.len() && rows.iter().all(|r| old.iter().any(|p| matches(r, p))) {
            legacy.push(owner);
        } else if rows.len() != 4
            || rows
                .iter()
                .any(|r| !PLACEMENTS[..4].iter().any(|p| matches(r, p)))
        {
            return Err(Error(
                "unsupported NPC placement; expected complete legacy or current set",
            ));
        }
    }
    let mut ids = BTreeSet::new();
    for table in ["items", "encounters", "npc_instances"] {
        let exists: bool = db.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?1)",
            [table],
            |r| r.get(0),
        )?;
        if !exists {
            continue;
        }
        let values = db
            .prepare(&format!("SELECT wire_id FROM {table}"))?
            .query_map([], |r| r.get::<_, u32>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        for id in values {
            if !ids.insert(id) {
                return Err(Error("shared object identity collision"));
            }
        }
    }
    let allocator_present: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='item_allocator')",
        [],
        |r| r.get(0),
    )?;
    if allocator_present {
        let allocator: u32 = db.query_row(
            "SELECT next_item_id FROM item_allocator WHERE singleton=1",
            [],
            |r| r.get(0),
        )?;
        if !legacy.is_empty() && !(100_000_000..=2_147_483_646).contains(&allocator) {
            return Err(Error("invalid object allocator"));
        }
    } else if !legacy.is_empty() {
        return Err(Error("missing object allocator"));
    }
    Ok(legacy)
}
pub(super) fn migrate_placements(db: &Connection, owners: &[u32]) -> Result<()> {
    for owner in owners {
        for p in &PLACEMENTS[1..4] {
            if p.key == "K07/general_store" {
                let wire = allocate(db)?;
                db.execute("INSERT INTO npc_instances(owner_id,npc_key,map,x,y,z,definition_id,display_name,wire_id,config_revision) VALUES(?1,?2,?3,?4,?5,0,?6,?7,?8,?9)",params![owner,p.key,p.map,p.xy[0],p.xy[1],p.definition,p.name,wire,p.revision])?;
            } else {
                db.execute("UPDATE npc_instances SET definition_id=?1,x=?2,y=?3,z=0,config_revision=?4 WHERE owner_id=?5 AND npc_key=?6",params![p.definition,p.xy[0],p.xy[1],p.revision,owner,p.key])?;
            }
        }
    }
    Ok(())
}

pub(super) fn check_npc(
    db: &Connection,
    owner: &SavedCharacter,
    key: &str,
    id: u32,
) -> Result<Npc> {
    let npc = db
        .query_row(
            "SELECT * FROM npc_instances WHERE owner_id=?1 AND npc_key=?2 AND wire_id=?3",
            params![owner.actor.id, key, id],
            decode,
        )
        .optional()?
        .ok_or(Error("NPC target changed"))?;
    let expected = PLACEMENTS
        .iter()
        .chain(CITY_SUPPLY.iter()).chain(BANKS.iter())
        .find(|p| p.key == key)
        .ok_or(Error("unsupported NPC"))?;
    let dx = i64::from(owner.actor.x) - i64::from(npc.x);
    let dy = i64::from(owner.actor.y) - i64::from(npc.y);
    if !matches(&npc, expected) || npc.map != owner.actor.map || dx * dx + dy * dy > 192 * 192 {
        return Err(Error("NPC is distant or placement changed"));
    }
    Ok(npc)
}

impl Store {
    pub fn ensure_npcs(&self, owner: u32, map: &str) -> Result<Vec<Npc>> {
        self.ensure_npcs_for(owner, map, false)
    }

    pub fn ensure_city_npcs(&self, owner: u32, map: &str) -> Result<Vec<Npc>> {
        self.ensure_npcs_for(owner, map, true)
    }

    fn ensure_npcs_for(&self, owner: u32, map: &str, city_supply: bool) -> Result<Vec<Npc>> {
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
        if !city_supply && matches!(map, "I09" | "M07") {
            return Ok(vec![]);
        }
        let bank_schema=tx.pragma_query_value(None,"user_version",|r|r.get::<_,u32>(0))?>=31;
        let banks=city_supply && bank_schema;
        let expected: Vec<_> = PLACEMENTS
            .iter()
            .chain(CITY_SUPPLY.iter().filter(|_| city_supply))
            .chain(BANKS.iter().filter(|_|banks))
            .filter(|p| p.map == map)
            .collect();
        if !expected.is_empty() {
            let mut existing = tx
                .prepare(
                    "SELECT * FROM npc_instances WHERE owner_id=?1 AND (map=?2 OR npc_key LIKE ?3)",
                )?
                .query_map(params![owner, map, format!("{map}/%")], decode)?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            // Earlier runtime modes cannot open banks. Keep the saved rows
            // intact while validating and hiding them from their K07 population.
            if bank_schema && !banks {
                if existing.iter().filter(|n|is_banker(&n.npc_key)).any(|n|!valid_placement(n)) {
                    return Err(Error("invalid hidden bank placement"));
                }
                existing.retain(|n|!is_banker(&n.npc_key));
            }
            // The previously accepted M07 population is exactly Karim alone.
            // Append Yahya atomically without changing Karim's identity. Any
            // other partial, custom or mixed population still fails closed.
            let prior_city = city_supply
                && map == "M07"
                && existing.len() == 1
                && existing[0].npc_key == "M07/karim"
                && expected.iter().any(|p| matches(&existing[0], p));
            let prior_bank=banks && matches!(map,"K07"|"I09")
                && existing.len()+1==expected.len()
                && existing.iter().all(|n|!is_banker(&n.npc_key) && expected.iter().any(|p|matches(n,p)));
            if !existing.is_empty()
                && ((existing.len() != expected.len() && !prior_city && !prior_bank)
                    || existing
                        .iter()
                        .any(|n| !expected.iter().any(|p| matches(n, p))))
            {
                // Legacy complete K07 rows require the later verified offline migration.
                // Never repair a partial, custom, or mixed set during world entry.
                return Err(Error(
                    "unsupported NPC placement; offline migration required",
                ));
            }
        }
        for p in expected {
            let exists: bool = tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM npc_instances WHERE owner_id=?1 AND npc_key=?2)",
                params![owner, p.key],
                |r| r.get(0),
            )?;
            if !exists {
                let id = allocate(&tx)?;
                tx.execute("INSERT INTO npc_instances(owner_id,npc_key,map,x,y,z,definition_id,display_name,wire_id,config_revision) VALUES(?1,?2,?3,?4,?5,0,?6,?7,?8,?9)",
                    params![owner,p.key,p.map,p.xy[0],p.xy[1],p.definition,p.name,id,p.revision])?;
            }
        }
        let result = tx
            .prepare("SELECT * FROM npc_instances WHERE owner_id=?1 AND map=?2 ORDER BY npc_key")?
            .query_map(params![owner, map], decode)?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        tx.commit()?;
        Ok(result.into_iter().filter(|n|banks || !is_banker(&n.npc_key)).collect())
    }
}
