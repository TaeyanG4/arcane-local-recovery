//! Preserved weapon requirements and explicitly local shop policies.
//! Weapon definitions use the checked original 43-byte CItem layout.
//! Prices and damage bonuses are restoration policy, not original server rules.

pub struct Weapon {
    pub knowledge: u8,
    pub definition: u16,
    pub name: &'static str,
    pub strength: u8,
    pub level: u8,
    pub damage_bonus: u8,
    pub price: u32,
    pub key: &'static str,
    pub origin: &'static str,
}

pub struct Armor {
    pub definition: u16,
    pub name: &'static str,
    pub strength: u8,
    pub slot: u8,
    pub price: u32,
    pub reduction: u16,
    pub origin: &'static str,
}
// Names, slots and strength are preserved property.inc values. Shop prices
// use the existing local 1/10 scale. Flat mitigation is a local combat policy;
// the original server's hit-location/armor formula has not been recovered.
pub const ARMORS: [Armor; 23] = [
    Armor {
        definition: 81,
        name: "캡",
        strength: 15,
        slot: 15,
        price: 50,
        reduction: 1,
        origin: "local_yahya_armor81_v1",
    },
    Armor {
        definition: 86,
        name: "레더 아머",
        strength: 25,
        slot: 4,
        price: 85,
        reduction: 2,
        origin: "local_yahya_armor86_v1",
    },
    Armor {
        definition: 92,
        name: "레더 레깅",
        strength: 21,
        slot: 3,
        price: 75,
        reduction: 1,
        origin: "local_yahya_armor92_v1",
    },
    Armor {
        definition: 98,
        name: "레더 건틀렛",
        strength: 19,
        slot: 8,
        price: 50,
        reduction: 1,
        origin: "local_yahya_armor98_v1",
    },
    Armor {
        definition: 87,
        name: "스튜드 레더 아머",
        strength: 30,
        slot: 4,
        price: 380,
        reduction: 3,
        origin: "local_yahya_armor87_v1",
    },
    Armor {
        definition: 93,
        name: "스튜드 레더 레깅",
        strength: 26,
        slot: 3,
        price: 136,
        reduction: 2,
        origin: "local_yahya_armor93_v1",
    },
    Armor {
        definition: 99,
        name: "스튜드 레더 건틀렛",
        strength: 24,
        slot: 8,
        price: 96,
        reduction: 2,
        origin: "local_yahya_armor99_v1",
    },
    Armor {
        definition: 82,
        name: "체인 헬름",
        strength: 32,
        slot: 15,
        price: 120,
        reduction: 2,
        origin: "local_yahya_armor82_v1",
    },
    Armor {
        definition: 88,
        name: "체인 메일",
        strength: 46,
        slot: 4,
        price: 1328,
        reduction: 4,
        origin: "local_yahya_armor88_v1",
    },
    Armor {
        definition: 94,
        name: "체인 레깅",
        strength: 40,
        slot: 3,
        price: 516,
        reduction: 3,
        origin: "local_yahya_armor94_v1",
    },
    Armor {
        definition: 100,
        name: "체인 건틀렛",
        strength: 36,
        slot: 8,
        price: 156,
        reduction: 3,
        origin: "local_yahya_armor100_v1",
    },
    Armor {
        definition: 83,
        name: "바이킹 헬름",
        strength: 39,
        slot: 15,
        price: 220,
        reduction: 3,
        origin: "local_yahya_armor83_v1",
    },
    Armor {
        definition: 84,
        name: "오픈 헬름",
        strength: 52,
        slot: 15,
        price: 280,
        reduction: 3,
        origin: "local_yahya_armor84_v1",
    },
    Armor {
        definition: 85,
        name: "풀 헬름",
        strength: 61,
        slot: 15,
        price: 400,
        reduction: 4,
        origin: "local_yahya_armor85_v1",
    },
    Armor {
        definition: 89,
        name: "밴디드 메일",
        strength: 57,
        slot: 4,
        price: 2213,
        reduction: 5,
        origin: "local_yahya_armor89_v1",
    },
    Armor {
        definition: 90,
        name: "스케일 메일",
        strength: 75,
        slot: 4,
        price: 3196,
        reduction: 6,
        origin: "local_yahya_armor90_v1",
    },
    Armor {
        definition: 91,
        name: "플레이트 메일",
        strength: 85,
        slot: 4,
        price: 4000,
        reduction: 7,
        origin: "local_yahya_armor91_v1",
    },
    Armor {
        definition: 95,
        name: "밴디드 레깅",
        strength: 50,
        slot: 3,
        price: 732,
        reduction: 4,
        origin: "local_yahya_armor95_v1",
    },
    Armor {
        definition: 96,
        name: "스케일 레깅",
        strength: 66,
        slot: 3,
        price: 1410,
        reduction: 5,
        origin: "local_yahya_armor96_v1",
    },
    Armor {
        definition: 97,
        name: "플레이트 레깅",
        strength: 74,
        slot: 3,
        price: 2232,
        reduction: 6,
        origin: "local_yahya_armor97_v1",
    },
    Armor {
        definition: 101,
        name: "밴디드 건틀렛",
        strength: 45,
        slot: 8,
        price: 464,
        reduction: 4,
        origin: "local_yahya_armor101_v1",
    },
    Armor {
        definition: 102,
        name: "스케일 건틀렛",
        strength: 60,
        slot: 8,
        price: 596,
        reduction: 5,
        origin: "local_yahya_armor102_v1",
    },
    Armor {
        definition: 103,
        name: "플레이트 건틀렛",
        strength: 68,
        slot: 8,
        price: 980,
        reduction: 6,
        origin: "local_yahya_armor103_v1",
    },
];
pub fn armor(definition: u16) -> Option<&'static Armor> {
    ARMORS.iter().find(|a| a.definition == definition)
}
impl Armor {
    pub fn confirm_key(&self) -> String {
        // The native menu wraps long labels into rows that do not preserve
        // the full clickable key. Keep the original item name in its details.
        let label = match self.definition {
            87 => "스튜드상의",
            93 => "스튜드하의",
            99 => "스튜드장갑",
            103 => "플레이트장갑",
            _ => self.name.strip_prefix("레더 ").unwrap_or(self.name),
        };
        format!("{label}{}G 구입", self.price)
    }
}
pub fn armor_from_key(key: &str) -> Option<&'static Armor> {
    ARMORS.iter().find(|a| a.confirm_key() == key)
}
pub fn armor_incompatible(items: &[crate::world::Item]) -> bool {
    items.iter().any(|i| i.container == 1 && i.slot == 3)
        && items.iter().any(|i| i.container == 1 && i.slot == 9)
}
pub fn armor_reduction(items: &[crate::world::Item], strength: u8) -> u16 {
    items
        .iter()
        .filter(|i| i.container == 1 && i.quantity == 1)
        .filter_map(|i| {
            armor(i.definition_id).filter(|a| a.slot == i.slot && strength >= a.strength)
        })
        .map(|a| a.reduction)
        .sum()
}

pub const SWORDS: [Weapon; 14] = [
    Weapon {
        knowledge: 18,
        definition: 59,
        name: "스틸레토우",
        strength: 15,
        level: 1,
        damage_bonus: 4,
        price: 75,
        key: "스틸레토우 구입 (75골드)",
        origin: "local_yahya_stiletto_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 55,
        name: "나이프",
        strength: 10,
        level: 1,
        damage_bonus: 0,
        price: 21,
        key: "나이프 구입 (21골드, 힘10/검술1)",
        origin: "local_yahya_sword55_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 58,
        name: "쇼트 소드",
        strength: 10,
        level: 5,
        damage_bonus: 5,
        price: 115,
        key: "쇼트 소드 구입 (115골드, 힘10/검술5)",
        origin: "local_yahya_sword58_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 57,
        name: "레이피어",
        strength: 24,
        level: 10,
        damage_bonus: 7,
        price: 190,
        key: "레이피어 구입 (190골드, 힘24/검술10)",
        origin: "local_yahya_sword57_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 54,
        name: "카타나",
        strength: 27,
        level: 10,
        damage_bonus: 8,
        price: 240,
        key: "카타나 구입 (240골드, 힘27/검술10)",
        origin: "local_yahya_sword54_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 53,
        name: "할라다이",
        strength: 20,
        level: 15,
        damage_bonus: 6,
        price: 83,
        key: "할라다이 구입 (83골드, 힘20/검술15)",
        origin: "local_yahya_sword53_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 56,
        name: "롱 소드",
        strength: 31,
        level: 20,
        damage_bonus: 9,
        price: 293,
        key: "롱 소드 구입 (293골드, 힘31/검술20)",
        origin: "local_yahya_sword56_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 48,
        name: "브로드 소드",
        strength: 36,
        level: 20,
        damage_bonus: 10,
        price: 442,
        key: "브로드 소드 구입 (442골드, 힘36/검술20)",
        origin: "local_yahya_sword48_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 51,
        name: "팔치온",
        strength: 38,
        level: 25,
        damage_bonus: 12,
        price: 752,
        key: "팔치온 구입 (752골드, 힘38/검술25)",
        origin: "local_yahya_sword51_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 47,
        name: "바스타드 소드",
        strength: 40,
        level: 35,
        damage_bonus: 12,
        price: 661,
        key: "바스타드 소드 구입 (661골드, 힘40/검술35)",
        origin: "local_yahya_sword47_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 50,
        name: "대거",
        strength: 10,
        level: 1,
        damage_bonus: 1,
        price: 0,
        key: "",
        origin: "local_quest_dagger_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 49,
        name: "크레모어",
        strength: 50,
        level: 40,
        damage_bonus: 14,
        price: 730,
        key: "크레모어 구입 (730골드, 힘50/검술40)",
        origin: "local_yahya_sword49_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 60,
        name: "투핸드 소드",
        strength: 58,
        level: 51,
        damage_bonus: 16,
        price: 969,
        key: "투핸드 소드 구입 (969골드, 힘58/검술51)",
        origin: "local_yahya_sword60_v1",
    },
    Weapon {
        knowledge: 18,
        definition: 52,
        name: "플램버지",
        strength: 61,
        level: 61,
        damage_bonus: 18,
        price: 1134,
        key: "플램버지 구입 (1134골드, 힘61/검술61)",
        origin: "local_yahya_sword52_v1",
    },
];

// Native definitions/requirements; price scale and damage bonuses are local.
pub const AXES: [Weapon; 6] = [
    Weapon {
        knowledge: 4,
        definition: 10,
        name: "배틀 액스",
        strength: 10,
        level: 1,
        damage_bonus: 6,
        price: 130,
        key: "",
        origin: "local_yahya_axe10_v1",
    },
    Weapon {
        knowledge: 4,
        definition: 12,
        name: "더블 액스",
        strength: 24,
        level: 10,
        damage_bonus: 9,
        price: 315,
        key: "",
        origin: "local_yahya_axe12_v1",
    },
    Weapon {
        knowledge: 4,
        definition: 13,
        name: "사형집행자의도끼",
        strength: 37,
        level: 25,
        damage_bonus: 12,
        price: 620,
        key: "",
        origin: "local_yahya_axe13_v1",
    },
    Weapon {
        knowledge: 4,
        definition: 11,
        name: "체인 액스",
        strength: 54,
        level: 55,
        damage_bonus: 16,
        price: 844,
        key: "",
        origin: "local_yahya_axe11_v1",
    },
    Weapon {
        knowledge: 4,
        definition: 14,
        name: "자이언트 엑스",
        strength: 67,
        level: 60,
        damage_bonus: 20,
        price: 1529,
        key: "",
        origin: "local_yahya_axe14_v1",
    },
    Weapon {
        knowledge: 4,
        definition: 61,
        name: "곡괭이",
        strength: 10,
        level: 1,
        damage_bonus: 2,
        price: 100,
        key: "",
        origin: "local_yahya_axe61_v1",
    },
];
// The original staffs also require KNOW_BLUNT. These are physical weapons;
// no unverified spell-power bonus is granted. Prices/bonuses are local policy.
pub const BLUNTS: [Weapon; 11] = [
    Weapon {
        knowledge: 5,
        definition: 18,
        name: "해머",
        strength: 10,
        level: 1,
        damage_bonus: 3,
        price: 90,
        key: "",
        origin: "local_yahya_blunt18_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 15,
        name: "브런트 해머",
        strength: 27,
        level: 10,
        damage_bonus: 5,
        price: 150,
        key: "",
        origin: "local_yahya_blunt15_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 19,
        name: "메이스",
        strength: 22,
        level: 20,
        damage_bonus: 7,
        price: 283,
        key: "",
        origin: "local_yahya_blunt19_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 21,
        name: "모닝스타",
        strength: 33,
        level: 25,
        damage_bonus: 9,
        price: 407,
        key: "",
        origin: "local_yahya_blunt21_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 17,
        name: "플레일",
        strength: 39,
        level: 30,
        damage_bonus: 10,
        price: 498,
        key: "",
        origin: "local_yahya_blunt17_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 20,
        name: "몰",
        strength: 45,
        level: 40,
        damage_bonus: 12,
        price: 640,
        key: "",
        origin: "local_yahya_blunt20_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 22,
        name: "워해머",
        strength: 54,
        level: 56,
        damage_bonus: 16,
        price: 805,
        key: "",
        origin: "local_yahya_blunt22_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 16,
        name: "브래이커",
        strength: 63,
        level: 61,
        damage_bonus: 19,
        price: 1103,
        key: "",
        origin: "local_yahya_blunt16_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 23,
        name: "스태프",
        strength: 10,
        level: 1,
        damage_bonus: 2,
        price: 300,
        key: "",
        origin: "local_yahya_blunt23_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 24,
        name: "쿼터 스태프",
        strength: 20,
        level: 10,
        damage_bonus: 4,
        price: 500,
        key: "",
        origin: "local_yahya_blunt24_v1",
    },
    Weapon {
        knowledge: 5,
        definition: 25,
        name: "서펀트 스태프",
        strength: 30,
        level: 1,
        damage_bonus: 6,
        price: 700,
        key: "",
        origin: "local_yahya_blunt25_v1",
    },
];
pub const SPEARS: [Weapon; 7] = [
    Weapon {
        knowledge: 15,
        definition: 44,
        name: "스피어",
        strength: 10,
        level: 1,
        damage_bonus: 7,
        price: 182,
        key: "",
        origin: "local_yahya_spear44_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 46,
        name: "트라이던트",
        strength: 25,
        level: 10,
        damage_bonus: 9,
        price: 320,
        key: "",
        origin: "local_yahya_spear46_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 45,
        name: "소드 스피어",
        strength: 37,
        level: 20,
        damage_bonus: 11,
        price: 537,
        key: "",
        origin: "local_yahya_spear45_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 41,
        name: "블레이드스피어",
        strength: 28,
        level: 35,
        damage_bonus: 12,
        price: 563,
        key: "",
        origin: "local_yahya_spear41_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 40,
        name: "바디체",
        strength: 45,
        level: 40,
        damage_bonus: 14,
        price: 702,
        key: "",
        origin: "local_yahya_spear40_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 42,
        name: "사이드",
        strength: 63,
        level: 58,
        damage_bonus: 18,
        price: 952,
        key: "",
        origin: "local_yahya_spear42_v1",
    },
    Weapon {
        knowledge: 15,
        definition: 43,
        name: "핼버드",
        strength: 56,
        level: 61,
        damage_bonus: 20,
        price: 1098,
        key: "",
        origin: "local_yahya_spear43_v1",
    },
];
pub fn weapons() -> impl Iterator<Item = &'static Weapon> {
    SWORDS
        .iter()
        .chain(AXES.iter())
        .chain(BLUNTS.iter())
        .chain(SPEARS.iter())
        .chain(BOWS.iter())
}
pub fn weapon(definition: u16) -> Option<&'static Weapon> {
    weapons().find(|s| s.definition == definition)
}

pub fn two_handed(definition: u16) -> bool {
    matches!(
        definition,
        49 | 52 | 60 | 11 | 12 | 13 | 14 | 61 | 17 | 20 | 22 | 16 | 23 | 24 | 25 | 26..=34 | 40..=46
    )
}
pub fn incompatible(items: &[crate::world::Item]) -> bool {
    items.iter().any(|i| i.container == 1 && i.slot == 17)
        && items
            .iter()
            .any(|i| i.container == 1 && i.slot == 16 && two_handed(i.definition_id))
}
pub fn damage(strength: u8, definition: Option<u16>) -> u16 {
    let bonus = definition.and_then(weapon).map_or(0, |s| s.damage_bonus);
    let limit = if definition.is_some_and(two_handed) {
        50
    } else {
        20
    };
    // The two-handed ceiling compensates for losing the shield. This is a
    // local policy, not the preserved server's damage calculation.
    u16::from((strength / 2 + bonus).clamp(5, limit))
}

pub fn sword(definition: u16) -> Option<&'static Weapon> {
    SWORDS.iter().find(|s| s.definition == definition)
}
pub fn stock() -> impl Iterator<Item = &'static Weapon> {
    weapons().filter(|s| s.price > 0)
}
pub fn from_key(key: &str) -> Option<&'static Weapon> {
    stock().find(|s| (!s.key.is_empty() && s.key == key) || s.confirm_key() == key)
}
impl Weapon {
    pub fn knowledge_name(&self) -> &'static str {
        match self.knowledge {
            4 => "도끼술",
            5 => "둔기술",
            6 => "양궁",
            15 => "창술",
            _ => "검술",
        }
    }
    pub fn view_key(&self) -> String {
        self.name.into()
    }
    pub fn confirm_key(&self) -> String {
        // Price is unique within this fixed stock. The product name is kept on
        // its own row so the original narrow menu never wraps either key.
        if self.knowledge == 4 {
            format!("도끼{}G 구입", self.price)
        } else if self.knowledge == 5 {
            format!("둔기{}G 구입", self.price)
        } else if self.knowledge == 15 {
            format!("창{}G 구입", self.price)
        } else if self.knowledge == 6 {
            format!("활{}G 구입", self.price)
        } else {
            format!("{}골드에 구입", self.price)
        }
    }
}
pub fn movable(definition: u16) -> bool {
    starter_clothing(definition)
        || definition == 113
        || weapon(definition).is_some()
        || armor(definition).is_some()
}
pub fn starter_clothing(definition: u16) -> bool {
    matches!(definition, 105 | 106 | 108)
}
pub fn requirement_error(definition: u16) -> &'static str {
    match definition {
        26..=34 => "bow requirements not met",
        40..=46 => "spear requirements not met",
        15..=25 => "blunt requirements not met",
        10..=14 | 61 => "axe requirements not met",
        50 => "dagger requirements not met",
        59 => "stiletto requirements not met",
        _ => "sword requirements not met",
    }
}

// Original names/requirements/ammunition; price scale and damage are local.
pub const BOWS: [Weapon; 9] = [
    Weapon {
        knowledge: 6,
        definition: 30,
        name: "쇼트 보우",
        strength: 10,
        level: 1,
        damage_bonus: 6,
        price: 75,
        key: "",
        origin: "local_yahya_bow30_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 28,
        name: "롱 보우",
        strength: 21,
        level: 10,
        damage_bonus: 7,
        price: 135,
        key: "",
        origin: "local_yahya_bow28_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 27,
        name: "헌팅 보우",
        strength: 34,
        level: 20,
        damage_bonus: 8,
        price: 250,
        key: "",
        origin: "local_yahya_bow27_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 29,
        name: "리커브 보우",
        strength: 56,
        level: 35,
        damage_bonus: 9,
        price: 570,
        key: "",
        origin: "local_yahya_bow29_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 26,
        name: "컴포지트 보우",
        strength: 51,
        level: 55,
        damage_bonus: 10,
        price: 890,
        key: "",
        origin: "local_yahya_bow26_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 32,
        name: "크로스보우",
        strength: 15,
        level: 1,
        damage_bonus: 7,
        price: 120,
        key: "",
        origin: "local_yahya_bow32_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 31,
        name: "아발레스트",
        strength: 39,
        level: 20,
        damage_bonus: 8,
        price: 405,
        key: "",
        origin: "local_yahya_bow31_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 33,
        name: "스네이크 아이",
        strength: 45,
        level: 30,
        damage_bonus: 10,
        price: 690,
        key: "",
        origin: "local_yahya_bow33_v1",
    },
    Weapon {
        knowledge: 6,
        definition: 34,
        name: "슈팅 스타",
        strength: 53,
        level: 55,
        damage_bonus: 11,
        price: 990,
        key: "",
        origin: "local_yahya_bow34_v1",
    },
];
pub fn ammunition(weapon: u16) -> Option<u16> {
    match weapon {
        26..=30 => Some(70),
        31..=34 => Some(71),
        _ => None,
    }
}
pub fn ammo_origin(definition: u16) -> Option<&'static str> {
    match definition {
        70 => Some("local_yahya_arrow_v1"),
        71 => Some("local_yahya_bolt_v1"),
        _ => None,
    }
}
pub fn ammo_key(definition: u16) -> Option<&'static str> {
    match definition {
        70 => Some("화살20개 20G"),
        71 => Some("볼트20개 20G"),
        _ => None,
    }
}

// D132: exact unenchanted price shown by preserved 42ffae..42ffef.
// GetPrice * 0.4, truncation, division by ten and cap1000; native69 checked.
pub fn sale_price(definition: u16) -> Option<u32> {
    Some(match definition {
        10 => 52,
        11 => 337,
        12 => 126,
        13 => 248,
        14 => 611,
        15 => 60,
        16 => 441,
        17 => 199,
        18 => 36,
        19 => 113,
        20 => 256,
        21 => 162,
        22 => 322,
        23 => 120,
        24 => 200,
        25 => 280,
        26 => 356,
        27 => 100,
        28 => 54,
        29 => 228,
        30 => 30,
        31 => 162,
        32 => 48,
        33 => 276,
        34 => 396,
        40 => 280,
        41 => 225,
        42 => 380,
        43 => 439,
        44 => 72,
        45 => 214,
        46 => 128,
        47 => 264,
        48 => 176,
        49 => 292,
        51 => 300,
        52 => 453,
        53 => 33,
        54 => 96,
        55 => 8,
        56 => 117,
        57 => 76,
        58 => 46,
        59 => 30,
        60 => 387,
        61 => 40,
        81 => 20,
        82 => 48,
        83 => 88,
        84 => 112,
        85 => 160,
        86 => 34,
        87 => 152,
        88 => 531,
        89 => 885,
        90 => 1000,
        91 => 1000,
        92 => 30,
        93 => 54,
        94 => 206,
        95 => 292,
        96 => 564,
        97 => 892,
        98 => 20,
        99 => 38,
        100 => 62,
        101 => 185,
        102 => 238,
        103 => 392,
        _ => return None,
    })
}
pub fn sale_name(definition: u16) -> Option<&'static str> {
    armor(definition)
        .map(|s| s.name)
        .or_else(|| weapon(definition).map(|s| s.name))
}
