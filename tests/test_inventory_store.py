"""Temporary SQLite fixtures for versioned inventory; no real save is opened."""
import copy
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from arcane.character_store import CharacterStore, SaveError, GRANT_KEY, ITEM_ID_START
from test_local_world import APPEARANCE


class InventoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'inventory.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'Inventory',APPEARANCE)

    def test_seed_ids_locations_grant_and_relogin_once(self):
        c=self.character; base=2_000_000+c['id']*32
        self.assertEqual({item['wire_id'] for item in c['items']},set(range(base,base+5)))
        self.assertEqual(next(item for item in c['items'] if item['definition_id']==803)['slot'],0)
        granted=self.store.claim_grant(c['id'])
        potion=next(item for item in granted['items'] if item['definition_id']==191)
        self.assertEqual((potion['wire_id'],potion['quantity'],potion['container'],potion['slot']),
                         (ITEM_ID_START,5,0,1))
        reopened=CharacterStore(self.path)
        self.assertEqual(reopened.claim_grant(c['id'])['items'],granted['items'])
        with reopened.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM inventory_grants WHERE owner_id=? AND grant_key=?',
                                        (c['id'],GRANT_KEY)).fetchone()[0],'claimed')

    def test_full_bag_keeps_grant_pending_without_allocator_change(self):
        owner=self.character['id']
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,owner,191,1,0,slot,0))
        self.store.claim_grant(owner)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM inventory_grants WHERE owner_id=?',(owner,)).fetchone()[0],
                             'pending')
            self.assertEqual(db.execute('SELECT next_item_id FROM item_allocator').fetchone()[0],ITEM_ID_START)
            db.execute('DELETE FROM items WHERE wire_id=?',(110_000_005,))
        granted=self.store.claim_grant(owner)
        potion=next(item for item in granted['items'] if item['wire_id']==ITEM_ID_START)
        self.assertEqual((potion['slot'],potion['quantity']),(5,5))

    def test_move_revision_ownership_occupancy_and_boundary_slots(self):
        c=self.store.claim_grant(self.character['id'])
        potion=next(item for item in c['items'] if item['definition_id']==191)
        moved=self.store.move_item(c['id'],c['revision'],potion['wire_id'],(0,1),(2,20))
        self.assertEqual(next(item for item in moved['items'] if item['definition_id']==191)['slot'],20)
        with self.assertRaises(SaveError):
            self.store.move_item(c['id'],c['revision'],potion['wire_id'],(0,1),(0,41))
        with self.assertRaises(SaveError):
            self.store.move_item(c['id'],moved['revision'],potion['wire_id'],(2,20),(0,0))
        moved=self.store.move_item(c['id'],moved['revision'],potion['wire_id'],(2,20),(0,41))
        self.assertEqual(next(item for item in moved['items'] if item['definition_id']==191)['slot'],41)
        other=self.store.create(1,'Second',APPEARANCE)
        with self.assertRaises(SaveError):
            self.store.move_item(other['id'],other['revision'],potion['wire_id'],(0,41),(2,0))

    def test_potion_hp_count_and_last_item_delete_are_atomic(self):
        c=self.store.claim_grant(self.character['id'])
        potion=next(item for item in c['items'] if item['definition_id']==191)
        with self.assertRaises(SaveError):self.store.consume_potion(c['id'],c['revision'],potion['wire_id'])
        c['hp']=1; self.store.save(c)
        for remaining in (4,3,2,1,0):
            c,actual=self.store.consume_potion(c['id'],c['revision'],potion['wire_id'])
            self.assertEqual(actual,remaining)
            c['hp']=1
            if remaining: self.store.save(c)
        self.assertFalse(any(item['wire_id']==potion['wire_id'] for item in c['items']))
        self.assertEqual(self.store.get(0)['hp'],65)
        with self.assertRaises(SaveError):self.store.consume_potion(c['id'],c['revision'],potion['wire_id'])
        self.assertEqual(self.store.claim_grant(c['id'])['items'],c['items'])

    def test_sql_abort_preserves_item_and_hp_without_revision_change(self):
        c=self.store.claim_grant(self.character['id']); c['hp']=1; self.store.save(c)
        potion=next(item for item in c['items'] if item['definition_id']==191)
        before=copy.deepcopy(self.store.get(0))
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_hp AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT, 'test'); END")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.consume_potion(c['id'],c['revision'],potion['wire_id'])
        finally:
            with self.store.connect() as db:db.execute('DROP TRIGGER abort_hp')
        self.assertEqual(self.store.get(0),before)

    def test_v2_migration_preserves_legacy_map_and_training_with_backup(self):
        c=self.character
        c.update(map='K08',x=4144,y=2992,hp=22,experience=70,kills=7,
                 map_container=2,map_slot=20)
        self.store.save(c)
        with self.store.connect() as db:
            # Reconstruct the historical v2 location columns explicitly;
            # v3 scalar save deliberately ignores these retired columns.
            db.execute('UPDATE characters SET map_container=2,map_slot=20 WHERE id=?',(c['id'],))
            db.execute('DROP TABLE inventory_grants')
            db.execute('DROP TABLE item_allocator')
            db.execute('DROP TABLE items')
            db.execute('ALTER TABLE characters DROP COLUMN revision')
            db.execute('PRAGMA user_version=2')
        reopened=CharacterStore(self.path)
        saved=reopened.get(0)
        self.assertEqual(tuple(saved[k] for k in ('map','x','y','hp','experience','kills')),
                         ('K08',4144,2992,22,70,7))
        map_row=next(item for item in saved['items'] if item['definition_id']==803)
        self.assertEqual((map_row['wire_id'],map_row['container'],map_row['slot']),
                         (2_000_000+c['id']*32+4,2,20))
        self.assertEqual(len(saved['items']),5)
        backups=list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups),1)
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertEqual(CharacterStore(self.path).get(0)['items'],saved['items'])

    def test_v1_migration_assigns_original_default_map_slot(self):
        c=self.character
        c.update(x=4304,y=3632,hp=19,experience=30,kills=3)
        self.store.save(c)
        with self.store.connect() as db:
            db.execute('DROP TABLE inventory_grants')
            db.execute('DROP TABLE item_allocator')
            db.execute('DROP TABLE items')
            db.execute('ALTER TABLE characters DROP COLUMN revision')
            db.execute('ALTER TABLE characters DROP COLUMN map_container')
            db.execute('ALTER TABLE characters DROP COLUMN map_slot')
            db.execute('PRAGMA user_version=1')
        reopened=CharacterStore(self.path)
        saved=reopened.get(0)
        self.assertEqual(tuple(saved[k] for k in ('x','y','hp','experience','kills')),
                         (4304,3632,19,30,3))
        map_row=next(item for item in saved['items'] if item['definition_id']==803)
        self.assertEqual((map_row['wire_id'],map_row['container'],map_row['slot']),
                         (2_000_000+c['id']*32+4,0,0))
        backup=next((self.path.parent/'backups').glob('*.sqlite3'))
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_failed_migration_rolls_back_version_and_legacy_rows(self):
        with self.store.connect() as db:
            db.execute('DROP TABLE ability_effects')
            db.execute('DROP TABLE knowledge_progress')
            db.execute('DROP TABLE base_stat_progress')
            db.execute('DROP TABLE inventory_grants')
            db.execute('DROP TABLE item_allocator')
            db.execute('DROP TABLE items')
            db.execute('ALTER TABLE characters DROP COLUMN revision')
            db.execute('UPDATE characters SET id=3100000')
            db.execute('PRAGMA user_version=2')
        with self.assertRaises((SaveError,sqlite3.IntegrityError)):
            CharacterStore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2)
            self.assertNotIn('revision',[row[1] for row in db.execute('PRAGMA table_info(characters)')])
            self.assertEqual(db.execute('SELECT id FROM characters').fetchone()[0],3100000)

    def test_allocator_skips_collision_and_rejects_exhaustion(self):
        other=self.store.create(1,'OtherOwner',APPEARANCE)
        with self.store.connect() as db:
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                       (ITEM_ID_START,other['id'],191,1,0,1,0))
        granted=self.store.claim_grant(self.character['id'])
        potion=next(item for item in granted['items'] if item['definition_id']==191)
        self.assertEqual(potion['wire_id'],ITEM_ID_START+1)
        with self.store.connect() as db:
            db.execute('UPDATE item_allocator SET next_item_id=2147483647')
        with self.assertRaises(SaveError):self.store.claim_grant(other['id'])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM inventory_grants WHERE owner_id=?',
                                        (other['id'],)).fetchone()[0],'pending')

    def test_stale_scalar_save_cannot_revert_committed_inventory_move(self):
        current=self.store.claim_grant(self.character['id'])
        stale=copy.deepcopy(current)
        potion=next(item for item in current['items'] if item['definition_id']==191)
        moved=self.store.move_item(current['id'],current['revision'],potion['wire_id'],(0,1),(2,20))
        stale['x']=5000
        with self.assertRaises(SaveError):self.store.save(stale)
        saved=self.store.get(0)
        self.assertEqual(saved['x'],4208)
        self.assertEqual(next(item for item in saved['items'] if item['definition_id']==191)['container'],2)
        self.assertEqual(saved['revision'],moved['revision'])

    def test_v3_missing_items_table_is_rejected_without_regeneration(self):
        with self.store.connect() as db:db.execute('DROP TABLE items')
        with self.assertRaises(SaveError):CharacterStore(self.path)
        with self.store.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='items'").fetchone())

    def test_move_sql_abort_preserves_location_and_revision(self):
        c=self.store.claim_grant(self.character['id'])
        potion=next(item for item in c['items'] if item['definition_id']==191)
        before=copy.deepcopy(self.store.get(0))
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_move AFTER UPDATE ON items BEGIN SELECT RAISE(ABORT, 'test'); END")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.move_item(c['id'],c['revision'],potion['wire_id'],(0,1),(2,20))
        finally:
            with self.store.connect() as db:db.execute('DROP TRIGGER abort_move')
        self.assertEqual(self.store.get(0),before)

    def test_existing_v3_map_reaches_bag_41_without_legacy_check_failure(self):
        c=self.character; map_id=2_000_000+c['id']*32+4
        quick=self.store.move_item(c['id'],c['revision'],map_id,(0,0),(2,20))
        with self.store.connect() as db:
            for slot in range(41):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],191,1,0,slot,0))
        bag=self.store.move_item(c['id'],quick['revision'],map_id,(2,20),(0,41))
        self.assertEqual((bag['map_container'],bag['map_slot']),(0,41))
        reopened=CharacterStore(self.path).get(0)
        self.assertEqual((reopened['map_container'],reopened['map_slot']),(0,41))
        self.assertEqual(next(row for row in reopened['items'] if row['wire_id']==map_id)['slot'],41)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT map_slot FROM characters WHERE id=?',(c['id'],)).fetchone()[0],0)
        with self.assertRaises(SaveError):
            self.store.move_item(c['id'],bag['revision'],map_id,(0,41),(2,21))
        self.assertEqual(CharacterStore(self.path).get(0),reopened)
        # An ordinary scalar save never rewrites the map's authoritative row.
        reopened['x']=4320
        self.store.save(reopened)
        self.assertEqual((self.store.get(0)['map_container'],self.store.get(0)['map_slot']),(0,41))


if __name__=='__main__':unittest.main(verbosity=2)
