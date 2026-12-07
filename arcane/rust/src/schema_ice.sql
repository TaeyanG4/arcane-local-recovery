CREATE TABLE target_effects (
    owner_id INTEGER NOT NULL REFERENCES characters(id),
    spawn_key TEXT NOT NULL,
    ability_id INTEGER NOT NULL CHECK(ability_id IN (1041,1042,1043,1241)),
    target_wire_id INTEGER NOT NULL CHECK(target_wire_id>=100000000 AND target_wire_id<2147483647),
    target_generation INTEGER NOT NULL CHECK(target_generation>=1),
    generation INTEGER NOT NULL CHECK(generation>=1),
    cast_at_epoch_ms INTEGER NOT NULL CHECK(cast_at_epoch_ms>=0),
    expires_at_epoch_ms INTEGER NOT NULL CHECK(expires_at_epoch_ms-cast_at_epoch_ms=CASE ability_id WHEN 1041 THEN 8000 WHEN 1042 THEN 12000 WHEN 1043 THEN 12000 WHEN 1241 THEN 8000 END),
    last_seen_epoch_ms INTEGER NOT NULL CHECK(last_seen_epoch_ms>=cast_at_epoch_ms AND last_seen_epoch_ms<expires_at_epoch_ms),
    PRIMARY KEY(owner_id,spawn_key,ability_id),
    FOREIGN KEY(owner_id,spawn_key) REFERENCES encounters(owner_id,spawn_key)
);

CREATE UNIQUE INDEX one_mental_effect ON target_effects(owner_id,spawn_key) WHERE ability_id IN (1042,1043);
