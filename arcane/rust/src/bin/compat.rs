//! Bounded JSON-lines diagnostic for differential tests. Never opens saves,
//! sockets, or the game; UTF-8 JSON surrounds the legacy CP949 wire boundary.
use arcane_server::{Error, Result, menu, rules, shop, wire, world};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use std::io::{self, BufRead, Read, Write};

fn field<T: DeserializeOwned>(request: &Value, key: &str) -> Result<T> {
    serde_json::from_value(
        request
            .get(key)
            .cloned()
            .ok_or(Error("missing diagnostic field"))?,
    )
    .map_err(|_| Error("invalid diagnostic field"))
}
fn hex(raw: &[u8]) -> String {
    const DIGITS: &[u8] = b"0123456789abcdef";
    raw.iter()
        .flat_map(|v| {
            [
                DIGITS[(v >> 4) as usize] as char,
                DIGITS[(v & 15) as usize] as char,
            ]
        })
        .collect()
}
fn unhex(text: &str) -> Result<Vec<u8>> {
    if text.len() % 2 != 0 {
        return Err(Error("invalid diagnostic hex"));
    }
    text.as_bytes()
        .chunks_exact(2)
        .map(|p| {
            let digit = |b: u8| {
                (b as char)
                    .to_digit(16)
                    .ok_or(Error("invalid diagnostic hex"))
            };
            Ok((digit(p[0])? * 16 + digit(p[1])?) as u8)
        })
        .collect()
}
fn raw(request: &Value) -> Result<Vec<u8>> {
    unhex(&field::<String>(request, "hex")?)
}
fn optional<T: DeserializeOwned>(r: &Value, key: &str) -> Result<Option<T>> {
    serde_json::from_value(r.get(key).cloned().unwrap_or(Value::Null))
        .map_err(|_| Error("invalid optional diagnostic field"))
}
fn request<T: DeserializeOwned>(r: &Value) -> Result<T> {
    serde_json::from_value(r.clone()).map_err(|_| Error("invalid diagnostic request"))
}
fn handle(r: &Value) -> Result<Value> {
    let op: String = field(r, "op")?;
    let encoded = match op.as_str() {
        "handshake" => wire::handshake(field(r, "session")?)?,
        "status" => wire::status(&field::<String>(r, "text")?)?,
        "cstring" => wire::cstring(&field::<String>(r, "text")?)?,
        "encode" => wire::encode_ansi(&field::<String>(r, "text")?)?,
        "decode" => return Ok(json!(wire::decode_ansi(&raw(r)?)?)),
        "read_string" => {
            let data = raw(r)?;
            let mut archive = wire::Archive::new(&data);
            let text = archive.cstring()?;
            archive.finish()?;
            return Ok(json!(text));
        }
        "login" => {
            let data = raw(r)?;
            let (account, password) = wire::parse_login(&data)?;
            // Do not echo credentials even in diagnostic output.
            return Ok(json!(account == b"local" && password == b"local"));
        }
        "frame" => wire::frame(field(r, "marker")?, &raw(r)?)?,
        "frames" => {
            let chunks: Vec<String> = field(r, "chunks")?;
            let mut reader = wire::FrameReader::default();
            let mut frames = Vec::new();
            let mut rejected = false;
            'chunks: for chunk in chunks {
                reader.push(&unhex(&chunk)?)?;
                loop {
                    match reader.next_frame() {
                        Ok(Some(f)) => frames.push(json!([f.marker, hex(&f.payload)])),
                        Ok(None) => break,
                        Err(_) => {
                            rejected = true;
                            break 'chunks;
                        }
                    }
                }
            }
            return Ok(
                json!({"frames":frames, "pending":reader.pending_len(), "rejected":rejected}),
            );
        }
        "rules" => {
            let points = field(r, "points")?;
            let race = field(r, "race")?;
            return Ok(json!({
                "levels":rules::stat_levels(points)?, "mp":rules::maximum_mp(points, race)?,
                "soul_cap":rules::soul_cap(race)?, "sword_cap":rules::sword_cap(race)?,
                "soul":rules::grow_soul_once(points)?, "sword":rules::grow_sword_once(points)?,
                "advance":rules::advance_sword(field(r, "xp")?, race)?,
                "initial":rules::initial_points(&field::<Vec<u8>>(r, "appearance")?)?,
            }));
        }
        "recovery_rules" => {
            return Ok(json!({"mp":rules::natural_mp_recovery(
                field(r,"intelligence")?, field(r,"traits")?, field(r,"hp")?, field(r,"max_hp")?)}));
        }
        "meditation_rules" => {
            return Ok(json!({"hp":rules::meditation_hp_recovery(field(r,"stamina")?, field(r,"traits")?, field(r,"race")?),
                "mp":rules::meditation_mp_recovery(field(r,"intelligence")?, field(r,"traits")?, field(r,"hp")?, field(r,"max_hp")?, field(r,"race")?),
                "growth":rules::grow_self_buff_once(field(r,"points")?,rules::SUPER_ID)?}));
        }
        "physical_recovery_rules" => {
            return Ok(json!({"hp":rules::natural_hp_recovery(field(r,"stamina")?, field(r,"traits")?),
                "pp":rules::natural_pp_recovery(field(r,"strength")?, field(r,"dexterity")?)?}));
        }
        "attack_spell_rules" => {
            let knowledge=field(r,"knowledge")?;let race=field(r,"race")?;
            return Ok(json!({"cap":rules::attack_spell_cap(knowledge,race)?,
                "growth":rules::grow_attack_spell_once(field(r,"points")?,knowledge)?,
                "advance":rules::advance_attack_spell(field(r,"xp")?,race,knowledge)?}));
        }
        "melee_rules" => {
            let knowledge = field(r, "knowledge")?;
            let race = field(r, "race")?;
            return Ok(json!({
                "cap":rules::melee_cap(race,knowledge)?,
                "growth":rules::grow_melee_once(field(r,"points")?,knowledge)?,
                "advance":rules::advance_melee(field(r,"xp")?,race,knowledge)?,
            }));
        }
        "medicine_rules" => {
            return Ok(json!({
                "knowledge_id":rules::MEDICINE_ID,
                "cap":rules::medicine_cap(field(r,"race")?)?,
                "growth":rules::grow_medicine_once(field(r,"points")?)?,
                "required_level":rules::medicine_requirement(field(r,"ability")?)?,
            }));
        }
        "maximum_pp" => {
            return Ok(json!(rules::maximum_pp(
                field(r, "strength")?,
                field(r, "dexterity")?
            )?));
        }
        "physical_power" => world::physical_power(field(r, "object")?, field(r, "value")?)?,
        "food_poison_effect" => world::food_poison_effect(field(r, "object")?, field(r, "kind")?)?,
        "item_infection" => {
            world::item_infection(field(r, "owner")?, field(r, "item")?, optional(r, "germ")?)?
        }
        "levels" => {
            return Ok(
                json!({"experience":rules::level_for_experience(field(r,"xp")?,field(r,"cap")?)?,
            "points":rules::level_for_points(field(r,"points")?)}),
            );
        }
        "player" => world::serialize_player(&field(r, "character")?, field(r, "preview")?)?,
        "live" => world::serialize_live_creature(&field(r, "character")?)?,
        "characters" => world::character_list(&field::<Vec<world::Character>>(r, "characters")?)?,
        "equipment" => world::equipment_item_body(&field(r, "item")?, field(r, "preview")?)?,
        "inventory" => world::map_inventory(&field(r, "character")?, field(r, "container")?)?,
        "spawn" => world::spawn(&field(r, "character")?, field(r, "live")?)?,
        "position" => world::position(&field(r, "character")?),
        "map_change" => world::map_change(&field(r, "character")?, field(r, "direction")?)?,
        "message" => world::message(field(r, "player")?, &field::<String>(r, "text")?)?,
        "live_item_add" => world::live_item_add(field(r, "player")?, &field(r, "item")?)?,
        "open_map" => world::open_map(field(r, "player")?)?,
        "health" => world::health(field(r, "object")?, field(r, "value")?),
        "mana" => world::mana(field(r, "object")?, field(r, "value")?),
        "combat_hit" => world::combat_hit(
            &field(r, "character")?,
            field(r, "attacker")?,
            field(r, "prior_hp")?,
            field(r, "damage")?,
            field(r, "react")?,
        ),
        "combat_death" => world::combat_death(&field(r, "character")?, field(r, "killer")?),
        "creature_attack" => world::creature_attack(&field(r, "character")?, field(r, "target")?)?,
        "arrow_effect" => world::arrow_effect(&field(r, "character")?, &field(r, "target")?)?,
        "arrow_control" => world::arrow_control(
            field(r, "session")?,
            field(r, "owner")?,
            field(r, "token")?,
            field(r, "source")?,
            field(r, "action")?,
        )?,
        "creature_move" => world::creature_move(
            &field(r, "character")?,
            &field::<Vec<(u16, u16)>>(r, "path")?,
            field(r, "extent")?,
        )?,
        "creature_stop" => {
            return Ok(json!(
                world::creature_stop(&field(r, "character")?, field(r, "extent")?,)?
                    .iter()
                    .map(|event| hex(event))
                    .collect::<Vec<_>>()
            ));
        }
        "speed" => world::movement_speed_delta(field(r, "object")?, field(r, "delta")?)?,
        "soul" => world::soul_experience(field(r, "object")?, field(r, "xp")?),
        "sword" => world::sword_experience(field(r, "object")?, field(r, "xp")?),
        "cat_effect" => world::cat_effect(field(r, "object")?, field(r, "kind")?)?,
        "menu_script" => {
            menu::script_body(&field::<String>(r, "key")?, &field::<String>(r, "source")?)?
        }
        "menu_open" => menu::open(
            field(r, "player")?,
            field(r, "npc")?,
            &field::<String>(r, "key")?,
        )?,
        "menu_body" => menu::body(
            field(r, "player")?,
            field(r, "npc")?,
            &field::<String>(r, "key")?,
            optional(r, "token")?,
            optional::<String>(r, "notice")?.as_deref(),
            optional::<String>(r, "source")?.as_deref(),
        )?,
        "menu_close" => menu::close(field(r, "player")?, field(r, "npc")?)?,
        "menu_release" => menu::release(
            field(r, "player")?,
            field(r, "npc")?,
            optional::<String>(r, "notice")?.as_deref(),
        )?,
        "shop_control" => shop::control(&request(r)?)?,
        "potion_control" => shop::potion_control(&request(r)?)?,
        "sell_control" => shop::sell_control(&request(r)?)?,
        "loot_sell_control" => shop::loot_sell_control(&request(r)?)?,
        "stock_body" => shop::stock_body(
            field(r, "npc")?,
            optional(r, "stock")?,
            field(r, "maximum")?,
            field(r, "definition")?,
        )?,
        "stock_snapshot" => shop::stock_snapshot(
            field(r, "player")?,
            field(r, "npc")?,
            optional(r, "stock")?,
            field(r, "maximum")?,
        )?,
        "potion_stock_body" => shop::potion_stock_body(
            field(r, "npc")?,
            optional(r, "health")?,
            optional(r, "magic")?,
        )?,
        "clear_stock" => shop::clear_stock(field(r, "player")?, field(r, "npc")?)?,
        "sell_intent" => {
            let i = shop::parse_sell_intent(&raw(r)?)?;
            return Ok(json!([
                i.flag,
                i.item,
                i.epoch,
                i.definition,
                i.quantity,
                i.npc
            ]));
        }
        "event" => world::event(field(r, "object")?, field(r, "kind")?, &raw(r)?),
        "batch" => {
            let events = field::<Vec<String>>(r, "events")?
                .iter()
                .map(|e| unhex(e))
                .collect::<Result<Vec<_>>>()?;
            world::batch(field(r, "player")?, &events, field(r, "entering")?)?
        }
        "creation" => return Ok(serde_json::to_value(world::parse_creation(&raw(r)?)?).unwrap()),
        "parse_position" => {
            return Ok(json!(world::parse_position(&raw(r)?, field(r, "extent")?)?));
        }
        "action" => {
            let a = world::parse_action(&raw(r)?, field(r, "extent")?)?;
            let args: Vec<Value> = a
                .args
                .iter()
                .map(|arg| match arg {
                    world::Argument::Object(id) => json!([5, id]),
                    world::Argument::Position(x, y) => json!([6, [x, y]]),
                    world::Argument::Short(v) => json!([7, v]),
                    world::Argument::Empty(kind) => json!([kind, null]),
                })
                .collect();
            return Ok(
                json!({"x":a.x,"y":a.y,"motion_mode":a.motion_mode,"kind":a.kind,
                "args":args,"path":a.path,"body":hex(&a.body)}),
            );
        }
        _ => return Err(Error("unknown diagnostic operation")),
    };
    Ok(json!(hex(&encoded)))
}
fn main() -> io::Result<()> {
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    loop {
        let mut line = Vec::new();
        let length = (&mut input)
            .take(8 * 1024 * 1024 + 1)
            .read_until(b'\n', &mut line)?;
        if length == 0 {
            return Ok(());
        }
        if length > 8 * 1024 * 1024 {
            return Err(io::Error::other("diagnostic line too long"));
        }
        let result = serde_json::from_slice::<Value>(&line)
            .map_err(|_| Error("invalid diagnostic JSON"))
            .and_then(|r| handle(&r));
        let result = match result {
            Ok(value) => json!({"ok":value}),
            Err(error) => json!({"error":error.0}),
        };
        serde_json::to_writer(&mut output, &result)?;
        output.write_all(b"\n")?;
        output.flush()?;
    }
}
