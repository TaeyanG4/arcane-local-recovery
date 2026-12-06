"""Rust projectile decisions and native PFX1 cancellation, disposable worlds."""
from contextlib import contextmanager
import struct
import unittest

import test_fireball as fireball
import test_monster_ai as monsters
from arcane.arcane_protocol import FrameReader
from test_client_projectile import ProjectileHarness


def controls(frames):
    records=[]
    for raw in frames:
        for marker,body in FrameReader().feed(bytes.fromhex(raw)):
            if marker==b'#' and body[:4]==b'PFX1':
                records.append(struct.unpack('<4sHBB6I',body))
    return records


class ProjectileControlTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=fireball.FireballTests.setUp
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    target_hp=fireball.FireballTests.target_hp
    pose=monsters.MonsterWorldTests.pose
    target_state=monsters.MonsterWorldTests.target_state
    fire=monsters.MonsterWorldTests.fire
    advance=monsters.MonsterWorldTests.advance
    brain=monsters.MonsterWorldTests.brain

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,('--monster-ai','--projectile-control','--session','7')):
            yield

    def launch(self):
        self.fire();return self.tick(.661)

    def test_arm_precedes_native_effect_and_expiry_cancels_once_without_refund(self):
        with self.running():
            mp=self.state['character']['mp'];out=self.launch()
            rec=controls(out['frames']);self.assertEqual(len(rec),1)
            self.assertEqual(rec[0],(b'PFX1',1,1,0,7,self.state['character']['object_id'],1,self.target['wire_id'],1040,0))
            bodies=[body for raw in out['frames'] for _,body in FrameReader().feed(bytes.fromhex(raw))]
            arm=next(i for i,b in enumerate(bodies) if b[:4]==b'PFX1')
            effect=next(i for i,b in enumerate(bodies) if struct.pack('<IBI',self.state['character']['object_id'],24,148) in b)
            self.assertLess(arm,effect)
            expired=self.tick(6.1)
            self.assertEqual([(r[2],r[6]) for r in controls(expired['frames'])],[(2,1)])
            self.assertEqual(self.state['character']['mp'],mp-10)
            self.assertFalse(controls(self.tick(.1)['frames']))
            self.assertEqual(self.target_hp(),40)

    def test_hit_retires_and_map_change_cancels_before_load_with_monotonic_tokens(self):
        with self.running():
            self.launch();frames=[]
            for _ in range(18):frames+=self.tick(.1)['frames']
            self.assertEqual([(r[2],r[6]) for r in controls(frames)],[(3,1)])
            self.assertLess(self.target_hp(),40)
            self.launch()
            changed=self.ok('command',text='travel L12')
            self.assertEqual([(r[2],r[6]) for r in controls(changed['frames'])],[(2,2)])
            self.assertEqual(changed['frames'][0][10:18],b'PFX1'.hex())
            self.assertEqual(self.state['projectiles'],0)

    def test_mp_failure_sends_no_arm_and_dead_target_cancels_other_flight(self):
        self.sql('CREATE TRIGGER fail_mana BEFORE UPDATE OF mp ON characters BEGIN SELECT RAISE(ABORT,"mp"); END')
        with self.running():
            before=self.snapshot();self.fire();self.now+=.7
            result=self.request('tick');self.assertIn('error',result)
            self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_mana')
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.launch();self.tick(.35);self.fire();self.tick(.661)
            self.assertEqual(self.state['projectiles'],2)
            frames=[]
            for _ in range(20):frames+=self.tick(.1)['frames']
            # Whichever flight commits the kill retires; a surviving old
            # flight cannot hit a dead generation and is canceled.
            self.assertEqual(self.target_hp(),0)
            self.assertEqual([(r[2],r[6]) for r in controls(frames)],[(3,1),(2,2)])
            self.assertEqual(self.state['projectiles'],0)

    def test_rust_launch_and_expiry_remove_the_actual_native_effect(self):
        with self.running():
            h=ProjectileHarness();c=h.c
            player=self.state['character'];target=self.target_state()
            h.player['object_id']=player['object_id'];c.put(h.owner+0x48,player['object_id'])
            c.put(0x533510,player['object_id']);c.call(0x4c2b00,0x58dd1c,[h.owner])
            h.animal['object_id']=target['wire_id'];c.put(h.target+0x48,target['wire_id'])
            c.put(h.target+4,target['x']);c.put(h.target+8,target['y'])
            c.call(0x4c2b00,0x58dd1c,[h.target])
            out=self.launch()
            for raw in out['frames']:
                wire=bytes.fromhex(raw)
                if controls([raw]) or struct.pack('<IBI',player['object_id'],24,148) in wire:
                    h.feed(wire)
            self.assertEqual(len(h.effects),1)
            pointer=h.effects[0];self.assertIn((1,target['wire_id'],pointer),h.slots())
            h.tick(2)
            for raw in self.tick(6.1)['frames']:
                if controls([raw]):h.feed(bytes.fromhex(raw))
            self.assertEqual(c.uc.mem_read(pointer+0x30,1),b'\1')
            h.tick(48)
            self.assertFalse([p for p in h.effects if c.uc.mem_read(p+0x22,1)==b'\x25'])
            self.assertEqual(h.closed,0)
