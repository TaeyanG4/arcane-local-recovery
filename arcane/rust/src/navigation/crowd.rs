//! Local crowd policy geometry, not recovered original actor collision radii.
use super::{Grid, VecDeque};
use crate::{Error, Result};

#[derive(Clone, Copy, Debug)]
pub struct Barrier {
    pub from: [u16; 2],
    pub to: [u16; 2],
    pub clearance: u16,
}
fn point_segment(p: [u16; 2], a: [u16; 2], b: [u16; 2]) -> f64 {
    let p = p.map(f64::from);
    let a = a.map(f64::from);
    let b = b.map(f64::from);
    let d = [b[0] - a[0], b[1] - a[1]];
    let length = d[0] * d[0] + d[1] * d[1];
    let t = if length == 0.0 {
        0.0
    } else {
        (((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / length).clamp(0.0, 1.0)
    };
    (p[0] - a[0] - t * d[0]).powi(2) + (p[1] - a[1] - t * d[1]).powi(2)
}
fn cross(a: [u16; 2], b: [u16; 2], p: [u16; 2]) -> i64 {
    (i64::from(b[0]) - i64::from(a[0])) * (i64::from(p[1]) - i64::from(a[1]))
        - (i64::from(b[1]) - i64::from(a[1])) * (i64::from(p[0]) - i64::from(a[0]))
}
fn segments(a: [u16; 2], b: [u16; 2], c: [u16; 2], d: [u16; 2]) -> f64 {
    let opposite = |x: i64, y: i64| x == 0 || y == 0 || x.signum() != y.signum();
    let bounds =
        (0..2).all(|i| a[i].min(b[i]) <= c[i].max(d[i]) && c[i].min(d[i]) <= a[i].max(b[i]));
    if bounds
        && opposite(cross(a, b, c), cross(a, b, d))
        && opposite(cross(c, d, a), cross(c, d, b))
    {
        return 0.0;
    }
    point_segment(a, c, d)
        .min(point_segment(b, c, d))
        .min(point_segment(c, a, b))
        .min(point_segment(d, a, b))
}
impl Barrier {
    pub fn body(at: [u16; 2], clearance: u16) -> Self {
        Self {
            from: at,
            to: at,
            clearance,
        }
    }
    pub fn contains(&self, point: [u16; 2]) -> bool {
        point_segment(point, self.from, self.to) + 1e-6 < f64::from(self.clearance).powi(2)
    }
    /// Sweep the entire segment. A spawn or owner teleport may start inside a
    /// body: permit only separation that never moves deeper, never traversal.
    pub fn allows(&self, from: [u16; 2], to: [u16; 2]) -> bool {
        let distance = segments(from, to, self.from, self.to);
        let minimum = f64::from(self.clearance).powi(2);
        if distance + 1e-6 >= minimum {
            return true;
        }
        let start = point_segment(from, self.from, self.to);
        let end = point_segment(to, self.from, self.to);
        start < minimum && end > start + 1e-6 && distance + 1e-6 >= start
    }
}
impl Grid {
    pub fn crowd_clear(&self, from: [u16; 2], to: [u16; 2], barriers: &[Barrier]) -> bool {
        self.line_clear(from, to) && barriers.iter().all(|b| b.allows(from, to))
    }
    /// A complete route to one of the goals in one bounded search. Goal order
    /// resolves ties; callers put the existing radial attack point first.
    pub fn route_avoiding(
        &self,
        from: [u16; 2],
        goals: &[[u16; 2]],
        barriers: &[Barrier],
        budget: usize,
    ) -> Result<Option<Vec<[u16; 2]>>> {
        self.crowd_search(from, goals, barriers, budget, None)
    }
    /// Find a reachable side pocket, at least one body-width off the blocked
    /// travel line. In a corridor with no pocket the correct result is waiting.
    pub fn refuge(
        &self,
        from: [u16; 2],
        toward: [u16; 2],
        barriers: &[Barrier],
    ) -> Result<Option<Vec<[u16; 2]>>> {
        self.crowd_search(from, &[], barriers, 1024, Some(toward))
    }
    fn crowd_search(
        &self,
        from: [u16; 2],
        goals: &[[u16; 2]],
        barriers: &[Barrier],
        budget: usize,
        refuge: Option<[u16; 2]>,
    ) -> Result<Option<Vec<[u16; 2]>>> {
        if !(1..=4096).contains(&budget) || goals.len() > 17 || barriers.len() > 4096 {
            return Err(Error("invalid crowd navigation budget"));
        }
        if !self.contains(from) {
            return Ok(None);
        }
        let goals: Vec<_> = goals
            .iter()
            .copied()
            .filter(|&p| self.contains(p) && !barriers.iter().any(|b| b.contains(p)))
            .collect();
        if refuge.is_none() && goals.is_empty() {
            return Ok(None);
        }
        let start = self.index(from).unwrap();
        let mut prev = vec![usize::MAX; self.clear.len()];
        let mut todo = VecDeque::from([start]);
        prev[start] = start;
        let point = |i| if i == start { from } else { self.center(i) };
        let mut visited = 0;
        while let Some(i) = todo.pop_front() {
            visited += 1;
            if visited > budget {
                return Ok(None);
            }
            let at = point(i);
            let goal = if let Some(toward) = refuge {
                let length = point_segment(toward, from, from);
                let away = if length == 0.0 {
                    point_segment(at, from, from)
                } else {
                    (cross(from, toward, at) as f64).powi(2) / length
                };
                (away >= 32.0_f64.powi(2) && !barriers.iter().any(|b| b.contains(at))).then_some(at)
            } else {
                goals
                    .iter()
                    .copied()
                    .find(|&p| self.crowd_clear(at, p, barriers))
            };
            if let Some(goal) = goal {
                let mut route = vec![goal];
                let mut node = i;
                while node != start {
                    route.push(point(node));
                    node = prev[node];
                }
                route.push(from);
                route.reverse();
                route.dedup();
                // Every shortcut must pass both terrain and full swept-body
                // checks; checking only its endpoints would cut through actors.
                let mut compact: Vec<[u16; 2]> = Vec::new();
                for p in route {
                    while compact.len() >= 2
                        && self.crowd_clear(compact[compact.len() - 2], p, barriers)
                    {
                        compact.pop();
                    }
                    compact.push(p);
                }
                if compact
                    .windows(2)
                    .any(|s| !self.crowd_clear(s[0], s[1], barriers))
                {
                    return Ok(None);
                }
                compact.remove(0);
                return Ok(Some(compact));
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
                let candidate = point(next);
                if refuge.is_some() && point_segment(candidate, from, from) > 256.0_f64.powi(2) {
                    continue;
                }
                if prev[next] == usize::MAX && self.crowd_clear(at, candidate, barriers) {
                    prev[next] = i;
                    todo.push_back(next);
                }
            }
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn grid(rows: &[&str]) -> Grid {
        Grid {
            width: rows[0].len(),
            height: rows.len(),
            cell: 32,
            clear: rows
                .iter()
                .flat_map(|s| s.bytes().map(|b| b == b'.'))
                .collect(),
        }
    }
    #[test]
    fn swept_bodies_and_crossing_reservations() {
        let body = Barrier::body([64, 64], 32);
        assert!(!body.allows([0, 64], [128, 64]));
        assert!(body.allows([0, 32], [128, 32]));
        assert!(!body.allows([0, 33], [128, 33]));
        let lane = Barrier {
            from: [64, 0],
            to: [64, 128],
            clearance: 32,
        };
        assert!(!lane.allows([0, 64], [128, 64]));
        assert!(lane.allows([32, 0], [32, 128]));
        assert!(body.allows([64, 64], [96, 64]));
        assert!(body.allows([80, 64], [100, 64]));
        assert!(!body.allows([80, 64], [32, 64]));
        assert!(!body.allows([80, 64], [80, 64]));
        let far = Barrier::body([65535, 65535], 32);
        assert!(!far.allows([0, 0], [65535, 65535]));
    }
    #[test]
    fn routes_detour_and_do_not_tunnel_or_accept_blocked_goals() {
        let g = grid(&[".......", ".......", ".......", ".......", "......."]);
        let barriers = [Barrier::body([112, 80], 32)];
        let route = g
            .route_avoiding([16, 80], &[[208, 80]], &barriers, 100)
            .unwrap()
            .unwrap();
        let mut at = [16, 80];
        assert!(route.len() > 1);
        for to in route {
            assert!(g.crowd_clear(at, to, &barriers));
            at = to;
        }
        assert_eq!(at, [208, 80]);
        assert!(
            g.route_avoiding([16, 80], &[[112, 80]], &barriers, 100)
                .unwrap()
                .is_none()
        );
        assert!(
            g.route_avoiding([16, 80], &[[208, 80]], &barriers, 1)
                .unwrap()
                .is_none()
        );
        assert!(
            g.route_avoiding([16, 80], &[[208, 80]], &barriers, 0)
                .is_err()
        );
        assert!(
            g.route_avoiding([16, 80], &[[208, 80]], &barriers, 4097)
                .is_err()
        );
    }
    #[test]
    fn alternative_attack_point_and_escape_from_overlap() {
        let g = grid(&[".......", ".......", ".......", ".......", "......."]);
        let barriers = [Barrier::body([112, 80], 32)];
        let route = g
            .route_avoiding([16, 80], &[[112, 80], [80, 48]], &barriers, 100)
            .unwrap()
            .unwrap();
        assert_eq!(route.last(), Some(&[80, 48]));
        let route = g
            .route_avoiding([112, 80], &[[176, 80]], &barriers, 100)
            .unwrap()
            .unwrap();
        assert_eq!(route, vec![[176, 80]]);
    }
    #[test]
    fn blocked_corridor_waits_but_side_pocket_allows_yielding() {
        let sealed = grid(&["#######", ".......", "#######"]);
        let blockers = [Barrier::body([112, 48], 32)];
        assert!(
            sealed
                .route_avoiding([48, 48], &[[176, 48]], &blockers, 100)
                .unwrap()
                .is_none()
        );
        assert!(
            sealed
                .refuge([48, 48], [176, 48], &blockers)
                .unwrap()
                .is_none()
        );
        let bay = grid(&["..#####", ".......", "#######"]);
        let route = bay.refuge([48, 48], [176, 48], &blockers).unwrap().unwrap();
        let mut at = [48, 48];
        for to in route {
            assert!(bay.crowd_clear(at, to, &blockers));
            at = to;
        }
        assert_eq!(at[1], 16);
        let waiting = [Barrier::body(at, 32)];
        assert!(
            bay.route_avoiding([112, 48], &[[16, 48]], &waiting, 100)
                .unwrap()
                .is_some()
        );
    }
}
