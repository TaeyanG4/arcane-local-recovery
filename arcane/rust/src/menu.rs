//! Audited original NPC menu scripts and continuation packets. The world layer
//! owns intent tokens, expiration, revision checks and guarded runtime support.
use crate::{
    Error, Result, wire,
    world::{batch, event},
};

pub const FOOD_MEDICINE_KEY: &str = "식중독약 구입 (50골드)";
pub const TYPHOID_MEDICINE_KEY:&str="장티푸스약 구입 (60골드)";
pub const ANTIDOTE_KEY:&str="저가해독포션 구입 (35골드)";
pub fn medicine_definition(key:&str)->Option<u16> {
    match key {FOOD_MEDICINE_KEY=>Some(174),TYPHOID_MEDICINE_KEY=>Some(175),ANTIDOTE_KEY=>Some(192),_=>None}
}
pub const BANK_KEY:&str="물품 보관";
pub const BANK:&str="void main(){DoBank();}";
pub const KEYS: [&str; 17] = [
    BANK_KEY,
    "임무 수락",
    "임무 납품",
    "버클러 보상",
    "대거 보상",
    "모험 안내",
    "포션 거래 안내",
    "포션 구입",
    "재료 판매 안내",
    "닭고기 판매",
    "잡화상 안내",
    "전리품 판매",
    "스틸레토우 구입 (75골드)",
    FOOD_MEDICINE_KEY,
    TYPHOID_MEDICINE_KEY,
    ANTIDOTE_KEY,
    EQUIPMENT_SELL_KEY,
];
pub const EXIT: &str = "void main(){Exit();}";
pub const BUY: &str = "void main(){DoBuy();}";
pub const SELL: &str = "void main(){DoSell();}";

fn supported_key(key: &str) -> bool {
    KEYS.contains(&key)
        || crate::rules::POTIONS.iter().skip(2).any(|p|p.key==key)
        || pharmacy_page(key,true,true).is_some()
        || crate::rules::RETURN_ORBS.iter().any(|o|o.key==key)
        || crate::equipment::from_key(key).is_some()
        || crate::equipment::armor_from_key(key).is_some()
        || [70, 71]
            .into_iter()
            .any(|d| crate::equipment::ammo_key(d) == Some(key))
        || equipment_page(key, true).is_some()
}

pub const EQUIPMENT_ROOT: &str = "장비 목록";
pub const EQUIPMENT_SELL_KEY: &str = "장비 판매";
pub const ARMOR_CATEGORY: &str = "방어구";
const SWORD_CATEGORY: &str = "검";
const AXE_CATEGORY: &str = "도끼";
const BLUNT_CATEGORY: &str = "둔기·스태프";
const SPEAR_CATEGORY: &str = "창";
const BOW_CATEGORY: &str = "활·석궁";
const BOW_CATEGORIES: [(&str, &[u16]); 4] = [
    ("입문 활", &[30, 28, 27]),
    ("상급 활", &[29, 26]),
    ("입문 석궁", &[32, 31]),
    ("상급 석궁", &[33, 34]),
];
const CATEGORIES: [(&str, &[u16]); 4] = [
    ("입문 검", &[59, 55, 58]),
    ("중급 검", &[57, 54, 53]),
    ("상급 검", &[56, 48, 51, 47]),
    ("양손검", &[49, 60, 52]),
];
const AXE_CATEGORIES: [(&str, &[u16]); 3] = [
    ("한손 도끼", &[10]),
    ("양손 도끼", &[12, 13, 61]),
    ("상급 도끼", &[11, 14]),
];
const BLUNT_CATEGORIES: [(&str, &[u16]); 4] = [
    ("한손 둔기", &[18, 15, 19, 21]),
    ("양손 둔기", &[17, 20]),
    ("상급 둔기", &[22, 16]),
    ("지팡이", &[23, 24, 25]),
];
const ARMOR_CATEGORIES: [(&str, &[u16]); 6] = [
    ("가죽 방어구", &[81, 86, 92, 98]),
    ("스튜드 방어구", &[87, 93, 99]),
    ("체인 방어구", &[82, 88, 94, 100]),
    ("밴디드 방어구", &[83, 89, 95, 101]),
    ("스케일 방어구", &[84, 90, 96, 102]),
    ("플레이트 방어구", &[85, 91, 97, 103]),
];
const SPEAR_CATEGORIES: [(&str, &[u16]); 3] = [
    ("입문 창", &[44, 46]),
    ("중급 창", &[45, 41, 40]),
    ("상급 창", &[42, 43]),
];

// Navigation scripts may be cached and reexecuted by the original client.
// They contain no transaction or mutable selection; each purchase key names
// exactly one immutable product, then uses the existing single-use intent.
pub fn equipment_page(key: &str, armor_enabled: bool) -> Option<(Vec<String>, Option<String>)> {
    if key == EQUIPMENT_ROOT {
        let mut shown: Vec<String> = vec![
            SWORD_CATEGORY.into(),
            AXE_CATEGORY.into(),
            BLUNT_CATEGORY.into(),
            SPEAR_CATEGORY.into(),
            BOW_CATEGORY.into(),
        ];
        if armor_enabled {
            shown.push(ARMOR_CATEGORY.into());
        }
        return Some((shown, None));
    }
    if key == SWORD_CATEGORY
        || key == AXE_CATEGORY
        || key == BLUNT_CATEGORY
        || key == SPEAR_CATEGORY
        || key == BOW_CATEGORY
    {
        let categories: &[(&str, &[u16])] = if key == SWORD_CATEGORY {
            &CATEGORIES
        } else if key == AXE_CATEGORY {
            &AXE_CATEGORIES
        } else if key == BLUNT_CATEGORY {
            &BLUNT_CATEGORIES
        } else if key == BOW_CATEGORY {
            &BOW_CATEGORIES
        } else {
            &SPEAR_CATEGORIES
        };
        let mut shown: Vec<String> = categories.iter().map(|(name, _)| (*name).into()).collect();
        if key == BOW_CATEGORY {
            shown.extend(
                [70, 71]
                    .into_iter()
                    .filter_map(crate::equipment::ammo_key)
                    .map(str::to_owned),
            );
        }
        shown.push(EQUIPMENT_ROOT.into());
        return Some((shown, None));
    }
    if armor_enabled {
        if key == ARMOR_CATEGORY {
            let mut shown: Vec<String> = ARMOR_CATEGORIES
                .iter()
                .map(|(name, _)| (*name).into())
                .collect();
            shown.push(EQUIPMENT_ROOT.into());
            return Some((shown, None));
        }
        for &(category, ids) in &ARMOR_CATEGORIES {
            if key == category {
                let mut shown: Vec<String> = ids
                    .iter()
                    .filter_map(|id| crate::equipment::armor(*id))
                    .map(|a| a.name.into())
                    .collect();
                shown.push(EQUIPMENT_ROOT.into());
                return Some((shown, None));
            }
            if let Some(a) = ids
                .iter()
                .filter_map(|id| crate::equipment::armor(*id))
                .find(|a| a.name == key)
            {
                return Some((
                    vec![a.confirm_key(), category.into(), EQUIPMENT_ROOT.into()],
                    Some(format!(
                        "{}: {}골드 / 착용 힘{}. 구입하면 가방에 지급됩니다.{}",
                        a.name,
                        a.price,
                        a.strength,
                        if a.slot == 3 {
                            " 부츠를 먼저 벗으세요."
                        } else {
                            ""
                        }
                    )),
                ));
            }
        }
    }
    for &(category, ids) in CATEGORIES
        .iter()
        .chain(AXE_CATEGORIES.iter())
        .chain(BLUNT_CATEGORIES.iter())
        .chain(SPEAR_CATEGORIES.iter())
        .chain(BOW_CATEGORIES.iter())
    {
        if key == category {
            let mut shown: Vec<_> = ids
                .iter()
                .filter_map(|id| crate::equipment::weapon(*id))
                .map(|s| s.view_key())
                .collect();
            shown.push(EQUIPMENT_ROOT.into());
            return Some((shown, None));
        }
        if let Some(s) = ids
            .iter()
            .filter_map(|id| crate::equipment::weapon(*id))
            .find(|s| s.view_key() == key)
        {
            return Some((
                vec![s.confirm_key(), category.into(), EQUIPMENT_ROOT.into()],
                Some(format!(
                    "{}: {}골드 / 착용 힘{}·{}{}. 구입을 선택하면 가방에 지급됩니다.",
                    s.name,
                    s.price,
                    s.strength,
                    s.knowledge_name(),
                    s.level
                )),
            ));
        }
    }
    None
}

pub const PHARMACY_ROOT:&str="약국 목록";
pub const HP_POTIONS:&str="상위 힐링포션";
pub const MP_POTIONS:&str="상위 매직포션";
pub const ORB_CATEGORY:&str="도시 귀환구슬";
pub fn pharmacy_page(key:&str, ailments:bool, orbs:bool)->Option<Vec<String>> {
    let mut shown:Vec<String>=match key {
        PHARMACY_ROOT=>{
            let mut keys=vec!["포션 구입",HP_POTIONS,MP_POTIONS,FOOD_MEDICINE_KEY];
            if ailments {keys.extend([TYPHOID_MEDICINE_KEY,ANTIDOTE_KEY]);}
            if orbs {keys.push(ORB_CATEGORY);}
            keys.into_iter().map(str::to_owned).collect()
        },
        HP_POTIONS|MP_POTIONS=>crate::rules::POTIONS.iter().skip(2)
            .filter(|p|p.magic==(key==MP_POTIONS)).map(|p|p.key.to_owned()).collect(),
        ORB_CATEGORY if orbs=>crate::rules::RETURN_ORBS.iter().map(|o|o.key.to_owned()).collect(),
        _=>return None,
    };
    if key!=PHARMACY_ROOT {shown.push(PHARMACY_ROOT.into());}
    Some(shown)
}
pub fn pharmacy_open(player:u32,npc:u32,ailments:bool,orbs:bool)->Result<Vec<u8>> {
    let mut registered:Vec<String>=vec!["#init".into(),"#close".into(),"닫기".into()];
    for key in [PHARMACY_ROOT,HP_POTIONS,MP_POTIONS,ORB_CATEGORY] {
        if let Some(shown)=pharmacy_page(key,ailments,orbs) {
            for value in std::iter::once(key.to_owned()).chain(shown) {
                if !registered.contains(&value) {registered.push(value);}
            }
        }
    }
    let mut listing=(registered.len() as u16).to_le_bytes().to_vec();
    for key in registered {listing.extend(wire::cstring(&key)?);}
    let shown=pharmacy_page(PHARMACY_ROOT,ailments,orbs).ok_or(Error("missing pharmacy page"))?;
    batch(player,&[
        event(npc,0x2a,&listing),
        event(npc,0x2b,&script_body("#init",&page_source(&shown))?),
        event(npc,0x61,&[]),
    ],false)
}
pub fn pharmacy_navigation(player:u32,npc:u32,key:&str,ailments:bool,orbs:bool)->Result<Vec<u8>> {
    let shown=pharmacy_page(key,ailments,orbs).ok_or(Error("unsupported pharmacy page"))?;
    let mut events=vec![event(npc,0x2b,&script_body(key,&page_source(&shown))?)];
    let notice=match key {
        HP_POTIONS=>Some("HP 회복량: 힐링 128 / 상급 192 / 고급 256 / 최고급 320. 최대 HP까지 회복합니다."),
        MP_POTIONS=>Some("MP 회복량: 매직 112 / 상급 168 / 고급 224 / 최고급 280. 최대 MP까지 회복합니다."),
        _=>None,
    };
    if let Some(text)=notice {events.push(event(player,0x3c,&wire::cstring(text)?));}
    events.push(event(npc,0x61,&[]));
    batch(player,&events,false)
}

fn page_source(shown: &[String]) -> String {
    let mut source = String::from("void main(){RemoveAllKey();");
    for key in shown {
        source.push_str(&format!("AddKey(\"{key}\");"));
    }
    source.push_str("AddKey(\"닫기\");}");
    source
}

pub fn equipment_client_page(
    key: &str,
    armor_enabled: bool,
    archery: bool,
) -> Option<(Vec<String>, Option<String>)> {
    if !archery
        && (key == BOW_CATEGORY
            || BOW_CATEGORIES.iter().any(|(name, _)| *name == key)
            || crate::equipment::BOWS.iter().any(|w| w.name == key))
    {
        return None;
    }
    let (mut shown, notice) = equipment_page(key, armor_enabled)?;
    if !archery && key == EQUIPMENT_ROOT {
        shown.retain(|k| k != BOW_CATEGORY);
    }
    Some((shown, notice))
}
pub fn equipment_trade_page(
    key: &str,
    armor_enabled: bool,
    archery: bool,
    sale: bool,
) -> Option<(Vec<String>, Option<String>)> {
    let (mut shown, notice) = equipment_client_page(key, armor_enabled, archery)?;
    if sale && key == EQUIPMENT_ROOT {
        shown.push(EQUIPMENT_SELL_KEY.into());
    }
    Some((shown, notice))
}
pub fn equipment_open(player: u32, npc: u32, armor_enabled: bool) -> Result<Vec<u8>> {
    equipment_client_open(player, npc, armor_enabled, true)
}
pub fn equipment_client_open(
    player: u32,
    npc: u32,
    armor_enabled: bool,
    archery: bool,
) -> Result<Vec<u8>> {
    equipment_trade_open(player, npc, armor_enabled, archery, false)
}
pub fn equipment_trade_open(
    player: u32,
    npc: u32,
    armor_enabled: bool,
    archery: bool,
    sale: bool,
) -> Result<Vec<u8>> {
    let mut registered = vec![
        "#init".to_owned(),
        "#close".into(),
        "닫기".into(),
        EQUIPMENT_ROOT.into(),
    ];
    registered.extend([
        SWORD_CATEGORY.into(),
        AXE_CATEGORY.into(),
        BLUNT_CATEGORY.into(),
        SPEAR_CATEGORY.into(),
        BOW_CATEGORY.into(),
    ]);
    registered.extend(
        CATEGORIES
            .iter()
            .chain(AXE_CATEGORIES.iter())
            .chain(BLUNT_CATEGORIES.iter())
            .chain(SPEAR_CATEGORIES.iter())
            .chain(BOW_CATEGORIES.iter())
            .map(|(name, _)| (*name).into()),
    );
    registered.extend(
        [70, 71]
            .into_iter()
            .filter_map(crate::equipment::ammo_key)
            .map(str::to_owned),
    );
    for s in crate::equipment::stock() {
        registered.extend([s.view_key(), s.confirm_key()]);
        // Only the historical stiletto entry is a visible-menu compatibility
        // key. Old sword request strings remain accepted by from_key, without
        // consuming the original menu's bounded registration budget.
        if s.definition == 59 {
            registered.push(s.key.into());
        }
    }
    if armor_enabled {
        registered.push(ARMOR_CATEGORY.into());
        registered.extend(ARMOR_CATEGORIES.iter().map(|(name, _)| (*name).into()));
        for a in &crate::equipment::ARMORS {
            registered.extend([a.name.into(), a.confirm_key()]);
        }
    }
    if sale {
        registered.push(EQUIPMENT_SELL_KEY.into());
    }
    // Local complexity budget, not an original-client array capacity. Native
    // registration and cached browsing are exercised for every current product.
    if registered.len() > 192
        || registered
            .iter()
            .collect::<std::collections::BTreeSet<_>>()
            .len()
            != registered.len()
    {
        return Err(Error("invalid equipment menu registration"));
    }
    let mut listing = (registered.len() as u16).to_le_bytes().to_vec();
    for key in &registered {
        listing.extend(wire::cstring(key)?);
    }
    let shown = equipment_trade_page(EQUIPMENT_ROOT, armor_enabled, archery, sale)
        .ok_or(Error("missing equipment root"))?
        .0;
    batch(
        player,
        &[
            event(npc, 0x2a, &listing),
            event(npc, 0x2b, &script_body("#init", &page_source(&shown))?),
            event(npc, 0x61, &[]),
        ],
        false,
    )
}

pub fn equipment_navigation(
    player: u32,
    npc: u32,
    key: &str,
    armor_enabled: bool,
) -> Result<Vec<u8>> {
    equipment_client_navigation(player, npc, key, armor_enabled, true)
}
pub fn equipment_client_navigation(
    player: u32,
    npc: u32,
    key: &str,
    armor_enabled: bool,
    archery: bool,
) -> Result<Vec<u8>> {
    equipment_trade_navigation(player, npc, key, armor_enabled, archery, false)
}
pub fn equipment_trade_navigation(
    player: u32,
    npc: u32,
    key: &str,
    armor_enabled: bool,
    archery: bool,
    sale: bool,
) -> Result<Vec<u8>> {
    let (shown, notice) = equipment_trade_page(key, armor_enabled, archery, sale)
        .ok_or(Error("unsupported equipment page"))?;
    let mut events = vec![event(npc, 0x2b, &script_body(key, &page_source(&shown))?)];
    if let Some(text) = notice {
        events.push(event(player, 0x3c, &wire::cstring(&text)?));
    }
    events.push(event(npc, 0x61, &[]));
    batch(player, &events, false)
}

pub fn script_body(key: &str, source: &str) -> Result<Vec<u8>> {
    if !supported_key(key) && !["#init", "#close", "닫기"].contains(&key) {
        return Err(Error("unsupported native menu key"));
    }
    let key_bytes = wire::encode_ansi(key)?;
    let mut source = wire::encode_ansi(source)?;
    if key_bytes.is_empty() || key_bytes.len() > 64 || source.len() >= 1024 || source.contains(&0) {
        return Err(Error("native menu source exceeds fixed bounds"));
    }
    source.push(0);
    let mut body = wire::cstring(key)?;
    body.extend((source.len() as u32).to_le_bytes());
    body.push(3);
    body.extend(source);
    Ok(body)
}
pub fn open(player: u32, npc: u32, action: &str) -> Result<Vec<u8>> {
    open_actions(player, npc, &[action])
}
pub fn open_actions(player: u32, npc: u32, actions: &[&str]) -> Result<Vec<u8>> {
    if actions.is_empty()
        || actions.len() > 13
        || actions.iter().any(|a| !supported_key(a))
        || actions
            .iter()
            .collect::<std::collections::BTreeSet<_>>()
            .len()
            != actions.len()
    {
        return Err(Error("unsupported native menu action"));
    }
    let mut listing = (actions.len() as u16 + 3).to_le_bytes().to_vec();
    for key in ["#init", "#close"]
        .into_iter()
        .chain(actions.iter().copied())
        .chain(["닫기"])
    {
        listing.extend(wire::cstring(key)?);
    }
    let mut init = String::from("void main(){");
    for action in actions {
        init.push_str(&format!("AddKey(\"{action}\");"));
    }
    init.push_str("AddKey(\"닫기\");}");
    batch(
        player,
        &[
            event(npc, 0x2a, &listing),
            event(npc, 0x2b, &script_body("#init", &init)?),
            event(npc, 0x61, &[]),
        ],
        false,
    )
}
pub fn body(
    player: u32,
    npc: u32,
    key: &str,
    token: Option<[u32; 2]>,
    notice: Option<&str>,
    source: Option<&str>,
) -> Result<Vec<u8>> {
    let generated;
    let source = if let Some(source) = source {
        if token.is_some()
            || !matches!(
                (key, source),
                (BANK_KEY,BANK) | ("포션 구입", BUY) | ("닭고기 판매" | "전리품 판매" | EQUIPMENT_SELL_KEY, SELL)
            )
        {
            return Err(Error("unsupported native shop body"));
        }
        source
    } else if let Some([first, second]) = token {
        if [first, second]
            .iter()
            .any(|v| !(1..=0x7fff_ffff).contains(v))
        {
            return Err(Error("invalid native intent token"));
        }
        generated = format!("void main(){{SetEvent({first},{second});Exit();}}");
        &generated
    } else {
        EXIT
    };
    let mut events = vec![event(npc, 0x2b, &script_body(key, source)?)];
    if let Some(text) = notice {
        events.push(event(player, 0x3c, &wire::cstring(text)?));
    }
    events.push(event(npc, 0x61, &[]));
    batch(player, &events, false)
}
pub fn close(player: u32, npc: u32) -> Result<Vec<u8>> {
    batch(
        player,
        &[
            event(npc, 0x2b, &script_body("#close", EXIT)?),
            event(npc, 0x61, &[]),
        ],
        false,
    )
}
pub fn release(player: u32, npc: u32, notice: Option<&str>) -> Result<Vec<u8>> {
    let mut events = Vec::new();
    if let Some(text) = notice {
        events.push(event(player, 0x3c, &wire::cstring(text)?));
    }
    events.push(event(npc, 0x61, &[]));
    batch(player, &events, false)
}
