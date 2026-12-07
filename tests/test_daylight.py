"""Version 1.1.0: native sight, independent effects and atomic schema22 saves."""
from contextlib import contextmanager
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import test_fireball as fireball
import test_rust_migration as migration
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY,pickup

ROOT=Path(__file__).resolve().parents[1]
SPECS=((1020,2,1,12,1,180000,140),(1271,14,11,20,2,120000,200))

def action(ability=1020,x=4208,y=3696):
    return struct.pack('<IHHB',0x231,x,y,0)+b'\x19\x04O\x01\x07Y'+struct.pack('<H',ability)+b'\x19\0\x19'

class DaylightTests(unittest.TestCase):
    SPECS=SPECS
    DEFAULT=1020
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    mp=fireball.FireballTests.mp

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=14',(EXPERIENCE[11],))

    @contextmanager
    def running(self,extra=()):
        with fireball.FireballTests.running(self,('--sight',*extra)):yield

    def cast(self,ability=None):
        if ability is None:ability=self.DEFAULT
        c=self.state['character'];return self.packet(action(ability,c['x'],c['y']))
    def launch(self,ability=None):
        if ability is None:ability=self.DEFAULT
        self.cast(ability);self.assertEqual(self.state.get('buff_cast'),ability)
        return self.tick(.661)
    def effects(self):
        return self.sql("SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM ability_effects WHERE state='ACTIVE' ORDER BY ability_id")
    def has(self,out,ability,kind):
        marker=struct.pack('<IBII',self.character['object_id'],kind,ability,self.character['object_id']).hex()
        return any(marker in f for f in out['frames'])
    def raw(self,saved):
        result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=saved,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,check=True,timeout=10)
        return bytes.fromhex(json.loads(result.stdout)['ok'])

    def test_each_cost_growth_native_effect_duplicate_and_deadline(self):
        for ability,knowledge,level,cost,gain,duration,effect in self.SPECS:
            with self.subTest(ability=ability),self.running():
                self.ok('heal');before=self.state['character'];mp=self.mp()
                xp=before['knowledge_xp'][knowledge]
                self.cast(ability);self.tick(.659);self.assertEqual(self.mp(),mp)
                out=self.tick(.002);self.assertTrue(self.has(out,ability,0x1c))
                self.assertEqual(self.mp(),mp-cost)
                self.assertEqual(self.state['character']['knowledge_xp'][knowledge],xp+gain)
                row=next(e for e in self.effects() if e[0]==ability)
                self.assertEqual(row[3]-row[2],duration)
                body=struct.pack('<III6h5I',effect,before['object_id'],before['object_id'],before['x'],before['y'],before['z'],before['x'],before['y'],before['z'],0,ability,0,0,0)
                self.assertTrue(any(body.hex() in f for f in out['frames']))
                self.tick(.4);self.cast(ability);self.tick(.661);self.assertEqual(self.mp(),mp-cost)
                self.assertFalse(self.has(self.packet(READY),ability,0x1c))
                self.tick(duration/1000-1.062);self.assertIn(ability,[e[0] for e in self.effects()])
                self.assertTrue(self.has(self.tick(.002),ability,0x1d));self.assertNotIn(ability,[e[0] for e in self.effects()])
                self.assertFalse(self.has(self.tick(1),ability,0x1d))

    def test_low_resources_target_path_mode_and_legacy_feature_rejected(self):
        for ability,knowledge,level,cost,gain,duration,effect in self.SPECS:
            self.sql('UPDATE characters SET mp=?',(cost-1,))
            with self.running():
                self.cast(ability);self.tick(1);self.assertEqual(self.mp(),cost-1);self.assertEqual(self.effects(),[])
            self.sql('UPDATE characters SET mp=?',(cost,))
            with self.running():
                c=self.state['character'];wire=action(ability,c['x'],c['y'])
                invalid=(action(ability,c['x']+1,c['y']),wire[:8]+b'\x01'+wire[9:],
                    wire[:-3]+b'\x19\x01\x19'+struct.pack('<HH',c['x']+32,c['y']),
                    wire[:12]+b'\x02'+wire[13:-3]+b'\x05Y'+struct.pack('<I',c['object_id'])+wire[-3:])
                for packet in invalid:self.packet(packet);self.tick(1)
                self.assertEqual(self.mp(),cost);self.assertEqual(self.effects(),[])
            with fireball.FireballTests.running(self):
                self.cast(ability);self.tick(1);self.assertEqual(self.effects(),[])
        for ability,knowledge,level,*_ in self.SPECS:
            if level<=1:continue
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?',(EXPERIENCE[level-1],knowledge))
            with self.running():self.cast(ability);self.tick(1);self.assertEqual(self.effects(),[])

    def test_unpaid_cancel_drag_hit_disconnect_and_late_mp_change(self):
        for ability,knowledge,level,cost,gain,duration,effect in self.SPECS:
            with self.running():
                self.ok('heal');mp=self.mp();self.cast(ability)
                self.packet(struct.pack('<Iiii',0x239,self.state['character']['x']+1,3696,0));self.tick(1)
                self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
                self.cast(ability);c=self.state['character'];item=next(i for i in c['items'] if i['definition_id']==803)
                self.packet(pickup(item,c['object_id']));self.tick(1)
                self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            with self.running():self.cast(ability)
            with self.running():
                self.tick(1);self.assertEqual(self.effects(),[]);self.cast(ability)
                self.sql('UPDATE characters SET mp=?',(cost-1,));self.tick(.661)
                self.assertEqual(self.mp(),cost-1);self.assertEqual(self.effects(),[])
        self.sql('UPDATE characters SET x=4208,y=3696,mp=32')
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        with self.running(('--monster-ai','--projectile-control','--arrow-control')):
            hp=self.state['character']['hp'];mp=self.mp();self.cast()
            out=[self.tick(.1),self.tick(.4),self.tick(.6)]
            self.assertLess(self.state['character']['hp'],hp);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            notice='피격으로 시전이 중단되었습니다.'.encode('cp949').hex()
            self.assertEqual(sum(notice in f for r in out for f in r['frames']),1)

    def test_failed_final_writes_roll_back_and_retry_once(self):
        for ability,*_ in self.SPECS:
            for table,event in (('ability_effects','INSERT'),('characters','UPDATE'),('knowledge_progress','UPDATE'),('base_stat_progress','UPDATE')):
                with self.subTest(ability=ability,table=table),self.running():
                    self.ok('heal');before=self.snapshot()
                    self.sql(f"CREATE TRIGGER fail_sight BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT,'injected'); END")
                    self.cast(ability);self.now+=.661
                    self.assertEqual(self.request('tick')['error'],'SQLite operation failed');self.assertEqual(self.snapshot(),before)
                    self.sql('DROP TRIGGER fail_sight');self.tick(.4)
                    self.assertTrue(self.has(self.launch(ability),ability,0x1c))
                    self.tick(181);self.assertEqual(self.effects(),[])

    def test_native_growth_and_full_replay_for_both_knowledge_families(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        for ability,knowledge,level,cost,gain,duration,effect in self.SPECS:
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?',(EXPERIENCE[level+1]-gain,knowledge))
            with self.running():
                self.ok('heal');before=self.state['character'];out=self.launch(ability);after=self.state['character']
                self.assertEqual(after['knowledge_xp'][knowledge],EXPERIENCE[level+1])
                self.assertNotEqual(after['base_points'],before['base_points'])
                c,_=prepared(before,self.raw(before));owner=before['object_id']
                marker=struct.pack('<IBII',owner,0x1c,ability,owner)
                wire=next(bytes.fromhex(f) for f in out['frames'] if marker.hex() in f);offset=wire.index(marker);events=[]
                for length in (13,10,8,8):events.append(wire[offset:offset+length]);offset+=length
                c.dispatch(owner,events);self.assertEqual(c.call(0x483850,c.actor),1)
                self.assertEqual(c.write_actor(),self.raw(after))
                fresh,_=prepared(after,self.raw(after));self.assertEqual(fresh.call(0x483850,fresh.actor),1)
                self.assertEqual(fresh.write_actor(),self.raw(after))
                self.tick(181)

    def test_coexistence_seven_buffs_native_and_independent_expiry(self):
        with self.running():
            self.launch(1020);self.tick(1);self.launch(1271)
        epoch=1000000+round((self.now-100)*1000)
        for ability,duration in ((1044,30000),(1046,30000),(1200,60000),(1270,30000),(1272,30000)):
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',?,?,?)",(ability,epoch,epoch+duration,epoch))
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        from arcane.world_protocol import event
        with self.running():
            saved=self.state['character'];self.assertEqual(len(self.effects()),7)
            for poisoned in (False,True):
                saved['nutrition']['food_poisoned']=poisoned
                c,_=prepared(saved,self.raw(saved));owner=saved['object_id']
                self.assertEqual(c.call(0x483850,c.actor),1)
                c.dispatch(owner,[event(owner,0x1d,struct.pack('<II',1020,owner))]);self.assertEqual(c.call(0x483850,c.actor),1)
                c.dispatch(owner,[event(owner,0x1d,struct.pack('<II',1271,owner))]);self.assertEqual(c.call(0x483850,c.actor),0)
                self.assertEqual(c.call(0x483930,c.actor),1)
            self.tick(120);self.assertEqual([e[0] for e in self.effects()],[1020])
            self.tick(60);self.assertEqual(self.effects(),[])

    def test_travel_frozen_epoch_backward_clock_and_monotonic_expiry(self):
        with self.running():self.launch();committed=self.effects()[0];mp=self.mp()
        with self.running():
            self.assertEqual(self.effects()[0][:4],committed[:4]);self.assertEqual(self.mp(),mp)
            epoch=1000000+round((self.now-100)*1000)
            self.ok('travel',destination='L12',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch);self.now+=181
            self.assertTrue(self.has(self.ok('tick',epoch_ms=epoch),1020,0x1d));self.assertEqual(self.effects(),[])
            self.ok('heal');self.launch();new=self.effects()[0]
            self.now+=.1;self.assertTrue(self.has(self.ok('tick',epoch_ms=new[2]-1),1020,0x1d))
            self.now+=1;self.ok('packet',hex=action().hex(),epoch_ms=new[2]-1);self.assertEqual(self.effects(),[])

class SightMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    sql=fireball.FireballTests.sql

    def test_legacy_backup_preserves_active_effects_and_no_downgrade(self):
        for version,command in ((7,None),(19,'migrate-debuff-store'),(21,'migrate-scouting-store')):
            self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(7,owners=1)
            if command:self.run_command(command)
            self.sql("INSERT INTO ability_effects VALUES(1,1270,2,'ACTIVE',1000000,1030000,1000000)")
            if version==21:self.sql("INSERT INTO ability_effects VALUES(1,1044,3,'ACTIVE',1000000,1030000,1000000)")
            before=migration.snapshot(self.path,schema=True);report=self.run_command('migrate-sight-store')
            self.check_backup(report['backup'],before);self.assertEqual((report['from_version'],report['to_version']),(version,22))
            after=migration.snapshot(self.path,schema=True)
            for key in ('ability_effects','knowledge_progress','base_stat_progress'):self.assertEqual(after[key],before[key])
            self.assertIsNone(self.run_command('migrate-sight-store')['backup'])
            self.assertEqual(self.run_command('migrate-scouting-store')['to_version'],22)
            self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_failed_rebuild_and_invalid_expired_sight_preserve_database(self):
        for index,mutation in enumerate(('CREATE TABLE ability_effects_v20 (blocked INTEGER)','CREATE INDEX custom_sight ON ability_effects(state)')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-scouting-store')
            self.sql(mutation);before=migration.snapshot(self.path,schema=True);self.run_command('migrate-sight-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
        for ability,duration in ((1020,179999),(1271,120001)):
            self.path=self.root/str(ability)/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-sight-store')
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'EXPIRED',1000000,?,1000000)",(ability,1000000+duration))
            before=migration.snapshot(self.path,schema=True);self.run_command('check-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=='__main__':unittest.main()
