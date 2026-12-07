//! Original field headers and pinned CEvnt links; entry and crossing policies
//! retain v21's explicit distinction between recovered and local coordinates.
use crate::{Error, Result, wire::Archive};
use serde::{
    Deserialize, Serialize,
    de::{self, MapAccess, SeqAccess, Visitor},
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    sync::OnceLock,
};

pub const EDGE_WIDTH: i32 = 200;
pub const ENTRY_BYTES: &[u8] = include_bytes!("../../data/field-entries-v1.json");
pub const EDGE_BYTES: &[u8] = include_bytes!("../../data/field-edge-entries-v1.json");
pub const PORTAL_BYTES: &[u8] = include_bytes!("../../data/field-portals-v1.json");
pub const EDGE_HASH: &str = "94c41609beb8836bdd28557c28dee47215420e527b1424c3d2bc1fb6011121af";
pub const PORTAL_HASH: &str = "36c457e647bdf5b9b4cac1994123fcb9985f628761acf5d39889e39ac580b274";

#[derive(Debug, Clone, Serialize)]
pub struct Field {
    pub id: String,
    pub path: PathBuf,
    pub name: String,
    pub width: i32,
    pub height: i32,
    pub neighbors: [Option<String>; 4],
    pub starts: [[i32; 3]; 8],
    pub entry: Option<[i32; 3]>,
}
impl Field {
    pub fn contains(&self, x: i32, y: i32, z: i32) -> bool {
        x >= 0 && x < self.width && y >= 0 && y < self.height && (0..=8192).contains(&z)
    }
    pub fn entry_point(&self) -> Result<[i32; 3]> {
        self.entry.ok_or(Error("field has no verified entry"))
    }
    pub fn edge(&self, x: i32, y: i32) -> Option<u8> {
        let edges = [
            y < EDGE_WIDTH,
            y >= self.height - EDGE_WIDTH,
            x < EDGE_WIDTH,
            x >= self.width - EDGE_WIDTH,
        ];
        if edges.iter().filter(|e| **e).count() != 1 {
            return None;
        }
        edges.iter().position(|e| *e).map(|i| i as u8)
    }
}
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Entry {
    pub map_id: String,
    pub category: String,
    pub x: i32,
    pub y: i32,
    pub z: i32,
    pub source: String,
    pub source_ref: String,
    pub field_sha256: String,
    pub entry_version: u32,
    pub provisional: bool,
    pub collision_checked: bool,
    pub reachability_checked: bool,
    pub evidence: BTreeMap<String, Value>,
}
#[derive(Deserialize)]
struct EntryRegistry {
    schema_version: u32,
    field_list_sha256: String,
    entries: Vec<Entry>,
}
#[derive(Deserialize)]
struct Edges {
    fields: BTreeMap<String, EdgeRecord>,
}
#[derive(Deserialize)]
struct EdgeRecord {
    field_sha256: String,
    sides: [Vec<[i32; 2]>; 4],
}
#[derive(Debug, Clone, Serialize)]
pub struct Portal {
    pub map_id: String,
    pub event_id: u32,
    pub rectangle: [i32; 4],
    pub destination: String,
    pub point: [i32; 3],
}
impl Portal {
    pub fn contains(&self, x: i32, y: i32, z: i32) -> bool {
        let [left, top, right, bottom] = self.rectangle;
        z == 0 && left <= x && x < right && top <= y && y < bottom
    }
}
#[derive(Debug, Serialize)]
pub struct PortalBody {
    pub event_id: u32,
    pub rectangle: [i32; 4],
    pub target: String,
    pub point: [i32; 3],
}
#[derive(Deserialize)]
struct PortalRegistry {
    schema_version: u32,
    policy: String,
    field_list_sha256: String,
    portals: Vec<PortalRecord>,
}
#[derive(Deserialize)]
struct PortalRecord {
    map_id: String,
    event_id: u32,
    rectangle: [i32; 4],
    destination: String,
    point: [i32; 3],
    body_offset: usize,
    body_size: usize,
    body_sha256: String,
}

pub fn hash(raw: &[u8]) -> String {
    format!("{:x}", Sha256::digest(raw))
}
pub(crate) fn file_hash(path: &Path) -> Result<String> {
    let mut file = File::open(path).map_err(|_| Error("field file missing"))?;
    let mut digest = Sha256::new();
    let mut buf = [0; 65536];
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|_| Error("cannot read field"))?;
        if n == 0 {
            break;
        }
        digest.update(&buf[..n]);
    }
    Ok(format!("{:x}", digest.finalize()))
}
fn valid_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 16 && id.bytes().all(|b| b.is_ascii_alphanumeric())
}
fn valid_hash(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn integer(r: &mut Archive<'_>) -> Result<i32> {
    Ok(r.dword()? as i32)
}
pub fn parse_header(raw: &[u8], path: &Path) -> Result<Field> {
    let stem = path
        .file_stem()
        .and_then(|s| s.to_str())
        .ok_or(Error("invalid field filename"))?;
    if !valid_id(stem) {
        return Err(Error("invalid field filename"));
    }
    let mut r = Archive::new(&raw[..raw.len().min(4096)]);
    r.read(4)?;
    if r.cstring_bytes()? != b"ARCANE" {
        return Err(Error("invalid field signature"));
    }
    r.read(8)?;
    let width = integer(&mut r)?;
    let height = integer(&mut r)?;
    if !(401..=65535).contains(&width) || !(401..=65535).contains(&height) {
        return Err(Error("invalid field size"));
    }
    r.read(4)?;
    let name = r.cstring()?;
    r.read(28)?;
    let mut neighbors = std::array::from_fn(|_| None);
    for neighbor in &mut neighbors {
        let text = r.cstring()?;
        if !text.is_empty() {
            let stem = text
                .get(..text.len().saturating_sub(4))
                .ok_or(Error("invalid field neighbor"))?;
            if !valid_id(stem)
                || !text
                    .get(text.len() - 4..)
                    .is_some_and(|s| s.eq_ignore_ascii_case(".fld"))
            {
                return Err(Error("invalid field neighbor"));
            }
            *neighbor = Some(stem.to_ascii_uppercase());
        }
    }
    let mut starts = [[0; 3]; 8];
    for start in &mut starts {
        for value in start {
            *value = integer(&mut r)?;
        }
    }
    Ok(Field {
        id: stem.to_ascii_uppercase(),
        path: path.to_path_buf(),
        name,
        width,
        height,
        neighbors,
        starts,
        entry: None,
    })
}

// Reject duplicate object keys at every depth, including evidence. Converting
// straight into Value would silently keep the last key unlike Python's loader.
struct Unique(Value);
impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: de::Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = Unique;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("JSON with unique keys")
            }
            fn visit_bool<E: de::Error>(self, v: bool) -> std::result::Result<Unique, E> {
                Ok(Unique(v.into()))
            }
            fn visit_i64<E: de::Error>(self, v: i64) -> std::result::Result<Unique, E> {
                Ok(Unique(v.into()))
            }
            fn visit_u64<E: de::Error>(self, v: u64) -> std::result::Result<Unique, E> {
                Ok(Unique(v.into()))
            }
            fn visit_f64<E: de::Error>(self, v: f64) -> std::result::Result<Unique, E> {
                Ok(Unique(v.into()))
            }
            fn visit_str<E: de::Error>(self, v: &str) -> std::result::Result<Unique, E> {
                Ok(Unique(v.into()))
            }
            fn visit_unit<E: de::Error>(self) -> std::result::Result<Unique, E> {
                Ok(Unique(Value::Null))
            }
            fn visit_seq<A: SeqAccess<'de>>(
                self,
                mut a: A,
            ) -> std::result::Result<Unique, A::Error> {
                let mut values = Vec::new();
                while let Some(Unique(v)) = a.next_element()? {
                    values.push(v);
                }
                Ok(Unique(Value::Array(values)))
            }
            fn visit_map<A: MapAccess<'de>>(
                self,
                mut a: A,
            ) -> std::result::Result<Unique, A::Error> {
                let mut values = serde_json::Map::new();
                while let Some(k) = a.next_key::<String>()? {
                    if values.contains_key(&k) {
                        return Err(de::Error::custom("duplicate registry key"));
                    }
                    values.insert(k, a.next_value::<Unique>()?.0);
                }
                Ok(Unique(Value::Object(values)))
            }
        }
        d.deserialize_any(V)
    }
}
fn listing(entries: &BTreeMap<String, Entry>) -> String {
    entries
        .iter()
        .map(|(id, r)| format!("{id}:{}\n", r.field_sha256))
        .collect()
}
pub fn parse_entries(raw: &[u8]) -> Result<BTreeMap<String, Entry>> {
    let unique = serde_json::from_slice::<Unique>(raw)
        .map_err(|_| Error("invalid or duplicate registry JSON"))?;
    let data: EntryRegistry =
        serde_json::from_value(unique.0).map_err(|_| Error("invalid entry registry"))?;
    if data.schema_version != 1 {
        return Err(Error("unsupported entry registry schema"));
    }
    let mut entries = BTreeMap::new();
    for r in data.entries {
        if !valid_id(&r.map_id)
            || r.map_id != r.map_id.to_ascii_uppercase()
            || !matches!(r.category.as_str(), "outdoor" | "special")
            || r.entry_version == 0
            || !matches!(
                r.source.as_str(),
                "header_start" | "birth_place" | "local_static_reconstruction"
            )
            || r.source_ref.trim().is_empty()
            || !valid_hash(&r.field_sha256)
            || r.provisional != (r.source == "local_static_reconstruction")
            || !r
                .evidence
                .get("verification_stage")
                .is_some_and(json_truthy)
        {
            return Err(Error("unproven field entry"));
        }
        if entries.insert(r.map_id.clone(), r).is_some() {
            return Err(Error("duplicate field entry"));
        }
    }
    if hash(listing(&entries).as_bytes()) != data.field_list_sha256 {
        return Err(Error("field listing hash mismatch"));
    }
    Ok(entries)
}
fn json_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}
pub fn parse_portal_body(raw: &[u8]) -> Result<PortalBody> {
    let mut r = Archive::new(raw);
    let event_id = r.dword()?;
    let rectangle = [
        integer(&mut r)?,
        integer(&mut r)?,
        integer(&mut r)?,
        integer(&mut r)?,
    ];
    let mut flags = vec![r.dword()?, r.dword()?];
    let mut strings = vec![r.cstring_bytes()?, r.cstring_bytes()?];
    for _ in 0..4 {
        flags.push(r.dword()?);
    }
    strings.push(r.cstring_bytes()?);
    flags.push(r.dword()?);
    strings.push(r.cstring_bytes()?);
    let enabled = r.dword()?;
    let target = r.cstring_bytes()?;
    if !target.is_ascii() {
        return Err(Error("portal target is not ASCII"));
    }
    let target = String::from_utf8(target.to_vec()).map_err(|_| Error("invalid portal target"))?;
    let point = [integer(&mut r)?, integer(&mut r)?, integer(&mut r)?];
    if r.byte()? != 0
        || enabled != 1
        || flags.iter().any(|f| *f != 0)
        || strings.iter().any(|s| !s.is_empty())
    {
        return Err(Error("conditional portal unsupported"));
    }
    r.finish()?;
    Ok(PortalBody {
        event_id,
        rectangle,
        target,
        point,
    })
}

pub struct Catalog {
    fields: BTreeMap<String, Field>,
    entries: BTreeMap<String, Entry>,
    edges: OnceLock<Edges>,
    portals: OnceLock<BTreeMap<String, Vec<Portal>>>,
    navigation: OnceLock<crate::navigation::Navigation>,
    dungeon_navigation: OnceLock<crate::navigation::Navigation>,
    regional_navigation: OnceLock<crate::navigation::Navigation>,
    frontier_navigation: OnceLock<crate::navigation::Navigation>,
}
// Failed I/O must remain retryable after an asset is restored. Cache only a
// successful snapshot; concurrent successful loads converge on the same value.
fn cached<T>(cell: &OnceLock<T>, load: impl FnOnce() -> Result<T>) -> Result<&T> {
    if let Some(value) = cell.get() {
        return Ok(value);
    }
    let value = load()?;
    Ok(cell.get_or_init(|| value))
}
impl Catalog {
    pub fn open(directory: &Path) -> Result<Self> {
        Self::with_entries(directory, ENTRY_BYTES)
    }
    pub fn with_entries(directory: &Path, entries: &[u8]) -> Result<Self> {
        let entries = parse_entries(entries)?;
        let mut fields = BTreeMap::new();
        for entry in fs::read_dir(directory).map_err(|_| Error("field directory unavailable"))? {
            let path = entry.map_err(|_| Error("cannot enumerate fields"))?.path();
            if !path
                .extension()
                .and_then(|s| s.to_str())
                .is_some_and(|s| s.eq_ignore_ascii_case("fld"))
            {
                continue;
            }
            let mut raw = Vec::new();
            File::open(&path)
                .map_err(|_| Error("field file missing"))?
                .take(4096)
                .read_to_end(&mut raw)
                .map_err(|_| Error("cannot read field"))?;
            let mut field = parse_header(&raw, &path)?;
            let record = entries
                .get(&field.id)
                .ok_or(Error("field absent from entry registry"))?;
            let coords = [record.x, record.y, record.z];
            if !field.contains(coords[0], coords[1], coords[2])
                || coords[0] < EDGE_WIDTH
                || coords[0] >= field.width - EDGE_WIDTH
                || coords[1] < EDGE_WIDTH
                || coords[1] >= field.height - EDGE_WIDTH
            {
                return Err(Error("entry outside field interior"));
            }
            if record.source == "header_start" {
                let index = record
                    .evidence
                    .get("header_start_index")
                    .and_then(Value::as_u64)
                    .ok_or(Error("missing header start evidence"))?;
                if index >= 8 || field.starts[index as usize] != coords {
                    return Err(Error("header start evidence mismatch"));
                }
            }
            if file_hash(&path)? != record.field_sha256 {
                return Err(Error("field hash differs from entry evidence"));
            }
            field.entry = Some(coords);
            if fields.insert(field.id.clone(), field).is_some() {
                return Err(Error("duplicate field ID"));
            }
        }
        if fields.is_empty() || fields.keys().ne(entries.keys()) {
            return Err(Error("field set differs from registry"));
        }
        Ok(Self {
            fields,
            entries,
            edges: OnceLock::new(),
            portals: OnceLock::new(),
            navigation: OnceLock::new(),
            dungeon_navigation: OnceLock::new(),
            regional_navigation: OnceLock::new(),
            frontier_navigation: OnceLock::new(),
        })
    }
    pub fn fields(&self) -> &BTreeMap<String, Field> {
        &self.fields
    }
    pub fn navigation(&self, id: &str) -> Result<Option<&crate::navigation::Grid>> {
        let field = self.get(id)?;
        if !matches!(field.id.as_str(), "K07" | "L12" | "OLD" | "I08" | "I09" | "K08" | "L11") {
            return Ok(None);
        }
        let root = field
            .path
            .parent()
            .and_then(Path::parent)
            .ok_or(Error("navigation runtime root missing"))?;
        // Validate/cache each source profile independently. A missing dungeon
        // sprite must not prevent loading the existing outdoor navigation.
        let data = if field.id == "OLD" {
            cached(&self.dungeon_navigation, || {
                crate::navigation::Navigation::open_dungeon(root)
            })?
        } else if matches!(field.id.as_str(), "K08" | "L11") {
            cached(&self.frontier_navigation, || {
                crate::navigation::Navigation::open_frontier(root)
            })?
        } else if matches!(field.id.as_str(), "I08" | "I09") {
            cached(&self.regional_navigation, || {
                crate::navigation::Navigation::open_regional(root)
            })?
        } else {
            cached(&self.navigation, || {
                crate::navigation::Navigation::open(root)
            })?
        };
        Ok(Some(
            data.get(&field.id, &self.entries[&field.id].field_sha256)?,
        ))
    }
    pub fn entries(&self) -> &BTreeMap<String, Entry> {
        &self.entries
    }
    pub fn get(&self, id: &str) -> Result<&Field> {
        if !valid_id(id) {
            return Err(Error("invalid field ID"));
        }
        let field = self
            .fields
            .get(&id.to_ascii_uppercase())
            .ok_or(Error("unknown field"))?;
        if file_hash(&field.path)? != self.entries[&field.id].field_sha256 {
            return Err(Error("field changed since verification"));
        }
        Ok(field)
    }
    pub fn list_maps(&self, category: &str) -> Result<Vec<&Field>> {
        if !matches!(category, "outdoor" | "special") {
            return Err(Error("invalid map category"));
        }
        Ok(self
            .fields
            .values()
            .filter(|f| self.entries[&f.id].category == category)
            .collect())
    }
    pub fn resolve(&self, source: &str, request: &str) -> Result<(&Field, u8)> {
        let source = self.get(source)?;
        let direction = match request.to_lowercase().as_str() {
            "north" | "n" | "북" | "북쪽" => Some(0),
            "south" | "s" | "남" | "남쪽" => Some(1),
            "west" | "w" | "서" | "서쪽" => Some(2),
            "east" | "e" | "동" | "동쪽" => Some(3),
            _ => None,
        };
        let direction = direction
            .or_else(|| {
                source
                    .neighbors
                    .iter()
                    .position(|n| n.as_deref() == Some(request.to_ascii_uppercase().as_str()))
            })
            .ok_or(Error("field is not directly connected"))?;
        let target = source.neighbors[direction]
            .as_ref()
            .ok_or(Error("no field in this direction"))?;
        if target == &source.id {
            return Err(Error("already in this field"));
        }
        let destination = self.get(target)?;
        destination.entry_point()?;
        Ok((destination, direction as u8))
    }
    pub fn exits(&self, id: &str) -> Result<Vec<String>> {
        let source = self.get(id)?;
        let mut result = Vec::new();
        for (i, target) in source.neighbors.iter().enumerate() {
            let Some(target) = target else {
                continue;
            };
            let label = if target == &source.id {
                format!("{target} (자기 지도 연결, 이동 없음)")
            } else if let Ok(field) = self.get(target) {
                format!("{} {}", field.id, field.name)
            } else {
                format!("{target} (파일/진입 좌표 미복원)")
            };
            result.push(format!("{}: {label}", ["북", "남", "서", "동"][i]));
        }
        Ok(result)
    }
    pub fn crossing_point(
        &self,
        source: &str,
        destination: &str,
        direction: u8,
        x: i32,
        y: i32,
    ) -> Result<[i32; 3]> {
        let source = self.get(source)?;
        let destination = self.get(destination)?;
        if direction > 3
            || source.neighbors[direction as usize].as_deref() != Some(&destination.id)
            || source.id == destination.id
            || !source.contains(x, y, 0)
        {
            return Err(Error("invalid crossing"));
        }
        let edges = cached(&self.edges, || {
            if hash(EDGE_BYTES) != EDGE_HASH {
                return Err(Error("edge registry fingerprint mismatch"));
            }
            serde_json::from_slice::<Edges>(EDGE_BYTES).map_err(|_| Error("invalid edge registry"))
        })?;
        let record = edges
            .fields
            .get(&destination.id)
            .ok_or(Error("field has no reconstructed edge entries"))?;
        if record.field_sha256 != self.entries[&destination.id].field_sha256 {
            return Err(Error("edge source fingerprint mismatch"));
        }
        crossing_candidates(
            [source.width, source.height],
            [destination.width, destination.height],
            direction,
            [x, y],
            &record.sides[(direction ^ 1) as usize],
        )
    }
    pub fn portals(&self, id: &str) -> Result<&[Portal]> {
        let portals = cached(&self.portals, || self.load_portals())?;
        portals
            .get(&id.to_ascii_uppercase())
            .map(Vec::as_slice)
            .ok_or(Error("unknown portal field"))
    }
    fn load_portals(&self) -> Result<BTreeMap<String, Vec<Portal>>> {
        if hash(PORTAL_BYTES) != PORTAL_HASH {
            return Err(Error("portal registry fingerprint mismatch"));
        }
        let data: PortalRegistry =
            serde_json::from_slice(PORTAL_BYTES).map_err(|_| Error("invalid portal registry"))?;
        if data.schema_version != 1
            || data.policy != "unconditional_cevnt_position_v1"
            || data.field_list_sha256 != hash(listing(&self.entries).as_bytes())
        {
            return Err(Error("portal source set mismatch"));
        }
        let mut result: BTreeMap<String, Vec<Portal>> = self
            .fields
            .keys()
            .map(|id| (id.clone(), Vec::new()))
            .collect();
        let mut sources = BTreeMap::new();
        let mut seen = BTreeSet::new();
        for row in data.portals {
            let source = self.get(&row.map_id)?;
            let destination = self.get(&row.destination)?;
            if !sources.contains_key(&source.id) {
                sources.insert(
                    source.id.clone(),
                    fs::read(&source.path).map_err(|_| Error("cannot read portal source"))?,
                );
            }
            if !(1..=4096).contains(&row.body_size) {
                return Err(Error("invalid portal body size"));
            }
            let end = row
                .body_offset
                .checked_add(row.body_size)
                .ok_or(Error("invalid portal offset"))?;
            let body = sources[&source.id]
                .get(row.body_offset..end)
                .ok_or(Error("portal body outside source"))?;
            if hash(body) != row.body_sha256 {
                return Err(Error("portal body fingerprint mismatch"));
            }
            let parsed = parse_portal_body(body)?;
            let expected = if source.id == destination.id {
                "this field".into()
            } else {
                format!("{}.fld", destination.id.to_ascii_lowercase())
            };
            let [left, top, right, bottom] = parsed.rectangle;
            if parsed.event_id != row.event_id
                || parsed.rectangle != row.rectangle
                || parsed.target != expected
                || parsed.point != row.point
                || !source.contains(left, top, 0)
                || left >= right
                || right > source.width
                || top >= bottom
                || bottom > source.height
                || !destination.contains(row.point[0], row.point[1], row.point[2])
                || !seen.insert((source.id.clone(), row.event_id))
            {
                return Err(Error("portal evidence mismatch"));
            }
            result
                .get_mut(&source.id)
                .ok_or(Error("missing portal source"))?
                .push(Portal {
                    map_id: source.id.clone(),
                    event_id: row.event_id,
                    rectangle: row.rectangle,
                    destination: destination.id.clone(),
                    point: row.point,
                });
        }
        Ok(result)
    }
}

/// Local opposite-edge policy. Integer arithmetic reproduces Python's round
/// ties-to-even and its distance/lateral/lexicographic candidate tie order.
pub fn crossing_candidates(
    source: [i32; 2],
    destination: [i32; 2],
    direction: u8,
    xy: [i32; 2],
    candidates: &[[i32; 2]],
) -> Result<[i32; 3]> {
    if direction > 3
        || source
            .iter()
            .chain(&destination)
            .any(|v| !(401..=65535).contains(v))
        || xy
            .iter()
            .zip(source)
            .any(|(v, limit)| *v < 0 || *v >= limit)
    {
        return Err(Error("invalid crossing coordinates"));
    }
    if candidates.iter().any(|p| {
        p.iter()
            .zip(destination)
            .any(|(v, limit)| *v < 0 || *v >= limit)
    }) {
        return Err(Error("edge candidate outside field"));
    }
    let axis = usize::from(direction >= 2);
    let numerator = i64::from(xy[axis]) * i64::from(destination[axis] - 1);
    let denominator = i64::from(source[axis] - 1);
    let quotient = numerator / denominator;
    let remainder = numerator % denominator;
    let rounded = quotient
        + i64::from(
            remainder * 2 > denominator || remainder * 2 == denominator && quotient % 2 == 1,
        );
    let along = (rounded as i32).min(destination[axis] - 240).max(240);
    let ideal = [
        [along, 240],
        [along, destination[1] - 240],
        [240, along],
        [destination[0] - 240, along],
    ][(direction ^ 1) as usize];
    let point = candidates
        .iter()
        .filter(|p| (i64::from(p[axis]) - i64::from(along)).abs() <= 512)
        .min_by_key(|p| {
            let dx = i64::from(p[0]) - i64::from(ideal[0]);
            let dy = i64::from(p[1]) - i64::from(ideal[1]);
            (
                dx * dx + dy * dy,
                (i64::from(p[axis]) - i64::from(along)).abs(),
                **p,
            )
        })
        .ok_or(Error("no nearby passage on opposite edge"))?;
    Ok([point[0], point[1], 0])
}
