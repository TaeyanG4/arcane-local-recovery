"""Version 1.0.0: original Explosion wire and atomic direct-spell outcomes.

Disposable stores, synthetic progression and isolated native serialization.
No real save, GUI or claim of original server timing/damage distribution.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import test_fireball as fireball
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY, pickup

ROOT=Path(__file__).resolve().parents[1]
ABILITY=1045

def action(target,x=4208,y=3696,extra=b''):
    return fireball.action(target,x,y,extra).replace(struct.pack('<H',1040),struct.pack('<H',ABILITY),1)

class ExplosionTests(unittest.TestCase):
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
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[31],))
        self.sql('UPDATE encounters SET hp=300,max_hp=300 WHERE wire_id=?',(self.target['wire_id'],))

    @contextmanager
    def running(self,*args):
        with fireball.FireballTests.running(self,('--power-armor',*args)):yield

    def cast(self):
        c=self.state['character'];return self.packet(action(self.target['wire_id'],c['x'],c['y']))

    def launch(self):
        self.cast();self.assertEqual(self.state['casting_target'],self.target['wire_id'])
        return self.tick(.661)

    def test_atomic_direct_hit_cost_growth_and_only_selected_target(self):
        with self.running():
            before=self.state['character'];mp=self.mp();revision=before['revision']
            others=self.sql('SELECT wire_id,hp FROM encounters WHERE wire_id<>?',(self.target['wire_id'],))
            self.cast();self.cast();self.tick(.659)
            self.assertEqual((self.mp(),self.target_hp(),self.state['character']['revision']),(mp,300,revision))
            out=self.tick(.002)
            self.assertEqual(self.mp(),mp-28);self.assertIn(300-self.target_hp(),range(30,41))
            self.assertEqual(self.state['projectiles'],0);self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['character']['knowledge_xp'][3],EXPERIENCE[31]+1)
            self.assertEqual(self.sql('SELECT wire_id,hp FROM encounters WHERE wire_id<>?',(self.target['wire_id'],)),others)
            body=struct.pack('<III6h5I',146,self.target['wire_id'],before['object_id'],
                self.target['x'],self.target['y'],self.target['z'],before['x'],before['y'],before['z'],0,ABILITY,0,0,0)
            self.assertTrue(any((struct.pack('<IB',before['object_id'],24)+body).hex() in f for f in out['frames']))
            saved=self.snapshot();self.cast();self.tick(.2);self.assertEqual(self.snapshot(),saved)

    def test_low_knowledge_and_low_mana_reject_without_mutation(self):
        for xp,mp in ((EXPERIENCE[30],51),(EXPERIENCE[31],27)):
            with self.subTest(xp=xp,mp=mp):
                self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(xp,))
                self.sql('UPDATE characters SET mp=?',(mp,))
                with self.running():
                    before=self.snapshot();self.cast();self.tick(1)
                    self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['casting_target'])

    def test_malformed_self_npc_and_spoofed_origin_rejected(self):
        with self.running():
            before=self.snapshot();target=self.target['wire_id']
            for packet in (action(target,extra=b'\x05Y'+struct.pack('<I',target)),
                    action(target,x=4300),action(self.character['object_id']),action(123),
                    action(target).replace(b'\x05Y'+struct.pack('<I',target),b'\xffY')):
                self.packet(packet);self.tick(.1)
                self.assertEqual(self.snapshot(),before)

    def test_current_range_height_and_generation_rechecked(self):
        for change,values in (('x=?',(4593,)),('z=?',(33,)),('generation=generation+1',())):
            with self.subTest(change=change):
                self.sql('UPDATE encounters SET x=4240,z=0 WHERE wire_id=?',(self.target['wire_id'],))
                with self.running():
                    self.cast();mp=self.mp()
                    self.sql('UPDATE encounters SET '+change+' WHERE wire_id=?',(*values,self.target['wire_id']))
                    self.tick(.661);self.assertEqual((self.mp(),self.target_hp()),(mp,300))

    def test_range_boundary_and_distant_target_has_no_counter(self):
        for dx,z,accepted in ((384,32,True),(385,0,False),(96,33,False)):
            with self.subTest(dx=dx,z=z):
                self.sql('UPDATE characters SET mp=51')
                self.sql('UPDATE encounters SET x=?,z=?,hp=300 WHERE wire_id=?',(4208+dx,z,self.target['wire_id']))
                with self.running():
                    mp=self.mp();hp=self.state['character']['hp'];self.cast();self.tick(.661)
                    self.assertEqual(self.mp(),mp-28*accepted);self.assertEqual(self.state['projectiles'],0)
                    self.assertEqual(self.target_hp()<300,accepted);self.assertEqual(self.state['character']['hp'],hp)

    def test_movement_travel_drag_disconnect_cancel_unpaid_cast(self):
        for mode in ('move','travel','drag','disconnect'):
            with self.subTest(mode=mode):
                with self.running():
                    self.cast();mp=self.mp();xp=self.state['character']['knowledge_xp'][3]
                    if mode=='move':self.packet(struct.pack('<Iiii',0x239,4209,3696,0))
                    elif mode=='travel':
                        self.ok('travel',destination='K07',direction=0,kind='teleport',point=[4208,3696,0]);self.packet(READY)
                    elif mode=='drag':
                        c=self.state['character'];self.packet(pickup(next(i for i in c['items'] if i['definition_id']==803),c['object_id']))
                    if mode!='disconnect':self.tick(1)
                with self.running():
                    self.tick(1);self.assertEqual((self.mp(),self.target_hp()),(mp,300))
                    self.assertEqual(self.state['character']['knowledge_xp'][3],xp)

    def test_late_mana_change_refuses_and_retry_can_commit(self):
        with self.running():
            self.cast();self.sql('UPDATE characters SET mp=27');self.tick(.661)
            self.assertEqual((self.mp(),self.target_hp()),(27,300))
        self.sql('UPDATE characters SET mp=28')
        with self.running():
            self.launch();self.assertEqual(self.mp(),0);self.assertLess(self.target_hp(),300)

    def test_late_corpse_sql_failure_rolls_back_cost_growth_kill_and_retry(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.sql("CREATE TRIGGER fail_corpse BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();mp=self.mp();self.cast();self.now+=.661
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_corpse')
            self.tick(1);self.launch();self.assertEqual(self.mp(),mp-28)
            self.assertEqual(self.target_hp(),0);self.assertEqual(len(self.sql('SELECT * FROM kill_claims')),1)
            self.assertEqual(len(self.sql('SELECT * FROM corpses')),1)

    def test_kill_replay_reconnect_preserves_one_manual_loot(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            mp=self.mp();self.launch();saved=self.snapshot()
            self.tick(.5);self.cast();self.tick(.661)
            self.assertEqual(self.snapshot(),saved)
            self.assertEqual(self.sql('SELECT loot_state FROM kill_claims'),[('pending',)])
            self.assertEqual(len(self.sql('SELECT * FROM corpses')),1)
            self.assertEqual(self.sql('SELECT definition_id FROM items WHERE definition_id=135'),[])
        with self.running():
            self.assertEqual(self.mp(),mp-28);self.assertEqual(self.target_hp(),0)
            self.assertEqual(len(self.sql('SELECT * FROM kill_claims')),1)

    def test_native_growth_and_capped_mana_reply_equal_reconnected_character(self):
        self.sql('UPDATE encounters SET x=4496 WHERE wire_id=?',(self.target['wire_id'],))
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        def raw(character):
            result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=character,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
            return bytes.fromhex(json.loads(result.stdout)['ok'])
        for xp,grows in ((EXPERIENCE[32]-1,True),(EXPERIENCE[50],False)):
            with self.subTest(xp=xp):
                self.sql('UPDATE characters SET mp=51')
                self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(xp,))
                with self.running():
                    before=self.state['character'];out=self.launch();after=self.state['character']
                owner=before['object_id'];c,_=prepared(before,raw(before));events=[]
                # Apply exactly the server's numeric events after its hit event.
                for kind,field,length in ((0x59,3,10),(0x19,0x23,8),(0x19,0x24,8)):
                    marker=struct.pack('<IBB',owner,kind,field)
                    matches=[bytes.fromhex(f) for f in out['frames'] if marker.hex() in f]
                    if matches:
                        frame=matches[-1];offset=frame.index(marker);events.append(frame[offset:offset+length])
                c.dispatch(owner,events)
                self.assertEqual(c.write_actor(),raw(after))
                self.assertEqual(after['knowledge_xp'][3],xp+int(grows))

    def test_incoming_hit_interrupts_direct_spell_without_debit(self):
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        with self.running('--monster-ai','--projectile-control','--arrow-control'):
            mp=self.mp();self.cast();out=[self.tick(.1),self.tick(.4),self.tick(.6)]
            self.assertEqual((self.mp(),self.target_hp()),(mp,300))
            notice='피격으로 시전이 중단되었습니다.'.encode('cp949').hex()
            self.assertEqual(sum(notice in f for r in out for f in r['frames']),1)

    def test_all_seven_creatures_and_counter_rescue_keep_atomic_cost(self):
        for kind in (150,161,162,181,201,205,209):
            with self.subTest(kind=kind):
                self.sql('UPDATE encounters SET definition_id=?,hp=300 WHERE wire_id=?',(kind,self.target['wire_id']))
                self.sql('UPDATE characters SET mp=51,hp=1')
                with self.running():
                    xp=self.state['character']['knowledge_xp'][3];self.launch()
                    self.assertEqual(self.mp(),23);self.assertIn(300-self.target_hp(),range(30,41))
                    self.assertEqual(self.state['character']['knowledge_xp'][3],xp+1)
                    self.assertEqual(self.state['pending_map'],'K07');self.assertFalse(self.state['ready'])
                    self.packet(READY);self.assertEqual(self.state['character']['map'],'K07')
                    self.assertGreater(self.state['character']['hp'],1)

    def test_blocked_ground_and_moving_live_target_use_current_position(self):
        with self.running('--monster-ai','--projectile-control','--arrow-control'):
            self.packet(struct.pack('<Iiii',0x239,4176,3600,0));mp=self.mp()
            self.cast();self.tick(.661);self.assertEqual((self.mp(),self.target_hp()),(mp,300))
            self.packet(struct.pack('<Iiii',0x239,4208,3696,0));self.tick(.4);self.launch()
            self.packet(struct.pack('<Iiii',0x239,4112,3696,0));self.ok('heal')
            for _ in range(6):self.tick(.1)
            self.cast()
            for _ in range(6):self.tick(.1)
            out=self.tick(.061)
            live=next(e for e in self.state['targets'] if e['wire_id']==self.target['wire_id'])
            self.assertNotEqual(live['x'],self.target['x'])
            owner=self.state['character']['object_id'];prefix=struct.pack('<IBIII',owner,0x18,146,live['wire_id'],owner)
            frames=[bytes.fromhex(f) for f in out['frames'] if prefix.hex() in f]
            self.assertEqual(len(frames),1)
            self.assertEqual(struct.unpack_from('<3h',frames[0],frames[0].index(prefix)+len(prefix)),(live['x'],live['y'],live['z']))

if __name__=='__main__':unittest.main()
