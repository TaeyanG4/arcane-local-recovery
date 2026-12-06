//! Native growth equations; +10 Sword XP is an explicit local policy.
use crate::{Error, Result};
use serde::Deserialize;
use std::sync::LazyLock;

pub const CAT_ABILITY: u32 = 1270;
pub const WOLF_ABILITY: u32 = 1272;
/// Original requirements/costs; the 30-second lifetime and XP10 are local policy.
pub fn soul_spell(ability: u32) -> Result<(u8, u16)> {
    match ability {
        CAT_ABILITY => Ok((1, 15)),
        WOLF_ABILITY => Ok((21, 35)),
        _ => Err(Error("unsupported Soul ability")),
    }
}
pub const SOUL_ID: u8 = 14;
pub const SWORD_ID: u8 = 18;
pub const AXE_ID: u8 = 4;
pub const MEDICINE_ID: u8 = 11;
pub const DETECT_INFECTION_ABILITY: u32 = 1200;
pub const DISINFECTION_ABILITY: u32 = 1201;
pub const FIRST_AID_ABILITY: u32 = 1202;
/// Original property.inc requirements, verified against native K selection.
pub fn medicine_requirement(ability: u32) -> Result<u8> {
    match ability {
        DETECT_INFECTION_ABILITY => Ok(1),
        DISINFECTION_ABILITY => Ok(11),
        FIRST_AID_ABILITY => Ok(21),
        _ => Err(Error("unsupported Medicine ability")),
    }
}
pub fn medicine_cap(race: u8) -> Result<u8> {
    cap(race, 3)
}
pub fn grow_medicine_once(points: [u32; 4]) -> Result<[u32; 4]> {
    grow_once(points, [2, 4, 3, 1], 1)
}
/// Reconstruction policies, not a conversion of the original raw time fields.
pub const DETECTION_DURATION_MS: i64 = 60_000;
pub fn support_duration_ms(ability: u32) -> Result<i64> {
    match ability {
        CAT_ABILITY | WOLF_ABILITY => Ok(30_000),
        DETECT_INFECTION_ABILITY => Ok(DETECTION_DURATION_MS),
        _ => Err(Error("unsupported persistent ability")),
    }
}
pub fn medicine_cooldown_ms(ability: u32) -> Result<i64> {
    match ability {
        DETECT_INFECTION_ABILITY | DISINFECTION_ABILITY => Ok(1_000),
        FIRST_AID_ABILITY => Ok(10_000),
        _ => Err(Error("unsupported Medicine ability")),
    }
}
pub fn advance_medicine(experience: u32, race: u8, gain: u32) -> Result<u32> {
    let cap = medicine_cap(race)? as usize;
    let limit = if cap == 50 {
        TABLE[51][0] - 1
    } else {
        TABLE[100][0]
    };
    if experience > limit || gain > 10 {
        return Err(Error("unsupported Medicine experience"));
    }
    Ok(if experience >= TABLE[cap][0] {
        experience
    } else {
        experience.saturating_add(gain).min(TABLE[cap][0])
    })
}
pub const FIREBALL_ABILITY: u32 = 1040;
pub const ATSHU_ID: u8 = 3;
// Local policies based on the preserved definition, not original server rules.
pub const FIREBALL_MP: u16 = 10;
pub const FIREBALL_RANGE: i64 = 384;
pub const FIREBALL_WINDUP: f64 = 0.660;
pub const FIREBALL_INTERVAL: f64 = 1.0;

pub const HEALTH_POTION: u16 = 191;
pub const MAGIC_POTION: u16 = 193;
pub const FOOD_MEDICINE: u16 = 174;
// Restored shop policy: raw item price500 informs a local price of50 gold.
pub const FOOD_MEDICINE_PRICE: u32 = 50;
pub fn stack_limit(definition: u16) -> u16 {
    if is_potion(definition) || definition == FOOD_MEDICINE {
        5
    } else {
        1
    }
}
pub fn is_potion(definition: u16) -> bool {
    matches!(definition, HEALTH_POTION | MAGIC_POTION)
}
/// Local recovery/shop policies, informed by the original item definitions and
/// no-discount native price display. They are not original server formulas.
pub fn potion_price(definition: u16) -> Result<u32> {
    match definition {
        HEALTH_POTION => Ok(25),
        MAGIC_POTION => Ok(35),
        _ => Err(Error("unsupported potion definition")),
    }
}

/// Estimated flight time: recovered acceleration3,5,..15 then16 per update.
/// The 66ms cadence and planar distance are explicit local timing policies.
pub fn fireball_flight_seconds(from: [u16; 3], to: [u16; 3]) -> f64 {
    let dx = i64::from(from[0]) - i64::from(to[0]);
    let dy = i64::from(from[1]) - i64::from(to[1]);
    let distance_squared = dx * dx + dy * dy;
    let mut travelled = 0i64;
    for tick in 1..=8192 {
        travelled += (1 + tick * 2).min(16);
        if travelled * travelled >= distance_squared {
            return tick as f64 * 0.066;
        }
    }
    unreachable!("u16 coordinates fit in8192 flight ticks")
}
pub fn atshu_cap(race: u8) -> Result<u8> {
    cap(race, 5)
}
pub fn advance_atshu(experience: u32, race: u8) -> Result<u32> {
    let cap = atshu_cap(race)? as usize;
    let limit = if cap == 50 {
        TABLE[51][0] - 1
    } else {
        TABLE[100][0]
    };
    if experience > limit {
        return Err(Error("unsupported saved Atshu experience"));
    }
    // Native cap plateaus survive reconnect; successful impact grants local XP1.
    Ok(if experience >= TABLE[cap][0] {
        experience
    } else {
        experience + 1
    })
}
pub fn grow_atshu_once(points: [u32; 4]) -> Result<[u32; 4]> {
    grow_once(points, [3, 0, 5, 0], 2)
}

#[derive(Deserialize)]
struct Row {
    values: Vec<u32>,
}
#[derive(Deserialize)]
struct Evidence {
    experience_table: Vec<Row>,
}
pub static TABLE: LazyLock<Vec<[u32; 2]>> = LazyLock::new(|| {
    let evidence: Evidence =
        serde_json::from_str(include_str!("../../data/knowledge-evidence.json"))
            .expect("embedded knowledge evidence");
    let result: Vec<_> = evidence
        .experience_table
        .iter()
        .map(|r| [r.values[0], r.values[1]])
        .collect();
    assert_eq!(result.len(), 201);
    assert_eq!(result[50][0], 63118);
    assert_eq!(result[100][0], 1022268);
    result
});

pub fn level_for_experience(value: u32, cap: u8) -> Result<u8> {
    if cap > 100 {
        return Err(Error("invalid knowledge cap"));
    }
    Ok(TABLE[..=cap as usize]
        .partition_point(|r| r[0] <= value)
        .saturating_sub(1) as u8)
}
pub fn level_for_points(value: u32) -> u8 {
    TABLE[..=100]
        .partition_point(|r| r[1] <= value)
        .saturating_sub(1) as u8
}
pub fn initial_points(appearance: &[u8]) -> Result<[u32; 4]> {
    if appearance.len() < 4 || appearance[..4].iter().any(|v| !(1..=99).contains(v)) {
        return Err(Error("invalid initial base stats"));
    }
    let mut levels: [u8; 4] = appearance[..4].try_into().unwrap();
    while levels.iter().map(|v| *v as u16).sum::<u16>() > 350 {
        let index = largest(&levels, None);
        levels[index] -= 1;
    }
    Ok(levels.map(|v| TABLE[v as usize][1]))
}
pub fn stat_levels(points: [u32; 4]) -> Result<[u8; 4]> {
    if points.iter().any(|v| *v > 1200) {
        return Err(Error("invalid base progress"));
    }
    Ok(points.map(level_for_points))
}
/// Original4829d0 without DST_MAX_HP effects. Current supported equipment and
/// Soul effects do not modify STA or maximum HP. No native minimum30 floor.
pub fn maximum_hp(stamina: u8, race: u8) -> u16 {
    u16::from(stamina)
        * match race {
            2 => 5,
            4 | 5 => 4,
            8 | 9 => 9,
            _ => 6,
        }
}
pub fn maximum_mp(points: [u32; 4], race: u8) -> Result<u16> {
    let intelligence = stat_levels(points)?[2] as u16;
    if race == 10 {
        return Ok(5);
    }
    Ok(intelligence
        * match race {
            4 => 4,
            5 => 5,
            8 | 9 => 1,
            _ => 3,
        })
}
/// Native482b00 uses current (modified) STR + 3*DEX. The archived FAQ mentions
/// STA, so callers use the executable's contract for this client version.
pub fn maximum_pp(strength: u16, dexterity: u16) -> Result<u16> {
    let value = u32::from(strength) + 3 * u32::from(dexterity);
    if value > i16::MAX as u32 {
        return Err(Error("PP exceeds native resource range"));
    }
    Ok(value as u16)
}
pub const FOOD_POISON_GERM: u32 = 492;
pub fn soul_cap(race: u8) -> Result<u8> {
    cap(race, 6)
}
/// Preserved STR requirements; knowledge levels are checked independently.
pub fn sword_requirement(definition: u16) -> Option<u8> {
    crate::equipment::sword(definition).map(|s| s.strength)
}
pub fn sword_level_requirement(definition: u16) -> Option<u8> {
    crate::equipment::sword(definition).map(|s| s.level)
}

pub fn sword_cap(race: u8) -> Result<u8> {
    cap(race, 3)
}
pub fn melee_cap(race: u8, knowledge: u8) -> Result<u8> {
    match knowledge {
        SWORD_ID => sword_cap(race),
        AXE_ID => cap(race, 6),
        _ => Err(Error("unsupported melee knowledge")),
    }
}
pub fn advance_melee(experience: u32, race: u8, knowledge: u8) -> Result<u32> {
    if knowledge == SWORD_ID {
        return advance_sword(experience, race);
    }
    let cap = melee_cap(race, knowledge)? as usize;
    let limit = if cap == 50 {
        TABLE[51][0] - 1
    } else {
        TABLE[100][0]
    };
    if experience > limit {
        return Err(Error("unsupported saved Axe experience"));
    }
    Ok(if experience >= TABLE[cap][0] {
        experience
    } else {
        (experience + 10).min(TABLE[cap][0])
    })
}
pub fn grow_melee_once(points: [u32; 4], knowledge: u8) -> Result<[u32; 4]> {
    match knowledge {
        SWORD_ID => grow_sword_once(points),
        AXE_ID => grow_once(points, [7, 0, 0, 3], 0),
        _ => Err(Error("unsupported melee knowledge")),
    }
}
fn cap(race: u8, specialist: u8) -> Result<u8> {
    if race > 10 {
        return Err(Error("undefined race"));
    }
    Ok(if race == specialist { 100 } else { 50 })
}
pub fn advance_sword(experience: u32, race: u8) -> Result<u32> {
    let cap = sword_cap(race)? as usize;
    let limit = if cap == 50 {
        TABLE[51][0] - 1
    } else {
        TABLE[100][0]
    };
    if experience > limit {
        return Err(Error("unsupported saved Sword experience"));
    }
    Ok(if experience >= TABLE[cap][0] {
        experience
    } else {
        (experience + 10).min(TABLE[cap][0])
    })
}
pub fn grow_soul_once(points: [u32; 4]) -> Result<[u32; 4]> {
    grow_once(points, [1, 0, 4, 5], 3)
}
pub fn grow_sword_once(points: [u32; 4]) -> Result<[u32; 4]> {
    grow_once(points, [6, 0, 0, 4], 0)
}
fn largest(levels: &[u8; 4], excluded: Option<usize>) -> usize {
    // Native tie order is first index; Iterator::max_by_key picks the last.
    (0..4)
        .filter(|i| Some(*i) != excluded)
        .max_by_key(|i| (levels[*i], 4 - i))
        .unwrap()
}
fn grow_once(mut points: [u32; 4], coefficients: [u32; 4], dominant: usize) -> Result<[u32; 4]> {
    let mut levels = stat_levels(points)?;
    let capped = levels.iter().map(|v| *v as u16).sum::<u16>() >= 350;
    for index in 0..4 {
        if capped && index != dominant {
            continue;
        }
        points[index] = (points[index] + coefficients[index]).min(TABLE[100][1]);
        levels[index] = level_for_points(points[index]).clamp(5, 100);
        points[index] = points[index].max(TABLE[5][1]);
        let mut reduced = [false; 4];
        while levels.iter().map(|v| *v as u16).sum::<u16>() > 350 {
            let other = largest(&levels, Some(index));
            levels[other] = levels[other].saturating_sub(1);
            reduced[other] = true;
        }
        for other in 0..4 {
            if reduced[other] {
                points[other] = TABLE[levels[other] as usize][1];
            }
        }
    }
    Ok(points)
}
