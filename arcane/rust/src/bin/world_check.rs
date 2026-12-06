//! Explicit-path, no-network world migration fixture. Use disposable saves.
use arcane_server::{
    Error, Result,
    fields::Catalog,
    local::{Clock, LocalWorld, PacketReply, Travel},
    store::Store,
};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::PathBuf,
};
fn value<T: DeserializeOwned>(r: &Value, key: &str) -> Result<T> {
    serde_json::from_value(
        r.get(key)
            .cloned()
            .ok_or(Error("missing world diagnostic field"))?,
    )
    .map_err(|_| Error("invalid world diagnostic field"))
}
fn raw(r: &Value) -> Result<Vec<u8>> {
    let s: String = value(r, "hex")?;
    if s.len() % 2 != 0 {
        return Err(Error("invalid world packet hex"));
    }
    s.as_bytes()
        .chunks_exact(2)
        .map(|p| {
            let a = (p[0] as char).to_digit(16).ok_or(Error("invalid hex"))?;
            let b = (p[1] as char).to_digit(16).ok_or(Error("invalid hex"))?;
            Ok((a * 16 + b) as u8)
        })
        .collect()
}
fn handle(world: &mut LocalWorld<'_>, r: &Value) -> Result<PacketReply> {
    let clock: Clock = serde_json::from_value(r.clone()).map_err(|_| Error("invalid clock"))?;
    let frames = match value::<String>(r, "op")?.as_str() {
        "enter" => world.enter(clock)?,
        "tick" => world.tick(clock)?,
        "attack" => world.attack(
            serde_json::from_value(r.get("target").cloned().unwrap_or(Value::Null))
                .map_err(|_| Error("invalid target"))?,
            clock,
        )?,
        "heal" => world.heal(clock)?,
        "command" => world.command(&value::<String>(r, "text")?, clock)?,
        "state" => vec![],
        "packet" => return world.packet(&raw(r)?, clock),
        "travel" => {
            let kind = match value::<String>(r, "kind")?.as_str() {
                "entry" => Travel::Entry {
                    local: value(r, "local")?,
                },
                "edge" => Travel::Edge,
                "teleport" => Travel::Teleport(value(r, "point")?),
                "portal" => Travel::Portal(value(r, "portal")?),
                _ => return Err(Error("invalid travel kind")),
            };
            world.travel(
                &value::<String>(r, "destination")?,
                value(r, "direction")?,
                kind,
                clock,
            )?
        }
        _ => return Err(Error("unknown world diagnostic operation")),
    };
    Ok(PacketReply {
        handled: true,
        frames,
    })
}
fn deterministic_token() -> Result<[u32; 2]> {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(1000);
    let value = NEXT.fetch_add(2, Ordering::Relaxed);
    Ok([value, value + 1])
}
fn deterministic_request_key() -> Result<String> {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(1);
    Ok(format!("{:032x}", NEXT.fetch_add(1, Ordering::Relaxed)))
}
fn deterministic_chat_key() -> Result<String> {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(1);
    Ok(format!("{:08x}", NEXT.fetch_add(1, Ordering::Relaxed)))
}
fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let mut save = None;
    let mut fields = None;
    let mut native = false;
    let mut deterministic = false;
    let mut shop = false;
    let mut sell = false;
    let mut potions = false;
    let mut monster_ai = false;
    let mut projectiles = false;
    let mut arrows = false;
    let mut loot_shop = false;
    let mut regional = false;
    let mut wearables = false;
    let mut armor = false;
    let mut vitals = false;
    let mut session = 1;
    while let Some(arg) = args.next() {
        if arg == "--creature-vitals" && !vitals {
            vitals = true;
            continue;
        }
        if arg == "--armor" && !armor {
            armor = true;
            continue;
        }
        if arg == "--wearables" && !wearables {
            wearables = true;
            continue;
        }
        if arg == "--regional-hunt" && !regional {
            regional = true;
            continue;
        }
        if arg == "--loot-shop" && !loot_shop {
            loot_shop = true;
            continue;
        }
        if arg == "--arrow-control" && !arrows {
            arrows = true;
            continue;
        }
        if arg == "--projectile-control" && !projectiles {
            projectiles = true;
            continue;
        }
        if arg == "--monster-ai" && !monster_ai {
            monster_ai = true;
            continue;
        }
        if arg == "--native-potions" && !potions {
            potions = true;
            continue;
        }
        if arg == "--native-shop" && !shop {
            shop = true;
            continue;
        }
        if arg == "--native-sell" && !sell {
            sell = true;
            continue;
        }
        if arg == "--session" {
            session = args
                .next()
                .ok_or(Error("missing session"))?
                .parse()
                .map_err(|_| Error("invalid session"))?;
            continue;
        }
        if arg == "--native-dialogue" && !native {
            native = true;
            continue;
        }
        if arg == "--deterministic-tokens" && !deterministic {
            deterministic = true;
            continue;
        }
        let dest = match arg.as_str() {
            "--save" if save.is_none() => &mut save,
            "--fields" if fields.is_none() => &mut fields,
            _ => {
                return Err(Error(
                    "usage: arcane-world-check --save TEMP_DB --fields FIELD_DIR",
                ));
            }
        };
        *dest = Some(PathBuf::from(
            args.next().ok_or(Error("missing diagnostic path"))?,
        ));
    }
    let catalog = Catalog::open(&fields.ok_or(Error("explicit field directory required"))?)?;
    if monster_ai {
        catalog.navigation("K07")?;
        catalog.navigation("L12")?;
    }
    if arrows {
        arcane_server::runtime::validate_dungeon(&catalog)?;
    }
    if regional {
        if !arrows || !projectiles || !monster_ai {
            return Err(Error("regional hunting requires arrow and monster runtime"));
        }
        arcane_server::runtime::validate_regional(&catalog)?;
    }
    let save = save.ok_or(Error("explicit temporary save path required"))?;
    let store = if armor {
        Store::open_armor(&save)?
    } else if wearables {
        Store::open_wearables(&save)?
    } else if regional {
        Store::open_regional(&save)?
    } else if arrows {
        Store::open_nutrition(&save)?
    } else {
        Store::open(&save)?
    };
    let character = store
        .get(0)?
        .ok_or(Error("diagnostic requires a slot-zero character"))?;
    let mut world = LocalWorld::new(&store, &catalog, character)?;
    world.configure_dialogue(native)?;
    world.configure_monsters(monster_ai)?;
    world.configure_projectiles(projectiles)?;
    world.configure_arrows(arrows)?;
    world.configure_shop(shop, sell, potions, session)?;
    world.configure_loot_shop(loot_shop)?;
    world.configure_regional(regional)?;
    world.configure_vitals(vitals)?;
    if deterministic {
        world.diagnostic_token_source(deterministic_token)?;
        world.diagnostic_request_key_source(deterministic_request_key)?;
        world.diagnostic_chat_key_source(deterministic_chat_key)?;
    }
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    writeln!(output, "{{\"ready\":true}}")
        .and_then(|_| output.flush())
        .map_err(|_| Error("output failed"))?;
    loop {
        let mut line = vec![];
        let n = (&mut input)
            .take(65537)
            .read_until(b'\n', &mut line)
            .map_err(|_| Error("input failed"))?;
        if n == 0 {
            return Ok(());
        }
        if n > 65536 {
            return Err(Error("world diagnostic request too long"));
        }
        let result = serde_json::from_slice::<Value>(&line)
            .map_err(|_| Error("invalid JSON"))
            .and_then(|r| handle(&mut world, &r));
        let response = match result {
            Ok(reply) => {
                let handled = reply.handled;
                let frames: Vec<String> = reply
                    .frames
                    .iter()
                    .map(|frame| frame.iter().map(|b| format!("{b:02x}")).collect())
                    .collect();
                json!({"ok":{"frames":frames,"handled":handled,"state":world.snapshot()}})
            }
            Err(e) => json!({"error":e.0,"state":world.snapshot()}),
        };
        serde_json::to_writer(&mut output, &response).map_err(|_| Error("output failed"))?;
        output
            .write_all(b"\n")
            .and_then(|_| output.flush())
            .map_err(|_| Error("output failed"))?;
    }
}
fn main() {
    if let Err(e) = run() {
        eprintln!("arcane-world-check: {e}");
        std::process::exit(1);
    }
}
