"""Version 1.1.0: Power Armor expiry preserves costs while quiet time restores MP.

Temporary saves and isolated original x86 only; no GUI or actual character data.
"""
from contextlib import contextmanager, closing
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import unittest

import test_fireball as fireball
import test_rust_migration as migration
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY

ROOT=Path(__file__).resolve().parents[1]
ABILITY=1046

def action(target,x=4208,y=3696):
    return fireball.action(target,x,y).replace(struct.pack('<H',1040),struct.pack('<H',ABILITY),1)

class PowerArmorTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    mp=fireball.FireballTests.mp

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[41],))

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,('--power-armor',)):yield

    def cast(self):
        c=self.state['character'];return self.packet(action(c['object_id'],c['x'],c['y']))

    def launch(self):
        self.cast();self.assertEqual(self.state.get('buff_cast'),ABILITY)
        return self.tick(.661)

    def effects(self):
        return self.sql("SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM ability_effects WHERE state='ACTIVE' ORDER BY ability_id")

    def has(self,out,kind):
        owner=self.character['object_id'];marker=struct.pack('<IBII',owner,kind,ABILITY,owner).hex()
        return any(marker in f for f in out['frames'])

    def test_normal_self_click_cost_growth_duplicate_and_exact_expiry(self):
        with self.running():
            before=self.state['character'];mp=self.mp()
            self.cast();self.tick(.659);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            out=self.tick(.002);self.assertTrue(self.has(out,0x1c));self.assertEqual(self.mp(),mp-48)
            self.assertEqual(self.state['character']['knowledge_xp'][3],EXPERIENCE[41]+1)
            self.assertEqual(self.effects()[0][3]-self.effects()[0][2],30000)
            body=struct.pack('<III6h5I',152,before['object_id'],before['object_id'],before['x'],before['y'],before['z'],before['x'],before['y'],before['z'],0,ABILITY,0,0,0).hex()
            self.assertTrue(any(body in f for f in out['frames']))
            self.tick(.4);self.cast();self.tick(.661)
            self.assertEqual(len(self.effects()),1);self.assertEqual(self.mp(),mp-48)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            self.tick(28.938);self.assertEqual(len(self.effects()),1)
            self.assertTrue(self.has(self.tick(.002),0x1d));self.assertEqual(self.effects(),[])
            self.assertFalse(self.has(self.tick(1),0x1d))

    def test_requirements_and_invalid_target_origin_empty_do_not_charge(self):
        for level,mp in ((40,48),(41,47)):
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
            self.sql('UPDATE characters SET mp=?',(mp,))
            with self.running():
                self.cast();self.tick(1);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
        self.sql('UPDATE characters SET mp=48')
        with self.running():
            c=self.state['character']
            invalid=(action(self.target['wire_id']),action(c['object_id'],x=c['x']+1),
                action(c['object_id']).replace(b'\x05Y'+struct.pack('<I',c['object_id']),b'\xffY',1))
            for wire in invalid:
                self.packet(wire);self.tick(1);self.assertNotIn('buff_cast',self.state)
            self.assertEqual(self.mp(),48);self.assertEqual(self.effects(),[])
            self.launch();self.assertEqual(self.mp(),0)

    def test_movement_travel_and_disconnect_cancel_unpaid(self):
        with self.running():
            mp=self.mp();self.cast();self.packet(struct.pack('<Iiii',0x239,4209,3696,0));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            self.cast();self.ok('travel',destination='L12',direction=0,kind='entry',local=False);self.packet(READY);self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
            self.cast()
        with self.running():
            self.tick(1);self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])

    def test_failed_commit_rolls_back_mp_xp_stats_effect_and_retry(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_buff BEFORE INSERT ON ability_effects WHEN NEW.ability_id=1046 BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed')
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_buff');self.tick(.4)
            self.assertTrue(self.has(self.launch(),0x1c))

    def test_reconnect_map_and_frozen_epoch_preserve_deadline_without_reapply(self):
        with self.running():
            self.launch();committed=self.effects()[0];mp=self.mp()
        with self.running():
            self.assertEqual(self.effects()[0][:4],committed[:4]);self.assertEqual(self.mp(),mp)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            epoch=1000000+round((self.now-100)*1000)
            self.ok('travel',destination='L12',direction=0,kind='entry',local=False,epoch_ms=epoch)
            self.ok('packet',hex=READY.hex(),epoch_ms=epoch)
            self.now+=31;out=self.ok('tick',epoch_ms=epoch)
            self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])
            # Quiet time restores one native INT17 recovery (3 MP), even if
            # wall-clock time is frozen. Expiry does not refund the48 MP cost.
            self.assertEqual(self.mp(),mp+3)
            self.assertEqual(self.ok('tick',epoch_ms=epoch)['state']['character']['mp'],mp+3)

    def test_clock_rollback_expires_once_and_blocks_recast_until_saved_time(self):
        with self.running():
            self.launch();committed=self.effects()[0];mp=self.mp()
            self.now+=.1;out=self.ok('tick',epoch_ms=committed[2]-1)
            self.assertTrue(self.has(out,0x1d));self.assertEqual(self.effects(),[])
            self.assertFalse(self.has(self.ok('tick',epoch_ms=committed[2]-1),0x1d))
            self.now+=1;self.ok('packet',hex=action(self.character['object_id']).hex(),epoch_ms=committed[2]-1)
            self.assertNotIn('buff_cast',self.state);self.assertEqual(self.mp(),mp)

    def test_counter_damage_two_less_minimum_one_and_expiry_all_creatures(self):
        for kind,base in ((150,10),(161,8),(162,6),(181,42),(201,5),(205,3),(209,3)):
            with self.subTest(kind=kind):
                self.sql('UPDATE encounters SET definition_id=?,hp=300,max_hp=300 WHERE wire_id=?',(kind,self.target['wire_id']))
                with self.running():
                    self.ok('heal');self.launch();hp=self.state['character']['hp']
                    self.tick(.76);self.ok('attack',target=self.target['wire_id'])
                    self.assertEqual(hp-self.state['character']['hp'],max(1,base-2))
                    self.tick(30.1);self.ok('heal');hp=self.state['character']['hp']
                    self.ok('attack',target=self.target['wire_id']);self.assertEqual(hp-self.state['character']['hp'],base)


    def test_incoming_hit_interrupts_without_debit_or_repeated_notices(self):
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        with fireball.FireballTests.running(self,('--power-armor','--monster-ai','--projectile-control','--arrow-control')):
            mp=self.mp();xp=self.state['character']['knowledge_xp'][3];hp=self.state['character']['hp']
            self.cast()
            notice='피격으로 시전이 중단되었습니다.'.encode('cp949').hex()
            replies=[self.tick(.1),self.tick(.4),self.tick(.6)]
            self.assertEqual(sum(notice in frame for r in replies for frame in r['frames']),1)
            self.assertLess(self.state['character']['hp'],hp);self.assertNotIn('buff_cast',self.state)
            self.assertEqual((self.mp(),self.state['character']['knowledge_xp'][3]),(mp,xp))
            self.assertEqual(self.effects(),[])

    def test_item_drag_and_late_resource_change_cancel_or_refuse_without_charge(self):
        from test_rust_world import pickup
        with self.running():
            mp=self.mp();self.cast();c=self.state['character']
            item=next(i for i in c['items'] if i['definition_id']==803)
            self.packet(pickup(item,c['object_id']));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.effects(),[])
        with self.running():
            self.cast();self.sql('UPDATE characters SET mp=47')
            self.tick(.661);self.assertEqual(self.mp(),47);self.assertEqual(self.effects(),[])

    def test_level_up_actual_numeric_reply_matches_native_full_snapshot(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[42]-1,))
        with self.running():
            before=self.state['character'];out=self.launch();after=self.state['character']
            self.assertEqual(after['knowledge_xp'][3],EXPERIENCE[42])
            self.assertNotEqual(after['base_points'],before['base_points'])
        def raw(character):
            p=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=character,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
            return bytes.fromhex(json.loads(p.stdout)['ok'])
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        c,_=prepared(before,raw(before));owner=before['object_id']
        marker=struct.pack('<IBII',owner,0x1c,ABILITY,owner)
        packet=next(bytes.fromhex(f) for f in out['frames'] if marker.hex() in f)
        offset=packet.index(marker);events=[]
        for length in (13,10,8,8):
            events.append(packet[offset:offset+length]);offset+=length
        c.dispatch(owner,events)
        self.assertEqual(c.write_actor(),raw(after))
        self.assertEqual(c.call(0x4830b0,c.actor),20)

    def test_original_property_four_effect_reload_and_removal(self):
        from resource_catalog import read_archive,tokenize
        rows={r[0]['value']:r for r in tokenize(read_archive((ROOT/'runtime/Arcane.res').read_bytes())['property.inc']['raw']) if r}
        row=rows['II_ATSHU_TACTICS_POWER_ARMOR']
        self.assertEqual([row[i]['value'] for i in (31,32,34,41,43,44,53,57)],
            ['900','DST_NATURAL_ARMOR','20','48','KNOW_ATSHU_TACTICS','41','WUI_TARGETOBJ','SFO_POWER_ARMOR'])
        with self.running():
            self.launch()
        for ability,duration in ((1200,60000),(1270,30000),(1272,30000)):
            epoch=1000000+round((self.now-100)*1000)
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',?,?,?)",(ability,epoch,epoch+duration,epoch))
        with self.running():
            saved=self.state['character'];self.assertEqual(len(self.effects()),4)
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        from arcane.world_protocol import event
        for poisoned in (False,True):
            with self.subTest(food_poisoned=poisoned):
                saved['nutrition']['food_poisoned']=poisoned
                result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=saved,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
                raw=bytes.fromhex(json.loads(result.stdout)['ok']);c,_=prepared(saved,raw)
                self.assertEqual(c.write_actor(),raw);self.assertEqual(c.call(0x4830b0,c.actor),20)
                self.assertEqual(c.state()['effect_count'],4+poisoned)
                owner=saved['object_id'];c.dispatch(owner,[event(owner,0x1d,struct.pack('<II',ABILITY,owner))])
                self.assertEqual(c.call(0x4830b0,c.actor),0);self.assertEqual(c.state()['effect_count'],3+poisoned)


class PowerArmorArrowTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[41],))
        self.sql('UPDATE encounters SET definition_id=162,x=4400,y=3696 WHERE wire_id=?',(self.target['wire_id'],))
        self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id<>?",(self.target['wire_id'],))
    def check_impact(self,expire):
        with fireball.FireballTests.running(self,('--power-armor','--monster-ai','--projectile-control','--arrow-control','--session','7')):
            self.tick(0);hp=self.state['character']['hp'];self.packet(action(self.character['object_id']))
            self.tick(.351);self.assertEqual(self.state['arrows'],1)
            self.tick(.31);self.assertEqual(self.state['character']['hp'],hp)
            self.assertEqual(self.sql("SELECT ability_id FROM ability_effects WHERE state='ACTIVE'"),[(1046,)])
            for _ in range(16):
                self.now+=.066
                self.ok('tick',epoch_ms=1000000+round((self.now-100)*1000)+(31000 if expire else 0))
                if not self.state['arrows']:break
            self.assertEqual(self.state['arrows'],0)
            self.assertEqual(hp-self.state['character']['hp'],6 if expire else 4)
    def test_arrow_launched_before_buff_uses_protection_at_impact(self):self.check_impact(False)
    def test_expiry_before_inflight_arrow_restores_unprotected_damage(self):self.check_impact(True)

class BuffMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    sql=fireball.FireballTests.sql

    def test_legacy_backup_rows_active_effects_and_reapply(self):
        for version,command in ((7,None),(11,'migrate-medicine-store'),(19,'migrate-debuff-store')):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(7,owners=1)
                if command:self.run_command(command)
                self.sql("INSERT INTO ability_effects VALUES(1,1270,2,'ACTIVE',1000000,1030000,1000000)")
                before=migration.snapshot(self.path,schema=True)
                report=self.run_command('migrate-buff-store');self.check_backup(report['backup'],before)
                self.assertEqual((report['from_version'],report['to_version']),(version,20))
                after=migration.snapshot(self.path,schema=True)
                for key in (('characters','items','ability_effects','knowledge_progress','base_stat_progress') if version==19 else ('ability_effects','knowledge_progress','base_stat_progress')):
                    self.assertEqual(after[key],before[key],key)
                self.assertIsNone(self.run_command('migrate-buff-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)
                self.assertEqual(self.run_command('migrate-debuff-store')['to_version'],20)

    def test_failed_rebuild_and_custom_trigger_preserve_save(self):
        for index,mutation in enumerate(('CREATE TABLE ability_effects_v20 (blocked INTEGER)',
            'CREATE INDEX custom_buff ON ability_effects(state)')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-debuff-store')
            self.sql(mutation);before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-buff-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            self.assertTrue(any(migration.snapshot(p,schema=True)==before for p in (self.path.parent/'backups').glob('*.sqlite3')))

    def test_false_schema_and_invalid_active_duration_rejected(self):
        self.seed(7,owners=1);self.run_command('migrate-debuff-store');self.sql('PRAGMA user_version=20')
        before=migration.snapshot(self.path,schema=True);self.run_command('migrate-buff-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.sql('PRAGMA user_version=19');self.run_command('migrate-buff-store')
        self.sql("INSERT INTO ability_effects VALUES(1,1046,1,'ACTIVE',1000000,1999999,1000000)")
        before=migration.snapshot(self.path,schema=True);self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=='__main__':unittest.main()
