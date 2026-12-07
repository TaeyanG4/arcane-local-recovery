"""Version 1.0.0: native Leglock, schema18 and generation-bound world effects.

Disposable stores, protocol input and isolated original x86; no game GUI.
"""
from contextlib import contextmanager
import copy
import json
from pathlib import Path
import struct
import subprocess
import unittest

import test_fireball as fireball
import test_rust_migration as migration
import test_rust_store as store_tests
from test_rust_world import READY
from arcane.skill_rules import EXPERIENCE

ROOT=Path(__file__).resolve().parents[1]

def action(target,x=4208,y=3696):
    return fireball.action(target,x,y).replace(struct.pack('<H',1040),struct.pack('<H',1041),1)

class LeglockTests(unittest.TestCase):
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
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[6],))

    @contextmanager
    def running(self,*args):
        with fireball.FireballTests.running(self,('--tactics',*args)):
            yield

    def cast(self):
        c=self.state['character']
        return self.packet(action(self.target['wire_id'],c['x'],c['y']))

    def launch(self):
        self.cast();self.assertEqual(self.state['casting_target'],self.target['wire_id'])
        return self.tick(.661)

    def effects(self):return self.sql('SELECT target_wire_id,target_generation,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM target_effects')
    def marker(self,kind):return struct.pack('<IBII',self.target['wire_id'],kind,1041,self.character['object_id']).hex()
    def has(self,out,kind):return any(self.marker(kind) in f for f in out['frames'])

    def test_native_input_atomic_cast_duplicate_ready_expiry_and_recast(self):
        with self.running():
            before=self.state['character'];hp=self.target_hp();mp=self.mp()
            self.cast();self.tick(.659);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            out=self.tick(.002)
            self.assertTrue(self.has(out,0x1c));self.assertEqual(self.mp(),mp-16)
            self.assertEqual(self.target_hp(),hp);self.assertEqual(self.state['character']['knowledge_xp'][3],EXPERIENCE[6]+1)
            self.assertEqual(len(self.effects()),1);self.assertEqual(self.effects()[0][4]-self.effects()[0][3],8000)
            body=struct.pack('<III6h5I',76,self.target['wire_id'],before['object_id'],self.target['x'],self.target['y'],self.target['z'],before['x'],before['y'],before['z'],0,1041,0,0,0).hex()
            self.assertTrue(any(body in f for f in out['frames']))
            self.assertEqual(self.state['projectiles'],0)
            self.tick(1);self.cast();self.tick(.661)
            self.assertEqual(self.mp(),mp-16);self.assertEqual(len(self.effects()),1)
            for _ in range(3):self.assertFalse(self.has(self.packet(READY),0x1c))
            out=self.tick(6.34);self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])
            self.ok('heal');out=self.launch();self.assertTrue(self.has(out,0x1c));self.assertEqual(len(self.effects()),1)

    def test_level_mp_range_height_and_dead_unknown_target_guards(self):
        for level,mp,dx,z,accepted in [(5,16,96,0,False),(6,15,96,0,False),(6,16,384,32,True),(6,16,385,0,False),(6,16,96,33,False)]:
            with self.subTest(level=level,mp=mp,dx=dx,z=z):
                # Start a new schema18 world for each condition without the
                # prior cast's target status or cooldown.
                self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
                self.sql('UPDATE characters SET mp=?',(mp,))
                self.sql('UPDATE encounters SET x=?,z=? WHERE wire_id=?',(4208+dx,z,self.target['wire_id']))
                with self.running():
                    self.cast();self.tick(.661)
                    self.assertEqual(self.mp(),mp-int(accepted)*16)
                    self.assertEqual(bool(self.effects()),accepted)
                    self.tick(8.01)
        self.sql('UPDATE characters SET mp=30')
        with self.running():
            before=self.snapshot()
            self.packet(action(12345));self.packet(action(self.character['object_id']));self.tick(.661)
            self.assertEqual(self.snapshot(),before)

    def test_windup_move_disconnect_and_late_target_death_are_free(self):
        with self.running():
            mp=self.mp();self.cast()
            self.packet(struct.pack('<Iiii',0x239,4209,3696,0));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            self.cast()
        with self.running():
            self.tick(1);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            self.cast();self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id=?",(self.target['wire_id'],))
            self.tick(.661);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])

    def test_reconnect_restores_only_remaining_duration_and_no_extra_debit(self):
        with self.running():
            self.launch();first=self.effects()[0];mp=self.mp();self.tick(2)
        self.now+=1
        with self.running():
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects()[0],first)
            self.assertIn(str(self.target['wire_id']),self.state['target_effects'])
            self.assertFalse(self.has(self.packet(READY),0x1c))
            remaining=(first[4]-(1000000+round((self.now-100)*1000)))/1000
            self.assertTrue(self.has(self.tick(remaining+.001),0x1d));self.assertEqual(self.effects(),[])

    def test_monotonic_expiry_and_wall_clock_rollback_cannot_extend_effect(self):
        with self.running():
            self.launch();epoch=self.effects()[0][3]
            self.now+=8.001
            out=self.ok('tick',epoch_ms=epoch)
            self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])
            self.ok('heal');self.launch();last=self.effects()[0][3]
            self.now+=.1
            self.assertTrue(self.has(self.ok('tick',epoch_ms=last-1),0x1d));self.assertEqual(self.effects(),[])

    def test_sql_failure_rolls_back_mp_growth_and_effect_then_does_not_replay(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_tactic BEFORE INSERT ON target_effects BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();mp=self.mp();self.cast();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed')
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_tactic');self.tick(1)
            self.assertEqual(self.effects(),[]);self.assertEqual(self.mp(),mp)

    def test_generation_change_and_kill_remove_status_without_new_spawn_inheritance(self):
        with self.running():
            self.launch();self.sql('UPDATE encounters SET generation=generation+1 WHERE wire_id=?',(self.target['wire_id'],))
            self.assertTrue(self.has(self.tick(.1),0x1d));self.assertEqual(self.effects(),[])
        with self.running():
            self.ok('heal');self.launch();self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
            self.tick(.76);self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.effects(),[])
            self.tick(8.1);self.assertEqual(self.effects(),[])

    def test_slowed_fowl_stops_then_resumes_chase_and_can_still_attack_nearby(self):
        self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id<>?",(self.target['wire_id'],))
        with self.running('--monster-ai'):
            self.launch();wire=self.target['wire_id']
            position=lambda:next((r['x'],r['y']) for r in self.state['targets'] if r['wire_id']==wire)
            original=position()
            for _ in range(25):self.tick(.1)
            self.assertEqual(position(),original)
            self.packet(struct.pack('<Iiii',0x239,original[0]-48,original[1],0))
            hp=self.state['character']['hp']
            for _ in range(20):self.tick(.1)
            self.assertLess(self.state['character']['hp'],hp)
            self.packet(struct.pack('<Iiii',0x239,4208,3696,0))
            for _ in range(50):self.tick(.1)
            self.assertNotEqual(position(),original);self.assertEqual(self.effects(),[])

    def test_full_npc_effect_matches_original_writer_and_attach_speed(self):
        from test_monster_movement import prepared
        from arcane.world_protocol import event
        from native_codec import OBJ
        import sys
        sys.path.insert(0,str(ROOT/'inspection/dagger-sword-research'))
        from probe_dagger_attack import read_into
        for kind,slow in [(150,0),(161,1),(162,0),(181,2),(201,0),(205,0),(209,0)]:
            with self.subTest(kind=kind):
                codec,player,animal,owner,target=prepared(kind)
                codec.dispatch(player['object_id'],[event(animal['object_id'],0x1c,struct.pack('<II',1041,player['object_id']))])
                codec.actor=target;expected=codec.write_actor()
                animal['active_effects']=[dict(ability_id=1041,state='ACTIVE')]
                result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=animal,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
                raw=bytes.fromhex(json.loads(result.stdout)['ok']);self.assertEqual(raw,expected)
                fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,raw);codec.call(0x47d720,fresh)
                self.assertEqual(codec.call(0x483400,fresh),slow)
                effects=codec.get(fresh+0x49d0);self.assertEqual(codec.get(effects+0x18),1)

    def test_level_growth_orders_native_xp_before_committed_mana(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[7]-1,))
        with self.running():
            before=copy.deepcopy(self.state['character']);out=self.launch();after=self.state['character']
            self.assertEqual(after['knowledge_xp'][3],EXPERIENCE[7])
            self.assertGreater(after['base_points'][2],before['base_points'][2])
            self.assertEqual(after['mp'],before['mp']-16)
            xp=struct.pack('<IBBI',after['object_id'],0x59,3,EXPERIENCE[7]).hex()
            mana=struct.pack('<IBBh',after['object_id'],0x19,0x24,after['mp']).hex()
            packet=next(f for f in out['frames'] if self.marker(0x1c) in f)
            self.assertIn(xp,packet);self.assertIn(mana,packet)
            self.assertLess(packet.index(xp),packet.index(mana))

    def test_pending_same_map_load_does_not_reset_monotonic_expiry(self):
        with self.running():
            self.launch();epoch=self.effects()[0][3]
            self.ok('travel',destination='K07',direction=0,kind='teleport',point=[4208,3697,0])
            self.now+=9
            out=self.ok('packet',hex=READY.hex(),epoch_ms=epoch)
            self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])

    def test_other_map_travel_cannot_renew_deadline_with_frozen_wall_clock(self):
        with self.running():
            self.launch();epoch=self.effects()[0][3]
            self.ok('travel',destination='L12',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch)
            self.now+=9
            self.ok('travel',destination='K07',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch)
            self.assertEqual(self.effects(),[]);self.assertNotIn('target_effects',self.state)

class TacticsMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    sql=fireball.FireballTests.sql
    run_command=migration.RustMigrationTests.run_command

    def test_all_legacy_schemas_verified_backup_once_and_reopen(self):
        commands={8:'dungeon',9:'campaign',10:'support',11:'medicine',12:'nutrition',13:'regional',14:'resource',15:'wearable',16:'equipment-color',17:'armor'}
        for version in range(1,18):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(min(version,7),owners=1)
                if version>=8:self.run_command(f'migrate-{commands[version]}-store')
                before=migration.snapshot(self.path,schema=True)
                report=self.run_command('migrate-tactics-store');self.check_backup(report['backup'],before)
                self.assertEqual((report['from_version'],report['to_version']),(version,18))
                after=migration.snapshot(self.path,schema=True);self.assertEqual(after['target_effects'],[])
                if version==17:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                self.assertIsNone(self.run_command('migrate-tactics-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)
                self.assertEqual(self.run_command('migrate-armor-store')['to_version'],18)

    def test_collision_rolls_back_all_rows_and_preserves_verified_backup(self):
        self.seed(7,owners=1);self.run_command('migrate-armor-store')
        self.sql('CREATE TABLE target_effects(custom INTEGER)')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('migrate-tactics-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        backups=list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertTrue(any(migration.snapshot(p,schema=True)==before for p in backups))

    def test_false_version_and_missing_or_modified_table_refused_without_changes(self):
        self.seed(7,owners=1);self.run_command('migrate-armor-store');self.sql('PRAGMA user_version=18')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('check-store',success=False);self.run_command('migrate-tactics-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.sql('PRAGMA user_version=17');self.run_command('migrate-tactics-store')
        self.sql('ALTER TABLE target_effects ADD COLUMN extra INTEGER')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)

class TacticsStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    run_command=migration.RustMigrationTests.run_command
    run_store=store_tests.RustStoreTests.run_store

    def setUp(self):
        migration.RustMigrationTests.setUp(self)
        from arcane.character_store import CharacterStore
        db=CharacterStore(self.path)
        for slot in (0,1):db.claim_grant(db.create(slot,f'Tactic{slot}',store_tests.APPEARANCE)['id'])
        self.target=db.ensure_encounters(1,'K07')[0]
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[6],))
        self.run_command('migrate-tactics-store')

    def cast(self,**overrides):
        revision=self.sql('SELECT revision FROM characters WHERE id=1')[0][0]
        r=dict(op='cast_leglock',owner=1,revision=revision,target=self.target['wire_id'],generation=self.target['generation'],epoch_ms=1000000)
        r.update(overrides);return self.run_store([r])[0]

    def test_wrong_owner_revision_generation_clock_and_resources_are_rechecked(self):
        for changes in [dict(owner=2),dict(revision=-1),dict(generation=2),dict(epoch_ms=-1),dict(epoch_ms=2**63-1),dict(target=1)]:
            with self.subTest(changes=changes):
                before=migration.snapshot(self.path,schema=True)
                self.assertIn('error',self.cast(**changes));self.assertEqual(migration.snapshot(self.path,schema=True),before)
        for level,mp in [(5,16),(6,15)]:
            self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=3',(EXPERIENCE[level],))
            self.sql('UPDATE characters SET mp=? WHERE id=1',(mp,))
            before=migration.snapshot(self.path,schema=True)
            self.assertIn('error',self.cast());self.assertEqual(migration.snapshot(self.path,schema=True),before)

    def test_repeat_does_not_charge_and_dead_target_is_rejected_after_expiry(self):
        self.assertIn('ok',self.cast());before=migration.snapshot(self.path,schema=True)
        self.assertEqual(self.cast(epoch_ms=1001000),{'error':'Leglock already active'})
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id=?",(self.target['wire_id'],))
        before=migration.snapshot(self.path,schema=True)
        self.assertIn('error',self.cast(epoch_ms=1009000));self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=='__main__':unittest.main()
