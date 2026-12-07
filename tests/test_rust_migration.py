"""Rust offline schema/NPC migration and verified backups; disposable saves only."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest

from arcane.character_store import CharacterStore, LEGACY_NPC_CONFIG, SaveLease
from test_rust_store import APPEARANCE

ROOT = Path(__file__).resolve().parents[1]


def snapshot(path, schema=False):
    with closing(sqlite3.connect(path)) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")]
        result = {'user_version':db.execute('PRAGMA user_version').fetchone()[0]}
        for table in tables:
            cursor = db.execute('SELECT * FROM "'+table+'" ORDER BY rowid')
            columns = [c[0] for c in cursor.description]
            result[table] = [dict(zip(columns,row)) for row in cursor]
        if schema:
            result['schema'] = db.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall()
        return result


class DungeonMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        RustMigrationTests.setUpClass.__func__(cls)

    def setUp(self): RustMigrationTests.setUp(self)
    def seed(self, *args, **kwargs): return RustMigrationTests.seed(self, *args, **kwargs)
    def check_backup(self, *args): return RustMigrationTests.check_backup(self, *args)
    def run_command(self, command='migrate-dungeon-store', **kwargs):
        return RustMigrationTests.run_command(self, command, **kwargs)

    def test_legacy_versions_and_current_rows_backup_once_then_reopen(self):
        for version in (1, 6, 7):
            self.path = self.root/f'v{version}'/'save.sqlite3'
            self.seed(version)
            before = snapshot(self.path, schema=True)
            result = self.run_command()
            self.assertEqual((result['from_version'], result['to_version']), (version,8))
            self.check_backup(result['backup'], before)
            after = snapshot(self.path, schema=True)
            self.assertEqual(after['user_version'], 8)
            self.assertEqual(after['characters'][0]['name'], before['characters'][0]['name'])
            self.assertEqual(self.run_command(), dict(from_version=8,to_version=8,backup=None,npc_owners=[]))
            self.assertEqual(snapshot(self.path,schema=True), after)
            self.assertEqual(self.run_command('migrate-store')['to_version'], 8)
            self.assertEqual(snapshot(self.path,schema=True), after)

    def test_existing_corpse_claims_and_ids_survive_and_dungeon_kinds_are_allowed(self):
        store = self.seed(7, owners=1)
        store.ensure_encounters(1, 'K07')
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/01'").fetchone()[0]
            db.execute("INSERT INTO kill_claims VALUES(1,'K07/fowl/01',1,?,1000,10,NULL,0,'none',NULL)",(row,))
            db.execute("INSERT INTO corpses VALUES(?,1,'K07/fowl/01',1,'K07',205,4304,3696,0,NULL,31000)",(row,))
            db.commit()
        before = snapshot(self.path,schema=True)
        result = self.run_command(); self.check_backup(result['backup'], before)
        after = snapshot(self.path)
        for table in before:
            if table not in ('schema','user_version'): self.assertEqual(after[table],before[table],table)
        with closing(sqlite3.connect(self.path)) as db:
            for kind in (161,162,181,205,209):
                db.execute('UPDATE corpses SET definition_id=?',(kind,))
            with self.assertRaises(sqlite3.IntegrityError): db.execute('UPDATE corpses SET definition_id=220')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_custom_table_or_failed_rebuild_rolls_back_every_byte_of_logical_state(self):
        for mutation in ('CREATE INDEX custom_corpse ON corpses(map)',
                         'ALTER TABLE corpses ADD COLUMN custom INTEGER',
                         'CREATE TABLE corpses_v8 (blocked INTEGER)'):
            self.path = self.root/str(len(list(self.root.iterdir())))/'save.sqlite3'
            self.seed(7, owners=1)
            with closing(sqlite3.connect(self.path)) as db: db.execute(mutation); db.commit()
            before = snapshot(self.path,schema=True)
            self.run_command(success=False)
            self.assertEqual(snapshot(self.path,schema=True), before)
            backups = list((self.path.parent/'backups').glob('*.sqlite3'))
            self.assertEqual(len(backups),1); self.check_backup(backups[0],before)

    def test_false_version_eight_and_corrupt_foreign_keys_are_refused(self):
        self.seed(7, owners=1)
        with closing(sqlite3.connect(self.path)) as db: db.execute('PRAGMA user_version=8')
        before = snapshot(self.path,schema=True)
        self.run_command(success=False)
        self.assertEqual(snapshot(self.path,schema=True),before)
        self.run_command('check-store',success=False)
        self.assertFalse((self.path.parent/'backups').exists())

    def test_new_empty_dungeon_save_initializes_without_fake_backup(self):
        self.assertEqual(self.run_command(),dict(from_version=0,to_version=8,backup=None,npc_owners=[]))
        self.assertEqual(snapshot(self.path)['user_version'],8)
        self.assertIsNone(self.run_command()['backup'])


class RustMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-server.exe' if os.name=='nt' else 'arcane-server')
        if not cls.binary.is_file(): raise unittest.SkipTest('Rust server must be built')

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/'save.sqlite3'

    def run_command(self, command='migrate-store', path=None, success=True):
        p=subprocess.run([str(self.binary),command,'--save',str(path or self.path)],
            input='',text=True,encoding='utf-8',capture_output=True,timeout=15,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if success:
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertEqual(p.stderr,'')
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode,0)
        self.assertNotIn('backup',p.stdout)
        return p.stderr

    def seed(self,version=7,owners=2):
        store=CharacterStore(self.path)
        for slot in range(owners):
            c=store.create(slot,'이관'+str(slot),APPEARANCE)
            with store.connect() as db:
                db.execute("UPDATE characters SET map='K08',x=4144,y=2992,hp=22,experience=70,kills=7,map_container=2,map_slot=20 WHERE id=?",(c['id'],))
        with closing(sqlite3.connect(self.path)) as db:
            for introduced,tables in ((7,('corpses',)),(6,('ability_effects','knowledge_progress','base_stat_progress')),
                (5,('trade_receipts','quest_progress','npc_instances')),(4,('kill_claims','encounters')),
                (3,('inventory_grants','items','item_allocator'))):
                if version<introduced:
                    for table in tables: db.execute('DROP TABLE '+table)
            for introduced,columns in ((6,('mp',)),(5,('gold',)),(3,('revision',)),(2,('map_slot','map_container'))):
                if version<introduced:
                    for column in columns: db.execute('ALTER TABLE characters DROP COLUMN '+column)
            db.execute(f'PRAGMA user_version={version}')
            db.commit()
        return store

    def legacy_npcs(self,owners=(1,2)):
        with closing(sqlite3.connect(self.path)) as db:
            for owner in owners:
                for key,field,definition,x,y,z,name in LEGACY_NPC_CONFIG:
                    wire=db.execute('SELECT next_item_id FROM item_allocator WHERE singleton=1').fetchone()[0]
                    db.execute('UPDATE item_allocator SET next_item_id=? WHERE singleton=1',(wire+1,))
                    db.execute('INSERT INTO npc_instances VALUES(?,?,?,?,?,?,?,?,?,1)',
                        (owner,key,field,x,y,z,definition,name,wire))
            db.commit()

    def check_backup(self,path,expected):
        backup=Path(path)
        self.assertTrue(backup.is_file())
        self.assertTrue(backup.parent.samefile(self.path.parent/'backups'))
        self.assertEqual(snapshot(backup,schema=True),expected)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        self.assertFalse(list(backup.parent.glob('*.partial')))

    def test_schema_one_through_six_match_python_and_reopen_without_reseeding(self):
        for version in range(1,7):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3'
                self.seed(version)
                before=snapshot(self.path,schema=True)
                oracle=self.path.with_name('oracle.sqlite3'); shutil.copyfile(self.path,oracle)
                expected=CharacterStore(oracle)
                result=self.run_command()
                self.assertEqual((result['from_version'],result['to_version'],result['npc_owners']),(version,7,[]))
                self.check_backup(result['backup'],before)
                self.assertEqual(snapshot(self.path),snapshot(oracle))
                self.assertEqual(CharacterStore(self.path).get(0),expected.get(0))
                after=snapshot(self.path,schema=True)
                self.assertIsNone(self.run_command()['backup'])
                self.assertEqual(snapshot(self.path,schema=True),after)

    def test_legacy_npcs_and_schema_are_one_migration_with_original_backup(self):
        self.seed(5); self.legacy_npcs()
        before=snapshot(self.path,schema=True)
        oracle=self.path.with_name('oracle.sqlite3'); shutil.copyfile(self.path,oracle)
        expected=CharacterStore(oracle); expected.migrate_named_npcs()
        result=self.run_command()
        self.assertEqual(result['npc_owners'],[1,2])
        self.check_backup(result['backup'],before)
        self.assertEqual(snapshot(self.path),snapshot(oracle))
        self.assertIsNone(self.run_command()['backup'])

    def test_current_npc_migration_preserves_other_map_and_progress(self):
        store=self.seed(); self.legacy_npcs()
        store.ensure_npcs(1,'L12')
        store.claim_grant(1)
        with store.connect() as db:
            db.execute("INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(1,'local_chickenmeat_v1','active')")
        before=snapshot(self.path,schema=True)
        result=self.run_command(); self.check_backup(result['backup'],before)
        after=snapshot(self.path)
        for table in before:
            if table not in ('schema','npc_instances','item_allocator'):
                self.assertEqual(after[table],before[table],table)
        for old in before['npc_instances']:
            new=next(n for n in after['npc_instances'] if (n['owner_id'],n['npc_key'])==(old['owner_id'],old['npc_key']))
            self.assertEqual(new['wire_id'],old['wire_id'])
            if old['map']=='L12': self.assertEqual(new,old)
        self.assertEqual(result['npc_owners'],[1,2])

    def test_current_schema_noop_and_explicit_unique_backups(self):
        self.seed()
        before=snapshot(self.path,schema=True)
        raw=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(self.run_command(),dict(from_version=7,to_version=7,backup=None,npc_owners=[]))
        self.assertFalse((self.root/'backups').exists())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),raw)
        paths=[self.run_command('backup-store')['backup'] for _ in range(2)]
        self.assertNotEqual(*paths)
        for path in paths: self.check_backup(path,before)
        self.assertEqual(snapshot(self.path,schema=True),before)

    def test_missing_tables_columns_future_version_and_unversioned_data_refused(self):
        self.seed()
        original=self.path.read_bytes()
        cases=['DROP TABLE corpses','ALTER TABLE items RENAME COLUMN quantity TO changed',
            'ALTER TABLE characters DROP COLUMN map_slot','DELETE FROM item_allocator',
            'PRAGMA user_version=999','PRAGMA user_version=0']
        for sql in cases:
            with self.subTest(sql=sql):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as db: db.execute(sql); db.commit()
                before=hashlib.sha256(self.path.read_bytes()).hexdigest()
                self.run_command(success=False)
                self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)
                self.assertFalse((self.root/'backups').exists())

    def test_partial_custom_mixed_owner_or_identity_npcs_refused_before_backup(self):
        self.seed(); self.legacy_npcs()
        original=self.path.read_bytes()
        cases=["UPDATE npc_instances SET x=x+1 WHERE npc_key='K07/food'",
            "DELETE FROM npc_instances WHERE owner_id=1 AND npc_key='K07/food'",
            "UPDATE npc_instances SET config_revision=2 WHERE npc_key='K07/food'",
            "UPDATE npc_instances SET map='L12' WHERE npc_key='K07/food'",
            "UPDATE npc_instances SET owner_id=3 WHERE owner_id=1",
            "UPDATE items SET wire_id=(SELECT wire_id FROM npc_instances WHERE owner_id=1 AND npc_key='K07/food') WHERE wire_id=2000032",
            "UPDATE item_allocator SET next_item_id=2147483647"]
        for sql in cases:
            with self.subTest(sql=sql):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as db: db.execute(sql); db.commit()
                before=snapshot(self.path,schema=True)
                self.run_command(success=False)
                self.assertEqual(snapshot(self.path,schema=True),before)
                self.assertFalse((self.root/'backups').exists())

    def test_backup_failure_does_not_change_schema_or_npc_rows(self):
        self.seed(5); self.legacy_npcs()
        (self.root/'backups').write_bytes(b'blocked')
        before=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertIn('backup directory',self.run_command(success=False))
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)
        self.assertEqual((self.root/'backups').read_bytes(),b'blocked')

    def test_schema_and_all_owner_npc_sql_failure_roll_back_together(self):
        self.seed(5); self.legacy_npcs()
        original=self.path.read_bytes()
        conditions=["BEFORE INSERT ON knowledge_progress WHEN NEW.owner_id=2",
            "BEFORE UPDATE ON npc_instances WHEN NEW.owner_id=2",
            "BEFORE INSERT ON npc_instances WHEN NEW.owner_id=2",
            "BEFORE UPDATE ON item_allocator WHEN NEW.next_item_id>OLD.next_item_id"]
        for condition in conditions:
            with self.subTest(condition=condition):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as db:
                    if 'knowledge_progress' in condition:
                        # Existing partial progress tables were possible in an interrupted old tool.
                        db.execute('CREATE TABLE knowledge_progress(owner_id INTEGER,knowledge_id INTEGER,experience INTEGER,PRIMARY KEY(owner_id,knowledge_id))')
                    db.execute(f"CREATE TRIGGER stop_migration {condition} BEGIN SELECT RAISE(ABORT,'injected'); END")
                    db.commit()
                before=snapshot(self.path,schema=True)
                existing=set((self.root/'backups').glob('*.sqlite3'))
                self.run_command(success=False)
                self.assertEqual(snapshot(self.path,schema=True),before)
                added=set((self.root/'backups').glob('*.sqlite3'))-existing
                self.assertEqual(len(added),1)
                self.check_backup(added.pop(),before)
        # The last rolled-back migration can be retried; no owner was partially moved.
        with closing(sqlite3.connect(self.path)) as db: db.execute('DROP TRIGGER stop_migration'); db.commit()
        self.assertEqual(self.run_command()['npc_owners'],[1,2])

    def test_progress_seed_failure_rolls_back_ddl_and_preserves_map_slot(self):
        self.seed(2)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TRIGGER stop_progress AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,\'injected\'); END')
            db.commit()
        before=snapshot(self.path,schema=True)
        self.run_command(success=False)
        self.assertEqual(snapshot(self.path,schema=True),before)
        self.check_backup(next((self.root/'backups').glob('*.sqlite3')),before)

    def test_migration_and_backup_respect_python_save_lease(self):
        self.seed(6)
        before=self.path.read_bytes()
        with SaveLease(self.path):
            self.assertIn('save is already in use',self.run_command(success=False))
            self.assertIn('save is already in use',self.run_command('backup-store',success=False))
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse((self.root/'backups').exists())
        self.run_command()

    def test_wal_backup_contains_committed_rows_without_sidecars(self):
        self.seed()
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('UPDATE characters SET gold=123 WHERE id=1'); writer.commit()
            before=snapshot(self.path,schema=True)
            backup=Path(self.run_command('backup-store')['backup'])
            self.check_backup(backup,before)
            self.assertEqual([p.name for p in backup.parent.iterdir()],[backup.name])
        copied=self.root/'restored.sqlite3'; shutil.copyfile(backup,copied)
        self.assertEqual(CharacterStore(copied).get(0)['gold'],123)

    def test_new_empty_database_initializes_without_fake_legacy_backup(self):
        result=self.run_command()
        self.assertEqual(result,dict(from_version=0,to_version=7,backup=None,npc_owners=[]))
        self.assertEqual(CharacterStore(self.path).list(),[])
        self.assertFalse((self.root/'backups').exists())

    def test_process_loss_rolls_back_migration_and_excludes_outside_writers(self):
        self.seed(5); self.legacy_npcs()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER pause_migration BEFORE UPDATE ON npc_instances WHEN NEW.owner_id=2
                BEGIN SELECT sum(x) FROM (WITH RECURSIVE numbers(x) AS
                (SELECT 1 UNION ALL SELECT x+1 FROM numbers WHERE x<100000000) SELECT x FROM numbers); END""")
            db.commit()
        before=snapshot(self.path,schema=True)
        p=subprocess.Popen([str(self.binary),'migrate-store','--save',str(self.path)],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            deadline=time.monotonic()+10
            journal=Path(str(self.path)+'-journal')
            while not (list((self.root/'backups').glob('*.sqlite3')) and journal.exists() and journal.stat().st_size>512):
                self.assertIsNone(p.poll(),'migration exited before interruption point')
                self.assertLess(time.monotonic(),deadline,'migration did not reach write phase')
                time.sleep(.01)
            with closing(sqlite3.connect(self.path,timeout=0)) as outsider:
                with self.assertRaisesRegex(sqlite3.OperationalError,'locked'):
                    outsider.execute('UPDATE characters SET gold=999 WHERE id=1')
            self.assertIsNone(p.poll())
            p.kill(); p.communicate(timeout=5)
        finally:
            if p.poll() is None: p.kill()
            p.communicate(timeout=5)
        self.assertEqual(snapshot(self.path,schema=True),before)
        self.check_backup(next((self.root/'backups').glob('*.sqlite3')),before)
        with closing(sqlite3.connect(self.path)) as db: db.execute('DROP TRIGGER pause_migration'); db.commit()
        self.assertEqual(self.run_command()['npc_owners'],[1,2])

