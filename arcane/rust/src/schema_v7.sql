-- Snapshot of Python v21 schema 7. Only initializes a new empty database.
CREATE TABLE ability_effects (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                ability_id INTEGER NOT NULL CHECK(ability_id=1270),
                generation INTEGER NOT NULL CHECK(generation>=1),
                state TEXT NOT NULL CHECK(state IN ('ACTIVE','EXPIRED')),
                cast_at_epoch_ms INTEGER NOT NULL,
                expires_at_epoch_ms INTEGER NOT NULL,
                last_seen_epoch_ms INTEGER NOT NULL,
                PRIMARY KEY(owner_id,ability_id));

CREATE TABLE base_stat_progress (
                owner_id INTEGER PRIMARY KEY REFERENCES characters(id),
                str_points INTEGER NOT NULL CHECK(typeof(str_points)='integer' AND str_points BETWEEN 0 AND 1200),
                dex_points INTEGER NOT NULL CHECK(typeof(dex_points)='integer' AND dex_points BETWEEN 0 AND 1200),
                int_points INTEGER NOT NULL CHECK(typeof(int_points)='integer' AND int_points BETWEEN 0 AND 1200),
                sta_points INTEGER NOT NULL CHECK(typeof(sta_points)='integer' AND sta_points BETWEEN 0 AND 1200));

CREATE TABLE characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slot INTEGER NOT NULL UNIQUE CHECK(slot BETWEEN 0 AND 4),
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                appearance TEXT NOT NULL,
                map TEXT NOT NULL DEFAULT 'K07',
                x INTEGER NOT NULL DEFAULT 4208, y INTEGER NOT NULL DEFAULT 3696,
                z INTEGER NOT NULL DEFAULT 0, battle_mode INTEGER NOT NULL DEFAULT 0,
                hp INTEGER NOT NULL, experience INTEGER NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
                gold INTEGER NOT NULL DEFAULT 0 CHECK(gold>=0 AND gold<=2147483647), map_container INTEGER NOT NULL DEFAULT 0 CHECK(map_container IN (0,2)), map_slot INTEGER NOT NULL DEFAULT 0 CHECK(map_slot BETWEEN 0 AND 20), mp INTEGER NOT NULL DEFAULT 0 CHECK(typeof(mp)='integer' AND mp BETWEEN 0 AND 500));

CREATE TABLE corpses (
                wire_id INTEGER PRIMARY KEY CHECK(wire_id>=100000000 AND wire_id<2147483647),
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, generation INTEGER NOT NULL,
                map TEXT NOT NULL, definition_id INTEGER NOT NULL CHECK(definition_id IN (205,209)),
                x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL,
                loot_wire_id INTEGER UNIQUE CHECK(loot_wire_id>=100000000 AND loot_wire_id<2147483647),
                visible_until_epoch_ms INTEGER NOT NULL,
                UNIQUE(owner_id,spawn_key,generation),
                FOREIGN KEY(owner_id,spawn_key,generation)
                    REFERENCES kill_claims(owner_id,spawn_key,generation));

CREATE TABLE encounters (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, map TEXT NOT NULL,
                definition_id INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
                z INTEGER NOT NULL, generation INTEGER NOT NULL CHECK(generation>=1),
                wire_id INTEGER NOT NULL UNIQUE CHECK(wire_id>=100000000 AND wire_id<2147483647),
                hp INTEGER NOT NULL, max_hp INTEGER NOT NULL CHECK(max_hp>0),
                state TEXT NOT NULL CHECK(state IN ('alive','cooldown')),
                respawn_due_epoch_ms INTEGER, revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
                config_revision INTEGER NOT NULL DEFAULT 1,
                CHECK((state='alive' AND hp>0 AND hp<=max_hp AND respawn_due_epoch_ms IS NULL) OR
                      (state='cooldown' AND hp=0 AND respawn_due_epoch_ms IS NOT NULL)),
                PRIMARY KEY(owner_id,spawn_key));

CREATE TABLE inventory_grants (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                grant_key TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','claimed')),
                PRIMARY KEY(owner_id,grant_key));

CREATE TABLE item_allocator (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), next_item_id INTEGER NOT NULL);

CREATE TABLE items (
                wire_id INTEGER PRIMARY KEY CHECK(wire_id>0 AND wire_id<2147483647),
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                definition_id INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
                container INTEGER NOT NULL, slot INTEGER NOT NULL,
                color INTEGER NOT NULL DEFAULT 0 CHECK(color BETWEEN 0 AND 255),
                origin_key TEXT,
                CHECK((container=0 AND slot BETWEEN 0 AND 41) OR
                      (container=1 AND slot BETWEEN 0 AND 17) OR
                      (container=2 AND slot BETWEEN 0 AND 20)),
                UNIQUE(owner_id,container,slot), UNIQUE(owner_id,origin_key));

CREATE TABLE kill_claims (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, generation INTEGER NOT NULL,
                defeated_wire_id INTEGER NOT NULL, claimed_at_epoch_ms INTEGER NOT NULL,
                experience_delta INTEGER NOT NULL, drop_definition INTEGER,
                drop_quantity INTEGER NOT NULL, loot_state TEXT NOT NULL
                    CHECK(loot_state IN ('none','pending','materialized')),
                item_wire_id INTEGER,
                CHECK((loot_state='none' AND drop_definition IS NULL AND drop_quantity=0 AND item_wire_id IS NULL) OR
                      (loot_state='pending' AND drop_definition=135 AND drop_quantity=1 AND item_wire_id IS NULL) OR
                      (loot_state='materialized' AND drop_definition=135 AND drop_quantity=1 AND item_wire_id IS NOT NULL)),
                PRIMARY KEY(owner_id,spawn_key,generation));

CREATE TABLE knowledge_progress (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                knowledge_id INTEGER NOT NULL CHECK(knowledge_id BETWEEN 0 AND 20),
                experience INTEGER NOT NULL CHECK(typeof(experience)='integer' AND experience>=0),
                PRIMARY KEY(owner_id,knowledge_id));

CREATE TABLE npc_instances (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                npc_key TEXT NOT NULL, map TEXT NOT NULL,
                x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL,
                definition_id INTEGER NOT NULL, display_name TEXT NOT NULL,
                wire_id INTEGER NOT NULL UNIQUE CHECK(wire_id>=100000000 AND wire_id<2147483647),
                config_revision INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(owner_id,npc_key));

CREATE TABLE quest_progress (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                quest_key TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('active','completed')),
                accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT, reward_gold INTEGER NOT NULL DEFAULT 0,
                completion_receipt TEXT UNIQUE,
                PRIMARY KEY(owner_id,quest_key));

CREATE TABLE trade_receipts (
                request_key TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                npc_key TEXT NOT NULL, verb TEXT NOT NULL CHECK(verb IN ('buy','sell')),
                definition_id INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
                unit_price INTEGER NOT NULL CHECK(unit_price>=0), gold_delta INTEGER NOT NULL,
                stock_wire_id INTEGER, input_item_ids TEXT NOT NULL, output_item_ids TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
