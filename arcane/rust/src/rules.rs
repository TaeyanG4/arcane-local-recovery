//! Native growth equations; +10 Sword XP is an explicit local policy.
use crate::{Error, Result};
use serde::Deserialize;
use std::sync::LazyLock;

pub const DAYLIGHT_ABILITY: u32 = 1020;
pub const BAT_ABILITY: u32 = 1271;
pub const TROT_ABILITY: u32 = 1021;
pub const HORSE_ABILITY: u32 = 1273;
pub const ATSHU_SPELL_ID: u8 = 2;
pub const SUPER_ID: u8 = 17;
pub const MEDITATION_ABILITY: u32 = 1332;
pub const POWER_BLADE_ABILITY: u32 = 1049;
pub const POWER_BLADE_BONUS: u16 = 20;
pub struct SelfBuff {
    pub schema: u32,
    pub knowledge: u8,
    pub level: u8,
    pub mp: u16,
    pub xp: u32,
    pub effect: u32,
    pub duration_ms: i64,
}
/// Native requirements, XP columns and effect IDs; lifetimes are local policy.
pub fn self_buff(ability: u32) -> Result<SelfBuff> {
    let (schema, knowledge, level, mp, xp, effect, duration_ms) = match ability {
        // The one-minute lifetime is local policy, not raw450 converted to seconds.
        POWER_BLADE_ABILITY => (29, ATSHU_ID, 61, 60, 1, 153, 30_000),
        MEDITATION_ABILITY => (28, SUPER_ID, 21, 0, 1, 0, 60_000),
        TROT_ABILITY => (23, ATSHU_SPELL_ID, 6, 20, 1, 158, 30_000),
        HORSE_ABILITY => (23, SOUL_ID, 31, 45, 2, 202, 120_000),
        DAYLIGHT_ABILITY => (22, ATSHU_SPELL_ID, 1, 12, 1, 140, 180_000),
        BAT_ABILITY => (22, SOUL_ID, 11, 20, 2, 200, 120_000),
        DETECT_ENEMY_ABILITY => (
            21,
            ATSHU_ID,
            21,
            DETECT_ENEMY_MP,
            1,
            141,
            DETECT_ENEMY_DURATION_MS,
        ),
        POWER_ARMOR_ABILITY => (
            20,
            ATSHU_ID,
            41,
            POWER_ARMOR_MP,
            1,
            152,
            POWER_ARMOR_DURATION_MS,
        ),
        _ => return Err(Error("unsupported self buff")),
    };
    Ok(SelfBuff {
        schema,
        knowledge,
        level,
        mp,
        xp,
        effect,
        duration_ms,
    })
}
pub fn self_buff_cap(knowledge: u8, race: u8) -> Result<u8> {
    match knowledge {
        ATSHU_ID | ATSHU_SPELL_ID => atshu_cap(race),
        SOUL_ID => soul_cap(race),
        SUPER_ID => cap(race, 7),
        _ => Err(Error("unsupported self buff knowledge")),
    }
}
pub fn grow_self_buff_once(points: [u32; 4], knowledge: u8) -> Result<[u32; 4]> {
    match knowledge {
        ATSHU_ID => grow_atshu_once(points),
        ATSHU_SPELL_ID => grow_once(points, [1, 3, 6, 0], 2),
        SOUL_ID => grow_soul_once(points),
        SUPER_ID => grow_once(points, [3, 2, 4, 1], 2),
        _ => Err(Error("unsupported self buff knowledge")),
    }
}
pub fn advance_self_buff(xp: u32, race: u8, spec: &SelfBuff) -> Result<u32> {
    let cap = self_buff_cap(spec.knowledge, race)? as usize;
    let limit = if cap == 50 {
        TABLE[51][0] - 1
    } else {
        TABLE[100][0]
    };
    if xp > limit {
        return Err(Error("unsupported saved self buff experience"));
    }
    Ok(if xp >= TABLE[cap][0] {
        xp
    } else {
        xp.saturating_add(spec.xp).min(TABLE[cap][0])
    })
}
pub const CAT_ABILITY: u32 = 1270;
pub const WOLF_ABILITY: u32 = 1272;
pub const DETECT_ENEMY_ABILITY: u32 = 1044;
pub const DETECT_ENEMY_MP: u16 = 32;
// Local 30-second lifetime; original raw150 has no verified unit conversion.
pub const DETECT_ENEMY_DURATION_MS: i64 = 30_000;
pub const POWER_ARMOR_ABILITY: u32 = 1046;
pub const POWER_ARMOR_MP: u16 = 48;
// Original natural armor +20; duration and damage reduction are local policy.
pub const POWER_ARMOR_DURATION_MS: i64 = 30_000;
pub const POWER_ARMOR_REDUCTION: u16 = 2;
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
pub const BLUNT_ID: u8 = 5;
pub const SPEAR_ID: u8 = 15;
pub const BOW_ID: u8 = 6;
pub const BOW_RANGE: i64 = 384;
pub const BOW_WINDUP: f64 = 0.396;
pub const BOW_INTERVAL: f64 = 1.0;
pub const MEDICINE_ID: u8 = 11;
pub const DETECT_INFECTION_ABILITY: u32 = 1200;
pub const DISINFECTION_ABILITY: u32 = 1201;
pub const FIRST_AID_ABILITY: u32 = 1202;
pub const CURE_DISEASE_ABILITY:u32=1203;
pub const CURE_POISON_ABILITY:u32=1204;
/// Original property.inc requirements, verified against native K selection.
pub fn medicine_requirement(ability: u32) -> Result<u8> {
    match ability {
        DETECT_INFECTION_ABILITY => Ok(1),
        DISINFECTION_ABILITY => Ok(11),
        FIRST_AID_ABILITY => Ok(21),
        CURE_DISEASE_ABILITY=>Ok(31),
        CURE_POISON_ABILITY=>Ok(41),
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
        POWER_ARMOR_ABILITY => Ok(POWER_ARMOR_DURATION_MS),
        DETECT_ENEMY_ABILITY => Ok(DETECT_ENEMY_DURATION_MS),
        DETECT_INFECTION_ABILITY => Ok(DETECTION_DURATION_MS),
        _ => self_buff(ability).map(|spec| spec.duration_ms),
    }
}
pub fn medicine_cooldown_ms(ability: u32) -> Result<i64> {
    match ability {
        DETECT_INFECTION_ABILITY | DISINFECTION_ABILITY => Ok(1_000),
        FIRST_AID_ABILITY | CURE_DISEASE_ABILITY | CURE_POISON_ABILITY => Ok(10_000),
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
pub const PASHAT_FIREBALL_ABILITY: u32 = 1240;
pub const ICE_ARROW_ABILITY: u32 = 1241;
pub const ICE_ARROW_MP:u16=14;
pub const ICE_ARROW_LEVEL:u8=11;
pub const ICE_WARMUP_TICKS:u32=8;
// Native DST18 increases by one. Eight-second expiry and the66ms increase
// to restored monster attack intervals are explicit local server policies.
pub const ICE_DURATION_MS:i64=8000;
pub const ICE_ATTACK_DELAY:f64=0.066;
pub const PASHAT_SPELL_ID: u8 = 13;
/// Original property ranges/effects; hit scheduling and XP-on-hit are local policy.
pub fn fireball_spec(ability:u32)->Result<(u8,u16,u16,u32)> {
    match ability {
        FIREBALL_ABILITY=>Ok((ATSHU_ID,10,18,148)),
        PASHAT_FIREBALL_ABILITY=>Ok((PASHAT_SPELL_ID,7,14,98)),
        ICE_ARROW_ABILITY=>Ok((PASHAT_SPELL_ID,15,22,88)),
        _=>Err(Error("unsupported fireball ability")),
    }
}
pub fn attack_spell_requirements(ability:u32)->Result<(u8,u16)> {
    fireball_spec(ability)?;
    Ok(if ability==ICE_ARROW_ABILITY {(ICE_ARROW_LEVEL,ICE_ARROW_MP)} else {(1,FIREBALL_MP)})
}
pub fn attack_spell_cap(knowledge:u8,race:u8)->Result<u8> {
    match knowledge {
        ATSHU_ID=>atshu_cap(race),
        PASHAT_SPELL_ID=>cap(race,4),
        _=>Err(Error("unsupported attack spell knowledge")),
    }
}
pub fn grow_attack_spell_once(points:[u32;4],knowledge:u8)->Result<[u32;4]> {
    match knowledge {
        ATSHU_ID=>grow_atshu_once(points),
        PASHAT_SPELL_ID=>grow_once(points,[0,3,5,2],2),
        _=>Err(Error("unsupported attack spell knowledge")),
    }
}
pub fn advance_attack_spell(experience:u32,race:u8,knowledge:u8)->Result<u32> {
    let cap=attack_spell_cap(knowledge,race)? as usize;
    let limit=if cap==50 { TABLE[51][0]-1 } else { TABLE[100][0] };
    if experience>limit {return Err(Error("unsupported saved attack spell experience"));}
    Ok(if experience>=TABLE[cap][0] {experience} else {experience+1})
}
pub const EXPLOSION_ABILITY: u32 = 1045;
pub const EXPLOSION_MP: u16 = 28;
pub const EXPLOSION_LEVEL: u8 = 31;
pub const ATSHU_ID: u8 = 3;
// Local policies based on the preserved definition, not original server rules.
pub const FIREBALL_MP: u16 = 10;
pub const FIREBALL_RANGE: i64 = 384;
pub const FIREBALL_WINDUP: f64 = 0.660;
pub const FIREBALL_INTERVAL: f64 = 1.0;
// D-A-123 native ability/MP/level/speed; eight seconds is a local policy.
pub const LEGLOCK_ABILITY: u32 = 1041;
pub const LEGLOCK_MP: u16 = 16;
pub const LEGLOCK_LEVEL: u8 = 6;
pub const LEGLOCK_DURATION_MS: i64 = 8000;
pub const LEGLOCK_SLOW: u8 = 3;
pub const CONFUSION_ABILITY: u32 = 1042;
// Native INT -10; the five-damage mapping and 12s duration are local policy.
pub const CONFUSION_DAMAGE_REDUCTION: u16 = 5;
pub const ENERVATION_ABILITY: u32 = 1043;
// Native mental state5 reduces current STR by10. Duration and mapping the
// ten-point loss to five damage follow local restoration combat policies.
pub const ENERVATION_DURATION_MS: i64 = 12000;
pub const ENERVATION_DAMAGE_REDUCTION: u16 = 5;
#[derive(Clone, Copy)]
pub struct TargetedTactic {
    pub ability: u32,
    pub level: u8,
    pub mp: u16,
    pub duration_ms: i64,
    pub effect: u32,
    pub schema: u32,
    pub active_error: &'static str,
    pub mana_error: &'static str,
    pub active_notice: &'static str,
    pub mana_notice: &'static str,
}
pub fn targeted_tactic(ability: u32) -> Option<TargetedTactic> {
    match ability {
        ICE_ARROW_ABILITY=>Some(TargetedTactic {
            ability,level:ICE_ARROW_LEVEL,mp:ICE_ARROW_MP,duration_ms:ICE_DURATION_MS,
            effect:88,schema:30,active_error:"Ice Arrow already active",mana_error:"Ice Arrow MP insufficient",
            active_notice:"아이스애로우 효과가 남아 있습니다.",mana_notice:"아이스애로우에 필요한 MP 14가 부족합니다.",
        }),
        LEGLOCK_ABILITY => Some(TargetedTactic {
            ability,
            level: LEGLOCK_LEVEL,
            mp: LEGLOCK_MP,
            duration_ms: LEGLOCK_DURATION_MS,
            effect: 76,
            schema: 18,
            active_error: "Leglock already active",
            mana_error: "Leglock MP insufficient",
            active_notice: "이 대상은 이미 발목잡기에 걸려 있습니다.",
            mana_notice: "발목잡기에 필요한 MP 16이 부족합니다.",
        }),
        CONFUSION_ABILITY => Some(TargetedTactic {
            ability, level: 11, mp: 24, duration_ms: 12000, effect: 138, schema: 27,
            active_error: "Confusion already active", mana_error: "Confusion MP insufficient",
            active_notice: "이 대상은 이미 정신혼란에 걸려 있습니다.",
            mana_notice: "정신혼란에 필요한 MP 24가 부족합니다.",
        }),
        ENERVATION_ABILITY => Some(TargetedTactic {
            ability,
            level: 16,
            mp: 28,
            duration_ms: ENERVATION_DURATION_MS,
            effect: 78,
            schema: 19,
            active_error: "Enervation already active",
            mana_error: "Enervation MP insufficient",
            active_notice: "이 대상은 이미 무력화에 걸려 있습니다.",
            mana_notice: "무력화에 필요한 MP 28이 부족합니다.",
        }),
        _ => None,
    }
}


// Original property.inc:776..779. Shop availability is local restoration policy.
#[derive(Clone, Copy, Debug)]
pub struct ReturnOrb {
    pub definition:u16, pub name:&'static str, pub key:&'static str,
    pub map:&'static str, pub point:[u16;3],
}
pub const RETURN_ORBS:[ReturnOrb;4]=[
    ReturnOrb{definition:473,name:"셀리안귀환구슬",key:"셀리안귀환구슬 (300골드)",map:"I09",point:[5207,3207,0]},
    ReturnOrb{definition:482,name:"스피노귀환구슬",key:"스피노귀환구슬 (300골드)",map:"K07",point:[4134,3693,0]},
    ReturnOrb{definition:485,name:"문트귀환구슬",key:"문트귀환구슬 (300골드)",map:"L12",point:[6545,5906,0]},
    ReturnOrb{definition:486,name:"헬로스귀환구슬",key:"헬로스귀환구슬 (300골드)",map:"M07",point:[4129,6096,0]},
];
pub fn return_orb(definition:u16)->Option<&'static ReturnOrb> {
    RETURN_ORBS.iter().find(|o|o.definition==definition)
}
pub const HEALTH_POTION: u16 = 191;
pub const MAGIC_POTION: u16 = 193;
pub const FOOD_MEDICINE: u16 = 174;
pub fn medicine_price(definition:u16)->Result<u32> {
    match definition {174=>Ok(50),175=>Ok(60),192=>Ok(35),_=>Err(Error("unsupported medicine"))}
}
pub fn medicine_name(definition:u16)->Result<&'static str> {
    match definition {174=>Ok("식중독약"),175=>Ok("장티푸스약"),192=>Ok("저가해독포션"),_=>Err(Error("unsupported medicine"))}
}
// Restored shop policy: raw item price500 informs a local price of50 gold.
pub const FOOD_MEDICINE_PRICE: u32 = 50;
pub fn stack_limit(definition: u16) -> u16 {
    if definition == 70 {
        500
    } else if definition == 71 {
        300
    } else if return_orb(definition).is_some() {
        20
    } else if is_potion(definition) || matches!(definition,174|175|192) {
        5
    } else {
        1
    }
}
#[derive(Clone,Copy)]
pub struct Potion {
    pub definition:u16, pub name:&'static str, pub key:&'static str,
    pub magic:bool, pub recovery:u16, pub price:u32,
}
pub const POTIONS:[Potion;10]=[
    Potion{definition:191,name:"저가힐링포션",key:"저가힐링포션 (25골드)",magic:false,recovery:64,price:25},
    Potion{definition:193,name:"저가매직포션",key:"저가매직포션 (35골드)",magic:true,recovery:56,price:35},
    Potion{definition:194,name:"힐링포션",key:"힐링포션 (50골드)",magic:false,recovery:128,price:50},
    Potion{definition:196,name:"매직포션",key:"매직포션 (60골드)",magic:true,recovery:112,price:60},
    Potion{definition:197,name:"상급힐링포션",key:"상급힐링포션 (95골드)",magic:false,recovery:192,price:95},
    Potion{definition:199,name:"상급매직포션",key:"상급매직포션 (110골드)",magic:true,recovery:168,price:110},
    Potion{definition:200,name:"고급힐링포션",key:"고급힐링포션 (100골드)",magic:false,recovery:256,price:100},
    Potion{definition:202,name:"고급매직포션",key:"고급매직포션 (130골드)",magic:true,recovery:224,price:130},
    Potion{definition:203,name:"최고급힐링포션",key:"최고급힐링포션 (170골드)",magic:false,recovery:320,price:170},
    Potion{definition:205,name:"최고급매직포션",key:"최고급매직포션 (180골드)",magic:true,recovery:280,price:180},
];
pub fn potion(definition:u16)->Option<&'static Potion> {
    POTIONS.iter().find(|p|p.definition==definition)
}
pub fn higher_potion(definition:u16)->Option<&'static Potion> {
    potion(definition).filter(|p|!matches!(p.definition,HEALTH_POTION|MAGIC_POTION))
}
pub fn is_potion(definition: u16) -> bool { potion(definition).is_some() }
/// Local recovery/shop policies, informed by the original item definitions and
/// no-discount native price display. They are not original server formulas.
pub fn potion_price(definition: u16) -> Result<u32> {
    potion(definition).map(|p|p.price).ok_or(Error("unsupported potion definition"))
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
/// Original482bd0 without recovery modifiers or Meditation/OfferRest.
/// StrongMind2 and low-HP StrongWill8 share one +5 bonus, not two.
/// Timing belongs to the local world policy, not this native getter.
pub fn natural_mp_recovery(intelligence: u8, traits: [u8; 2], hp: u16, max_hp: u16) -> u16 {
    let bonus = traits.contains(&2)
        || (traits.contains(&8) && u32::from(max_hp) / (u32::from(hp) + 1) > 4);
    u16::from(intelligence) / 6 + 1 + if bonus { 5 } else { 0 }
}
/// Original482b30 without Meditation/OfferRest or DST_HP_RECOVERY modifiers.
pub fn natural_hp_recovery(stamina: u8, traits: [u8; 2]) -> u16 {
    u16::from(stamina) / 5 + 1 + if traits.contains(&1) { 5 } else { 0 }
}
/// Original meditation multiplies the base before either trait bonus.
pub fn meditation_hp_recovery(stamina: u8, traits: [u8; 2], race: u8) -> u16 {
    (u16::from(stamina) / 5 + 1) * if race == 7 { 3 } else { 2 }
        + if traits.contains(&1) { 5 } else { 0 }
}
pub fn meditation_mp_recovery(intelligence: u8, traits: [u8; 2], hp: u16, max_hp: u16, race: u8) -> u16 {
    let base = u16::from(intelligence) / 6 + 1;
    let bonus = natural_mp_recovery(intelligence, traits, hp, max_hp) - base;
    (if race == 7 { base * 3 } else { base * 3 / 2 }) + bonus
}
/// Original482ca0 uses current STR/DEX, including supported Soul effects.
pub fn natural_pp_recovery(strength: u16, dexterity: u16) -> Result<u16> {
    Ok(maximum_pp(strength, dexterity)? / 20 + 1)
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
pub const MARTIAL_ID: u8 = 10;
pub fn melee_cap(race: u8, knowledge: u8) -> Result<u8> {
    match knowledge {
        SWORD_ID => sword_cap(race),
        AXE_ID => cap(race, 6),
        BLUNT_ID => cap(race, 1),
        SPEAR_ID => cap(race, 7),
        BOW_ID => cap(race, 2),
        MARTIAL_ID => cap(race, 4),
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
        return Err(Error("unsupported saved melee experience"));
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
        BLUNT_ID => grow_once(points, [6, 1, 0, 3], 0),
        SPEAR_ID => grow_once(points, [3, 0, 0, 7], 3),
        BOW_ID => grow_once(points, [4, 3, 0, 3], 0),
        MARTIAL_ID => grow_once(points, [4, 0, 0, 6], 3),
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
