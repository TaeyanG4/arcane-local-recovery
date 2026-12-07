CREATE TABLE poison_timers (
    owner_id INTEGER PRIMARY KEY REFERENCES character_ailments(owner_id) ON DELETE CASCADE,
    expires_epoch_ms INTEGER NOT NULL CHECK(typeof(expires_epoch_ms)='integer' AND expires_epoch_ms>=30000),
    next_tick_epoch_ms INTEGER NOT NULL CHECK(typeof(next_tick_epoch_ms)='integer' AND next_tick_epoch_ms>=3000),
    CHECK(next_tick_epoch_ms<=expires_epoch_ms)
);
