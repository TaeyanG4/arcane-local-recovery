//! Conservative ground navigation from preserved terrain/static geometry.
//! A clear cell reserves its profile's square footprint everywhere inside it. Routes
//! avoid obstacle corners; obstructed routes use a four-way grid search.
//! The world supplies dynamic bodies/reservations separately from this evidence.
mod crowd;
use crate::{Error, Result, fields};
pub use crowd::Barrier;
use serde::Deserialize;
use std::{
    collections::{BTreeMap, VecDeque},
    path::Path,
};

const DATA: &[u8] = include_bytes!("../../data/field-navigation-v1.json");
const HASH: &str = "7be4da8922ce088eed8dc41f3795a3e4e82aab3cc4ec65a4284ea4346ec71a4e";
const DUNGEON_DATA: &[u8] = include_bytes!("../../data/field-navigation-dungeon-v1.json");
const DUNGEON_HASH: &str = "ff04de2a5236564314dedd1814c1946b5705ef89ff0934cb2e1e01da7e4ae514";
const FRONTIER_DATA: &[u8] = include_bytes!("../../data/field-navigation-frontier-v1.json");
const FRONTIER_HASH: &str = "45b67bec8fe1599ae69c6c32f241019c5bdeeb86861b97fb5250ac9cac568c3a";
const REGIONAL_DATA: &[u8] = include_bytes!("../../data/field-navigation-regional-v1.json");
const REGIONAL_HASH: &str = "7948ce4405b2d168959816dde51a3636c6ce04997d65e844d3cc6ed7605b855c";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Registry {
    schema_version: u32,
    policy: String,
    cell_size: u16,
    width: u16,
    height: u16,
    footprint_half: u16,
    assets: BTreeMap<String, String>,
    fields: BTreeMap<String, Record>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    field_sha256: String,
    walkable_hex: String,
    clear_cells: usize,
    rectangles: usize,
}
pub struct Navigation {
    grids: BTreeMap<String, (String, Grid)>,
}
pub struct Grid {
    width: usize,
    height: usize,
    cell: u16,
    clear: Vec<bool>,
}
impl Navigation {
    pub(crate) fn open_frontier(root: &Path) -> Result<Self> {
        Self::open_profile(root, FRONTIER_DATA, FRONTIER_HASH, "frontier_ground_static_v1",
            (255, 255, 32, 32), &["K08", "L11"])
    }
    pub(crate) fn open_regional(root: &Path) -> Result<Self> {
        Self::open_profile(
            root,
            REGIONAL_DATA,
            REGIONAL_HASH,
            "regional_ground_static_v1",
            (255, 255, 32, 32),
            &["I08", "I09"],
        )
    }
    pub(crate) fn open_dungeon(root: &Path) -> Result<Self> {
        Self::open_profile(
            root,
            DUNGEON_DATA,
            DUNGEON_HASH,
            "dungeon_ground_static_v1",
            (1020, 1020, 8, 8),
            &["OLD"],
        )
    }
    pub(crate) fn open(root: &Path) -> Result<Self> {
        Self::open_profile(
            root,
            DATA,
            HASH,
            "monster_ground_static_v1",
            (255, 255, 32, 32),
            &["K07", "L12"],
        )
    }
    fn open_profile(
        root: &Path,
        data: &[u8],
        hash: &str,
        policy: &str,
        dimensions: (u16, u16, u16, u16),
        maps: &[&str],
    ) -> Result<Self> {
        if fields::hash(data) != hash {
            return Err(Error("navigation evidence changed"));
        }
        let r: Registry =
            serde_json::from_slice(data).map_err(|_| Error("invalid navigation registry"))?;
        if r.schema_version != 1
            || r.policy != policy
            || (r.width, r.height, r.cell_size, r.footprint_half) != dimensions
            || r.fields.len() != maps.len()
            || maps.iter().any(|id| !r.fields.contains_key(*id))
            || r.assets.is_empty()
        {
            return Err(Error("unsupported navigation evidence"));
        }
        // These names come from the fingerprinted, embedded registry, not from
        // the client. Still reject traversal before joining a runtime path.
        for (name, hash) in r.assets {
            if name.contains('\\')
                || name.contains("..")
                || name.starts_with('/')
                || !(name == "Arcane.res"
                    || name.starts_with("tile/")
                    || name.starts_with("sprite/"))
                || fields::file_hash(&root.join(&name))? != hash
            {
                return Err(Error("navigation asset differs from evidence"));
            }
        }
        let mut grids = BTreeMap::new();
        for (id, record) in r.fields {
            let n = usize::from(r.width) * usize::from(r.height);
            if record.rectangles == 0 {
                return Err(Error("invalid navigation bitmap"));
            }
            let clear = decode_bitmap(&record.walkable_hex, n, record.clear_cells)?;
            grids.insert(
                id,
                (
                    record.field_sha256,
                    Grid {
                        width: usize::from(r.width),
                        height: usize::from(r.height),
                        cell: r.cell_size,
                        clear,
                    },
                ),
            );
        }
        Ok(Self { grids })
    }
    pub(crate) fn get(&self, id: &str, hash: &str) -> Result<&Grid> {
        let (expected, grid) = self
            .grids
            .get(id)
            .ok_or(Error("navigation not established for field"))?;
        if expected != hash {
            return Err(Error("navigation field differs from evidence"));
        }
        Ok(grid)
    }
}

fn decode_bitmap(hex: &str, n: usize, count: usize) -> Result<Vec<bool>> {
    if n == 0 || hex.len() != n.div_ceil(8) * 2 {
        return Err(Error("invalid navigation bitmap"));
    }
    let mut bytes = Vec::with_capacity(n.div_ceil(8));
    for pair in hex.as_bytes().chunks_exact(2) {
        let a = (pair[0] as char)
            .to_digit(16)
            .ok_or(Error("invalid navigation hex"))?;
        let b = (pair[1] as char)
            .to_digit(16)
            .ok_or(Error("invalid navigation hex"))?;
        bytes.push(((a << 4) | b) as u8);
    }
    let clear: Vec<_> = (0..n).map(|i| bytes[i / 8] & (1 << (i % 8)) != 0).collect();
    // An exact multiple of eight has no padding byte. In particular OLD's
    // 1020x1020 fine grid must not index one byte beyond its bitmap.
    if clear.iter().filter(|v| **v).count() != count || (n % 8 != 0 && bytes[n / 8] >> (n % 8) != 0)
    {
        return Err(Error("navigation count or padding mismatch"));
    }
    Ok(clear)
}
impl Grid {
    fn index(&self, [x, y]: [u16; 2]) -> Option<usize> {
        let x = usize::from(x / self.cell);
        let y = usize::from(y / self.cell);
        (x < self.width && y < self.height).then_some(y * self.width + x)
    }
    fn cell_clear(&self, x: i64, y: i64) -> bool {
        x >= 0
            && y >= 0
            && (x as usize) < self.width
            && (y as usize) < self.height
            && self.clear[y as usize * self.width + x as usize]
    }
    pub fn contains(&self, point: [u16; 2]) -> bool {
        self.index(point).is_some_and(|i| self.clear[i])
    }
    /// Integer supercover traversal; a segment touching a grid corner requires
    /// both adjacent cells as well as the diagonal cell to be clear.
    pub fn line_clear(&self, from: [u16; 2], to: [u16; 2]) -> bool {
        if !self.contains(from) || !self.contains(to) {
            return false;
        }
        let [x0, y0] = from.map(i64::from);
        let [x1, y1] = to.map(i64::from);
        let size = i64::from(self.cell);
        let (mut x, mut y) = (x0 / size, y0 / size);
        let (end_x, end_y) = (x1 / size, y1 / size);
        let (sx, sy) = ((x1 - x0).signum(), (y1 - y0).signum());
        let (dx, dy) = ((x1 - x0).abs(), (y1 - y0).abs());
        let mut nx = if sx > 0 {
            (x + 1) * size - x0
        } else {
            x0 - x * size
        };
        let mut ny = if sy > 0 {
            (y + 1) * size - y0
        } else {
            y0 - y * size
        };
        while (x, y) != (end_x, end_y) {
            // An endpoint exactly on a boundary belongs to its floor cell.
            // Do not step past that cell on an axis that has already arrived
            // (especially a negative axis meeting another axis at t == 1).
            let order = if x == end_x {
                std::cmp::Ordering::Greater
            } else if y == end_y {
                std::cmp::Ordering::Less
            } else {
                (nx * dy).cmp(&(ny * dx))
            };
            match order {
                std::cmp::Ordering::Less => {
                    x += sx;
                    nx += size;
                }
                std::cmp::Ordering::Greater => {
                    y += sy;
                    ny += size;
                }
                std::cmp::Ordering::Equal => {
                    if !self.cell_clear(x + sx, y) || !self.cell_clear(x, y + sy) {
                        return false;
                    }
                    x += sx;
                    y += sy;
                    nx += size;
                    ny += size;
                }
            }
            if !self.cell_clear(x, y) {
                return false;
            }
        }
        true
    }
    fn center(&self, i: usize) -> [u16; 2] {
        [
            (i % self.width) as u16 * self.cell + self.cell / 2,
            (i / self.width) as u16 * self.cell + self.cell / 2,
        ]
    }
    /// Exact goal or no route. A budget exhaustion must never be presented as
    /// a reachable endpoint. The world may send only a prefix of a valid route.
    pub fn route(
        &self,
        from: [u16; 2],
        to: [u16; 2],
        budget: usize,
    ) -> Result<Option<Vec<[u16; 2]>>> {
        if !(1..=4096).contains(&budget) {
            return Err(Error("invalid navigation budget"));
        }
        if !self.contains(from) || !self.contains(to) {
            return Ok(None);
        }
        if from == to {
            return Ok(Some(vec![]));
        }
        if self.line_clear(from, to) {
            return Ok(Some(vec![to]));
        }
        let start = self.index(from).unwrap();
        let end = self.index(to).unwrap();
        let mut prev = vec![usize::MAX; self.clear.len()];
        prev[start] = start;
        let mut todo = VecDeque::from([start]);
        let mut visited = 0;
        while let Some(i) = todo.pop_front() {
            if i == end {
                break;
            }
            visited += 1;
            if visited > budget {
                return Ok(None);
            }
            let (x, y) = (i % self.width, i / self.width);
            for (nx, ny) in [
                (x as i64 - 1, y as i64),
                (x as i64 + 1, y as i64),
                (x as i64, y as i64 - 1),
                (x as i64, y as i64 + 1),
            ] {
                if !self.cell_clear(nx, ny) {
                    continue;
                }
                let next = ny as usize * self.width + nx as usize;
                if prev[next] == usize::MAX {
                    prev[next] = i;
                    todo.push_back(next);
                }
            }
        }
        if prev[end] == usize::MAX {
            return Ok(None);
        }
        let mut cells = vec![end];
        let mut i = end;
        while i != start {
            i = prev[i];
            cells.push(i);
        }
        cells.reverse();
        let mut points = vec![from];
        points.extend(cells.into_iter().map(|i| self.center(i)));
        points.push(to);
        points.dedup();
        let mut route: Vec<[u16; 2]> = Vec::new();
        for p in points {
            while route.len() >= 2 {
                let a = route[route.len() - 2].map(i64::from);
                let b = route[route.len() - 1].map(i64::from);
                let c = p.map(i64::from);
                let ab = [b[0] - a[0], b[1] - a[1]];
                let bc = [c[0] - b[0], c[1] - b[1]];
                if ab[0] * bc[1] != ab[1] * bc[0] || ab[0] * bc[0] + ab[1] * bc[1] <= 0 {
                    break;
                }
                route.pop();
            }
            route.push(p);
        }
        if route.windows(2).any(|p| !self.line_clear(p[0], p[1])) {
            return Ok(None);
        }
        route.remove(0);
        Ok(Some(route))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bitmap_exact_bytes_padding_and_truncation() {
        assert_eq!(decode_bitmap("ff", 8, 8).unwrap(), vec![true; 8]);
        assert_eq!(decode_bitmap("ffff", 16, 16).unwrap(), vec![true; 16]);
        assert_eq!(decode_bitmap("ff01", 9, 9).unwrap(), vec![true; 9]);
        for (hex, n, count) in [
            ("ff", 9, 8),
            ("ff01", 8, 8),
            ("ff81", 9, 9),
            ("ff01", 9, 8),
            ("gg", 8, 0),
            ("", 0, 0),
        ] {
            assert!(decode_bitmap(hex, n, count).is_err());
        }
        let n = 1020 * 1020;
        assert_eq!(decode_bitmap(&"ff".repeat(n / 8), n, n).unwrap().len(), n);
    }
    fn grid(rows: &[&str]) -> Grid {
        Grid {
            width: rows[0].len(),
            height: rows.len(),
            cell: 32,
            clear: rows
                .iter()
                .flat_map(|row| row.bytes().map(|b| b == b'.'))
                .collect(),
        }
    }
    #[test]
    fn walls_corners_and_detours() {
        let g = grid(&[".....", "..#..", "..#..", "....."]);
        assert!(!g.line_clear([16, 48], [144, 48]));
        let path = g.route([16, 48], [144, 48], 100).unwrap().unwrap();
        assert_eq!(path.last(), Some(&[144, 48]));
        let mut prior = [16, 48];
        for point in path {
            assert!(g.line_clear(prior, point));
            prior = point;
        }
        assert!(g.route([16, 48], [144, 48], 1).unwrap().is_none());
        assert!(!grid(&[".#", "#."]).line_clear([16, 16], [48, 48]));
        assert!(
            grid(&[".#", "#."])
                .route([16, 16], [48, 48], 10)
                .unwrap()
                .is_none()
        );
    }
    #[test]
    fn bounds_zero_length_and_reverse_segments() {
        let g = grid(&["...", "...", "..."]);
        assert!(g.route([16, 16], [16, 16], 1).unwrap().unwrap().is_empty());
        assert!(!g.contains([96, 16]));
        assert!(!g.contains([16, 96]));
        assert!(!g.line_clear([65535, 65535], [16, 16]));
        for from in [[0, 0], [16, 16], [32, 32], [95, 95]] {
            for to in [[0, 0], [16, 16], [32, 32], [95, 95]] {
                assert!(g.line_clear(from, to));
            }
        }
        assert!(g.route([16, 16], [48, 48], 0).is_err());
        assert!(g.route([16, 16], [48, 48], 4097).is_err());
    }
    #[test]
    fn boundary_endpoints_are_symmetric_and_never_overshoot() {
        let points: Vec<_> = [0, 16, 32, 48, 64, 80, 95]
            .into_iter()
            .flat_map(|x| [0, 16, 32, 48, 64, 80, 95].map(|y| [x, y]))
            .collect();
        let mut g = grid(&["...", "...", "..."]);
        for &a in &points {
            for &b in &points {
                assert!(g.line_clear(a, b), "open {a:?} -> {b:?}");
                if a != b {
                    assert_eq!(g.route(a, b, 1).unwrap(), Some(vec![b]));
                }
            }
        }
        for blocked in 0..9 {
            g.clear[blocked] = false;
            for &a in &points {
                for &b in &points {
                    assert_eq!(
                        g.line_clear(a, b),
                        g.line_clear(b, a),
                        "wall {blocked}, {a:?} <-> {b:?}"
                    );
                }
            }
            g.clear[blocked] = true;
        }
    }
}
