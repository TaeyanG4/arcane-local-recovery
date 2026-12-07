CREATE TABLE character_ailments (
    owner_id INTEGER PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
    typhoid INTEGER NOT NULL DEFAULT 0 CHECK(typeof(typhoid)='integer' AND typhoid IN (0,1)),
    poisoned INTEGER NOT NULL DEFAULT 0 CHECK(typeof(poisoned)='integer' AND poisoned IN (0,1)),
    last_changed_epoch_ms INTEGER NOT NULL CHECK(typeof(last_changed_epoch_ms)='integer' AND last_changed_epoch_ms>=0)
);
