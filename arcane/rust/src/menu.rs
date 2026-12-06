//! Audited original NPC menu scripts and continuation packets. The world layer
//! owns intent tokens, expiration, revision checks and guarded runtime support.
use crate::{
    Error, Result, wire,
    world::{batch, event},
};

pub const FOOD_MEDICINE_KEY: &str = "식중독약 구입 (50골드)";
pub const KEYS: [&str; 13] = [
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
];
pub const EXIT: &str = "void main(){Exit();}";
pub const BUY: &str = "void main(){DoBuy();}";
pub const SELL: &str = "void main(){DoSell();}";

fn supported_key(key: &str) -> bool {
    KEYS.contains(&key)
        || crate::equipment::from_key(key).is_some()
        || crate::equipment::armor_from_key(key).is_some()
        || equipment_page(key, true).is_some()
}

pub const EQUIPMENT_ROOT: &str = "장비 목록";
pub const ARMOR_CATEGORY: &str = "가죽 방어구";
const SWORD_CATEGORY: &str = "검";
const AXE_CATEGORY: &str = "도끼";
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

// Navigation scripts may be cached and reexecuted by the original client.
// They contain no transaction or mutable selection; each purchase key names
// exactly one immutable product, then uses the existing single-use intent.
pub fn equipment_page(key: &str, armor_enabled: bool) -> Option<(Vec<String>, Option<String>)> {
    if key == EQUIPMENT_ROOT {
        let mut shown: Vec<String> = vec![SWORD_CATEGORY.into(), AXE_CATEGORY.into()];
        if armor_enabled {
            shown.push(ARMOR_CATEGORY.into());
        }
        return Some((shown, None));
    }
    if key == SWORD_CATEGORY || key == AXE_CATEGORY {
        let categories: &[(&str, &[u16])] = if key == SWORD_CATEGORY {
            &CATEGORIES
        } else {
            &AXE_CATEGORIES
        };
        let mut shown: Vec<String> = categories.iter().map(|(name, _)| (*name).into()).collect();
        shown.push(EQUIPMENT_ROOT.into());
        return Some((shown, None));
    }
    if armor_enabled {
        if key == ARMOR_CATEGORY {
            let mut shown: Vec<String> = crate::equipment::ARMORS
                .iter()
                .map(|a| a.name.into())
                .collect();
            shown.push(EQUIPMENT_ROOT.into());
            return Some((shown, None));
        }
        if let Some(a) = crate::equipment::ARMORS.iter().find(|a| a.name == key) {
            return Some((
                vec![
                    a.confirm_key(),
                    ARMOR_CATEGORY.into(),
                    EQUIPMENT_ROOT.into(),
                ],
                Some(format!(
                    "{}: {}골드 / 착용 힘{}. 구입하면 가방에 지급됩니다.{}",
                    a.name,
                    a.price,
                    a.strength,
                    if a.definition == 92 {
                        " 레깅은 부츠를 벗은 뒤 장착하세요."
                    } else {
                        ""
                    }
                )),
            ));
        }
    }
    for &(category, ids) in CATEGORIES.iter().chain(AXE_CATEGORIES.iter()) {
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

fn page_source(shown: &[String]) -> String {
    let mut source = String::from("void main(){RemoveAllKey();");
    for key in shown {
        source.push_str(&format!("AddKey(\"{key}\");"));
    }
    source.push_str("AddKey(\"닫기\");}");
    source
}

pub fn equipment_open(player: u32, npc: u32, armor_enabled: bool) -> Result<Vec<u8>> {
    let mut registered = vec![
        "#init".to_owned(),
        "#close".into(),
        "닫기".into(),
        EQUIPMENT_ROOT.into(),
    ];
    registered.extend([SWORD_CATEGORY.into(), AXE_CATEGORY.into()]);
    registered.extend(
        CATEGORIES
            .iter()
            .chain(AXE_CATEGORIES.iter())
            .map(|(name, _)| (*name).into()),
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
        for a in &crate::equipment::ARMORS {
            registered.extend([a.name.into(), a.confirm_key()]);
        }
    }
    if registered.len() > 64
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
    let shown = equipment_page(EQUIPMENT_ROOT, armor_enabled)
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
    let (shown, notice) =
        equipment_page(key, armor_enabled).ok_or(Error("unsupported equipment page"))?;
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
                ("포션 구입", BUY) | ("닭고기 판매" | "전리품 판매", SELL)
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
