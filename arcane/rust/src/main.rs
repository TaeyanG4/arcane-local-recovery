//! Version 0.28.0: explicit Ice Arrow schema30 migration.
//! Explicit-save migration entry point. Never starts the original game.
use arcane_server::{
    Error, Result,
    runtime::{ClientFeatures, WorldConfig},
    server::Server,
    store::Store,
};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::PathBuf,
};

fn value<T: serde::de::DeserializeOwned>(request: &Value, key: &str) -> Result<T> {
    serde_json::from_value(
        request
            .get(key)
            .cloned()
            .ok_or(Error("missing request field"))?,
    )
    .map_err(|_| Error("invalid request field"))
}
fn check_store(store: Store) -> Result<()> {
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    writeln!(output, "{{\"ready\":true}}")
        .and_then(|_| output.flush())
        .map_err(|_| Error("diagnostic output failed"))?;
    loop {
        let mut line = Vec::new();
        let length = (&mut input)
            .take(65537)
            .read_until(b'\n', &mut line)
            .map_err(|_| Error("diagnostic input failed"))?;
        if length == 0 {
            return Ok(());
        }
        if length > 65536 {
            return Err(Error("diagnostic request too long"));
        }
        let result = (|| -> Result<Value> {
            let r: Value =
                serde_json::from_slice(&line).map_err(|_| Error("invalid diagnostic JSON"))?;
            match value::<String>(&r, "op")?.as_str() {
                "list" => {
                    serde_json::to_value(store.list()?).map_err(|_| Error("serialization failed"))
                }
                "get" => serde_json::to_value(store.get(value(&r, "slot")?)?)
                    .map_err(|_| Error("serialization failed")),
                "create" => serde_json::to_value(store.create(
                    value(&r, "slot")?,
                    &value::<String>(&r, "name")?,
                    value(&r, "appearance")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "save" => serde_json::to_value(store.save(&value(&r, "character")?)?)
                    .map_err(|_| Error("serialization failed")),
                "grant" => serde_json::to_value(store.claim_grant(value(&r, "owner")?)?)
                    .map_err(|_| Error("serialization failed")),
                "move" => serde_json::to_value(store.move_item(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "wire_id")?,
                    value(&r, "source")?,
                    value(&r, "destination")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "move_at" => serde_json::to_value(store.move_item_at(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "wire_id")?,
                    [value(&r, "source")?, value(&r, "destination")?],
                    value(&r, "now_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "potion" => serde_json::to_value(store.consume_potion(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "wire_id")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "food" => serde_json::to_value(store.consume_food(&value(&r, "use")?)?)
                    .map_err(|_| Error("serialization failed")),
                "ailment_tick" => serde_json::to_value(store.tick_ailments(value(&r,"owner")?,value(&r,"revision")?,value(&r,"epoch_ms")?)?).map_err(|_|Error("cannot encode diagnostic")),
                "ailment" => {
                    serde_json::to_value(store.apply_ailment(value(&r,"owner")?,value(&r,"revision")?,value(&r,"definition")?,value(&r,"epoch_ms")?)?).map_err(|_|Error("cannot encode diagnostic"))
                },
                "ailment_medicine" => { serde_json::to_value(store.consume_ailment_medicine(&value(&r,"use")?)?).map_err(|_|Error("cannot encode diagnostic")) },
                "food_medicine" => {
                    serde_json::to_value(store.consume_food_medicine(&value(&r, "use")?)?)
                        .map_err(|_| Error("serialization failed"))
                }
                "buy_food_medicine" => {
                    serde_json::to_value(store.buy_food_medicine(&value(&r, "buy")?)?)
                        .map_err(|_| Error("serialization failed"))
                }
                "heal" => serde_json::to_value(
                    store.heal_resources(value(&r, "owner")?, value(&r, "revision")?)?,
                )
                .map_err(|_| Error("serialization failed")),
                "cast_cat" => serde_json::to_value(store.cast_cat(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "now_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "cast_soul" => serde_json::to_value(store.cast_soul(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "now_ms")?,
                    value(&r, "ability")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "use_medicine" => serde_json::to_value(store.use_medicine(&value(&r, "use")?)?)
                    .map_err(|_| Error("serialization failed")),
                "check_medicine" => {
                    store.check_medicine(&value(&r, "use")?)?;
                    Ok(json!(true))
                }
                "expire_support" => serde_json::to_value(store.expire_support(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "now_ms")?,
                    &value::<Vec<u32>>(&r, "force")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "expire_cat" => serde_json::to_value(store.expire_cat(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "now_ms")?,
                    value(&r, "force")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "travel" => serde_json::to_value(store.complete_travel_with_effect(
                    &value(&r, "character")?,
                    value(&r, "now_ms")?,
                    value(&r, "force")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "npcs" => serde_json::to_value(
                    if r.get("city_supply")
                        .and_then(Value::as_bool)
                        .unwrap_or(false)
                    {
                        store.ensure_city_npcs(value(&r, "owner")?, &value::<String>(&r, "map")?)?
                    } else {
                        store.ensure_npcs(value(&r, "owner")?, &value::<String>(&r, "map")?)?
                    },
                )
                .map_err(|_| Error("serialization failed")),
                "quest_status" => serde_json::to_value(store.quest_status(value(&r, "owner")?)?)
                    .map_err(|_| Error("serialization failed")),
                "reward_claimed" => Ok(json!(store.equipment_reward_claimed(
                    value(&r, "owner")?,
                    &value::<String>(&r, "grant")?
                )?)),
                "accept_quest" => serde_json::to_value(store.accept_quest(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "turnin_quest" => serde_json::to_value(store.turnin_quest(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "buy_stiletto" => serde_json::to_value(store.buy_stiletto(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                    &value::<String>(&r, "request_key")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "buy_sword" => serde_json::to_value(store.buy_sword(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                    &value::<String>(&r, "request_key")?,
                    value(&r, "definition")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "buy_weapon" => serde_json::to_value(store.buy_weapon(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                    &value::<String>(&r, "request_key")?,
                    value(&r, "definition")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "buy_armor" => serde_json::to_value(store.buy_armor(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                    &value::<String>(&r, "request_key")?,
                    value(&r, "definition")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "claim_equipment" => serde_json::to_value(store.claim_equipment(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "npc_wire_id")?,
                    value(&r, "definition")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "stock" => Ok(json!(
                    store.reserve_stock_id(value(&r, "owner")?, value(&r, "revision")?)?
                )),
                "receipt" => serde_json::to_value(
                    store
                        .trade_receipt(value(&r, "owner")?, &value::<String>(&r, "request_key")?)?,
                )
                .map_err(|_| Error("serialization failed")),
                "buy" => serde_json::to_value(store.buy_potion(&value(&r, "trade")?)?)
                    .map_err(|_| Error("serialization failed")),
                "buy_potion_stacks" => serde_json::to_value(store.buy_potion_stacks(&value(&r, "trade")?)?)
                    .map_err(|_| Error("serialization failed")) ,
                "sell" => serde_json::to_value(store.sell_item(&value(&r, "trade")?)?)
                    .map_err(|_| Error("serialization failed")),
                "ensure_encounters" => serde_json::to_value(
                    store.ensure_encounters(value(&r, "owner")?, &value::<String>(&r, "map")?)?,
                )
                .map_err(|_| Error("serialization failed")),
                "encounters" => serde_json::to_value(
                    store.load_encounters(value(&r, "owner")?, &value::<String>(&r, "map")?)?,
                )
                .map_err(|_| Error("serialization failed")),
                "cast_tactic" => serde_json::to_value(store.cast_tactic(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "target")?,
                    value(&r, "generation")?,
                    value(&r, "ability")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "cast_leglock" => serde_json::to_value(store.cast_leglock(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "target")?,
                    value(&r, "generation")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "corpses" => serde_json::to_value(store.load_corpses(
                    value(&r, "owner")?,
                    &value::<String>(&r, "map")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "inspect_corpse" => serde_json::to_value(store.inspect_corpse(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "corpse_id")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "corpse_item" => serde_json::to_value(
                    store
                        .inspect_corpse(
                            value(&r, "owner")?,
                            value(&r, "revision")?,
                            value(&r, "corpse_id")?,
                            value(&r, "epoch_ms")?,
                        )?
                        .item(),
                )
                .map_err(|_| Error("serialization failed")),
                "take_loot" => serde_json::to_value(store.take_corpse_item(&value(&r, "loot")?)?)
                    .map_err(|_| Error("serialization failed")),
                "pending_loot" => serde_json::to_value(store.materialize_pending_loot(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "max_items")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "attack" => serde_json::to_value(store.resolve_attack(
                    value(&r, "owner")?,
                    value(&r, "revision")?,
                    value(&r, "target_id")?,
                    value(&r, "target_revision")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                "respawn" => serde_json::to_value(store.respawn_encounter(
                    value(&r, "owner")?,
                    &value::<String>(&r, "spawn_key")?,
                    value(&r, "generation")?,
                    value(&r, "due_ms")?,
                    value(&r, "epoch_ms")?,
                )?)
                .map_err(|_| Error("serialization failed")),
                _ => Err(Error("unsupported store diagnostic")),
            }
        })();
        let response = match result {
            Ok(value) => json!({"ok":value}),
            Err(e) => json!({"error":e.0}),
        };
        serde_json::to_writer(&mut output, &response)
            .map_err(|_| Error("diagnostic output failed"))?;
        output
            .write_all(b"\n")
            .and_then(|_| output.flush())
            .map_err(|_| Error("diagnostic output failed"))?;
    }
}
fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let command = args.next().ok_or(Error(
        "usage: arcane-server serve|check-store|migrate-store|backup-store --save PATH [--port PORT] [--runtime EXE --fields DIR]; check-runtime --runtime EXE",
    ))?;
    let mut path = None;
    let mut port = 6101;
    let mut runtime = None;
    let mut fields = None;
    while let Some(option) = args.next() {
        match option.as_str() {
            "--save" if path.is_none() => {
                path = Some(PathBuf::from(
                    args.next().ok_or(Error("missing save path"))?,
                ))
            }
            "--port" => {
                port = args
                    .next()
                    .ok_or(Error("missing port"))?
                    .parse::<u16>()
                    .map_err(|_| Error("invalid port"))?
            }
            "--runtime" if runtime.is_none() => {
                runtime = Some(PathBuf::from(
                    args.next().ok_or(Error("missing runtime path"))?,
                ))
            }
            "--fields" if fields.is_none() => {
                fields = Some(PathBuf::from(
                    args.next().ok_or(Error("missing fields path"))?,
                ))
            }
            _ => return Err(Error("unsupported command option")),
        }
    }
    if command == "check-runtime" {
        if path.is_some() || fields.is_some() {
            return Err(Error("unsupported runtime diagnostic option"));
        }
        let features =
            ClientFeatures::verify(&runtime.ok_or(Error("explicit --runtime path is required"))?)?;
        println!("{}", json!({"client_features":features}));
        return Ok(());
    }
    let path = path.ok_or(Error("explicit --save path is required"))?;
    match command.as_str() {
        "migrate-store"
        | "migrate-dungeon-store"
        | "migrate-campaign-store"
        | "migrate-support-store"
        | "migrate-medicine-store"
        | "migrate-nutrition-store"
        | "migrate-regional-store"
        | "migrate-resource-store"
        | "migrate-wearable-store"
        | "migrate-equipment-color-store"
        | "migrate-armor-store"
        | "migrate-sight-store"
        | "migrate-mobility-store"
        | "migrate-meditation-store"
        | "migrate-ice-store"
        | "migrate-bank-store"
        | "migrate-power-blade-store"
        | "migrate-caster-store"
        | "migrate-infected-store"
        | "migrate-ailment-store"
        | "migrate-frontier-store"
        | "migrate-scouting-store"
        | "migrate-buff-store"
        | "migrate-tactics-store"
        | "migrate-debuff-store"
        | "backup-store" => {
            if runtime.is_some() || fields.is_some() {
                return Err(Error("world options require serve"));
            }
            if command != "backup-store" {
                let store = if command == "migrate-bank-store" { Store::open_bank(&path)? }
                else if command == "migrate-ice-store" { Store::open_ice(&path)? }
                else if command == "migrate-power-blade-store" { Store::open_power_blade(&path)? }
                else if command == "migrate-meditation-store" { Store::open_meditation(&path)? }
                else if command == "migrate-caster-store" { Store::open_casters(&path)? }
                else if command == "migrate-infected-store" { Store::open_infected(&path)? }
                else if command == "migrate-ailment-store" { Store::open_ailments(&path)? }
                else if command == "migrate-frontier-store" {
                    Store::open_frontier(&path)?
                } else if command == "migrate-mobility-store" {
                    Store::open_mobility(&path)?
                } else if command == "migrate-sight-store" {
                    Store::open_sight(&path)?
                } else if command == "migrate-scouting-store" {
                    Store::open_scouting(&path)?
                } else if command == "migrate-debuff-store" {
                    Store::open_debuffs(&path)?
                } else if command == "migrate-buff-store" {
                    Store::open_buffs(&path)?
                } else if command == "migrate-tactics-store" {
                    Store::open_tactics(&path)?
                } else if command == "migrate-armor-store" {
                    Store::open_armor(&path)?
                } else if command == "migrate-equipment-color-store" {
                    Store::open_equipment_colors(&path)?
                } else if command == "migrate-wearable-store" {
                    Store::open_wearables(&path)?
                } else if command == "migrate-resource-store" {
                    Store::open_resources(&path)?
                } else if command == "migrate-regional-store" {
                    Store::open_regional(&path)?
                } else if command == "migrate-nutrition-store" {
                    Store::open_nutrition(&path)?
                } else if command == "migrate-medicine-store" {
                    Store::open_medicine(&path)?
                } else if command == "migrate-support-store" {
                    Store::open_support(&path)?
                } else if command == "migrate-campaign-store" {
                    Store::open_campaign(&path)?
                } else if command == "migrate-dungeon-store" {
                    Store::open_dungeon(&path)?
                } else {
                    Store::open_migrating(&path)?
                };
                println!(
                    "{}",
                    serde_json::to_string(store.migration_report())
                        .map_err(|_| Error("migration output failed"))?
                );
            } else {
                let store = Store::open(&path)?;
                println!("{}", json!({"backup":store.backup()?}));
            }
            Ok(())
        }
        "check-store" => {
            if runtime.is_some() || fields.is_some() {
                return Err(Error("world options require serve"));
            }
            check_store(Store::open(&path)?)
        }
        "serve" => {
            let config = match (runtime, fields) {
                (None, None) => None,
                (Some(runtime), Some(fields)) => Some(WorldConfig::open(&runtime, &fields)?),
                _ => return Err(Error("world entry requires both --runtime and --fields")),
            };
            let features = config.as_ref().map(WorldConfig::features);
            let mut server = match config {
                Some(config) => Server::start_world(&path, port, config)?,
                None => Server::start(&path, port)?,
            };
            let ready = match features {
                Some(features) => {
                    json!({"listening":server.port(),"build":"rust-migration-world","world_ready":true,"client_features":features,"startup":server.startup()})
                }
                None => {
                    json!({"listening":server.port(),"build":"rust-migration-login","world_ready":false})
                }
            };
            println!("{ready}");
            io::stdout()
                .flush()
                .map_err(|_| Error("listener output failed"))?;
            // Launcher owns stdin; closing it or writing shutdown joins every
            // session before releasing the save lease. No detached game process.
            let mut input = io::stdin().lock();
            loop {
                let mut line = Vec::new();
                let n = (&mut input)
                    .take(1025)
                    .read_until(b'\n', &mut line)
                    .map_err(|_| Error("launcher input failed"))?;
                if n == 0 || line.starts_with(b"shutdown") {
                    break;
                }
                if n > 1024 {
                    return Err(Error("launcher command too long"));
                }
            }
            server.shutdown();
            Ok(())
        }
        _ => Err(Error("unsupported server command")),
    }
}
fn main() {
    if let Err(error) = run() {
        eprintln!("arcane-server: {error}");
        std::process::exit(1);
    }
}
