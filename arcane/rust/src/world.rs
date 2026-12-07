//! Original mode-3/full and mode-4/live object layouts. No game assets run here.
use crate::{
    Error, Result,
    rules::CAT_ABILITY,
    wire::{self, Archive},
};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, sync::LazyLock};

pub const UNASSIGNED_ID: u32 = 0x7fff_ffff;
pub fn equipment_slot(definition: u16) -> Result<u8> {
    if crate::equipment::weapon(definition).is_some() {
        return Ok(16);
    }
    if let Some(armor) = crate::equipment::armor(definition) {
        return Ok(armor.slot);
    }
    ITEMS
        .get(&definition.to_string())
        .map(|d| d.slot)
        .ok_or(Error("unsupported equipment definition"))
}
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
pub struct Item {
    pub wire_id: u32,
    pub definition_id: u16,
    pub quantity: u16,
    pub container: u8,
    pub slot: u8,
    #[serde(default)]
    pub color: u8,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub germ: Option<u16>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Effect {
    pub ability_id: u32,
    pub state: String,
}
/// Schema12 nutrition. Earlier stores leave it absent for wire compatibility.
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Nutrition {
    pub pp: u16,
    pub food_poisoned: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub typhoid: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub poisoned: bool,
}
impl Nutrition {
    pub fn disease(&self)->Option<u32> {
        if self.typhoid {Some(493)} else if self.food_poisoned {Some(492)} else {None}
    }
    pub fn ailments(&self)->Vec<u32> {
        self.disease().into_iter().chain(self.poisoned.then_some(509)).collect()
    }
}
#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Character {
    #[serde(default)]
    pub id: u32,
    #[serde(default)]
    pub slot: u8,
    pub object_id: u32,
    pub appearance: [u8; 13],
    pub name: String,
    pub map: String,
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub hp: u16,
    pub battle_mode: u8,
    #[serde(default = "default_mp")]
    pub mp: u16,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub nutrition: Option<Nutrition>,
    #[serde(default)]
    pub npc: bool,
    #[serde(default)]
    pub creature: Option<u16>,
    #[serde(default)]
    pub base_points: Option<[u32; 4]>,
    #[serde(default)]
    pub knowledge_xp: Option<[u32; 21]>,
    #[serde(default)]
    pub items: Option<Vec<Item>>,
    #[serde(default)]
    pub active_effects: Vec<Effect>,
    #[serde(default)]
    pub map_container: u8,
    #[serde(default)]
    pub map_slot: u8,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub bank: bool,
}
fn default_mp() -> u16 {
    100
}
#[derive(Deserialize)]
struct Field {
    offset: u32,
    size: usize,
    string: bool,
}
#[derive(Deserialize)]
struct ItemDefinition {
    slot: u8,
    fields: Vec<Field>,
}
static PLAYER: LazyLock<Vec<Field>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../data/player-mode3-schema.json"))
        .expect("embedded player layout")
});
static NPC: LazyLock<Vec<Field>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../data/npc-mode3-schema.json"))
        .expect("embedded NPC layout")
});
static ITEMS: LazyLock<BTreeMap<String, ItemDefinition>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../data/starter-items.json"))
        .expect("embedded item layout")
});
static STATS: LazyLock<Vec<[u32; 2]>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../data/stat-table.json")).expect("embedded stat table")
});

fn number(out: &mut Vec<u8>, value: u32, size: usize) -> Result<()> {
    if !matches!(size, 1 | 2 | 4) || (size < 4 && value >= 1u32 << (size * 8)) {
        return Err(Error("value outside native field range"));
    }
    out.extend_from_slice(&value.to_le_bytes()[..size]);
    Ok(())
}
pub fn equipment_item_body(item: &Item, preview: bool) -> Result<Vec<u8>> {
    // Native create/move/full-reload checks cover each ordinary one-handed sword.
    let layout = if crate::equipment::weapon(item.definition_id).is_some() {
        50
    } else if crate::equipment::armor(item.definition_id).is_some() {
        113
    } else {
        item.definition_id
    };
    let definition = ITEMS
        .get(&layout.to_string())
        .ok_or(Error("unsupported appearance item"))?;
    if item.quantity != 1 || item.germ.is_some() {
        return Err(Error("unsupported appearance quantity"));
    }
    let mut out = Vec::new();
    for field in &definition.fields {
        if field.string {
            out.extend(wire::cstring("")?);
            continue;
        }
        let value = match field.offset {
            0x48 => {
                if preview {
                    UNASSIGNED_ID
                } else {
                    item.wire_id
                }
            }
            0x22 => item.definition_id.into(),
            0x9c => item.quantity.into(),
            0x9e => item.color.into(),
            0xa6 | 0xa8
                if crate::equipment::movable(item.definition_id)
                    && !crate::equipment::starter_clothing(item.definition_id) =>
            {
                0xffff
            }
            0xa4 if crate::equipment::weapon(item.definition_id).is_some() => 1,
            0xa0 if crate::equipment::weapon(item.definition_id).is_some() => 0xffff,
            _ => 0,
        };
        number(&mut out, value, field.size)?;
    }
    Ok(out)
}
pub fn starter_equipment(character: &Character, preview: bool) -> Result<Vec<u8>> {
    let generated;
    let items = if let Some(items) = &character.items {
        items
    } else {
        let a = &character.appearance;
        let base = character
            .id
            .checked_mul(32)
            .and_then(|n| n.checked_add(2_000_000))
            .ok_or(Error("item ID overflow"))?;
        generated = [
            (105, a[11]),
            (106, a[12]),
            (108, 0),
            (614 + u16::from(a[5]), a[6]),
        ]
        .into_iter()
        .enumerate()
        .map(|(i, (definition_id, color))| {
            let definition = ITEMS
                .get(&definition_id.to_string())
                .ok_or(Error("unsupported appearance item"))?;
            Ok(Item {
                wire_id: base
                    .checked_add(i as u32)
                    .ok_or(Error("item ID overflow"))?,
                definition_id,
                quantity: 1,
                container: 1,
                slot: definition.slot,
                color,
                germ: None,
            })
        })
        .collect::<Result<Vec<_>>>()?;
        &generated
    };
    let mut slots = BTreeMap::new();
    for item in items.iter().filter(|i| i.container == 1) {
        if item.slot != equipment_slot(item.definition_id)?
            || item.slot >= 18
            || slots.contains_key(&item.slot)
        {
            return Err(Error("invalid or duplicate equipment slot"));
        }
        slots.insert(item.slot, equipment_item_body(item, preview)?);
    }
    let mut out = vec![18];
    for slot in 0..18 {
        if let Some(body) = slots.get(&slot) {
            out.push(1);
            out.extend(body);
        } else {
            out.push(0);
        }
    }
    Ok(out)
}
pub fn map_inventory(character: &Character, container: u8) -> Result<Vec<u8>> {
    let count = match container {
        0 => 42,
        2 => 21,
        3 if character.bank => 42,
        _ => return Err(Error("invalid inventory container")),
    };
    let generated;
    let items = if let Some(items) = &character.items {
        items
    } else {
        let valid = match character.map_container {
            0 => character.map_slot < 42,
            2 => character.map_slot < 21,
            _ => false,
        };
        if !valid {
            return Err(Error("invalid saved map location"));
        }
        let wire_id = character
            .id
            .checked_mul(32)
            .and_then(|n| n.checked_add(2_000_004))
            .ok_or(Error("item ID overflow"))?;
        generated = vec![Item {
            wire_id,
            definition_id: 803,
            quantity: 1,
            container: character.map_container,
            slot: character.map_slot,
            color: 0,
            germ: None,
        }];
        &generated
    };
    let mut slots = BTreeMap::new();
    for item in items.iter().filter(|i| i.container == container) {
        let equipment = crate::equipment::movable(item.definition_id);
        if item.slot >= count
            || item
                .germ
                .is_some_and(|g| item.definition_id != 135 || !(491..=499).contains(&g))
            || slots.contains_key(&item.slot)
            || !(crate::rules::is_potion(item.definition_id) || matches!(item.definition_id, 70 | 71 | 803 | 174 | 175 | 192 | 473 | 482 | 485 | 486)
                || equipment
                || crate::creatures::is_loot(item.definition_id))
            || item.quantity == 0
            || item.quantity > crate::rules::stack_limit(item.definition_id)
            || (equipment && !matches!(container,0|3))
        {
            return Err(Error("invalid saved inventory item"));
        }
        let body = if equipment {
            equipment_item_body(item, false)?
        } else {
            let mut body = item.wire_id.to_le_bytes().to_vec();
            body.extend(item.definition_id.to_le_bytes());
            body.extend(item.quantity.to_le_bytes());
            body.extend([0; 6]);
            if item.definition_id == 135 {
                body.extend(item.germ.unwrap_or(0xffff).to_le_bytes());
            }
            // Portal items append three words and an empty CString (original46db writer).
            if crate::rules::return_orb(item.definition_id).is_some() {body.extend([0;7]);}
            else {body.extend([0; 4]);}
            body
        };
        slots.insert(item.slot, body);
    }
    let mut out = vec![count];
    for slot in 0..count {
        if let Some(body) = slots.get(&slot) {
            out.push(1);
            out.extend(body);
        } else {
            out.push(0);
        }
    }
    Ok(out)
}
fn player_values(c: &Character) -> Result<BTreeMap<u32, u32>> {
    if c.nutrition
        .as_ref()
        .is_some_and(|n| c.npc || n.pp > i16::MAX as u16 || (n.food_poisoned && n.typhoid))
    {
        return Err(Error("invalid player nutrition"));
    }
    let a = &c.appearance;
    let creature = c.creature.unwrap_or(220 + u16::from(a[4]));
    let style = if c.npc {
        crate::creatures::profile(creature).map_or(0, |p| u32::from(p.motion_style))
    } else {
        0
    };
    let mut values = BTreeMap::from([
        (0x20, creature.into()),
        (0x22, (if c.npc && c.hp == 0 { 170 } else { 30 }) + style),
        (
            0x24,
            if c.npc && c.hp == 0 {
                crate::creatures::profile(creature).map_or(0, |p| u32::from(p.corpse_frame))
            } else {
                0
            },
        ),
        (4, c.x.into()),
        (8, c.y.into()),
        (12, c.z.into()),
        (0x48, c.object_id),
        (0x66, c.hp.into()),
        (0x6a, 0),
        (0x3d0d, c.npc as u32),
        (0x3fa0, c.battle_mode.into()),
        (0x4018, a[4].into()),
        (0x4019, a[10].into()),
        (0x401a, a[7].into()),
        (0x4548, a[8].into()),
        (0x4549, a[9].into()),
        (
            0x44fc,
            c.nutrition.as_ref().map_or(100, |n| u32::from(n.pp)),
        ),
        (0x4500, c.mp.into()),
        (
            0x4504,
            c.nutrition.as_ref().map_or(0, |n| u32::from(n.disease().is_some())*64 + u32::from(n.poisoned)),
        ),
        (0x4534, 100),
        (0x45a0, creature.into()),
        (0x4554, 0xffff),
        (0x4558, 0xffff),
        (0x455c, 0xffff),
    ]);
    let points = if let Some(points) = c.base_points {
        points
    } else {
        let mut points = [0; 4];
        for i in 0..4 {
            points[i] = STATS.get(a[i] as usize).ok_or(Error("invalid base stat"))?[1];
        }
        points
    };
    for (offset, point) in [0x4524, 0x4528, 0x452c, 0x4530].into_iter().zip(points) {
        values.insert(offset, (point as f32).to_bits());
    }
    for (i, xp) in c
        .knowledge_xp
        .unwrap_or([STATS[1][0]; 21])
        .into_iter()
        .enumerate()
    {
        values.insert(0x4674 + i as u32 * 4, xp);
    }
    Ok(values)
}
pub fn serialize_player(c: &Character, preview: bool) -> Result<Vec<u8>> {
    let mut values = player_values(c)?;
    if preview {
        values.insert(0x48, UNASSIGNED_ID);
        values.insert(0x4504, 0);
    }
    let mut out = Vec::new();
    for field in if c.npc { &*NPC } else { &*PLAYER } {
        match field.offset {
            0x40cc | 0x429c if !c.npc => {
                if preview {
                    out.push(0);
                } else {
                    out.extend(map_inventory(
                        c,
                        if field.offset == 0x40cc { 0 } else { 2 },
                    )?);
                }
            }
            0x41b4 => out.extend(starter_equipment(c, preview)?),
            0x4384 if !c.npc && c.bank && !preview => out.extend(map_inventory(c,3)?),
            0x49d0 => {
                let effects = if preview { &[][..] } else { &c.active_effects };
                if effects.len() > 11
                    || effects.iter().any(|e| {
                        (if c.npc {
                            crate::rules::targeted_tactic(e.ability_id).is_none()
                        } else {
                            crate::rules::support_duration_ms(e.ability_id).is_err()
                        }) || e.state != "ACTIVE"
                    })
                    || effects.iter().enumerate().any(|(i, e)| {
                        effects[..i]
                            .iter()
                            .any(|other| other.ability_id == e.ability_id)
                    })
                {
                    return Err(Error("unsupported full actor effect"));
                }
                let ailments = if preview {vec![]} else {c.nutrition.as_ref().map_or_else(Vec::new, |n|n.ailments())};
                out.extend((effects.len() as u32 + ailments.len() as u32).to_le_bytes());
                for effect in effects {
                    out.extend(effect.ability_id.to_le_bytes());
                    out.extend([0; 4]);
                }
                for ailment in ailments {
                    out.extend(ailment.to_le_bytes());
                    out.extend([0; 4]);
                }
            }
            _ if field.string => out.extend(wire::cstring(match field.offset {
                0x98 => &c.name,
                0x9c => &c.map,
                _ => "",
            })?),
            _ => number(
                &mut out,
                *values.get(&field.offset).unwrap_or(&0),
                field.size,
            )?,
        }
    }
    Ok(out)
}
pub fn serialize_live_creature(c: &Character) -> Result<Vec<u8>> {
    if !c.npc || c.creature.and_then(crate::creatures::profile).is_none() {
        return Err(Error("unsupported live creature"));
    }
    let values = player_values(c)?;
    let layout = [
        (0x20, 2),
        (0x22, 2),
        (0x24, 1),
        (4, 2),
        (8, 2),
        (12, 2),
        (0x48, 4),
        (0x6a, 1),
        (0x66, 2),
        (0x9c, 0),
        (0x98, 0),
        (0x4018, 1),
        (0x4019, 1),
        (0x3d0d, 1),
        (0x3fa0, 1),
        (0x3f78, 1),
        (0x66, 2),
        (0x4530, 4),
        (0x49e8, 1),
        (0x45a0, 2),
        (0x4534, 2),
        (0x3ffd, 1),
        (0x4a14, 4),
        (0x4a10, 1),
        (0x3ffc, 1),
        (0x49a8, 4),
        (0x48c8, 1),
        (0x48c9, 1),
        (0x49d0, 4),
    ];
    let mut out = Vec::new();
    for (offset, size) in layout {
        if size == 0 {
            out.extend(wire::cstring(if offset == 0x98 {
                &c.name
            } else {
                &c.map
            })?);
        } else {
            number(&mut out, *values.get(&offset).unwrap_or(&0), size)?;
        }
    }
    Ok(out)
}
pub fn character_list(characters: &[Character]) -> Result<Vec<u8>> {
    let mut slots = BTreeMap::new();
    for c in characters {
        if c.slot >= 5 || slots.insert(c.slot, c).is_some() {
            return Err(Error("invalid character slots"));
        }
    }
    let mut out = 0x1201u32.to_le_bytes().to_vec();
    out.extend(5u16.to_le_bytes());
    out.extend([1; 5]);
    for slot in 0..5 {
        let character = slots.get(&slot);
        out.extend(u32::from(character.is_some()).to_le_bytes());
        if let Some(c) = character {
            out.extend([0; 2]);
            out.extend(serialize_player(c, true)?);
        }
    }
    out.push(0);
    wire::frame(b'#', &out)
}
pub fn event(object_id: u32, kind: u8, payload: &[u8]) -> Vec<u8> {
    let mut out = object_id.to_le_bytes().to_vec();
    out.push(kind);
    out.extend(payload);
    out
}
pub fn batch(player_id: u32, events: &[Vec<u8>], entering: bool) -> Result<Vec<u8>> {
    let count = u16::try_from(events.len()).map_err(|_| Error("too many events"))?;
    let mut out = (if entering { 0x1204u32 } else { 0x1203u32 })
        .to_le_bytes()
        .to_vec();
    out.extend(player_id.to_le_bytes());
    out.extend(count.to_le_bytes());
    for event in events {
        out.extend(event);
    }
    wire::frame(b'#', &out)
}
pub fn spawn(character: &Character, live: bool) -> Result<Vec<u8>> {
    let mut body = vec![6, 0];
    body.extend(if live {
        serialize_live_creature(character)?
    } else {
        serialize_player(character, false)?
    });
    body.push(0);
    Ok(event(character.object_id, 2, &body))
}
pub fn position(c: &Character) -> Vec<u8> {
    let mut body = c.x.to_le_bytes().to_vec();
    body.extend(c.y.to_le_bytes());
    body.extend(c.z.to_le_bytes());
    body.push(c.battle_mode);
    event(c.object_id, 7, &body)
}
pub fn live_item_add(player_id: u32, item: &Item) -> Result<Vec<u8>> {
    if !(crate::rules::is_potion(item.definition_id) || matches!(item.definition_id, 70 | 71 | 174 | 175 | 192 | 473 | 482 | 485 | 486)
        || crate::equipment::movable(item.definition_id)
        || crate::creatures::is_loot(item.definition_id))
        || item.container != 0
        || item.quantity == 0
        || item.quantity > crate::rules::stack_limit(item.definition_id)
    {
        return Err(Error("unsupported live item grant"));
    }
    let body: Vec<u8> = [
        UNASSIGNED_ID,
        item.wire_id,
        item.definition_id.into(),
        item.quantity.into(),
        player_id,
        item.color.into(),
    ]
    .into_iter()
    .flat_map(u32::to_le_bytes)
    .collect();
    Ok(event(player_id, 0x21, &body))
}
pub fn open_map(player_id: u32) -> Result<Vec<u8>> {
    batch(player_id, &[event(player_id, 0x3e, &[])], false)
}
pub fn health(object_id: u32, hp: i16) -> Vec<u8> {
    let mut body = vec![0x23];
    body.extend(hp.to_le_bytes());
    event(object_id, 0x19, &body)
}
pub fn mana(object_id: u32, mp: i16) -> Vec<u8> {
    let mut body = vec![0x24];
    body.extend(mp.to_le_bytes());
    event(object_id, 0x19, &body)
}
pub fn physical_power(object_id: u32, pp: u16) -> Result<Vec<u8>> {
    if !(1..UNASSIGNED_ID).contains(&object_id) || pp > i16::MAX as u16 {
        return Err(Error("invalid PP resource update"));
    }
    let mut body = vec![37];
    body.extend(pp.to_le_bytes());
    Ok(event(object_id, 0x19, &body))
}
/// Native modifier492 represents infection2/BODY_COND_INFECTED64, not poison1.
pub fn food_poison_effect(object_id: u32, kind: u8) -> Result<Vec<u8>> {
    if !(1..UNASSIGNED_ID).contains(&object_id) || !matches!(kind, 0x1c | 0x1d) {
        return Err(Error("invalid food poisoning effect"));
    }
    let mut body = crate::rules::FOOD_POISON_GERM.to_le_bytes().to_vec();
    body.extend(object_id.to_le_bytes());
    Ok(event(object_id, kind, &body))
}
/// Original event28 changes CItem+a0 in place. The enclosing object is the
/// owner actor; the payload selects its item. None is the native clean value-1.
/// Callers must validate ownership and commit the saved change before sending.
pub fn item_infection(owner: u32, item: u32, germ: Option<u16>) -> Result<Vec<u8>> {
    if !(1..UNASSIGNED_ID).contains(&owner) || !(1..UNASSIGNED_ID).contains(&item) {
        return Err(Error("invalid infection update identity"));
    }
    if germ.is_some_and(|g| !(491..=499).contains(&g)) {
        return Err(Error("unsupported infection definition"));
    }
    let mut body = item.to_le_bytes().to_vec();
    body.extend(3u16.to_le_bytes());
    body.extend(germ.map_or(-1, i32::from).to_le_bytes());
    body.push(0); // Empty native CString; no text parameter for item property3.
    Ok(event(owner, 0x28, &body))
}
/// The native reader assigns prior HP before subtracting the clamped damage.
pub fn combat_hit(
    target: &Character,
    attacker: u32,
    prior_hp: u16,
    damage: u16,
    react: bool,
) -> Vec<u8> {
    let mut body = attacker.to_le_bytes().to_vec();
    for value in [target.x, target.y, target.z, prior_hp, damage.min(prior_hp)] {
        body.extend(value.to_le_bytes());
    }
    body.extend([0, 0, 0, u8::from(react)]);
    event(target.object_id, 0x0b, &body)
}
pub fn combat_death(target: &Character, killer: u32) -> Vec<u8> {
    let mut body: Vec<u8> = [target.x, target.y, target.z]
        .into_iter()
        .flat_map(u16::to_le_bytes)
        .collect();
    body.extend(killer.to_le_bytes());
    body.push(0);
    event(target.object_id, 0x0c, &body)
}
/// Remote no-path attack. Never replay the owning player's action as a creature.
pub fn creature_attack(actor: &Character, target: u32) -> Result<Vec<u8>> {
    if !actor.npc || actor.creature.and_then(crate::creatures::profile).is_none() {
        return Err(Error("unsupported remote attack actor"));
    }
    let mut body = actor.x.to_le_bytes().to_vec();
    body.extend(actor.y.to_le_bytes());
    body.extend([0, 0x19, 1, b'O', 1, 5, b'Y']);
    body.extend(target.to_le_bytes());
    body.extend([0x19, 0, 0x19]);
    Ok(event(actor.object_id, 0x14, &body))
}
/// Native remote action9. The caller owns collision checks and movement timing;
/// serializing a path does not establish that its endpoint has been reached.
/// An empty path clears translation but preserves the current animation. Use
/// `creature_stop` when returning to an idle pose.
pub fn creature_move(actor: &Character, path: &[(u16, u16)], extent: [u16; 2]) -> Result<Vec<u8>> {
    let inside = |(x, y): (u16, u16)| x < extent[0] && y < extent[1];
    if !actor.npc
        || actor.creature.and_then(crate::creatures::profile).is_none()
        || actor.hp == 0
        || actor.z != 0
        || path.len() > 50
        || !inside((actor.x, actor.y))
        || path.iter().any(|p| !inside(*p))
    {
        return Err(Error("invalid remote creature path"));
    }
    let mut body = actor.x.to_le_bytes().to_vec();
    body.extend(actor.y.to_le_bytes());
    body.extend([0, 0x19, 9, b'O', 0x19, path.len() as u8, 0x19]);
    for (x, y) in path {
        body.extend(x.to_le_bytes());
        body.extend(y.to_le_bytes());
    }
    Ok(event(actor.object_id, 0x14, &body))
}
/// Clear a remote actor's path, then restore its committed position/idle pose.
/// Event7 alone leaves the old path active; a current-point path can first finish
/// its old segment. Both events must be sent in this order in the same batch.
pub fn creature_stop(actor: &Character, extent: [u16; 2]) -> Result<Vec<Vec<u8>>> {
    let cancel = creature_move(actor, &[], extent)?;
    let mut stopped = actor.clone();
    stopped.battle_mode = 0;
    Ok(vec![cancel, position(&stopped)])
}
pub fn movement_speed_delta(object_id: u32, delta: i16) -> Result<Vec<u8>> {
    if !(-18..=18).contains(&delta) {
        return Err(Error("invalid local movement speed delta"));
    }
    let mut body = vec![0x3e];
    body.extend(delta.to_le_bytes());
    body.extend([0; 2]);
    Ok(event(object_id, 0x1a, &body))
}
pub fn experience(object_id: u32, index: u8, xp: u32) -> Vec<u8> {
    let mut body = vec![index];
    body.extend(xp.to_le_bytes());
    event(object_id, 0x59, &body)
}
pub fn soul_experience(object_id: u32, xp: u32) -> Vec<u8> {
    experience(object_id, 14, xp)
}
pub fn sword_experience(object_id: u32, xp: u32) -> Vec<u8> {
    experience(object_id, 18, xp)
}
pub fn atshu_experience(object_id: u32, xp: u32) -> Vec<u8> {
    experience(object_id, 3, xp)
}
pub fn medicine_experience(object_id: u32, xp: u32) -> Vec<u8> {
    experience(object_id, crate::rules::MEDICINE_ID, xp)
}
/// Original event24 body: effect, recipient, caster, targetXYZ, startXYZ,
/// unknown0, ability, unknown0, unknown0, factory-extra0. D-A-045/046.
pub fn fireball_effect(caster: &Character, target: &Character) -> Result<Vec<u8>> {
    attack_spell_effect(caster,target,crate::rules::FIREBALL_ABILITY)
}
pub fn attack_spell_effect(caster:&Character,target:&Character,ability:u32)->Result<Vec<u8>> {
    targeted_spell_effect(caster,target,crate::rules::fireball_spec(ability)?.3,ability)
}
pub fn attack_spell_control(session:u32,owner:u32,token:u32,target:u32,op:u8,ability:u32)->Result<Vec<u8>> {
    crate::rules::fireball_spec(ability)?;
    if ability==crate::rules::FIREBALL_ABILITY {return projectile_control(session,owner,token,target,op);}
    if session==0 || !matches!(op,1..=3) || owner==target
        || [owner,token,target].iter().any(|v|*v==0 || *v>=i32::MAX as u32) {
        return Err(Error("invalid projectile control"));
    }
    let mut body=b"PFX5".to_vec();
    body.extend(5u16.to_le_bytes());body.extend([op,0]);
    for v in [session,owner,token,owner,target,ability,0] {body.extend(v.to_le_bytes());}
    wire::frame(b'#',&body)
}
pub fn explosion_effect(caster: &Character, target: &Character) -> Result<Vec<u8>> {
    targeted_spell_effect(caster, target, 146, crate::rules::EXPLOSION_ABILITY)
}
pub fn self_buff_effect(caster: &Character, ability: u32) -> Result<Vec<u8>> {
    targeted_spell_effect(
        caster,
        caster,
        crate::rules::self_buff(ability)?.effect,
        ability,
    )
}
pub fn detect_enemy_effect(caster: &Character) -> Result<Vec<u8>> {
    targeted_spell_effect(caster, caster, 141, crate::rules::DETECT_ENEMY_ABILITY)
}
pub fn power_armor_effect(caster: &Character) -> Result<Vec<u8>> {
    targeted_spell_effect(caster, caster, 152, crate::rules::POWER_ARMOR_ABILITY)
}
pub fn leglock_effect(caster: &Character, target: &Character) -> Result<Vec<u8>> {
    targeted_spell_effect(caster, target, 76, crate::rules::LEGLOCK_ABILITY)
}
pub fn tactic_effect(caster: &Character, target: &Character, ability: u32) -> Result<Vec<u8>> {
    let spec =
        crate::rules::targeted_tactic(ability).ok_or(Error("unsupported targeted tactic"))?;
    targeted_spell_effect(caster, target, spec.effect, ability)
}
pub fn monster_spell_effect(caster:&Character,target:&Character)->Result<Vec<u8>> {
    if !caster.npc || caster.creature!=Some(193) || target.npc || caster.hp==0 || target.hp==0 { return Err(Error("invalid monster spell actors")); }
    targeted_spell_effect(caster,target,93,1052)
}
fn targeted_spell_effect(
    caster: &Character,
    target: &Character,
    effect: u32,
    ability: u32,
) -> Result<Vec<u8>> {
    if (caster.object_id == target.object_id
        && !matches!(
            ability,
            crate::rules::POWER_ARMOR_ABILITY
                | crate::rules::POWER_BLADE_ABILITY
                | crate::rules::DETECT_ENEMY_ABILITY
                | crate::rules::DAYLIGHT_ABILITY
                | crate::rules::BAT_ABILITY
                | crate::rules::TROT_ABILITY
                | crate::rules::HORSE_ABILITY
        ))
        || caster.map != target.map
    {
        return Err(Error("invalid fireball effect actors"));
    }
    let mut body = Vec::with_capacity(44);
    for value in [effect, target.object_id, caster.object_id] {
        body.extend(value.to_le_bytes());
    }
    for value in [target.x, target.y, target.z, caster.x, caster.y, caster.z] {
        let signed: i16 = value
            .try_into()
            .map_err(|_| Error("effect coordinate overflow"))?;
        body.extend(signed.to_le_bytes());
    }
    for value in [0, ability, 0, 0, 0] {
        body.extend(value.to_le_bytes());
    }
    Ok(event(caster.object_id, 0x18, &body))
}
/// Original SFO_ARROW=1, inherent archer weapon28. Coordinates are captured at
/// launch: the native arrow does not follow the target's later movement.
pub fn arrow_effect(source: &Character, target: &Character) -> Result<Vec<u8>> {
    if !source.npc
        || source.creature != Some(162)
        || target.npc
        || source.object_id == target.object_id
        || source.map != target.map
        || source.hp == 0
        || target.hp == 0
        || [source.object_id, target.object_id]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid arrow effect actors"));
    }
    let mut body = Vec::with_capacity(44);
    for value in [1u32, target.object_id, source.object_id] {
        body.extend(value.to_le_bytes());
    }
    for value in [target.x, target.y, target.z, source.x, source.y, source.z] {
        let signed: i16 = value
            .try_into()
            .map_err(|_| Error("effect coordinate overflow"))?;
        body.extend(signed.to_le_bytes());
    }
    for value in [0u32, 28, 0, 0, 0] {
        body.extend(value.to_le_bytes());
    }
    Ok(event(source.object_id, 24, &body))
}
/// Restoration-only NPC-to-owner identity; PFX1 retains its separate tokens.
pub fn arrow_control(session:u32,owner:u32,token:u32,source:u32,op:u8)->Result<Vec<u8>> {
    npc_projectile_control(session,owner,token,source,op,b"PFX2",2,28)
}
pub fn caster_control(session:u32,owner:u32,token:u32,source:u32,op:u8)->Result<Vec<u8>> {
    npc_projectile_control(session,owner,token,source,op,b"PFX4",4,1052)
}
fn npc_projectile_control(session:u32,owner:u32,token:u32,source:u32,op:u8,magic:&[u8;4],version:u16,ability:u32)->Result<Vec<u8>> {
    if session == 0
        || !matches!(op, 1..=3)
        || owner == source
        || [owner, token, source]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid arrow control"));
    }
    let mut body = magic.to_vec();
    body.extend(version.to_le_bytes());
    body.extend([op, 0]);
    for value in [session, owner, token, source, owner, ability, 0] {
        body.extend(value.to_le_bytes());
    }
    wire::frame(b'#', &body)
}
/// Original owner-to-creature SFO_ARROW/SFO_BOLT; authority stays on the server.
pub fn bow_effect(source: &Character, target: &Character, weapon: u16) -> Result<Vec<u8>> {
    let ammo = crate::equipment::ammunition(weapon).ok_or(Error("invalid bow weapon"))?;
    if source.npc
        || !target.npc
        || source.object_id == target.object_id
        || source.map != target.map
        || source.hp == 0
        || target.hp == 0
        || [source.object_id, target.object_id]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid bow effect actors"));
    }
    let mut body = Vec::with_capacity(44);
    for v in [
        if ammo == 70 { 1u32 } else { 2 },
        target.object_id,
        source.object_id,
    ] {
        body.extend(v.to_le_bytes());
    }
    for v in [target.x, target.y, target.z, source.x, source.y, source.z] {
        let value: i16 = v
            .try_into()
            .map_err(|_| Error("effect coordinate overflow"))?;
        body.extend(value.to_le_bytes());
    }
    for v in [0u32, weapon.into(), 0, 0, 0] {
        body.extend(v.to_le_bytes());
    }
    Ok(event(source.object_id, 0x18, &body))
}
pub fn bow_control(
    session: u32,
    owner: u32,
    token: u32,
    target: u32,
    weapon: u16,
    op: u8,
) -> Result<Vec<u8>> {
    if session == 0
        || !matches!(op, 1..=3)
        || owner == target
        || crate::equipment::ammunition(weapon).is_none()
        || [owner, token, target]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid bow control"));
    }
    let mut body = b"PFX3".to_vec();
    body.extend(3u16.to_le_bytes());
    body.extend([op, 0]);
    for v in [session, owner, token, owner, target, weapon.into(), 0] {
        body.extend(v.to_le_bytes());
    }
    wire::frame(b'#', &body)
}
/// Restoration-only PFX1: arm before the native effect, cancel on rejection,
/// retire after a committed hit. Only fingerprinted clients receive this.
pub fn projectile_control(
    session: u32,
    owner: u32,
    token: u32,
    target: u32,
    op: u8,
) -> Result<Vec<u8>> {
    if session == 0
        || !matches!(op, 1..=3)
        || owner == target
        || [owner, token, target]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid projectile control"));
    }
    let mut body = b"PFX1".to_vec();
    body.extend(1u16.to_le_bytes());
    body.extend([op, 0]);
    for value in [
        session,
        owner,
        token,
        target,
        crate::rules::FIREBALL_ABILITY,
        0,
    ] {
        body.extend(value.to_le_bytes());
    }
    wire::frame(b'#', &body)
}
pub fn cat_effect(object_id: u32, kind: u8) -> Result<Vec<u8>> {
    soul_effect(object_id, kind, CAT_ABILITY)
}
pub fn soul_effect(object_id: u32, kind: u8, ability: u32) -> Result<Vec<u8>> {
    crate::rules::soul_spell(ability)?;
    ability_effect(object_id, kind, ability)
}
pub fn ailment_effect(object_id:u32, kind:u8, definition:u32)->Result<Vec<u8>> {
    if !matches!(kind,0x1c|0x1d) || !matches!(definition,492|493|509) {return Err(Error("invalid ailment effect"));}
    Ok(event(object_id,kind,&[definition.to_le_bytes(),object_id.to_le_bytes()].concat()))
}
pub fn ability_effect(object_id: u32, kind: u8, ability: u32) -> Result<Vec<u8>> {
    crate::rules::support_duration_ms(ability)?;
    if !matches!(kind, 0x1c | 0x1d) {
        return Err(Error("invalid persistent effect event"));
    }
    let mut body = ability.to_le_bytes().to_vec();
    body.extend(object_id.to_le_bytes());
    Ok(event(object_id, kind, &body))
}
pub fn leglock_status(target: u32, caster: u32, kind: u8) -> Result<Vec<u8>> {
    tactic_status(target, caster, crate::rules::LEGLOCK_ABILITY, kind)
}
pub fn tactic_status(target: u32, caster: u32, ability: u32, kind: u8) -> Result<Vec<u8>> {
    if !matches!(kind, 0x1c | 0x1d)
        || crate::rules::targeted_tactic(ability).is_none()
        || target == caster
        || [target, caster]
            .iter()
            .any(|v| *v == 0 || *v >= i32::MAX as u32)
    {
        return Err(Error("invalid targeted effect event"));
    }
    let mut body = ability.to_le_bytes().to_vec();
    body.extend(caster.to_le_bytes());
    Ok(event(target, kind, &body))
}
pub fn message(player_id: u32, text: &str) -> Result<Vec<u8>> {
    batch(
        player_id,
        &[event(player_id, 0x3c, &wire::cstring(text)?)],
        false,
    )
}
pub fn map_change(c: &Character, direction: u8) -> Result<Vec<u8>> {
    if direction > 3 {
        return Err(Error("invalid entry direction"));
    }
    let mut out = 0x21fu32.to_le_bytes().to_vec();
    out.push(0);
    out.extend(wire::cstring(&c.map)?);
    out.push(direction);
    for value in [c.x, c.y, c.z] {
        out.extend(i32::from(value).to_le_bytes());
    }
    out.extend([0; 4]);
    wire::frame(b'#', &out)
}
#[derive(Debug, Serialize)]
pub struct Creation {
    pub slot: u8,
    pub name: String,
    pub appearance: [u8; 13],
}
pub fn parse_creation(payload: &[u8]) -> Result<Creation> {
    let mut r = Archive::new(payload);
    if r.dword()? != 0x21a || r.byte()? != 0 {
        return Err(Error("unsupported creation format"));
    }
    let slot = r.byte()?;
    r.cstring_bytes()?;
    r.read(4)?;
    let name = r.cstring()?;
    let appearance = r.read(13)?.try_into().unwrap();
    r.finish()?;
    Ok(Creation {
        slot,
        name,
        appearance,
    })
}
pub fn parse_position(payload: &[u8], extent: [u16; 2]) -> Result<(u16, u16, u16, u8)> {
    if payload.len() != 12 || payload[4] != 0 {
        return Err(Error("invalid position packet"));
    }
    let mut r = Archive::new(&payload[5..]);
    let (x, y, z, mode) = (r.word()?, r.word()?, r.word()?, r.byte()?);
    if x >= extent[0] || y >= extent[1] || z > 8192 || mode > 31 {
        return Err(Error("position outside local field"));
    }
    Ok((x, y, z, mode))
}
#[derive(Debug, Serialize)]
pub enum Argument {
    Object(u32),
    Position(u16, u16),
    Short(u16),
    Empty(u8),
}
#[derive(Debug, Serialize)]
pub struct Action {
    pub x: u16,
    pub y: u16,
    pub motion_mode: u8,
    pub kind: u8,
    pub args: Vec<Argument>,
    pub path: Vec<(u16, u16)>,
    pub body: Vec<u8>,
}
pub fn parse_action(payload: &[u8], extent: [u16; 2]) -> Result<Action> {
    let body = payload.get(4..).ok_or(Error("truncated action"))?;
    let mut r = Archive::new(body);
    let (x, y, motion_mode) = (r.word()?, r.word()?, r.byte()?);
    if r.byte()? != 0x19 {
        return Err(Error("invalid action sentinel"));
    }
    let kind = r.byte()?;
    if r.byte()? != b'O' {
        return Err(Error("invalid action format"));
    }
    let mut args = Vec::new();
    if kind != 9 {
        let count = r.byte()?;
        if count > 5 {
            return Err(Error("too many action arguments"));
        }
        for _ in 0..count {
            let kind = r.byte()?;
            if r.byte()? != b'Y' {
                return Err(Error("invalid argument sentinel"));
            }
            args.push(match kind {
                5 => Argument::Object(r.dword()?),
                6 => Argument::Position(r.word()?, r.word()?),
                7 => Argument::Short(r.word()?),
                0 | 255 => Argument::Empty(kind),
                _ => return Err(Error("unsupported action argument")),
            });
        }
    }
    if r.byte()? != 0x19 {
        return Err(Error("invalid path sentinel"));
    }
    let count = r.byte()?;
    if count > 50 {
        return Err(Error("path too long"));
    }
    if r.byte()? != 0x19 {
        return Err(Error("invalid path sentinel"));
    }
    let path = (0..count)
        .map(|_| Ok((r.word()?, r.word()?)))
        .collect::<Result<Vec<_>>>()?;
    r.finish()?;
    let inside = |(x, y): (u16, u16)| x < extent[0] && y < extent[1];
    if kind > 32
        || motion_mode > 31
        || !inside((x, y))
        || path.iter().any(|p| !inside(*p))
        || args
            .iter()
            .any(|a| matches!(a, Argument::Position(x, y) if !inside((*x, *y))))
    {
        return Err(Error("invalid local action"));
    }
    Ok(Action {
        x,
        y,
        motion_mode,
        kind,
        args,
        path,
        body: body.to_vec(),
    })
}
