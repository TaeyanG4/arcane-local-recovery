//! Preserved weapon requirements and explicitly local shop policies.
//! All twenty definitions use the checked original 43-byte CItem layout.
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
pub const ARMORS: [Armor; 4] = [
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
];
pub fn armor(definition: u16) -> Option<&'static Armor> {
    ARMORS.iter().find(|a| a.definition == definition)
}
impl Armor {
    pub fn confirm_key(&self) -> String {
        format!(
            "{}{}G 구입",
            self.name.strip_prefix("레더 ").unwrap_or(self.name),
            self.price
        )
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
pub fn weapons() -> impl Iterator<Item = &'static Weapon> {
    SWORDS.iter().chain(AXES.iter())
}
pub fn weapon(definition: u16) -> Option<&'static Weapon> {
    weapons().find(|s| s.definition == definition)
}

pub fn two_handed(definition: u16) -> bool {
    matches!(definition, 49 | 52 | 60 | 11 | 12 | 13 | 14 | 61)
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
        if self.knowledge == 4 {
            "도끼술"
        } else {
            "검술"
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
        10..=14 | 61 => "axe requirements not met",
        50 => "dagger requirements not met",
        59 => "stiletto requirements not met",
        _ => "sword requirements not met",
    }
}
