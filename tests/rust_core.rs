use arcane_server::{
    rules,
    wire::{self, Archive, FrameReader, MAX_FRAME_SIZE},
    world,
};

#[test]
fn atshu_growth_matches_preserved_native_boundaries() {
    // Original event59 observations, D-A-046 / growth-review-result.json.
    for (before, after) in [
        ([28, 31, 35, 38], [31, 31, 40, 38]),
        ([1, 2, 4, 5], [6, 6, 9, 6]),
        ([863, 863, 863, 642], [863, 863, 868, 642]),
        ([889, 863, 889, 623], [863, 863, 894, 623]),
        ([28, 31, 1200, 38], [31, 31, 1200, 38]),
    ] {
        assert_eq!(rules::grow_atshu_once(before).unwrap(), after);
    }
    for race in 0..=10 {
        let cap = if race == 5 { 100 } else { 50 };
        assert_eq!(rules::atshu_cap(race).unwrap(), cap);
        let end = rules::TABLE[cap as usize][0];
        assert_eq!(rules::advance_atshu(end - 1, race).unwrap(), end);
        assert_eq!(rules::advance_atshu(end, race).unwrap(), end);
        if cap == 50 {
            let plateau = rules::TABLE[51][0] - 1;
            assert_eq!(rules::advance_atshu(plateau, race).unwrap(), plateau);
            assert!(rules::advance_atshu(plateau + 1, race).is_err());
        }
    }
    assert_eq!(
        rules::fireball_flight_seconds([4208, 3696, 8], [4240, 3696, 8]),
        0.330
    );
    assert_eq!(
        rules::fireball_flight_seconds([4208, 3696, 8], [4496, 3696, 8]),
        22.0 * 0.066
    );
}

#[test]
fn partial_and_coalesced_frames_preserve_order_before_malformed_input() {
    let first = wire::handshake(19).unwrap();
    let second = wire::frame(b'%', b"A").unwrap();
    let mut reader = FrameReader::default();
    for byte in &first[..first.len() - 1] {
        reader.push(&[*byte]).unwrap();
        assert!(reader.next_frame().unwrap().is_none());
    }
    let mut tail = vec![first[first.len() - 1]];
    tail.extend(second);
    tail.push(b'!');
    reader.push(&tail).unwrap();
    assert_eq!(
        reader.next_frame().unwrap().unwrap().payload,
        [b'D', 19, 0, 0, 0]
    );
    assert_eq!(reader.next_frame().unwrap().unwrap().payload, b"A");
    assert!(reader.next_frame().is_err());
}

#[test]
fn frame_limits_and_every_truncation() {
    for raw in [&b"!"[..], &b"#\x05\0\0\0"[..], &b"#\xff\xff\xff\xff"[..]] {
        let mut reader = FrameReader::default();
        reader.push(raw).unwrap();
        assert!(reader.next_frame().is_err());
    }
    assert!(wire::frame(b'#', &[]).is_err());
    assert!(wire::frame(b'!', b"x").is_err());
    let maximum = wire::frame(b'#', &vec![1; MAX_FRAME_SIZE - 5]).unwrap();
    assert_eq!(maximum.len(), MAX_FRAME_SIZE);
    assert!(wire::frame(b'#', &vec![1; MAX_FRAME_SIZE - 4]).is_err());
    let mut reader = FrameReader::default();
    for chunk in maximum.chunks(65536) {
        reader.push(chunk).unwrap();
    }
    assert_eq!(
        reader.next_frame().unwrap().unwrap().payload.len(),
        MAX_FRAME_SIZE - 5
    );
    assert_eq!(reader.pending_len(), 0);
    assert!(reader.push(&vec![0; MAX_FRAME_SIZE + 65537]).is_err());
}

#[test]
fn strict_archive_lengths_and_utf8_cp949_boundary() {
    let text = "제이미 약국";
    assert_eq!(
        wire::decode_ansi(&wire::encode_ansi(text).unwrap()).unwrap(),
        text
    );
    assert!(wire::encode_ansi("🦀").is_err());
    assert!(wire::decode_ansi(&[0x81]).is_err());
    for size in [0, 1, 254, 255, 4096] {
        let text = "a".repeat(size);
        let data = wire::cstring(&text).unwrap();
        let mut r = Archive::new(&data);
        assert_eq!(r.cstring().unwrap(), text);
        r.finish().unwrap();
        for cut in 0..data.len() {
            assert!(Archive::new(&data[..cut]).cstring().is_err());
        }
    }
    assert!(Archive::new(&[0xff, 0xfe, 0xff]).cstring().is_err());
    assert!(
        Archive::new(&[0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff])
            .cstring()
            .is_err()
    );
    let data = wire::cstring(&"a".repeat(4097)).unwrap();
    assert!(Archive::new(&data).cstring().is_err());
    let mut r = Archive::new(&[0, 0]);
    r.cstring().unwrap();
    assert!(r.finish().is_err());
}

#[test]
fn login_truncation_and_duplicate_tail_are_rejected() {
    let mut body = 0x200u32.to_le_bytes().to_vec();
    body.extend(wire::cstring("local").unwrap());
    body.extend(wire::cstring("local").unwrap());
    assert_eq!(
        wire::parse_login(&body).unwrap(),
        (&b"local"[..], &b"local"[..])
    );
    for cut in 0..body.len() {
        assert!(wire::parse_login(&body[..cut]).is_err());
    }
    body.push(0);
    assert!(wire::parse_login(&body).is_err());
}

#[test]
fn growth_cap_plateaus_and_validation() {
    for race in 0..=10 {
        let cap = rules::sword_cap(race).unwrap() as usize;
        let ceiling = rules::TABLE[cap][0];
        assert_eq!(rules::advance_sword(ceiling - 1, race).unwrap(), ceiling);
        assert_eq!(rules::advance_sword(ceiling, race).unwrap(), ceiling);
        if cap == 50 {
            let plateau = rules::TABLE[51][0] - 1;
            assert_eq!(rules::advance_sword(plateau, race).unwrap(), plateau);
            assert!(rules::advance_sword(plateau + 1, race).is_err());
        }
    }
    let points = rules::initial_points(&[99; 4]).unwrap();
    assert_eq!(
        rules::stat_levels(points)
            .unwrap()
            .iter()
            .map(|v| *v as u16)
            .sum::<u16>(),
        350
    );
    for grow in [rules::grow_sword_once, rules::grow_soul_once] {
        let grown = grow(points).unwrap();
        assert!(
            rules::stat_levels(grown)
                .unwrap()
                .iter()
                .map(|v| *v as u16)
                .sum::<u16>()
                <= 350
        );
    }
    assert!(rules::sword_cap(11).is_err());
    assert!(rules::soul_cap(255).is_err());
    assert!(rules::initial_points(&[0, 1, 1, 1]).is_err());
    assert!(rules::stat_levels([1201, 0, 0, 0]).is_err());
}

#[test]
fn empty_selection_matches_original_five_slot_archive() {
    assert_eq!(
        world::character_list(&[]).unwrap(),
        [
            vec![b'#', 37, 0, 0, 0, 1, 0x12, 0, 0, 5, 0],
            vec![1; 5],
            vec![0; 21]
        ]
        .concat()
    );
}

#[test]
fn action_rejects_truncation_and_out_of_field_path() {
    let mut data = 0x231u32.to_le_bytes().to_vec();
    data.extend([16, 0, 32, 0, 0, 0x19, 9, b'O', 0x19, 1, 0x19, 20, 0, 40, 0]);
    let action = world::parse_action(&data, [8160; 2]).unwrap();
    assert_eq!(action.path, [(20, 40)]);
    for cut in 0..data.len() {
        assert!(world::parse_action(&data[..cut], [8160; 2]).is_err());
    }
    assert!(world::parse_action(&data, [40, 40]).is_err());
    data.push(0);
    assert!(world::parse_action(&data, [8160; 2]).is_err());
}

#[test]
fn concurrent_hits_loot_and_respawns_commit_once() {
    use arcane_server::store::{Store, combat::LootRequest};
    use std::{
        sync::{Arc, Barrier},
        time::{SystemTime, UNIX_EPOCH},
    };
    let unique = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir =
        std::env::temp_dir().join(format!("arcane-rust-race-{}-{unique}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let path = dir.join("disposable.sqlite3");
    let store = Arc::new(Store::open(&path).unwrap());
    let c = store
        .create(0, "RaceTest", [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7])
        .unwrap();
    let target = store
        .ensure_encounters(c.actor.id, "K07")
        .unwrap()
        .remove(0);
    {
        let db = rusqlite::Connection::open(&path).unwrap();
        db.execute(
            "UPDATE encounters SET hp=1 WHERE wire_id=?1",
            [target.wire_id],
        )
        .unwrap();
    }
    let run = |operation: &(dyn Fn(&Store) -> bool + Sync)| {
        let barrier = Barrier::new(8);
        std::thread::scope(|scope| {
            let workers: Vec<_> = (0..8)
                .map(|_| {
                    scope.spawn(|| {
                        barrier.wait();
                        operation(&store)
                    })
                })
                .collect();
            workers
                .into_iter()
                .map(|worker| usize::from(worker.join().unwrap()))
                .sum::<usize>()
        })
    };
    assert_eq!(
        run(&|s| s
            .resolve_attack(
                c.actor.id,
                c.revision,
                target.wire_id,
                target.revision,
                2000
            )
            .is_ok()),
        1
    );
    let killed = store.get(0).unwrap().unwrap();
    assert_eq!(
        (killed.kills, killed.experience, killed.revision),
        (1, 10, 1)
    );
    let corpses = store.load_corpses(c.actor.id, "K07", 100000).unwrap();
    assert_eq!(corpses.len(), 1);
    let loot = LootRequest {
        owner: c.actor.id,
        revision: killed.revision,
        corpse_id: target.wire_id,
        wire_id: corpses[0].loot_wire_id.unwrap(),
        destination: 0,
        slot: 0,
        epoch_ms: 100000,
    };
    assert_eq!(run(&|s| s.take_corpse_item(&loot).is_ok()), 1);
    assert_eq!(
        run(&|s| s
            .respawn_encounter(c.actor.id, &target.spawn_key, 1, 10000, 10000)
            .is_ok()),
        1
    );
    let saved = store.get(0).unwrap().unwrap();
    assert_eq!((saved.kills, saved.experience, saved.revision), (1, 10, 2));
    assert_eq!(
        saved
            .actor
            .items
            .unwrap()
            .iter()
            .filter(|i| i.definition_id == 135)
            .count(),
        1
    );
    let respawn = store.load_encounters(c.actor.id, "K07").unwrap().remove(0);
    assert_eq!(respawn.generation, 2);
    assert_ne!(respawn.wire_id, target.wire_id);
    assert_ne!(respawn.wire_id, loot.wire_id);
    drop(store);
    let db = rusqlite::Connection::open(&path).unwrap();
    assert_eq!(
        db.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "ok"
    );
    assert!(
        db.prepare("PRAGMA foreign_key_check")
            .unwrap()
            .query([])
            .unwrap()
            .next()
            .unwrap()
            .is_none()
    );
    drop(db);
    // Delete only the two files this test created, never a recursive path.
    std::fs::remove_file(&path).unwrap();
    std::fs::remove_file(dir.join("disposable.sqlite3.lock")).unwrap();
    std::fs::remove_dir(&dir).unwrap();
}

#[test]
fn concurrent_food_use_commits_one_meal_and_infection() {
    use arcane_server::store::{Store, nutrition::FoodUse};
    use std::{
        sync::Barrier,
        time::{SystemTime, UNIX_EPOCH},
    };
    let unique = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir =
        std::env::temp_dir().join(format!("arcane-food-race-{}-{unique}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let path = dir.join("disposable.sqlite3");
    let store = Store::open_nutrition(&path).unwrap();
    let c = store
        .create(0, "MealRace", [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7])
        .unwrap();
    {
        let db = rusqlite::Connection::open(&path).unwrap();
        db.execute("UPDATE character_nutrition SET pp=0", [])
            .unwrap();
        db.execute("INSERT INTO items VALUES(100000900,1,135,1,0,2,0,NULL)", [])
            .unwrap();
        db.execute("INSERT INTO medicine_items VALUES(100000900,492,0)", [])
            .unwrap();
    }
    let request = FoodUse {
        owner: c.actor.id,
        revision: c.revision,
        wire_id: 100000900,
        epoch_ms: 1000,
    };
    let barrier = Barrier::new(8);
    let count = std::thread::scope(|scope| {
        let workers: Vec<_> = (0..8)
            .map(|_| {
                scope.spawn(|| {
                    barrier.wait();
                    store.consume_food(&request).is_ok()
                })
            })
            .collect();
        workers
            .into_iter()
            .map(|w| usize::from(w.join().unwrap()))
            .sum::<usize>()
    });
    assert_eq!(count, 1);
    let saved = store.get(0).unwrap().unwrap();
    assert_eq!(saved.revision, c.revision + 1);
    let n = saved.actor.nutrition.unwrap();
    assert_eq!(n.pp, 28);
    assert!(n.food_poisoned);
    assert!(
        !saved
            .actor
            .items
            .unwrap()
            .iter()
            .any(|i| i.wire_id == request.wire_id)
    );
    drop(store);
    std::fs::remove_file(&path).unwrap();
    std::fs::remove_file(dir.join("disposable.sqlite3.lock")).unwrap();
    std::fs::remove_dir(&dir).unwrap();
}
