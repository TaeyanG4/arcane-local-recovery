// Included in monsters::tests to exercise private session state without adding
// a production command that bypasses validated spawn placement. No game GUI.
#[test]
fn old_nineteen_mixed_crowd_under_irregular_ticks() {
    use std::{
        path::Path,
        time::{SystemTime, UNIX_EPOCH},
    };
    let fields = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../runtime/field");
    if !fields.join("OLD.fld").is_file() {
        eprintln!("preserved OLD assets absent; native crowd integration skipped");
        return;
    }
    let unique = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!("arcane-crowd-{}-{unique}", std::process::id()));
    std::fs::create_dir(&root).unwrap();
    struct Cleanup(std::path::PathBuf);
    impl Drop for Cleanup {
        fn drop(&mut self) {
            assert_eq!(self.0.parent(), Some(std::env::temp_dir().as_path()));
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }
    let _cleanup = Cleanup(root.clone());
    let path = root.join("crowd.sqlite3");
    let store = Store::open_campaign(&path).unwrap();
    let catalog = Catalog::open(&fields).unwrap();
    let c = store
        .create(0, "Crowd", [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7])
        .unwrap();
    let c = store
        .save(&SaveUpdate {
            id: c.actor.id,
            revision: c.revision,
            map: "OLD".into(),
            x: 1500,
            y: 1244,
            z: 0,
            battle_mode: 0,
            hp: c.actor.hp,
            experience: 0,
            kills: 0,
        })
        .unwrap();
    let mut world = LocalWorld::new(&store, &catalog, c).unwrap();
    world.configure_monsters(true).unwrap();
    world.configure_projectiles(true).unwrap();
    world.configure_arrows(true).unwrap();
    let mut clock = Clock {
        monotonic: 100.0,
        epoch_ms: 1000000,
    };
    world.enter(clock).unwrap();
    world.packet(&[0x70, 3, 0, 0, 0xff, 0xff], clock).unwrap();
    // After normal validated entry, inject only this test's live/database
    // positions. Production still rejects modified OLD spawn configurations.
    let db = rusqlite::Connection::open(&path).unwrap();
    let grid = catalog.navigation("OLD").unwrap().unwrap();
    for (i, row) in world.population.encounters.iter_mut().enumerate() {
        row.x = 1132 + 36 * i as u16;
        row.y = 1100;
        assert!(grid.contains([row.x, row.y]));
        db.execute(
            "UPDATE encounters SET x=?1,y=?2 WHERE wire_id=?3",
            rusqlite::params![row.x, row.y, row.wire_id],
        )
        .unwrap();
        let mut brain = Brain::new(row, clock.monotonic);
        brain.mode = Mode::Chase;
        brain.aggro_until = clock.monotonic + 30.0;
        world.monsters.insert(row.wire_id, brain);
    }
    let homes: Vec<_> = world
        .population
        .encounters
        .iter()
        .map(|r| (r.wire_id, r.x, r.y))
        .collect();
    let mut moved = std::collections::BTreeSet::new();
    let mut attacks = std::collections::BTreeSet::new();
    for dt in [0.033, 0.066, 0.12, 0.04, 0.1]
        .into_iter()
        .cycle()
        .take(100)
    {
        let before = world.population.encounters.clone();
        clock.monotonic += dt;
        clock.epoch_ms += (dt * 1000.0).round() as i64;
        world.tick(clock).unwrap();
        assert!(
            world.pending.is_none(),
            "crowd must not collapse the healed fixture"
        );
        let rows = &world.population.encounters;
        for (i, row) in rows.iter().enumerate() {
            for other in &rows[i + 1..] {
                assert!(
                    squared([row.x, row.y], [other.x, other.y]) >= 32 * 32,
                    "overlap at {}: {:?} {:?}",
                    clock.monotonic,
                    row,
                    other
                );
            }
            let prior = &before[i];
            let distance = (f64::from(row.x) - f64::from(prior.x))
                .hypot(f64::from(row.y) - f64::from(prior.y));
            let speed = f64::from(
                crate::creatures::profile(row.definition_id)
                    .unwrap()
                    .walk_step,
            ) / 0.066;
            assert!(distance <= speed * dt + 1.5);
            assert!(grid.line_clear([prior.x, prior.y], [row.x, row.y]));
            if distance > 0.0 {
                moved.insert(row.definition_id);
            }
            if world.monsters[&row.wire_id].mode == Mode::Windup {
                attacks.insert(row.definition_id);
            }
        }
        world.heal(clock).unwrap();
    }
    assert!(moved.contains(&161) && moved.contains(&181), "{moved:?}");
    assert!(attacks.contains(&162), "{attacks:?}");
    for (id, x, y) in homes {
        let saved: (u16, u16) = db
            .query_row("SELECT x,y FROM encounters WHERE wire_id=?1", [id], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })
            .unwrap();
        assert_eq!(saved, (x, y));
    }
}
