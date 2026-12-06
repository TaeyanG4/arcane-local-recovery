//! Read-only map diagnostics. No saves, network listener, or game process.
use arcane_server::{
    Error, Result,
    fields::{self, Catalog},
};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
};
fn value<T: serde::de::DeserializeOwned>(r: &Value, key: &str) -> Result<T> {
    serde_json::from_value(
        r.get(key)
            .cloned()
            .ok_or(Error("missing field diagnostic value"))?,
    )
    .map_err(|_| Error("invalid field diagnostic value"))
}
fn raw(r: &Value) -> Result<Vec<u8>> {
    let text: String = value(r, "hex")?;
    if text.len() % 2 != 0 {
        return Err(Error("invalid hex"));
    }
    text.as_bytes()
        .chunks_exact(2)
        .map(|p| {
            let a = (p[0] as char).to_digit(16).ok_or(Error("invalid hex"))?;
            let b = (p[1] as char).to_digit(16).ok_or(Error("invalid hex"))?;
            Ok((a * 16 + b) as u8)
        })
        .collect()
}
fn handle(c: &Catalog, r: &Value) -> Result<Value> {
    let result = match value::<String>(r, "op")?.as_str() {
        "list" => json!(c.fields()),
        "entries" => json!(c.entries()),
        "category" => json!(c.list_maps(&value::<String>(r, "category")?)?),
        "get" => json!(c.get(&value::<String>(r, "map")?)?),
        "exits" => json!(c.exits(&value::<String>(r, "map")?)?),
        "contains" => json!(c.get(&value::<String>(r, "map")?)?.contains(
            value(r, "x")?,
            value(r, "y")?,
            value(r, "z")?
        )),
        "edge" => json!(
            c.get(&value::<String>(r, "map")?)?
                .edge(value(r, "x")?, value(r, "y")?)
        ),
        "resolve" => {
            let (f, d) = c.resolve(
                &value::<String>(r, "source")?,
                &value::<String>(r, "request")?,
            )?;
            json!([f.id, d])
        }
        "crossing" => json!(c.crossing_point(
            &value::<String>(r, "source")?,
            &value::<String>(r, "destination")?,
            value(r, "direction")?,
            value(r, "x")?,
            value(r, "y")?
        )?),
        "candidates" => json!(fields::crossing_candidates(
            value(r, "source_extent")?,
            value(r, "destination_extent")?,
            value(r, "direction")?,
            value(r, "xy")?,
            &value::<Vec<[i32; 2]>>(r, "candidates")?
        )?),
        "portals" => json!(c.portals(&value::<String>(r, "map")?)?),
        "portal_hits" => {
            let (x, y, z) = (value(r, "x")?, value(r, "y")?, value(r, "z")?);
            json!(
                c.portals(&value::<String>(r, "map")?)?
                    .iter()
                    .filter(|p| p.contains(x, y, z))
                    .map(|p| p.event_id)
                    .collect::<Vec<_>>()
            )
        }
        "header" => json!(fields::parse_header(
            &raw(r)?,
            Path::new(&value::<String>(r, "name")?)
        )?),
        "portal_body" => json!(fields::parse_portal_body(&raw(r)?)?),
        "navigation" => {
            let grid = c
                .navigation(&value::<String>(r, "map")?)?
                .ok_or(Error("navigation unavailable"))?;
            let from = value(r, "from")?;
            let to = value(r, "to")?;
            json!({"from_clear":grid.contains(from),"to_clear":grid.contains(to),
                "line_clear":grid.line_clear(from,to),"path":grid.route(from,to,value(r,"budget")?)?})
        }
        "entry_registry" => json!(fields::parse_entries(
            value::<String>(r, "text")?.as_bytes()
        )?),
        _ => return Err(Error("unsupported field diagnostic")),
    };
    Ok(result)
}
fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let mut directory = None;
    let mut registry = None;
    while let Some(arg) = args.next() {
        let destination = match arg.as_str() {
            "--fields" if directory.is_none() => &mut directory,
            "--registry" if registry.is_none() => &mut registry,
            _ => {
                return Err(Error(
                    "usage: arcane-fields --fields PATH [--registry PATH]",
                ));
            }
        };
        *destination = Some(PathBuf::from(
            args.next().ok_or(Error("missing diagnostic path"))?,
        ));
    }
    let directory = directory.ok_or(Error("explicit --fields path is required"))?;
    let catalog = if let Some(path) = registry {
        Catalog::with_entries(
            &directory,
            &std::fs::read(path).map_err(|_| Error("entry registry unavailable"))?,
        )?
    } else {
        Catalog::open(&directory)?
    };
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    writeln!(output, "{{\"ready\":true}}")
        .and_then(|_| output.flush())
        .map_err(|_| Error("diagnostic output failed"))?;
    loop {
        let mut line = Vec::new();
        let n = (&mut input)
            .take(65537)
            .read_until(b'\n', &mut line)
            .map_err(|_| Error("diagnostic input failed"))?;
        if n == 0 {
            return Ok(());
        }
        if n > 65536 {
            return Err(Error("field request too long"));
        }
        let result = serde_json::from_slice::<Value>(&line)
            .map_err(|_| Error("invalid JSON"))
            .and_then(|r| handle(&catalog, &r));
        let response = match result {
            Ok(v) => json!({"ok":v}),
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
fn main() {
    if let Err(error) = run() {
        eprintln!("arcane-fields: {error}");
        std::process::exit(1);
    }
}
