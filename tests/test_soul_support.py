"""Soul Wolf: original x86, schema10 rollback and playable Rust lifetimes.

Temporary saves only. No game process, actual save or network outside loopback.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import unittest

from arcane.skill_rules import EXPERIENCE, POINTS, grow_soul_once
from test_cat_soul import cat_action
from test_rust_world import READY, pickup, place
import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_rust_migration as migration

ROOT=Path(__file__).resolve().parents[1]
SERVER=ROOT/'arcane/rust/target/debug/arcane-server.exe'
WOLF=1272


class WolfMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup

    def test_all_legacy_versions_backup_and_preserve_rows(self):
        for version in range(1,10):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3'
                self.seed(min(version,7))
                if version>=8:
                    self.run_command('migrate-dungeon-store' if version==8 else 'migrate-campaign-store')
                before=migration.snapshot(self.path,schema=True)
                result=self.run_command('migrate-support-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,10))
                self.check_backup(result['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=7:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(before[key],after[key],key)
                self.assertIsNone(self.run_command('migrate-support-store')['backup'])
                self.assertEqual(self.run_command('migrate-store')['to_version'],10)
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_custom_table_and_failed_rebuild_preserve_backup_and_original(self):
        for index,mutation in enumerate((
            'CREATE INDEX custom_effect ON ability_effects(state)',
            'ALTER TABLE ability_effects ADD COLUMN custom INTEGER',
            'CREATE TABLE ability_effects_v10 (blocked INTEGER)',
        )):
            self.path=self.root/str(index)/'save.sqlite3';self.seed()
            self.run_command('migrate-campaign-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(mutation);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-support-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            self.assertTrue(any(migration.snapshot(p,schema=True)==before
                for p in (self.path.parent/'backups').glob('*.sqlite3')))

    def test_false_schema10_rejected_and_new_store_has_no_fake_backup(self):
        result=self.run_command('migrate-support-store')
        self.assertEqual((result['from_version'],result['to_version'],result['backup']),(0,10,None))
        self.path=self.root/'false'/'save.sqlite3';self.seed()
        self.run_command('migrate-campaign-store')
        with closing(sqlite3.connect(self.path)) as db:db.execute('PRAGMA user_version=10')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('migrate-support-store',success=False)
        self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)


class WolfTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    store=campaign.CampaignWorldTests.store
    running=fireball.FireballTests.running

    def setUp(self):
        fireball.FireballTests.setUp(self)
        p=subprocess.run([str(SERVER),'migrate-support-store','--save',str(self.path)],
            text=True,encoding='utf-8',capture_output=True,timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=14',(EXPERIENCE[21],))

    def saved(self):return self.store(dict(op='get',slot=0))[0]['ok']
    def cast_store(self,ability=WOLF,now=1000000):
        return self.store(dict(op='cast_soul',owner=1,revision=self.saved()['revision'],now_ms=now,ability=ability))[0]
    def cast(self,ability=WOLF):return self.packet(cat_action(args=((7,ability),)))
    def marker(self,ability,kind):
        identity=self.state['character']['object_id']
        return struct.pack('<IBII',identity,kind,ability,identity).hex()

    def test_original_properties_effect_coexistence_and_reload(self):
        from resource_catalog import read_archive,tokenize
        rows={r[0]['value']:r for r in tokenize(read_archive((ROOT/'runtime/Arcane.res').read_bytes())['property.inc']['raw']) if r}
        row=rows['II_SOUL_WOLF']
        self.assertEqual([row[i]['value'] for i in (1,27,31,32,34,41,43,44,53)],
            ['늑대의 영혼','SA_SELFCHGPARAMET','1500','DST_STR','10','35','KNOW_SOUL','21','WUI_NOW'])
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import wolf_probe,prepared
        result=wolf_probe()
        self.assertTrue(result['fresh_reload_equal'] and result['both_reload_equal'])
        self.assertEqual(result['active']['strength']-result['before']['strength'],10)
        self.cast_store();self.cast_store(1270,1000001)
        saved=self.saved()
        binary=ROOT/'arcane/rust/target/debug/arcane-compat.exe'
        p=subprocess.run([str(binary)],input=json.dumps(dict(op='player',character=saved,preview=False))+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=15,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        raw=bytes.fromhex(json.loads(p.stdout)['ok'])
        c,_=prepared(saved,raw)
        self.assertEqual(c.write_actor(),raw)
        self.assertEqual(c.call(0x4831a0,c.actor),saved['base_levels'][0]+10)

    def test_requirements_duplicate_generation_growth_and_atomic_rollback(self):
        for xp,mp in ((EXPERIENCE[21]-1,51),(EXPERIENCE[21],34)):
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=14',(xp,))
            self.sql('UPDATE characters SET mp=?',(mp,));before=self.snapshot()
            self.assertIn('error',self.cast_store());self.assertEqual(self.snapshot(),before)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=14',(EXPERIENCE[22]-10,))
        self.sql('UPDATE characters SET mp=51')
        self.sql("CREATE TRIGGER fail_effect BEFORE INSERT ON ability_effects BEGIN SELECT RAISE(ABORT,'effect'); END")
        before=self.snapshot();self.assertIn('error',self.cast_store());self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_effect')
        points=self.saved()['base_points'];saved,generation,_=self.cast_store()['ok']
        self.assertEqual((saved['mp'],generation),(16,1))
        self.assertEqual(saved['base_points'],list(grow_soul_once(points)))
        self.assertEqual(saved['knowledge_xp'][14],EXPERIENCE[22])
        self.sql('UPDATE characters SET mp=51');before=self.snapshot()
        self.assertIn('error',self.cast_store());self.assertEqual(self.snapshot(),before)
        expired=self.store(dict(op='expire_support',owner=1,revision=self.saved()['revision'],now_ms=1030000,force=[]))[0]['ok']
        self.assertEqual(expired[1],[[WOLF,1]])
        self.assertEqual(self.cast_store(now=1030001)['ok'][1],2)

    def test_native_request_independent_expiry_and_no_double_debit(self):
        with self.running():
            wolf=self.cast();self.assertEqual(self.state['character']['mp'],16)
            self.assertTrue(any(self.marker(WOLF,0x1c) in f for f in wolf['frames']))
            before=self.snapshot();self.cast();self.assertEqual(self.snapshot(),before)
            self.now+=5;self.cast(1270)
            self.assertEqual(self.state['character']['mp'],1)
            self.assertEqual(set(self.state['client_effects']),{'1270','1272'})
            self.now+=25.001;out=self.ok('tick')
            self.assertEqual(set(self.state['client_effects']),{'1270'})
            self.assertTrue(any(self.marker(WOLF,0x1d) in f for f in out['frames']))
            self.tick(5);self.assertEqual(self.state['client_effects'],{})

    def test_population_ready_clock_reversal_and_reconnect(self):
        with self.running():
            self.cast();self.cast(1270)
            self.ok('command',text='travel k08');self.now+=31
            self.packet(READY)
            self.assertEqual(self.state['client_effects'],{})
            self.assertEqual(self.state['character']['active_effects'],[])
        self.sql('UPDATE characters SET mp=51')
        with self.running():
            self.cast();saved=self.state['character'];xp=saved['knowledge_xp'][14]
        with self.running():
            self.assertEqual(self.state['client_effects'],{'1272':2})
            self.assertEqual(self.state['character']['knowledge_xp'][14],xp)
            self.now-=10;self.ok('tick')
            self.assertEqual(self.state['client_effects'],{})

    def test_frozen_wallclock_and_loading_expire_only_due_effect(self):
        with self.running():
            self.cast();self.now+=10;self.cast(1270)
            # Monotonic time reaches Wolf's deadline with a frozen wall clock.
            self.now+=20.001
            result=self.ok('tick',epoch_ms=1011010)
            self.assertEqual(self.state['client_effects'],{'1270':1})
            self.assertTrue(any(self.marker(WOLF,0x1d) in f for f in result['frames']))
            self.assertEqual([e['ability_id'] for e in self.state['character']['active_effects']],[1270])

    def test_effective_strength_combat_and_equipment_expiry(self):
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[5],))
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(100000100,1,50,1,0,2,5,'local_quest_dagger_v1')")
        with self.running():
            self.cast();item=next(i for i in self.state['character']['items'] if i['definition_id']==50)
            player=self.state['character']['object_id']
            self.packet(pickup(item,player));self.packet(place(item,1,16,1))
            self.assertIn((1,16),self.sql('SELECT container,slot FROM items WHERE definition_id=50'))
            before=self.sql('SELECT hp FROM encounters WHERE wire_id=?',(self.target['wire_id'],))[0][0]
            self.ok('attack',target=self.target['wire_id'])
            after=self.sql('SELECT hp FROM encounters WHERE wire_id=?',(self.target['wire_id'],))[0][0]
            self.assertEqual(before-after,8)
            self.tick(30.001);before=self.snapshot();reply=self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.snapshot(),before)
            self.assertTrue(any('무기를 해제'.encode('cp949').hex() in f for f in reply['frames']))

    def test_held_input_and_expiration_failure_preserve_transaction(self):
        with self.running():
            player=self.state['character']['object_id']
            item=next(i for i in self.state['character']['items'] if i['definition_id']==803)
            self.packet(pickup(item,player));before=self.snapshot();self.cast()
            self.assertEqual(self.snapshot(),before)
            self.packet(place(item,0,item['slot'],1))
            self.cast();self.cast(1270)
            self.sql("CREATE TRIGGER fail_expire BEFORE UPDATE ON ability_effects WHEN NEW.ability_id=1272 AND NEW.state='EXPIRED' BEGIN SELECT RAISE(ABORT,'expire'); END")
            self.now+=31;before=self.snapshot()
            self.assertIn('error',self.request('tick'))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_expire');out=self.ok('tick')
            self.assertEqual(self.state['client_effects'],{})
            for ability in (1270,1272):
                self.assertTrue(any(self.marker(ability,0x1d) in f for f in out['frames']))

