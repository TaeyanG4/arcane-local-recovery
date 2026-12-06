"""Rust fixed-aim archer combat with disposable saves and original effects."""
from contextlib import contextmanager
import struct
import unittest

from arcane.arcane_protocol import FrameReader
import test_fireball as fireball
import test_monster_ai as monsters
import test_client_arrow as native
from test_rust_world import READY


def controls(frames):
    return [struct.unpack('<4sHBB7I', body) for raw in frames
            for marker, body in FrameReader().feed(bytes.fromhex(raw))
            if marker == b'#' and body[:4] == b'PFX2']


class ArrowWorldTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    pose = monsters.MonsterWorldTests.pose
    target_state = monsters.MonsterWorldTests.target_state
    brain = monsters.MonsterWorldTests.brain

    def setUp(self):
        fireball.FireballTests.setUp(self)
        # Synthetic placement only; this does not claim a historical K07 archer.
        self.sql('UPDATE encounters SET definition_id=162,x=4400,y=3696 WHERE wire_id=?', (self.target['wire_id'],))

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self, ('--monster-ai', '--projectile-control', '--arrow-control', '--session', '7')):
            yield

    def launch(self):
        self.tick(0)
        self.assertEqual(self.brain()['mode'], 'windup')
        before = self.state['character']['hp']
        self.tick(.349)
        self.assertEqual(self.state['arrows'], 0)
        out = self.tick(.002)
        self.assertEqual(self.state['arrows'], 1)
        self.assertEqual(self.state['character']['hp'], before)
        self.assertEqual(len(controls(out['frames'])), 1)
        return out

    def arrive(self):
        frames = []
        for _ in range(9): frames.extend(self.tick(.066)['frames'])
        return frames

    def test_ai_launch_wire_impact_and_no_melee_damage_at_a_distance(self):
        with self.running():
            before = self.state['character']['hp']; out = self.launch()
            player = self.state['character']; source = self.target_state()
            self.assertEqual(controls(out['frames']), [(b'PFX2', 2, 1, 0, 7, player['object_id'], 1,
                                                      source['wire_id'], player['object_id'], 28, 0)])
            effect = struct.pack('<IBIII6h5I', source['wire_id'], 24, 1, player['object_id'], source['wire_id'],
                                 4208, 3696, 0, 4400, 3696, 0, 0, 28, 0, 0, 0)
            self.assertTrue(any(effect.hex() in f for f in out['frames'][1:]))
            for _ in range(8): self.tick(.066)
            self.assertEqual(self.state['character']['hp'], before)
            impact = self.tick(.066)
            self.assertEqual(self.state['character']['hp'], before-6)
            self.assertEqual([(r[2],r[6]) for r in controls(impact['frames'])], [(3,1)])
            self.assertEqual(self.state['arrows'], 0)
            snapshot = self.snapshot(); self.tick(.01); self.assertEqual(self.snapshot(), snapshot)

    def test_sidestep_dodges_and_next_shot_aims_at_new_position(self):
        with self.running():
            before = self.state['character']['hp']; self.launch(); self.pose(4208, 3824)
            frames = self.arrive()
            self.assertEqual(self.state['character']['hp'], before)
            self.assertEqual([(r[2],r[6]) for r in controls(frames)], [(3,1)])
            frames = []
            for _ in range(20): frames.extend(self.tick(.1)['frames'])
            self.assertIn((1,2), [(r[2],r[6]) for r in controls(frames)])
            self.assertLess(self.state['character']['hp'], before)

    def test_hit_radius_and_height_boundary(self):
        for dx, z, damage in ((24,0,6), (25,0,0), (0,32,6), (0,33,0)):
            self.sql('UPDATE characters SET x=4208,y=3696,z=0,hp=60')
            with self.running():
                self.launch(); self.pose(4208+dx, 3696, z); self.arrive()
                self.assertEqual(self.state['character']['hp'], 60-damage, (dx,z))

    def test_two_archers_have_distinct_shots_and_both_hits_commit(self):
        self.sql("UPDATE encounters SET definition_id=162,x=4400,y=3760 WHERE spawn_key='K07/fowl/02'")
        with self.running():
            hp = self.state['character']['hp']
            self.tick(0); launched = self.tick(.351)
            records = controls(launched['frames'])
            self.assertEqual([r[6] for r in records], [1,2])
            self.assertEqual(len({r[7] for r in records}), 2)
            self.assertEqual(self.state['arrows'], 2)
            frames = []
            for _ in range(10): frames.extend(self.tick(.066)['frames'])
            self.assertEqual(self.state['character']['hp'], hp-12)
            self.assertEqual([(r[2],r[6]) for r in controls(frames)], [(3,1),(3,2)])
            self.assertEqual(self.state['arrows'], 0)

    def test_map_change_and_disconnect_discard_flight_without_replay(self):
        with self.running():
            before = self.state['character']['hp']; self.launch()
            out = self.ok('command', text='travel L12')
            self.assertEqual([(r[2],r[6]) for r in controls(out['frames'])], [(2,1)])
            self.assertEqual(out['frames'][0][10:18], b'PFX2'.hex())
            self.assertEqual(self.state['arrows'], 0); self.packet(READY)
            self.tick(.7); self.assertEqual(self.state['character']['hp'], before)
        self.sql("UPDATE characters SET map='K07',x=4208,y=3696")
        with self.running(): self.launch()
        with self.running():
            self.assertEqual(self.state['arrows'], 0)
            self.assertEqual(self.state['character']['hp'], before)

    def test_lethal_hit_rescues_and_failed_save_never_replays_impact(self):
        self.sql('UPDATE characters SET hp=6')
        with self.running():
            self.launch(); self.arrive()
            self.assertIsNotNone(self.state['pending_map']); self.assertEqual(self.state['arrows'], 0)
            self.assertGreater(self.state['character']['hp'], 6)
            self.packet(READY); self.tick(.1)
        self.sql('UPDATE characters SET hp=60')
        self.sql('CREATE TRIGGER reject_arrow BEFORE UPDATE OF hp ON characters BEGIN SELECT RAISE(ABORT,"hp"); END')
        with self.running():
            self.launch()
            for _ in range(8): self.tick(.066)
            before = self.snapshot(); self.now += .066
            self.assertIn('error', self.request('tick'))
            self.assertEqual(self.snapshot(), before)
            self.tick(.01); self.assertEqual(self.state['arrows'], 0)
            self.assertEqual(self.snapshot(), before)

    def test_shooter_kill_and_long_stall_cancel(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?', (self.target['wire_id'],))
        with self.running():
            self.launch(); self.pose(4352, 3696)
            self.ok('attack', target=self.target['wire_id'])
            out = self.tick(.01)
            self.assertEqual([(r[2],r[6]) for r in controls(out['frames'])], [(2,1)])
            self.assertEqual(self.state['arrows'], 0)
        self.sql("UPDATE encounters SET hp=40,state='alive',respawn_due_epoch_ms=NULL WHERE wire_id=?", (self.target['wire_id'],))
        self.sql('UPDATE characters SET x=4208,y=3696')
        with self.running():
            before = self.state['character']['hp']; self.launch(); out = self.tick(6.1)
            self.assertIn((2,1), [(r[2],r[6]) for r in controls(out['frames'])])
            self.assertEqual(self.state['character']['hp'], before)

    def test_rust_shot_creates_native_arrow_and_dodge_keeps_fixed_endpoint(self):
        with self.running():
            h = native.ArrowHarness(); c = h.c
            player = self.state['character']; source = self.target_state()
            for pointer, object_id in ((h.owner, player['object_id']), (h.target, source['wire_id'])):
                c.put(pointer+0x48, object_id); c.call(0x4c2b00, 0x58dd1c, [pointer])
            h.player['object_id'] = player['object_id']; h.animal['object_id'] = source['wire_id']
            c.put(0x533510, player['object_id']); c.put(h.target+4, 4400)
            out = self.launch()
            for raw in out['frames']:
                if controls([raw]) or struct.pack('<IBI', source['wire_id'], 24, 1).hex() in raw:
                    h.feed(bytes.fromhex(raw))
            self.assertEqual(len(h.effects), 1)
            pointer = h.effects[0]; self.assertIn(h.binding(1,pointer), h.slots())
            self.pose(4208,3824); c.put(h.owner+8,3824)
            for raw in self.arrive():
                if controls([raw]): h.feed(bytes.fromhex(raw))
            h.tick(24)
            self.assertEqual(struct.unpack('<3i',c.uc.mem_read(pointer+4,12)), (4208,3696,0))
            self.assertTrue(h.removed(pointer)); self.assertEqual(h.closed, 0)
