//! Connection-local world migration. Entry, READY, movement and travel are
//! connected to real catalog/store contracts alongside inventory, combat,
//! native menus/trading and chat commands through a guarded TCP transport.
//! A transport failure must close this instance, never flush a pending position.
use crate::{
    Error, Result,
    fields::Catalog,
    rules::{self, CAT_ABILITY},
    store::{
        self, SaveUpdate, SavedCharacter, Store,
        combat::{Corpse, Encounter},
        npcs::Npc,
    },
    wire::Archive,
    world::{self, Character, Item},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
mod arrows;
mod combat;
mod commands;
mod dialogue;
mod inventory;
mod medicine;
mod monsters;
mod spells;
mod vitals;

#[derive(Clone, Debug, Serialize)]
struct HeldItem {
    #[serde(flatten)]
    item: Item,
    #[serde(skip_serializing_if = "Option::is_none")]
    corpse_id: Option<u32>,
}

pub type Frames = Vec<Vec<u8>>;
pub struct PacketReply {
    pub handled: bool,
    pub frames: Frames,
}
#[derive(Clone, Copy, Debug, Deserialize)]
pub struct Clock {
    pub monotonic: f64,
    pub epoch_ms: i64,
}
impl Clock {
    fn validate(self) -> Result<()> {
        if !self.monotonic.is_finite() || self.monotonic < 0.0 || self.epoch_ms < 0 {
            return Err(Error("invalid world clock"));
        }
        Ok(())
    }
}
#[derive(Clone, Copy, Debug)]
pub enum Travel {
    Entry { local: bool },
    Edge,
    Teleport([u16; 3]),
    Portal(u32),
}
#[derive(Clone, Default)]
struct Population {
    encounters: Vec<Encounter>,
    npcs: Vec<Npc>,
    corpses: Vec<Corpse>,
}
struct Pending {
    character: SavedCharacter,
    population: Population,
    deadline: f64,
    kind: Travel,
    origin: Option<(String, [u16; 3])>,
    committed: bool,
}
#[derive(Serialize)]
pub struct Snapshot<'a> {
    pub character: &'a SavedCharacter,
    pub ready: bool,
    pub pending_map: Option<&'a str>,
    pub portal_occupied: &'a BTreeSet<u32>,
    pub teleport_origin: &'a Option<(String, [u16; 3])>,
    pub client_effects: &'a BTreeMap<u32, i64>,
    held_item: &'a Option<HeldItem>,
    open_corpse_id: Option<u32>,
    targets: Vec<&'a Encounter>,
    corpses: &'a [Corpse],
    native: &'a Option<dialogue::Context>,
    shop: &'a Option<dialogue::trading::Quote>,
    interaction: &'a Option<dialogue::conversation::ChatContext>,
    motion_mode: u8,
    speed_multiplier: u8,
    speed_bonus: i16,
    casting_target: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    medicine_cast: Option<u32>,
    projectiles: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    arrows: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    monsters: Option<&'a BTreeMap<u32, monsters::Brain>>,
}
pub struct LocalWorld<'a> {
    store: &'a Store,
    catalog: &'a Catalog,
    character: SavedCharacter,
    ready: bool,
    entered: bool,
    pending: Option<Pending>,
    population: Population,
    portal_occupied: BTreeSet<u32>,
    teleport_origin: Option<(String, [u16; 3])>,
    effect_deadlines: BTreeMap<u32, (i64, f64)>,
    pending_effects: Option<BTreeMap<u32, i64>>,
    client_effects: BTreeMap<u32, i64>,
    motion_mode: u8,
    speed_multiplier: u8,
    speed_bonus: i16,
    last_edge: Option<(u8, Option<(u16, u16)>)>,
    held_item: Option<HeldItem>,
    open_corpse_id: Option<u32>,
    last_hit: f64,
    last_melee: f64,
    last_heal: f64,
    cast_interrupt_notice_at: Option<f64>,
    loot_hint_shown: bool,
    cooldowns: Vec<combat::Cooldown>,
    counter_attacks: Vec<(f64, u32, i64)>,
    windup: Option<spells::Windup>,
    medical_windup: Option<medicine::Windup>,
    projectiles: Vec<spells::Flight>,
    projectile_control: bool,
    next_projectile_token: u32,
    arrows: Vec<arrows::Flight>,
    arrow_control: bool,
    regional_hunt: bool,
    vitals_enabled: bool,
    vitals_epoch: u32,
    next_arrow_token: u32,
    spell_ready_at: f64,
    monster_ai: bool,
    monsters: BTreeMap<u32, monsters::Brain>,
    native_enabled: bool,
    native: Option<dialogue::Context>,
    native_epoch: u64,
    native_used_tokens: BTreeSet<[u32; 2]>,
    token_source: fn() -> Result<[u32; 2]>,
    native_shop_enabled: bool,
    native_sell_enabled: bool,
    native_potions_enabled: bool,
    native_loot_shop_enabled: bool,
    session_id: u32,
    shop_epoch: u32,
    shop: Option<dialogue::trading::Quote>,
    request_key_source: fn() -> Result<String>,
    interaction: Option<dialogue::conversation::ChatContext>,
    interaction_epoch: u64,
    chat_key_source: fn() -> Result<String>,
}
fn update(c: &SavedCharacter) -> SaveUpdate {
    SaveUpdate {
        id: c.actor.id,
        revision: c.revision,
        map: c.actor.map.clone(),
        x: c.actor.x,
        y: c.actor.y,
        z: c.actor.z,
        battle_mode: c.actor.battle_mode,
        hp: c.actor.hp,
        experience: c.experience,
        kills: c.kills,
    }
}
fn npc_actor(
    id: u32,
    definition: u16,
    name: &str,
    map: &str,
    point: [u16; 3],
    hp: u16,
) -> Character {
    Character {
        id: 0,
        slot: 0,
        object_id: id,
        appearance: if definition == 209 {
            [10, 12, 12, 11, 0, 9, 0, 4, 0, 0, 0, 0, 0]
        } else {
            [11, 14, 14, 12, 0, 9, 0, 4, 0, 0, 0, 0, 0]
        },
        name: name.into(),
        map: map.into(),
        x: point[0],
        y: point[1],
        z: point[2],
        hp,
        battle_mode: 0,
        mp: 100,
        nutrition: None,
        npc: true,
        creature: Some(definition),
        base_points: crate::creatures::native_points(definition),
        knowledge_xp: None,
        items: None,
        active_effects: vec![],
        map_container: 0,
        map_slot: 0,
    }
}
fn creature_name(definition: u16) -> &'static str {
    crate::creatures::profile(definition).map_or("알 수 없는 생물", |p| p.name)
}
impl Population {
    fn frame(&self, c: &SavedCharacter) -> Result<Vec<u8>> {
        let mut events = vec![world::spawn(&c.actor, false)?];
        for n in &self.npcs {
            events.push(world::spawn(
                &npc_actor(
                    n.wire_id,
                    n.definition_id,
                    &n.display_name,
                    &n.map,
                    [n.x, n.y, n.z],
                    65535,
                ),
                false,
            )?);
        }
        for n in self.encounters.iter().filter(|n| n.state == "alive") {
            events.push(world::spawn(
                &npc_actor(
                    n.wire_id,
                    n.definition_id,
                    creature_name(n.definition_id),
                    &n.map,
                    [n.x, n.y, n.z],
                    n.hp,
                ),
                false,
            )?);
        }
        for n in &self.corpses {
            events.push(world::spawn(
                &npc_actor(
                    n.wire_id,
                    n.definition_id,
                    creature_name(n.definition_id),
                    &n.map,
                    [n.x, n.y, n.z],
                    n.hp,
                ),
                false,
            )?);
        }
        world::batch(c.actor.object_id, &events, true)
    }
}
impl<'a> LocalWorld<'a> {
    pub fn new(store: &'a Store, catalog: &'a Catalog, character: SavedCharacter) -> Result<Self> {
        let f = catalog.get(&character.actor.map)?;
        let c = &character.actor;
        if !f.contains(c.x.into(), c.y.into(), c.z.into()) {
            return Err(Error("saved position outside field"));
        }
        let portal_occupied = catalog
            .portals(&f.id)?
            .iter()
            .filter(|p| p.contains(c.x.into(), c.y.into(), c.z.into()))
            .map(|p| p.event_id)
            .collect();
        Ok(Self {
            store,
            catalog,
            character,
            ready: false,
            entered: false,
            pending: None,
            population: Population::default(),
            portal_occupied,
            teleport_origin: None,
            effect_deadlines: BTreeMap::new(),
            pending_effects: None,
            client_effects: BTreeMap::new(),
            motion_mode: 0,
            speed_multiplier: 1,
            speed_bonus: 0,
            last_edge: None,
            held_item: None,
            open_corpse_id: None,
            last_hit: -100.0,
            last_melee: -100.0,
            last_heal: 0.0,
            cast_interrupt_notice_at: None,
            loot_hint_shown: false,
            cooldowns: vec![],
            counter_attacks: vec![],
            windup: None,
            medical_windup: None,
            projectiles: vec![],
            projectile_control: false,
            next_projectile_token: 1,
            arrows: vec![],
            arrow_control: false,
            regional_hunt: false,
            vitals_enabled: false,
            vitals_epoch: 0,
            next_arrow_token: 1,
            spell_ready_at: 0.0,
            monster_ai: false,
            monsters: BTreeMap::new(),
            native_enabled: false,
            native: None,
            native_epoch: 0,
            native_used_tokens: BTreeSet::new(),
            token_source: dialogue::random_token,
            native_shop_enabled: false,
            native_sell_enabled: false,
            native_potions_enabled: false,
            native_loot_shop_enabled: false,
            session_id: 1,
            shop_epoch: 0,
            shop: None,
            request_key_source: dialogue::trading::random_request_key,
            interaction: None,
            interaction_epoch: 0,
            chat_key_source: dialogue::conversation::random_chat_key,
        })
    }
    pub fn snapshot(&self) -> Snapshot<'_> {
        Snapshot {
            character: &self.character,
            ready: self.ready,
            pending_map: self
                .pending
                .as_ref()
                .map(|p| p.character.actor.map.as_str()),
            portal_occupied: &self.portal_occupied,
            teleport_origin: &self.teleport_origin,
            client_effects: &self.client_effects,
            held_item: &self.held_item,
            open_corpse_id: self.open_corpse_id,
            targets: self
                .population
                .encounters
                .iter()
                .filter(|e| e.state == "alive")
                .collect(),
            corpses: &self.population.corpses,
            native: &self.native,
            shop: &self.shop,
            interaction: &self.interaction,
            motion_mode: self.motion_mode,
            speed_multiplier: self.speed_multiplier,
            speed_bonus: self.speed_bonus,
            casting_target: self.windup.as_ref().map(|s| s.target.wire_id),
            medicine_cast: self.medical_windup.as_ref().map(|s| s.ability),
            projectiles: self.projectiles.len(),
            arrows: self.arrow_control.then_some(self.arrows.len()),
            monsters: self.monster_ai.then_some(&self.monsters),
        }
    }
    pub(crate) fn say(&self, text: &str) -> Result<Vec<u8>> {
        world::message(self.character.actor.object_id, text)
    }
    fn prepare_population(&self, map: &str, clock: Clock) -> Result<Population> {
        let owner = self.character.actor.id;
        let mut encounters = if (map == "OLD" && !self.arrow_control)
            || (store::combat::regional_map(map) && !self.regional_hunt)
        {
            vec![]
        } else {
            self.store.ensure_encounters(owner, map)?
        };
        for row in &mut encounters {
            if let Some(due) = row
                .respawn_due_epoch_ms
                .filter(|due| row.state == "cooldown" && *due <= clock.epoch_ms)
            {
                *row = self.store.respawn_encounter(
                    owner,
                    &row.spawn_key,
                    row.generation,
                    due,
                    clock.epoch_ms,
                )?;
            }
        }
        let npcs = if self.arrow_control {
            self.store.ensure_city_npcs(owner, map)?
        } else {
            self.store.ensure_npcs(owner, map)?
        };
        let corpses = if store::combat::regional_map(map) && !self.regional_hunt {
            vec![]
        } else {
            self.store.load_corpses(owner, map, clock.epoch_ms)?
        };
        Ok(Population {
            encounters,
            npcs,
            corpses,
        })
    }
    fn bind_effect(&mut self, c: &SavedCharacter, clock: Clock) {
        self.effect_deadlines.retain(|ability, (generation, _)| {
            c.effects
                .iter()
                .any(|e| e.ability_id == *ability && e.generation == *generation)
        });
        for e in &c.effects {
            self.effect_deadlines
                .entry(e.ability_id)
                .or_insert_with(|| {
                    let remaining = ((e.expires_at_epoch_ms.saturating_sub(clock.epoch_ms)) as f64
                        / 1000.0)
                        .clamp(
                            0.0,
                            rules::support_duration_ms(e.ability_id).unwrap_or(0) as f64 / 1000.0,
                        );
                    (e.generation, clock.monotonic + remaining)
                });
        }
    }
    fn prepare_effects(&mut self, c: &SavedCharacter, clock: Clock) {
        self.pending_effects = Some(
            c.effects
                .iter()
                .map(|e| (e.ability_id, e.generation))
                .collect(),
        );
        self.client_effects.clear();
        self.motion_mode = 0;
        self.speed_bonus = 0;
        self.bind_effect(c, clock);
    }
    fn effects_due(&self, clock: Clock) -> Vec<u32> {
        self.effect_deadlines
            .iter()
            .filter_map(|(ability, (g, due))| {
                (clock.monotonic >= *due
                    && self
                        .character
                        .effects
                        .iter()
                        .any(|e| e.ability_id == *ability && e.generation == *g))
                .then_some(*ability)
            })
            .collect()
    }
    fn remove_effect(&mut self, ability: u32, generation: i64, out: &mut Frames) -> Result<()> {
        if self
            .effect_deadlines
            .get(&ability)
            .is_some_and(|(g, _)| *g == generation)
        {
            self.effect_deadlines.remove(&ability);
        }
        if self.client_effects.get(&ability) == Some(&generation) {
            out.push(world::batch(
                self.character.actor.object_id,
                &[world::ability_effect(
                    self.character.actor.object_id,
                    0x1d,
                    ability,
                )?],
                false,
            )?);
            self.client_effects.remove(&ability);
        }
        Ok(())
    }
    fn sync_speed(&mut self, out: &mut Frames) -> Result<()> {
        let bonus = 3 * i16::from(1 + self.motion_mode) * i16::from(self.speed_multiplier - 1);
        if bonus != self.speed_bonus {
            out.push(world::batch(
                self.character.actor.object_id,
                &[world::movement_speed_delta(
                    self.character.actor.object_id,
                    bonus - self.speed_bonus,
                )?],
                false,
            )?);
        }
        self.speed_bonus = bonus;
        Ok(())
    }
    fn finish_effects(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let Some(effects) = self.pending_effects.take() else {
            return Ok(());
        };
        self.client_effects = effects;
        self.sync_speed(out)?;
        if self
            .character
            .effects
            .iter()
            .any(|e| self.client_effects.get(&e.ability_id) != Some(&e.generation))
        {
            return Err(Error("active effect changed during population; reconnect"));
        }
        self.bind_effect(&self.character.clone(), clock);
        for (ability, g) in self.client_effects.clone() {
            if !self
                .character
                .effects
                .iter()
                .any(|e| e.ability_id == ability && e.generation == g)
            {
                self.remove_effect(ability, g, out)?;
            }
        }
        Ok(())
    }
    pub fn enter(&mut self, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        if self.entered {
            return Err(Error("world already entered"));
        }
        self.character = self
            .store
            .expire_support(
                self.character.actor.id,
                self.character.revision,
                clock.epoch_ms,
                &[],
            )?
            .0;
        let population = self.prepare_population(&self.character.actor.map, clock)?;
        let frame = population.frame(&self.character)?;
        let message = if self.arrow_control {
            self.say(self.location_guidance(&population))?
        } else {
            self.say(&format!(
                "로컬 필드 입장. I 소지품 지도 우클릭 / !map / !help{}",
                if population.npcs.is_empty() {
                    ""
                } else if self.character.actor.map == "M07" {
                    " / 카림 약국 (6887,7031), talk karim / 야흐야 무구점 (6323,6935), 스틸레토우"
                } else if self.character.actor.map == "I09" {
                    " / 떠돌이 약장수 (5360,7120), talk drugseller"
                } else {
                    " / 수련 조교 클릭 또는 !talk 조교"
                }
            ))?
        };
        self.prepare_effects(&self.character.clone(), clock);
        self.install_population(population, clock);
        self.last_heal = clock.monotonic;
        // Every new connection waits at least the spell interval. Reconnecting
        // cannot bypass a prior connection's remaining cast cooldown.
        self.spell_ready_at = clock.monotonic + crate::rules::FIREBALL_INTERVAL;
        self.entered = true;
        Ok(vec![frame, message])
    }
    // Show services that are actually present, including legacy/custom saves.
    // Old comparison clients retain their frozen v21 text above.
    fn location_guidance(&self, population: &Population) -> &'static str {
        let has = |key| population.npcs.iter().any(|npc| npc.npc_key == key);
        if has("K07/instructor") {
            "수련 조교와 상인을 왼쪽 클릭해 대화하세요. C: 전투/평화 전환, I: 소지품."
        } else if has("L12/jamie") {
            "제이미를 왼쪽 클릭하면 물약을 살 수 있습니다. I: 소지품."
        } else if has("M07/karim") && has("M07/yahya") {
            "카림은 물약, 야흐야는 무기와 방어구를 판매합니다. 상인을 왼쪽 클릭하세요."
        } else if has("I09/drugseller") {
            "떠돌이 약장수를 왼쪽 클릭하면 물약을 살 수 있습니다. I: 소지품."
        } else if !population.encounters.is_empty() {
            "C 키로 전투 모드를 바꾸고 가까운 적을 왼쪽 클릭해 공격하세요."
        } else {
            "I 키로 소지품을 열고 지도를 오른쪽 클릭하면 주변을 살펴볼 수 있습니다."
        }
    }
    fn timeout(&self, clock: Clock) -> Result<()> {
        if self
            .pending
            .as_ref()
            .is_some_and(|p| clock.monotonic >= p.deadline)
        {
            return Err(Error(
                "map entry timed out; reconnect from committed position",
            ));
        }
        Ok(())
    }
    pub fn tick_effect(&mut self, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        self.timeout(clock)?;
        let mut out = vec![];
        if self.pending.is_none() && self.ready {
            let (c, expired) = self.store.expire_support(
                self.character.actor.id,
                self.character.revision,
                clock.epoch_ms,
                &self.effects_due(clock),
            )?;
            self.publish(c, clock, &mut out)?;
            for (ability, g) in expired {
                self.remove_effect(ability, g, &mut out)?;
            }
        }
        Ok(out)
    }
    pub fn travel(
        &mut self,
        destination: &str,
        direction: u8,
        kind: Travel,
        clock: Clock,
    ) -> Result<Frames> {
        clock.validate()?;
        self.timeout(clock)?;
        if self.holding_equipment() {
            return Ok(vec![self.say("장비를 먼저 놓거나 취소한 뒤 이동하세요.")?]);
        }
        if self.pending.is_some() {
            return Ok(vec![]);
        }
        if !self.ready {
            return Ok(vec![self.say("필드 입장 처리가 끝난 뒤 다시 이동하세요.")?]);
        }
        let mut out = self.tick_effect(clock)?;
        if destination.eq_ignore_ascii_case(&self.character.actor.map)
            && matches!(kind, Travel::Entry { .. } | Travel::Edge)
        {
            out.push(self.say("이미 이 지도에 있습니다.")?);
            return Ok(out);
        }
        let dest = self.catalog.get(destination)?;
        let c = &self.character.actor;
        let point = match kind {
            Travel::Entry { .. } => dest.entry_point()?,
            Travel::Edge => {
                self.catalog
                    .crossing_point(&c.map, &dest.id, direction, c.x.into(), c.y.into())?
            }
            Travel::Teleport(point) => {
                if dest.id != c.map
                    || !dest.contains(point[0].into(), point[1].into(), point[2].into())
                {
                    return Err(Error("teleport must stay inside current field"));
                }
                point.map(i32::from)
            }
            Travel::Portal(id) => {
                self.catalog.get(&c.map)?;
                let p = self
                    .catalog
                    .portals(&c.map)?
                    .iter()
                    .find(|p| p.event_id == id)
                    .ok_or(Error("unknown portal"))?;
                if p.destination != dest.id || !p.contains(c.x.into(), c.y.into(), c.z.into()) {
                    return Err(Error("portal source or destination mismatch"));
                }
                p.point
            }
        };
        let mut candidate = self.character.clone();
        candidate.actor.map = dest.id.clone();
        candidate.actor.x = point[0] as u16;
        candidate.actor.y = point[1] as u16;
        candidate.actor.z = point[2] as u16;
        candidate.actor.battle_mode = 0;
        let population = self.prepare_population(&dest.id, clock)?;
        let load = world::map_change(&candidate.actor, direction)?;
        let frame = population.frame(&candidate)?;
        let origin = if matches!(kind, Travel::Teleport(_)) {
            Some((c.map.clone(), [c.x, c.y, c.z]))
        } else {
            None
        };
        self.cancel_drag(false, &mut out)?;
        self.close_native(None, true, clock, &mut out)?;
        self.close_interaction();
        self.prepare_effects(&candidate, clock);
        self.cancel_casts();
        self.cancel_projectiles(&mut out)?;
        self.pending = Some(Pending {
            character: candidate,
            population,
            deadline: clock.monotonic + 60.0,
            kind,
            origin,
            committed: false,
        });
        out.extend([load, frame]);
        Ok(out)
    }
    fn complete_travel(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        let p = self.pending.as_ref().ok_or(Error("no pending travel"))?;
        // Keep the old committed snapshot and pending request intact if SQL fails.
        let (updated, _) = self.store.complete_travel_with_effects(
            &update(&p.character),
            clock.epoch_ms,
            &self.effects_due(clock),
        )?;
        // Keep the loading barrier through publication. In particular, the
        // wallet must wait for the READY reconciliation below, not precede it.
        self.publish(updated, clock, out)?;
        let p = self
            .pending
            .take()
            .ok_or(Error("pending travel disappeared"))?;
        self.install_population(p.population, clock);
        self.last_hit = -100.0;
        self.last_melee = -100.0;
        self.last_heal = clock.monotonic;
        self.teleport_origin = p.origin;
        self.last_edge = None;
        let c = &self.character.actor;
        self.portal_occupied = self
            .catalog
            .portals(&c.map)?
            .iter()
            .filter(|p| p.contains(c.x.into(), c.y.into(), c.z.into()))
            .map(|p| p.event_id)
            .collect();
        let message = if self.teleport_origin.is_some() {
            format!(
                "순간이동 완료: {} ({}, {}, {}). tp back으로 직전 위치 복귀.",
                c.map, c.x, c.y, c.z
            )
        } else if self.arrow_control {
            self.location_guidance(&self.population).to_string()
        } else {
            let f = self.catalog.get(&c.map)?;
            let label = match p.kind {
                Travel::Portal(_) => "원본 포탈 이동",
                Travel::Entry { local: true } => "로컬 여행",
                _ => "지도 이동",
            };
            format!(
                "{} {} 진입 및 위치 저장 완료. {label}. exits로 연결 지도를 확인하세요.",
                f.id,
                if f.name.is_empty() { &f.id } else { &f.name }
            )
        };
        out.push(self.say(&message)?);
        if self.arrow_control && self.store.journey_status(c.id)?.state == "active" {
            out.push(self.say(&self.journey_notice()?)?);
        }
        Ok(())
    }
    pub fn packet(&mut self, payload: &[u8], clock: Clock) -> Result<PacketReply> {
        clock.validate()?;
        self.timeout(clock)?;
        if !self.entered {
            return Err(Error("world entry has not started"));
        }
        let opcode = Archive::new(payload).dword()?;
        let mut out = vec![];
        if opcode == 0x23a {
            // The original 447390/458910 completion sender also runs after
            // local party/guild scripts. Without event61, 58173c stays set
            // and 48bd30 rejects every visible menu hit, including Exit.
            // This is a presentation acknowledgement, never a quest intent.
            let mut r = Archive::new(payload);
            r.dword()?;
            if r.byte()? != 0 {
                return Err(Error("invalid script completion flag"));
            }
            r.finish()?;
            if self.ready && self.pending.is_none() {
                let player = self.character.actor.object_id;
                out.push(world::batch(
                    player,
                    &[world::event(player, 0x61, &[])],
                    false,
                )?);
            }
            return Ok(PacketReply {
                handled: true,
                frames: out,
            });
        }
        if opcode == 0x383 {
            self.native_ack(payload)?;
            return Ok(PacketReply {
                handled: true,
                frames: out,
            });
        }
        // Original client control traffic, not inventory or gameplay intents.
        // 446b60 emits a bodyless timer notice. 4787d0/478810 emit the full
        // actor+45e4 state mask through4468f0, even when several bits are set.
        // This local server has no consumer for these client-side flags yet.
        // 0335's nonzero meaning remains unresolved; only the observed zero
        // bootstrap from actor+45dc is a supported no-op.
        if matches!(opcode, 0x249 | 0x24b | 0x335) {
            let mut r = Archive::new(payload);
            r.dword()?;
            let value = if opcode == 0x249 { 0 } else { r.dword()? };
            r.finish()?;
            if opcode != 0x335 || value == 0 {
                return Ok(PacketReply {
                    handled: true,
                    frames: out,
                });
            }
        }
        if self.expire_native(clock, &mut out)? {
            return Ok(PacketReply {
                handled: true,
                frames: out,
            });
        }
        self.advance_monsters(clock, &mut out)?;
        let frames = self.packet_inner(payload, clock)?;
        let handled = frames.is_some();
        out.extend(frames.unwrap_or_default());
        Ok(PacketReply {
            handled,
            frames: out,
        })
    }
    fn packet_inner(&mut self, payload: &[u8], clock: Clock) -> Result<Option<Frames>> {
        clock.validate()?;
        self.timeout(clock)?;
        if !self.entered {
            return Err(Error("world entry has not started"));
        }
        let mut r = Archive::new(payload);
        let opcode = r.dword()?;
        let mut out = vec![];
        if opcode == 0x370 {
            let group = r.word()?;
            r.finish()?;
            if group == 65535 {
                let committed_return = self.pending.as_ref().is_some_and(|p| p.committed);
                if committed_return {
                    self.pending = None;
                }
                let generation = if self.pending.is_some() {
                    self.complete_travel(clock, &mut out)?;
                    vec![]
                } else {
                    let (c, g) = self.store.expire_support(
                        self.character.actor.id,
                        self.character.revision,
                        clock.epoch_ms,
                        &self.effects_due(clock),
                    )?;
                    self.publish(c, clock, &mut out)?;
                    g
                };
                self.ready = true;
                if self.pending_effects.is_some() {
                    self.finish_effects(clock, &mut out)?;
                } else {
                    for (ability, g) in generation {
                        self.remove_effect(ability, g, &mut out)?;
                    }
                }
                self.drain_loot(clock, &mut out)?;
                self.shop_wallet(&mut out)?;
                self.send_vitals(&mut out)?;
            }
            return Ok(Some(out));
        }
        if self.pending.is_some() || !self.ready && matches!(opcode, 0x21c | 0x239 | 0x231 | 0x21e)
        {
            return Ok(Some(out));
        }
        let f = self.catalog.get(&self.character.actor.map)?;
        let extent = [f.width as u16, f.height as u16];
        let mut candidate = update(&self.character);
        match opcode {
            0x221 if self.native_shop_enabled => {
                self.native_buy(payload, clock, &mut out)?;
                return Ok(Some(out));
            }
            0x222 if self.native_shop_enabled => {
                if !self.native_sell_enabled {
                    return Err(Error("native sale is not enabled"));
                }
                self.native_sell(payload, clock, &mut out)?;
                return Ok(Some(out));
            }
            0x226 if self.native_enabled => {
                self.native_body(payload, clock, &mut out)?;
                return Ok(Some(out));
            }
            0x242 if self.native_enabled => {
                self.native_intent(payload, clock, &mut out)?;
                return Ok(Some(out));
            }
            0x23e | 0x232 | 0x230 => return self.drag_packet(opcode, payload, clock).map(Some),
            0x224 => return self.transfer_corpse_packet(payload, clock).map(Some),
            0x229 => return self.cancel_item_packet(payload).map(Some),
            0x32c => {
                let owner = r.dword()?;
                r.finish()?;
                if self.population.corpses.iter().any(|c| c.wire_id == owner) {
                    return self.corpse_stock(owner, clock).map(Some);
                }
                if self.native_shop_enabled {
                    self.native_stock(owner, clock, &mut out)?;
                    return Ok(Some(out));
                }
                return Ok(None);
            }
            0x21c => {
                let (x, y, z, mode) = world::parse_position(payload, extent)?;
                candidate.x = x;
                candidate.y = y;
                candidate.z = z;
                candidate.battle_mode = mode;
            }
            0x239 => {
                let point = [r.dword()? as i32, r.dword()? as i32, r.dword()? as i32];
                r.finish()?;
                if !f.contains(point[0], point[1], point[2]) {
                    return Err(Error("movement outside local field"));
                }
                if point == [candidate.x, candidate.y, candidate.z].map(i32::from) {
                    out.extend(self.check_edge(clock)?);
                    return Ok(Some(out));
                }
                candidate.x = point[0] as u16;
                candidate.y = point[1] as u16;
                candidate.z = point[2] as u16;
            }
            0x231 => {
                let a = world::parse_action(payload, extent)?;
                if a.kind == 2 {
                    if let [world::Argument::Object(id)] = &a.args[..] {
                        if self.population.npcs.iter().any(|n| n.wire_id == *id) {
                            self.open_native(*id, clock, &mut out)?;
                            return Ok(Some(out));
                        }
                    }
                }
                if a.kind == 2
                    && matches!(&a.args[..],[world::Argument::Object(id)] if self.population.corpses.iter().any(|c|c.wire_id==*id))
                {
                    return Ok(Some(out));
                }
                if a.kind == 4 {
                    return self.use_action(&a, clock).map(Some);
                }
                if a.kind == 1 {
                    if let [world::Argument::Object(id)] = &a.args[..] {
                        if self
                            .population
                            .encounters
                            .iter()
                            .any(|e| e.state == "alive" && e.wire_id == *id)
                        {
                            if self.items()?.iter().any(|i| {
                                rules::sword_requirement(i.definition_id).is_some()
                                    && i.container == 1
                            }) && (a.motion_mode != 0 || !a.path.is_empty())
                            {
                                return Ok(Some(vec![self.say(
                                    "먼저 가까운 바닥으로 이동해 멈춘 뒤 대상을 다시 선택하세요.",
                                )?]));
                            }
                            return self.attack(Some(*id), clock).map(Some);
                        }
                    }
                }
                if a.kind != 9 {
                    return Ok(Some(vec![self.say("이 행동은 아직 복원되지 않았습니다.")?]));
                }
                self.cancel_casts();
                if a.motion_mode <= 1 {
                    self.motion_mode = a.motion_mode;
                    self.sync_speed(&mut out)?;
                }
                candidate.x = a.x;
                candidate.y = a.y;
            }
            0x21e | 0x238 => {
                if r.byte()? != 0 {
                    return Err(Error("invalid motion/preference flag"));
                }
                let mode = r.byte()?;
                r.finish()?;
                if mode > 1 {
                    return Err(Error("invalid motion/preference mode"));
                }
                self.medical_windup = None;
                if opcode == 0x21e {
                    out.push(world::batch(
                        self.character.actor.object_id,
                        &[world::event(self.character.actor.object_id, 0x0d, &[mode])],
                        false,
                    )?);
                    self.motion_mode = mode;
                    self.sync_speed(&mut out)?;
                }
                return Ok(Some(out));
            }
            0x320 | 0x228 => {
                let text = crate::wire::decode_ansi(r.cstring_bytes()?)?;
                r.finish()?;
                out.extend(self.command(text.trim_matches(dialogue::conversation::space), clock)?);
                return Ok(Some(out));
            }
            _ => return Ok(None),
        }
        let updated = self.store.save(&candidate)?;
        self.publish(updated, clock, &mut out)?;
        // Owner movement is never echoed and its future endpoint is not saved.
        out.extend(self.check_edge(clock)?);
        Ok(Some(out))
    }

    fn check_edge(&mut self, clock: Clock) -> Result<Frames> {
        if !self.ready || self.pending.is_some() {
            return Ok(vec![]);
        }
        let c = &self.character.actor;
        let occupied: BTreeSet<u32> = self
            .catalog
            .portals(&c.map)?
            .iter()
            .filter(|p| p.contains(c.x.into(), c.y.into(), c.z.into()))
            .map(|p| p.event_id)
            .collect();
        let entered: Vec<u32> = occupied
            .difference(&self.portal_occupied)
            .copied()
            .collect();
        self.portal_occupied = occupied;
        if !entered.is_empty() {
            if self.portal_occupied.len() != 1 {
                return Ok(vec![self.say(
                    "이동 지점이 겹쳐 이동하지 않았습니다. 밖으로 나와 다시 접근하세요.",
                )?]);
            }
            let id = entered[0];
            let destination = self
                .catalog
                .portals(&c.map)?
                .iter()
                .find(|p| p.event_id == id)
                .ok_or(Error("portal disappeared"))?
                .destination
                .clone();
            return self
                .travel_or_notice(&destination, 0, Travel::Portal(id), clock)
                .map(|(frames, _)| frames);
        }
        if !self.portal_occupied.is_empty() {
            return Ok(vec![]);
        }
        let f = self.catalog.get(&c.map)?;
        let Some(edge) = f.edge(c.x.into(), c.y.into()) else {
            self.last_edge = None;
            return Ok(vec![]);
        };
        let tile = (c.x / 32, c.y / 32);
        if matches!(self.last_edge,Some((e,p)) if e==edge && (p.is_none() || p==Some(tile))) {
            return Ok(vec![]);
        }
        let Some(destination) = f.neighbors[edge as usize].clone() else {
            return Ok(vec![]);
        };
        self.last_edge = Some((edge, None));
        if self.holding_equipment() {
            return Ok(vec![self.say(
                "장비를 먼저 놓거나 취소한 뒤 지도 가장자리로 이동하세요.",
            )?]);
        }
        if destination == f.id {
            return Ok(vec![
                self.say("이 방향은 같은 지도에 연결되어 있어 이동하지 않습니다.")?,
            ]);
        }
        let (frames, started) = self.travel_or_notice(&destination, edge, Travel::Edge, clock)?;
        if !started {
            self.last_edge = Some((edge, Some(tile)));
        }
        Ok(frames)
    }
    fn travel_or_notice(
        &mut self,
        destination: &str,
        direction: u8,
        kind: Travel,
        clock: Clock,
    ) -> Result<(Frames, bool)> {
        // Expiration commits before travel validation. Retain its removal frame
        // even if the attempted crossing is refused with a recoverable notice.
        let mut out = self.tick_effect(clock)?;
        match self.travel(destination, direction, kind, clock) {
            Ok(frames) => {
                out.extend(frames);
                Ok((out, true))
            }
            Err(e) => {
                // Only a recoverable travel refusal may become a notice.
                // Save or native cleanup failure must terminate the instance.
                let Some(text) = commands::travel_notice(e) else {
                    return Err(e);
                };
                out.push(self.say(text)?);
                Ok((out, false))
            }
        }
    }
}
