CREATE TABLE character_nutrition (
    owner_id INTEGER PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
    pp INTEGER NOT NULL CHECK(typeof(pp)='integer' AND pp BETWEEN 0 AND 32767),
    food_poisoned INTEGER NOT NULL CHECK(typeof(food_poisoned)='integer' AND food_poisoned IN (0,1)),
    last_meal_epoch_ms INTEGER CHECK(last_meal_epoch_ms IS NULL OR
        (typeof(last_meal_epoch_ms)='integer' AND last_meal_epoch_ms>=0))
);
