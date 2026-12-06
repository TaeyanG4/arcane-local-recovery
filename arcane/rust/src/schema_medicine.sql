CREATE TABLE medicine_items (
    wire_id INTEGER PRIMARY KEY REFERENCES items(wire_id) ON DELETE CASCADE,
    germ_definition INTEGER CHECK(germ_definition IS NULL OR
        (typeof(germ_definition)='integer' AND germ_definition BETWEEN 491 AND 499)),
    examined INTEGER NOT NULL DEFAULT 0 CHECK(typeof(examined)='integer' AND examined IN (0,1))
);
CREATE TABLE medicine_loot (
    owner_id INTEGER NOT NULL,
    spawn_key TEXT NOT NULL,
    generation INTEGER NOT NULL,
    germ_definition INTEGER NOT NULL CHECK(typeof(germ_definition)='integer' AND germ_definition BETWEEN 491 AND 499),
    PRIMARY KEY(owner_id,spawn_key,generation),
    FOREIGN KEY(owner_id,spawn_key,generation)
        REFERENCES kill_claims(owner_id,spawn_key,generation) ON DELETE CASCADE
);
CREATE TABLE medicine_cooldowns (
    owner_id INTEGER NOT NULL REFERENCES characters(id),
    ability_id INTEGER NOT NULL CHECK(ability_id IN (1200,1201,1202)),
    used_at_epoch_ms INTEGER NOT NULL CHECK(typeof(used_at_epoch_ms)='integer' AND used_at_epoch_ms>=0),
    ready_at_epoch_ms INTEGER NOT NULL CHECK(typeof(ready_at_epoch_ms)='integer' AND ready_at_epoch_ms>used_at_epoch_ms),
    PRIMARY KEY(owner_id,ability_id)
);
