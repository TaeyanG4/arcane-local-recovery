//! SHOP is a versioned local runtime extension, not an original server opcode.
//! Stock event 0x46 uses the audited original 0x457b00 layout.
use crate::{
    Error, Result,
    wire::{self, Archive},
    world::{self, UNASSIGNED_ID},
};
use serde::{Deserialize, Serialize};
pub const MAGIC: u32 = 0x504f4853;
pub const POLICY: u32 = 2;
pub const BUY_PRICE: u32 = 25;
pub const MAGIC_BUY_PRICE: u32 = 35;
pub const MEAT_SELL_PRICE: u32 = 8;
const INT_MAX: u32 = 0x7fff_ffff;

#[derive(Clone, Debug, Deserialize)]
pub struct Wallet {
    pub session: u32,
    pub owner: u32,
    pub revision: u64,
    pub gold: u32,
}
impl Wallet {
    fn validate(&self) -> Result<()> {
        if self.session == 0
            || !(1..INT_MAX).contains(&self.owner)
            || self.revision > i64::MAX as u64
            || self.gold > INT_MAX
        {
            return Err(Error(
                "shop control identity or wallet outside supported range",
            ));
        }
        Ok(())
    }
    fn prefix(&self, version: u16, kind: u8, flags: u8) -> Vec<u8> {
        let mut out = MAGIC.to_le_bytes().to_vec();
        out.extend(version.to_le_bytes());
        out.extend([kind, flags]);
        out.extend(self.session.to_le_bytes());
        out.extend(self.owner.to_le_bytes());
        out.extend(self.revision.to_le_bytes());
        out.extend(self.gold.to_le_bytes());
        out
    }
}
fn open_kind() -> u8 {
    1
}
#[derive(Debug, Deserialize)]
pub struct Control {
    #[serde(flatten)]
    pub wallet: Wallet,
    #[serde(default = "open_kind")]
    pub kind: u8,
    #[serde(default)]
    pub epoch: u32,
    #[serde(default)]
    pub npc: u32,
    #[serde(default)]
    pub stock: u32,
    #[serde(default)]
    pub maximum: u32,
}
pub fn control(c: &Control) -> Result<Vec<u8>> {
    c.wallet.validate()?;
    let identity = (1..=INT_MAX).contains(&c.epoch)
        && (1..INT_MAX).contains(&c.npc)
        && (1..INT_MAX).contains(&c.stock);
    let (flags, policy, price) = if c.kind == 1 && [c.epoch, c.npc, c.stock, c.maximum] == [0; 4] {
        (0, 0, 0)
    } else if c.kind == 1 && identity && (1..=5).contains(&c.maximum) {
        (1, POLICY, BUY_PRICE)
    } else if c.kind == 2 && identity && c.maximum == 0 {
        (0, POLICY, 0)
    } else {
        return Err(Error("invalid shop control state"));
    };
    let mut out = c.wallet.prefix(1, c.kind, flags);
    for value in [c.epoch, c.npc, c.stock, policy, price, c.maximum] {
        out.extend(value.to_le_bytes());
    }
    wire::frame(b'#', &out)
}
/// Local SHOP v3: fixed HP slot0 / MP slot1. Both IDs are reserved even
/// when one row has zero capacity; one purchase closes the entire quote.
#[derive(Debug, Deserialize)]
pub struct PotionControl {
    #[serde(flatten)]
    pub wallet: Wallet,
    pub kind: u8,
    pub epoch: u32,
    pub npc: u32,
    pub health_stock: u32,
    pub health_maximum: u16,
    pub magic_stock: u32,
    pub magic_maximum: u16,
}
pub fn potion_control(c: &PotionControl) -> Result<Vec<u8>> {
    c.wallet.validate()?;
    if ![c.epoch, c.npc, c.health_stock, c.magic_stock]
        .iter()
        .all(|v| (1..INT_MAX).contains(v))
        || c.health_stock == c.magic_stock
        || c.health_maximum > 5
        || c.magic_maximum > 5
        || !matches!(c.kind, 1 | 2)
        || (c.kind == 1 && c.health_maximum == 0 && c.magic_maximum == 0)
        || (c.kind == 2 && (c.health_maximum != 0 || c.magic_maximum != 0))
    {
        return Err(Error("invalid dual-potion control state"));
    }
    let open = c.kind == 1;
    let mut out = c.wallet.prefix(3, c.kind, u8::from(open));
    for value in [
        c.epoch,
        c.npc,
        c.health_stock,
        POLICY,
        if open { BUY_PRICE } else { 0 },
        u32::from(c.health_maximum),
        c.magic_stock,
        if open { MAGIC_BUY_PRICE } else { 0 },
        u32::from(c.magic_maximum),
    ] {
        out.extend(value.to_le_bytes());
    }
    wire::frame(b'#', &out)
}
#[derive(Debug, Deserialize)]
pub struct SellControl {
    #[serde(flatten)]
    pub wallet: Wallet,
    pub kind: u8,
    pub epoch: u32,
    pub npc: u32,
}
pub fn sell_control(c: &SellControl) -> Result<Vec<u8>> {
    sale_control(c, 2)
}
pub fn loot_sell_control(c: &SellControl) -> Result<Vec<u8>> {
    sale_control(c, 4)
}
pub fn equipment_sell_control(c: &SellControl) -> Result<Vec<u8>> {
    sale_control(c, 5)
}
fn sale_control(c: &SellControl, version: u16) -> Result<Vec<u8>> {
    c.wallet.validate()?;
    if !(1..=3).contains(&c.kind)
        || !(1..=INT_MAX).contains(&c.epoch)
        || !(1..INT_MAX).contains(&c.npc)
    {
        return Err(Error("invalid sell control state"));
    }
    let open = c.kind == 1;
    let mut out = c.wallet.prefix(version, c.kind, if open { 3 } else { 2 });
    for value in [
        c.epoch,
        c.npc,
        0,
        u32::from(version),
        if open && version == 2 {
            MEAT_SELL_PRICE
        } else {
            0
        },
        u32::from(open),
    ] {
        out.extend(value.to_le_bytes());
    }
    wire::frame(b'#', &out)
}
#[derive(Debug, Serialize)]
pub struct SellIntent {
    pub flag: u8,
    pub item: u32,
    pub epoch: u32,
    pub definition: u32,
    pub quantity: u32,
    pub npc: u32,
}
pub fn parse_sell_intent(payload: &[u8]) -> Result<SellIntent> {
    let mut r = Archive::new(payload);
    if r.dword()? != 0x222 {
        return Err(Error("invalid sell intent opcode"));
    }
    let intent = SellIntent {
        flag: r.byte()?,
        item: r.dword()?,
        epoch: r.dword()?,
        definition: r.dword()?,
        quantity: r.dword()?,
        npc: r.dword()?,
    };
    r.finish()?;
    if !matches!(intent.flag, 1 | 2)
        || !(1..=INT_MAX).contains(&intent.epoch)
        || !(1..INT_MAX).contains(&intent.npc)
        || intent.flag == 2 && [intent.item, intent.definition, intent.quantity] != [0; 3]
    {
        return Err(Error("invalid sell intent identity"));
    }
    Ok(intent)
}
pub fn stock_body(npc: u32, stock: Option<u32>, maximum: u16, definition: u16) -> Result<Vec<u8>> {
    if !(1..INT_MAX).contains(&npc) {
        return Err(Error("invalid NPC stock owner"));
    }
    let mut body = if let Some(stock) = stock {
        if !(1..INT_MAX).contains(&stock)
            || !(definition == 191 || crate::creatures::is_loot(definition))
            || !(1..=if definition == 191 { 5 } else { 1 }).contains(&maximum)
        {
            return Err(Error("invalid stock item"));
        }
        let mut body = vec![0; 763];
        body[5..9].copy_from_slice(&stock.to_le_bytes());
        body[173..175].copy_from_slice(&definition.to_le_bytes());
        body[299..301].copy_from_slice(&maximum.to_le_bytes());
        body[719..721].copy_from_slice(&42u16.to_le_bytes());
        body
    } else {
        if maximum != 0 {
            return Err(Error("empty stock has nonzero maximum"));
        }
        vec![0; 721]
    };
    body[0] = 0x46;
    body[1..5].copy_from_slice(&npc.to_le_bytes());
    Ok(body)
}
pub fn stock_snapshot(player: u32, npc: u32, stock: Option<u32>, maximum: u16) -> Result<Vec<u8>> {
    let body = stock_body(npc, stock, maximum, 191)?;
    world::batch(player, &[world::event(npc, 0x46, &body[1..])], false)
}
/// Original event46 layout, fixed HP slot0 / MP slot1. The versioned
/// purchase guard must authorize both rows before this stock is sent in play.
/// An absent row remains empty even when the other row has stock.
pub fn potion_stock_body(
    npc: u32,
    health: Option<(u32, u16)>,
    magic: Option<(u32, u16)>,
) -> Result<Vec<u8>> {
    if !(1..INT_MAX).contains(&npc) {
        return Err(Error("invalid NPC stock owner"));
    }
    if health.is_none() && magic.is_none() {
        return stock_body(npc, None, 0, 191);
    }
    if health.zip(magic).is_some_and(|(h, m)| h.0 == m.0) {
        return Err(Error("duplicate potion stock identity"));
    }
    let mut body = vec![0; 763];
    body[0] = 0x46;
    body[1..5].copy_from_slice(&npc.to_le_bytes());
    body[719..721].copy_from_slice(&42u16.to_le_bytes());
    for (slot, definition, row) in [(0, 191u16, health), (1, 193u16, magic)] {
        if let Some((stock, maximum)) = row {
            if !(1..INT_MAX).contains(&stock) || !(1..=5).contains(&maximum) {
                return Err(Error("invalid potion stock item"));
            }
            let id_at = 5 + slot * 4;
            let definition_at = 173 + slot * 2;
            let quantity_at = 299 + slot * 2;
            body[id_at..id_at + 4].copy_from_slice(&stock.to_le_bytes());
            body[definition_at..definition_at + 2].copy_from_slice(&definition.to_le_bytes());
            body[quantity_at..quantity_at + 2].copy_from_slice(&maximum.to_le_bytes());
            // Event46 uses an explicit palette; full player loads instead
            // construct undyed consumables with 0xff. Match that appearance.
            body[257 + slot] = 0xff;
        }
    }
    Ok(body)
}
pub fn potion_stock_snapshot(
    player: u32,
    npc: u32,
    health: Option<(u32, u16)>,
    magic: Option<(u32, u16)>,
) -> Result<Vec<u8>> {
    let body = potion_stock_body(npc, health, magic)?;
    world::batch(player, &[world::event(npc, 0x46, &body[1..])], false)
}
pub fn clear_stock(player: u32, npc: u32) -> Result<Vec<u8>> {
    // Cancel the original cursor before replacing/freeing the NPC stock.
    let cancel: Vec<u8> = [UNASSIGNED_ID, UNASSIGNED_ID, 191, 1, player]
        .into_iter()
        .flat_map(u32::to_le_bytes)
        .collect();
    let body = stock_body(npc, None, 0, 191)?;
    world::batch(
        player,
        &[
            world::event(player, 0x20, &cancel),
            world::event(npc, 0x46, &body[1..]),
        ],
        false,
    )
}
