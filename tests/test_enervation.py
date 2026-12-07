"""Version 1.0.0: native Enervation, mixed target effects and schema19.

Temporary stores and isolated original code; no GUI or actual character saves.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import struct
import sqlite3
import subprocess
import unittest

import test_fireball as fireball
import test_leglock as leglock
import test_rust_migration as migration
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY

ROOT=Path(__file__).resolve().parents[1]

def action(target,x=4208,y=3696,ability=1043):
    return fireball.action(target,x,y).replace(struct.pack('<H',1040),struct.pack('<H',ability),1)

class EnervationTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    mp=fireball.FireballTests.mp
    target_hp=fireball.FireballTests.target_hp

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[16],))

    @contextmanager
    def running(self,*args):
        with fireball.FireballTests.running(self,('--debuffs',*args)):yield

    def cast(self,ability=1043):
        c=self.state['character'];return self.packet(action(self.target['wire_id'],c['x'],c['y'],ability))
    def launch(self,ability=1043):
        self.cast(ability);self.assertEqual(self.state['casting_target'],self.target['wire_id'])
        return self.tick(.661)
    def effects(self):return self.sql('SELECT ability_id,target_wire_id,target_generation,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM target_effects ORDER BY ability_id')
    def has(self,out,kind,ability=1043):
        marker=struct.pack('<IBII',self.target['wire_id'],kind,ability,self.character['object_id']).hex()
        return any(marker in f for f in out['frames'])

    def test_normal_cast_exact_cost_growth_duplicate_and_expiry(self):
        with self.running():
            before=self.state['character'];mp=self.mp();hp=self.target_hp()
            self.cast();self.tick(.659);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            out=self.tick(.002);self.assertTrue(self.has(out,0x1c));self.assertEqual(self.mp(),mp-28)
            self.assertEqual(self.target_hp(),hp);self.assertEqual(self.state['character']['knowledge_xp'][3],EXPERIENCE[16]+1)
            self.assertEqual(self.effects()[0][5]-self.effects()[0][4],12000)
            body=struct.pack('<III6h5I',78,self.target['wire_id'],before['object_id'],self.target['x'],self.target['y'],self.target['z'],before['x'],before['y'],before['z'],0,1043,0,0,0).hex()
            self.assertTrue(any(body in f for f in out['frames']));self.assertEqual(self.state['projectiles'],0)
            self.tick(1);self.cast();self.tick(.661)
            self.assertEqual(self.mp(),mp-28);self.assertEqual(len(self.effects()),1)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            self.assertTrue(self.has(self.tick(10.34),0x1d));self.assertEqual(self.effects(),[])

    def test_leglock_and_enervation_expire_independently_after_reconnect(self):
        with self.running():
            self.launch();self.tick(.4);self.launch(1041)
            committed=self.effects();mp=self.mp();self.assertEqual(len(committed),2)
        with self.running():
            self.assertEqual(self.effects(),committed);self.assertEqual(self.mp(),mp)
            self.assertEqual({e['ability_id'] for e in self.state['target_effects'][str(self.target['wire_id'])]},{1041,1043})
            self.assertFalse(self.has(self.packet(READY),0x1c));self.assertFalse(self.has(self.packet(READY),0x1c,1041))
            remaining=(committed[0][5]-(1000000+round((self.now-100)*1000)))/1000
            out=self.tick(remaining+.001)
            self.assertTrue(self.has(out,0x1d,1041));self.assertFalse(self.has(out,0x1d))
            self.assertEqual([e[0] for e in self.effects()],[1043]);self.assertEqual(self.mp(),mp)
            out=self.tick(4);self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])

    def test_reverse_order_and_frozen_clock_map_roundtrip_keep_distinct_deadlines(self):
        with self.running():
            self.launch(1041);self.tick(.4);self.launch();epoch=self.effects()[1][4]
            self.ok('travel',destination='L12',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch);self.now+=8
            self.ok('travel',destination='K07',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch)
            self.assertEqual([e[0] for e in self.effects()],[1043])
            self.now+=4.1;self.ok('tick',epoch_ms=epoch);self.assertEqual(self.effects(),[])

    def test_requirements_and_cancelled_windup_do_not_charge(self):
        for level,mp in [(15,28),(16,27)]:
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],));self.sql('UPDATE characters SET mp=?',(mp,))
            with self.running():
                self.cast();self.tick(.661);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
        self.sql('UPDATE characters SET mp=28')
        with self.running():
            self.cast();self.packet(struct.pack('<Iiii',0x239,4209,3696,0));self.tick(1)
            self.assertEqual(self.mp(),28);self.assertEqual(self.effects(),[])
            self.cast()
        with self.running():
            self.tick(1);self.assertEqual(self.mp(),28);self.assertEqual(self.effects(),[])

    def test_failure_preserves_other_effect_and_knowledge_then_recast_succeeds(self):
        with self.running():
            self.launch(1041);self.tick(.4)
            self.sql("CREATE TRIGGER fail_enervation BEFORE INSERT ON target_effects WHEN NEW.ability_id=1043 BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed')
            after=self.snapshot()
            # Routine expiry observation may advance last_seen, not cast state.
            before.pop('target_effects');after.pop('target_effects');self.assertEqual(after,before)
            self.assertEqual([e[0] for e in self.effects()],[1041])
            self.sql('DROP TRIGGER fail_enervation');self.tick(.4);out=self.launch()
            self.assertTrue(self.has(out,0x1c));self.assertEqual(len(self.effects()),2)

    def test_same_target_death_removes_both_and_rollback_clock_releases_both(self):
        with self.running():
            self.launch(1041);self.tick(.4);self.launch();epoch=self.effects()[1][4]
            self.now+=.1;out=self.ok('tick',epoch_ms=epoch-1)
            self.assertTrue(self.has(out,0x1d));self.assertTrue(self.has(out,0x1d,1041));self.assertEqual(self.effects(),[])
            self.ok('heal');self.tick(1);self.launch(1041);self.tick(.4);self.launch()
            self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
            self.tick(.76);self.ok('attack',target=self.target['wire_id']);self.assertEqual(self.effects(),[])

    def test_counter_attack_reduction_minimum_and_expiry_all_seven_creatures(self):
        for kind,base in [(150,10),(161,8),(162,6),(181,42),(201,5),(205,3),(209,3)]:
            with self.subTest(kind=kind):
                self.sql('UPDATE encounters SET definition_id=?,hp=300,max_hp=300 WHERE wire_id=?',(kind,self.target['wire_id']))
                with self.running():
                    self.ok('heal');self.launch();hp=self.state['character']['hp']
                    self.tick(.76);self.ok('attack',target=self.target['wire_id'])
                    self.assertEqual(hp-self.state['character']['hp'],max(1,base-5))
                    self.tick(12.1);self.ok('heal');hp=self.state['character']['hp']
                    self.ok('attack',target=self.target['wire_id']);self.assertEqual(hp-self.state['character']['hp'],base)

    def test_full_two_effect_npc_matches_original_and_separate_removal(self):
        from test_monster_movement import prepared
        from arcane.world_protocol import event
        from native_codec import OBJ
        import sys
        sys.path.insert(0,str(ROOT/'inspection/dagger-sword-research'))
        from probe_dagger_attack import read_into
        for kind in (150,161,162,181,201,205,209):
            with self.subTest(kind=kind):
                codec,player,animal,owner,target=prepared(kind)
                strength=codec.call(0x4831a0,target);speed=codec.call(0x483400,target)
                for ability in (1041,1043):codec.dispatch(player['object_id'],[event(animal['object_id'],0x1c,struct.pack('<II',ability,player['object_id']))])
                codec.actor=target;expected=codec.write_actor()
                animal['active_effects']=[dict(ability_id=a,state='ACTIVE') for a in (1041,1043)]
                result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=animal,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
                raw=bytes.fromhex(json.loads(result.stdout)['ok']);self.assertEqual(raw,expected)
                fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,raw);codec.call(0x47d720,fresh)
                self.assertEqual(codec.call(0x483120,fresh),5);self.assertEqual(codec.call(0x4831a0,fresh),strength-10)
                self.assertEqual(codec.call(0x483400,fresh),max(0,speed-3))

class DebuffMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    sql=fireball.FireballTests.sql
    run_store=leglock.store_tests.RustStoreTests.run_store

    def test_all_legacy_schemas_and_active_leglock_preserved_with_verified_backup(self):
        commands={8:'dungeon',9:'campaign',10:'support',11:'medicine',12:'nutrition',13:'regional',14:'resource',15:'wearable',16:'equipment-color',17:'armor',18:'tactics'}
        for version in range(1,19):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(min(version,7),owners=1)
                if version>=8:self.run_command(f'migrate-{commands[version]}-store')
                if version==18:
                    self.assertIn('ok',self.run_store([dict(op='ensure_encounters',owner=1,map='K07')])[0])
                    self.sql("INSERT INTO target_effects SELECT owner_id,spawn_key,1041,wire_id,generation,1,1000000,1008000,1000000 FROM encounters LIMIT 1")
                before=migration.snapshot(self.path,schema=True)
                report=self.run_command('migrate-debuff-store');self.check_backup(report['backup'],before)
                self.assertEqual((report['from_version'],report['to_version']),(version,19))
                after=migration.snapshot(self.path,schema=True)
                if version==18:
                    self.assertTrue(before['target_effects'])
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                self.assertIsNone(self.run_command('migrate-debuff-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)
                self.assertEqual(self.run_command('migrate-tactics-store')['to_version'],19)

    def test_malformed_schema_and_forged_state_fail_without_mutation(self):
        self.seed(7,owners=1);self.run_command('migrate-tactics-store')
        self.sql('ALTER TABLE target_effects ADD COLUMN extra INTEGER')
        before=migration.snapshot(self.path,schema=True);self.run_command('migrate-debuff-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.path=self.root/'forged'/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-debuff-store')
        self.assertIn('ok',self.run_store([dict(op='ensure_encounters',owner=1,map='K07')])[0])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA ignore_check_constraints=ON')
            db.execute("INSERT INTO target_effects SELECT owner_id,spawn_key,1042,wire_id,generation,1,1000000,1012000,1000000 FROM encounters LIMIT 1")
            db.commit()
        before=migration.snapshot(self.path,schema=True);self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)

class EnervationArrowTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[16],))
        self.sql('UPDATE encounters SET definition_id=162,x=4400,y=3696 WHERE wire_id=?',(self.target['wire_id'],))
        self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id<>?",(self.target['wire_id'],))
    def check_impact(self,expire):
        with fireball.FireballTests.running(self,('--debuffs','--monster-ai','--projectile-control','--arrow-control','--session','7')):
            self.tick(0)
            hp=self.state['character']['hp'];self.packet(action(self.target['wire_id']))
            self.tick(.351);self.assertEqual(self.state['arrows'],1)
            self.tick(.31);self.assertEqual(self.state['character']['hp'],hp)
            self.assertEqual(self.sql('SELECT ability_id FROM target_effects'),[(1043,)])
            for _ in range(16):
                self.now+=.066
                self.ok('tick',epoch_ms=1000000+round((self.now-100)*1000)+(13000 if expire else 0))
                if not self.state['arrows']:break
            self.assertEqual(self.state['arrows'],0)
            self.assertEqual(hp-self.state['character']['hp'],6 if expire else 1)
    def test_arrow_launched_before_debuff_uses_weakened_damage_at_impact(self):self.check_impact(False)
    def test_debuff_expiry_before_inflight_arrow_impact_restores_damage(self):self.check_impact(True)

class EnervationStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    run_command=migration.RustMigrationTests.run_command
    run_store=leglock.store_tests.RustStoreTests.run_store
    def setUp(self):
        leglock.TacticsStoreTests.setUp(self)
        self.run_command('migrate-debuff-store')
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[16],))
    def cast(self,**overrides):
        r=dict(op='cast_tactic',owner=1,revision=self.sql('SELECT revision FROM characters WHERE id=1')[0][0],
            target=self.target['wire_id'],generation=self.target['generation'],ability=1043,epoch_ms=1000000)
        r.update(overrides);return self.run_store([r])[0]
    def test_owner_generation_revision_unsupported_spell_clock_and_duplicate_are_atomic(self):
        for change in [dict(owner=2),dict(generation=2),dict(revision=-1),dict(ability=1042),dict(ability=1040),dict(epoch_ms=-1),dict(epoch_ms=2**63-1)]:
            with self.subTest(change=change):
                before=migration.snapshot(self.path,schema=True);self.assertIn('error',self.cast(**change))
                self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.assertIn('ok',self.cast(ability=1041));self.assertIn('ok',self.cast(epoch_ms=1001000))
        self.sql('UPDATE characters SET mp=50 WHERE id=1')
        before=migration.snapshot(self.path,schema=True)
        self.assertEqual(self.cast(epoch_ms=1002000),{'error':'Enervation already active'})
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
    def test_old_schema_and_late_resource_changes_refuse_without_modification(self):
        for level,mp in [(15,28),(16,27)]:
            self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=3',(EXPERIENCE[level],))
            self.sql('UPDATE characters SET mp=? WHERE id=1',(mp,))
            before=migration.snapshot(self.path,schema=True);self.assertIn('error',self.cast())
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.path=self.root/'schema18.sqlite3'
        self.run_command('migrate-tactics-store')
        before=migration.snapshot(self.path,schema=True)
        request=dict(op='cast_tactic',owner=1,revision=0,target=100000000,generation=1,ability=1043,epoch_ms=1000000)
        self.assertEqual(self.run_store([request])[0],{'error':'targeted tactic schema not enabled'})
        self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=='__main__':unittest.main()
