"""Version 1.0.0: native immediate Detect Enemy, atomic schema21 and lifetimes.

Disposable databases and isolated original x86 only; no game GUI or real save.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import test_fireball as fireball
import test_rust_migration as migration
from test_power_armor import action as armor_action
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY, pickup

ROOT=Path(__file__).resolve().parents[1]
ABILITY=1044

def action(x=4208,y=3696):
    return struct.pack('<IHHB',0x231,x,y,0)+b'\x19\x04O\x01\x07Y'+struct.pack('<H',ABILITY)+b'\x19\0\x19'

class DetectEnemyTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    mp=fireball.FireballTests.mp

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[21],))

    @contextmanager
    def running(self,extra=()):
        with fireball.FireballTests.running(self,('--detect-enemy',*extra)):yield

    def cast(self):
        c=self.state['character'];return self.packet(action(c['x'],c['y']))
    def launch(self):
        self.cast();self.assertEqual(self.state.get('buff_cast'),ABILITY)
        return self.tick(.661)
    def effects(self):
        return self.sql("SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM ability_effects WHERE state='ACTIVE' ORDER BY ability_id")
    def has(self,out,kind):
        owner=self.character['object_id'];marker=struct.pack('<IBII',owner,kind,ABILITY,owner).hex()
        return any(marker in f for f in out['frames'])

    def test_immediate_selection_atomic_cost_duplicate_and_expiry(self):
        with self.running():
            before=self.state['character'];mp=self.mp()
            self.cast();self.tick(.659);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            out=self.tick(.002);self.assertTrue(self.has(out,0x1c));self.assertEqual(self.mp(),mp-32)
            self.assertEqual(self.state['character']['knowledge_xp'][3],EXPERIENCE[21]+1)
            self.assertEqual(self.effects()[0][3]-self.effects()[0][2],30000)
            body=struct.pack('<III6h5I',141,before['object_id'],before['object_id'],before['x'],before['y'],before['z'],before['x'],before['y'],before['z'],0,ABILITY,0,0,0).hex()
            self.assertTrue(any(body in f for f in out['frames']))
            self.tick(.4);self.cast();self.tick(.661)
            self.assertEqual(len(self.effects()),1);self.assertEqual(self.mp(),mp-32)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            self.tick(28.938);self.assertEqual(len(self.effects()),1)
            self.assertTrue(self.has(self.tick(.002),0x1d));self.assertEqual(self.effects(),[])
            self.assertFalse(self.has(self.tick(1),0x1d))

    def test_level_mp_and_forged_target_origin_motion_path_no_charge(self):
        for level,mp in ((20,32),(21,31)):
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
            self.sql('UPDATE characters SET mp=?',(mp,))
            with self.running():
                self.cast();self.tick(1);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
        self.sql('UPDATE characters SET mp=32')
        with self.running():
            c=self.state['character'];wire=action(c['x'],c['y'])
            invalid=(action(c['x']+1,c['y']),wire[:8]+b'\x01'+wire[9:],
                wire[:-3]+b'\x19\x01\x19'+struct.pack('<HH',c['x']+32,c['y']),
                armor_action(c['object_id']).replace(struct.pack('<H',1046),struct.pack('<H',1044),1))
            for w in invalid:
                self.packet(w);self.tick(1);self.assertNotIn('buff_cast',self.state)
            self.assertEqual(self.mp(),32);self.assertEqual(self.effects(),[])
            self.launch();self.assertEqual(self.mp(),0)

    def test_unpaid_move_drag_disconnect_and_late_mp_failure(self):
        with self.running():
            mp=self.mp();self.cast();self.packet(struct.pack('<Iiii',0x239,4209,3696,0));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            self.cast();c=self.state['character'];item=next(i for i in c['items'] if i['definition_id']==803)
            self.packet(pickup(item,c['object_id']));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
        with self.running():self.cast()
        with self.running():
            self.tick(1);self.assertEqual(self.effects(),[]);self.cast();self.sql('UPDATE characters SET mp=31')
            self.tick(.661);self.assertEqual(self.mp(),31);self.assertEqual(self.effects(),[])

    def test_incoming_hit_cancels_once_without_cost(self):
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        with self.running(('--monster-ai','--projectile-control','--arrow-control')):
            mp=self.mp();xp=self.state['character']['knowledge_xp'][3];hp=self.state['character']['hp'];self.cast()
            notice='피격으로 시전이 중단되었습니다.'.encode('cp949').hex()
            replies=[self.tick(.1),self.tick(.4),self.tick(.6)]
            self.assertEqual(sum(notice in f for r in replies for f in r['frames']),1)
            self.assertLess(self.state['character']['hp'],hp);self.assertNotIn('buff_cast',self.state)
            self.assertEqual((self.mp(),self.state['character']['knowledge_xp'][3]),(mp,xp));self.assertEqual(self.effects(),[])

    def test_cross_buff_windup_cannot_switch_and_both_expire_independently(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[41],))
        with self.running():
            mp=self.mp();self.cast();self.packet(armor_action(self.character['object_id']))
            self.assertEqual(self.state['buff_cast'],ABILITY);self.tick(.661)
            self.assertEqual([e[0] for e in self.effects()],[1044]);self.assertEqual(self.mp(),mp-32)
            self.ok('heal');self.tick(1);mp=self.mp();self.packet(armor_action(self.character['object_id']))
            self.cast();self.assertEqual(self.state['buff_cast'],1046);self.tick(.661)
            self.assertEqual([e[0] for e in self.effects()],[1044,1046]);self.assertEqual(self.mp(),mp-48)
            self.tick(28.34);self.assertEqual([e[0] for e in self.effects()],[1046])
            self.tick(1.661);self.assertEqual(self.effects(),[])

    def test_failed_commit_rolls_back_every_row_and_retry(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_detect BEFORE INSERT ON ability_effects WHEN NEW.ability_id=1044 BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed');self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_detect');self.tick(.4);self.assertTrue(self.has(self.launch(),0x1c))

    def test_reconnect_travel_frozen_epoch_and_clock_rollback(self):
        with self.running():self.launch();committed=self.effects()[0];mp=self.mp()
        with self.running():
            self.assertEqual(self.effects()[0][:4],committed[:4]);self.assertEqual(self.mp(),mp)
            self.assertFalse(self.has(self.packet(READY),0x1c));epoch=1000000+round((self.now-100)*1000)
            self.ok('travel',destination='L12',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch);self.now+=31
            self.assertTrue(self.has(self.ok('tick',epoch_ms=epoch),0x1d));self.assertEqual(self.effects(),[])
            self.ok('heal');self.launch();new=self.effects()[0]
            self.now+=.1;self.assertTrue(self.has(self.ok('tick',epoch_ms=new[2]-1),0x1d))
            self.now+=1;self.ok('packet',hex=action(self.state['character']['x'],self.state['character']['y']).hex(),epoch_ms=new[2]-1)
            self.assertNotIn('buff_cast',self.state);self.assertEqual(self.effects(),[])

    def test_numeric_level_growth_matches_original_and_no_armor_bonus(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[22]-1,))
        with self.running():
            before=self.state['character'];out=self.launch();after=self.state['character']
            self.assertEqual(after['knowledge_xp'][3],EXPERIENCE[22]);self.assertNotEqual(after['base_points'],before['base_points'])
        def raw(c):return bytes.fromhex(json.loads(subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=c,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True).stdout)['ok'])
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        c,_=prepared(before,raw(before));owner=before['object_id'];marker=struct.pack('<IBII',owner,0x1c,ABILITY,owner)
        wire=next(bytes.fromhex(f) for f in out['frames'] if marker.hex() in f);offset=wire.index(marker);events=[]
        for length in (13,10,8,8):events.append(wire[offset:offset+length]);offset+=length
        c.dispatch(owner,events);self.assertEqual(c.write_actor(),raw(after))
        self.assertEqual(c.call(0x483930,c.actor),1);self.assertEqual(c.call(0x4830b0,c.actor),0)

    def test_native_five_buffs_and_food_poison_reload_remove(self):
        with self.running():self.launch()
        epoch=1000000+round((self.now-100)*1000)
        for ability,duration in ((1046,30000),(1200,60000),(1270,30000),(1272,30000)):
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',?,?,?)",(ability,epoch,epoch+duration,epoch))
        with self.running():saved=self.state['character'];self.assertEqual(len(self.effects()),5)
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        from arcane.world_protocol import event
        for poisoned in (False,True):
            saved['nutrition']['food_poisoned']=poisoned
            result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=saved,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
            raw=bytes.fromhex(json.loads(result.stdout)['ok']);c,_=prepared(saved,raw)
            self.assertEqual(c.write_actor(),raw);self.assertEqual(c.state()['effect_count'],5+poisoned)
            self.assertEqual(c.call(0x4830b0,c.actor),20);self.assertEqual(c.call(0x483930,c.actor),1)
            owner=saved['object_id'];c.dispatch(owner,[event(owner,0x1d,struct.pack('<II',ABILITY,owner))])
            self.assertEqual(c.call(0x4830b0,c.actor),20);self.assertEqual(c.call(0x483930,c.actor),0)
            self.assertEqual(c.state()['effect_count'],4+poisoned)

class ScoutingMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    sql=fireball.FireballTests.sql

    def test_legacy_and_active_armor_backup_no_downgrade(self):
        for version,command in ((7,None),(11,'migrate-medicine-store'),(19,'migrate-debuff-store'),(20,'migrate-buff-store')):
            self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(7,owners=1)
            if command:self.run_command(command)
            self.sql("INSERT INTO ability_effects VALUES(1,1270,2,'ACTIVE',1000000,1030000,1000000)")
            if version==20:self.sql("INSERT INTO ability_effects VALUES(1,1046,3,'ACTIVE',1000000,1030000,1000000)")
            before=migration.snapshot(self.path,schema=True);report=self.run_command('migrate-scouting-store')
            self.check_backup(report['backup'],before);self.assertEqual((report['from_version'],report['to_version']),(version,21))
            after=migration.snapshot(self.path,schema=True)
            for key in ('ability_effects','knowledge_progress','base_stat_progress'):self.assertEqual(after[key],before[key])
            self.assertIsNone(self.run_command('migrate-scouting-store')['backup'])
            self.assertEqual(self.run_command('migrate-buff-store')['to_version'],21)
            self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_rebuild_custom_schema_and_invalid_expired_lifetime_refused(self):
        for index,mutation in enumerate(('CREATE TABLE ability_effects_v20 (blocked INTEGER)','CREATE INDEX custom_buff ON ability_effects(state)')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-buff-store')
            self.sql(mutation);before=migration.snapshot(self.path,schema=True);self.run_command('migrate-scouting-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.path=self.root/'invalid'/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-scouting-store')
        self.sql("INSERT INTO ability_effects VALUES(1,1044,1,'EXPIRED',1000000,1999999,1000000)")
        before=migration.snapshot(self.path,schema=True);self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=='__main__':unittest.main()
