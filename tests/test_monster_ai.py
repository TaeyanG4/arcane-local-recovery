"""Actual-position monster combat in disposable Rust worlds; no game GUI."""
from contextlib import contextmanager
import struct
import unittest

import test_fireball as fireball
from test_fireball import action
from test_rust_world import READY


class MonsterWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=fireball.FireballTests.setUp
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    target_hp=fireball.FireballTests.target_hp

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,('--monster-ai',)):
            yield

    def pose(self,x,y,z=0):
        return self.packet(struct.pack('<Iiii',0x239,x,y,z))

    def target_state(self,wire=None):
        wire=self.target['wire_id'] if wire is None else wire
        return next(e for e in self.state['targets'] if e['wire_id']==wire)

    def brain(self,wire=None):
        return self.state['monsters'][str(self.target['wire_id'] if wire is None else wire)]

    def advance(self,seconds):
        for _ in range(round(seconds*10)):self.tick(.1)

    def fire(self):
        c=self.state['character'];self.packet(action(self.target['wire_id'],c['x'],c['y']))

    def movements(self,frames):
        from arcane.arcane_protocol import FrameReader
        from arcane.world_protocol import parse_action
        for wire in frames:
            for marker,body in FrameReader().feed(bytes.fromhex(wire)):
                if marker==b'#' and body[:4]==struct.pack('<I',0x1203) and body[8:10]==b'\x01\0':
                    event=body[10:]
                    if len(event)>5 and event[4]==0x14:
                        yield struct.unpack_from('<I',event)[0],parse_action(struct.pack('<I',0x231)+event[5:])

    def test_two_chasers_choose_separated_routes_and_both_reach_combat(self):
        second=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/02'")[0][0]
        self.sql('UPDATE encounters SET x=4368,y=3696 WHERE wire_id=?',(second,))
        with self.running():
            self.pose(4272,3696);self.ok('attack',target=self.target['wire_id'])
            self.tick(.76);self.pose(4336,3696);self.ok('attack',target=second)
            self.pose(4208,3696)
            attacks=set();paths=[]
            for _ in range(95):
                out=self.tick(.1)
                live=[self.target_state(wire) for wire in (self.target['wire_id'],second)]
                distance=sum((live[0][axis]-live[1][axis])**2 for axis in ('x','y'))
                self.assertGreaterEqual(distance,32**2,live)
                for wire in (self.target['wire_id'],second):
                    if self.brain(wire)['mode']=='windup':attacks.add(wire)
                paths.extend(self.movements(out['frames']))
            self.assertEqual(attacks,{self.target['wire_id'],second})
            self.assertTrue(any(p['path'] and any(y!=3696 for x,y in p['path']) for wire,p in paths if wire==second))
            self.assertEqual(self.sql('SELECT x,y FROM encounters WHERE wire_id=?',(second,)),[(4368,3696)])

    def test_player_enters_reserved_path_stop_then_escape_does_not_push_owner(self):
        with self.running():
            self.fire();self.advance(2.7)
            live=self.target_state();self.assertTrue(self.brain()['route'])
            owner=(live['x']-16,live['y'])
            self.pose(*owner)
            prior=(live['x']-owner[0])**2+(live['y']-owner[1])**2
            frames=[]
            for _ in range(25):
                frames+=self.tick(.1)['frames'];live=self.target_state()
                distance=(live['x']-owner[0])**2+(live['y']-owner[1])**2
                self.assertGreaterEqual(distance,min(prior,32**2))
                prior=distance
                self.assertEqual((self.state['character']['x'],self.state['character']['y']),owner)
            self.assertGreaterEqual(prior,32**2)
            self.assertTrue(any(not p['path'] for wire,p in self.movements(frames) if wire==self.target['wire_id']))
            self.assertEqual(self.sql('SELECT x,y FROM characters'),[owner])

    def test_native_consumes_crowd_detour_without_crossing_stationary_body(self):
        from test_monster_movement import prepared,prepare_movement_field
        second=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/02'")[0][0]
        # The first fowl must pass the second's stationary body to reach us.
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE wire_id=?',(second,))
        with self.running():
            self.pose(4368,3696);self.ok('attack',target=self.target['wire_id']);self.pose(4144,3696)
            frames=[]
            for _ in range(10):frames+=self.tick(.1)['frames']
            move=next(p for wire,p in self.movements(frames) if wire==self.target['wire_id'] and p['path'])
            self.assertTrue(any(y!=3696 for x,y in move['path']))
            c,player,animal,owner,target=prepared(205)
            c.put(target+4,move['x']);c.put(target+8,move['y']);animal.update(x=move['x'],y=move['y'])
            prepare_movement_field(c,animal,owner,target)
            from test_monster_movement import RemoteMovementTests
            event=bytes.fromhex(RemoteMovementTests().encode(animal,move['path'])['ok'])
            c.capture_transport();c.dispatch(player['object_id'],[event]);c.reading=False
            for _ in range(300):
                c.call(0x484b00,target,[0])
                x,y,z=struct.unpack('<3i',c.uc.mem_read(target+4,12))
                # Original integer animation may round by one pixel. The
                # server reserves 32px; this checks the actual native path.
                self.assertGreaterEqual((x-4256)**2+(y-3696)**2,31**2,(x,y))
            self.assertEqual((x,y),tuple(move['path'][-1]))
            self.assertEqual(c.get(target+0x3ca0),0)

    def test_occupied_home_separates_once_waits_then_returns_when_clear(self):
        self.sql('UPDATE characters SET x=4304,y=3696')
        with self.running():
            points=[]
            for _ in range(70):
                self.tick(.1);r=self.target_state();points.append((r['x'],r['y']))
            self.assertNotEqual(points[-1],(4304,3696))
            self.assertGreaterEqual((points[-1][0]-4304)**2+(points[-1][1]-3696)**2,32**2)
            self.assertEqual(len(set(points[-20:])),1,points[-20:])
            self.assertEqual(self.brain()['mode'],'return')
            self.pose(3900,3696);self.advance(4)
            r=self.target_state();self.assertEqual((r['x'],r['y']),(4304,3696))
            self.assertEqual(self.brain()['mode'],'idle')

    def test_incoming_hit_does_not_extend_own_melee_cooldown(self):
        second=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/02'")[0][0]
        self.sql('UPDATE encounters SET x=4368,y=3696 WHERE wire_id=?',(second,))
        with self.running():
            self.pose(4272,3696);self.ok('attack',target=self.target['wire_id'])
            hp=self.state['character']['hp'];self.tick(.4);self.tick(.36)
            self.assertEqual(self.state['character']['hp'],hp-3)
            self.pose(4336,3696);self.ok('attack',target=second)
            injured=self.target_state(second)['hp'];self.assertLess(injured,40)
            self.ok('attack',target=second)
            self.assertEqual(self.target_state(second)['hp'],injured)
            self.tick(.4);self.tick(.36);self.ok('attack',target=second)
            self.assertLess(self.target_state(second)['hp'],injured)

    def test_neutral_idle_then_ranged_hit_chase_and_native_path(self):
        with self.running():
            self.advance(1)
            self.assertEqual(self.brain()['mode'],'idle')
            self.assertEqual(self.target_state()['x'],4304)
            hp=self.state['character']['hp'];self.fire();self.advance(1.8)
            self.assertLess(self.target_hp(),40)
            self.assertEqual(self.state['character']['hp'],hp)  # No instant counterdamage.
            frames=[]
            for _ in range(15):frames+=self.tick(.1)['frames']
            self.assertLess(self.target_state()['x'],4304)
            self.assertTrue(any((struct.pack('<IB',self.target['wire_id'],0x14)).hex() in f for f in frames))
            self.assertEqual(self.sql('SELECT x,y FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[(4304,3696)])

    def test_rat_detects_player_without_hit_and_windup_can_be_evaded(self):
        with self.running():
            rat=next(e for e in self.state['targets'] if e['definition_id']==209)
            self.pose(4304,3744);self.tick(.1)
            self.assertEqual(self.brain(rat['wire_id'])['mode'],'windup')
            hp=self.state['character']['hp'];self.tick(.34)
            self.assertEqual(self.state['character']['hp'],hp)
            self.pose(4064,3696);self.tick(.02)
            self.assertEqual(self.state['character']['hp'],hp)
            self.assertEqual(self.brain(rat['wire_id'])['mode'],'recover')

    def test_strike_applies_once_at_deadline_and_sql_failure_does_not_replay(self):
        with self.running():
            rat=next(e for e in self.state['targets'] if e['definition_id']==209)
            self.pose(4304,3744);self.tick(.1)
            before=self.state['character']['hp'];self.tick(.351)
            self.assertEqual(self.state['character']['hp'],before-3)
            snapshot=self.snapshot();self.tick(0);self.assertEqual(self.snapshot(),snapshot)
            self.tick(.91);self.assertEqual(self.brain(rat['wire_id'])['mode'],'windup')
            self.sql("CREATE TRIGGER fail_hit AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();hp_before=self.state['character']['hp'];self.now+=.351
            failed=self.request('tick');self.assertIn('error',failed)
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_hit');self.tick(0)
            self.assertEqual(self.state['character']['hp'],hp_before)

    def test_chase_leash_returns_home_and_reconnect_preserves_damage(self):
        with self.running():
            self.fire();self.advance(3)
            self.assertNotEqual(self.target_state()['x'],4304)
            damaged=self.target_hp()
            self.pose(3600,3696);self.advance(5)
            self.assertEqual(self.brain()['mode'],'idle')
            self.assertEqual((self.target_state()['x'],self.target_state()['y']),(4304,3696))
        with self.running():
            self.assertEqual(self.target_hp(),damaged)
            self.assertEqual(self.brain()['mode'],'idle')
            self.assertEqual(self.target_state()['x'],4304)

    def test_actual_death_position_corpse_and_respawn_home_are_separate(self):
        with self.running():
            self.fire();self.advance(2.6)
            live=self.target_state();self.assertLess(live['x'],4304)
            self.pose(live['x']-32,live['y'])
            for _ in range(8):
                if not any(e['wire_id']==self.target['wire_id'] for e in self.state['targets']):break
                self.ok('attack',target=self.target['wire_id']);self.tick(.76)
            self.assertFalse(any(e['wire_id']==self.target['wire_id'] for e in self.state['targets']))
            corpse=next(c for c in self.state['corpses'] if c['wire_id']==self.target['wire_id'])
            self.assertLess(corpse['x'],4304)
            self.assertEqual(self.sql('SELECT x,y FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[(4304,3696)])
            self.pose(3900,3696);self.advance(8.1)
            born=next(e for e in self.state['targets'] if e['spawn_key']==self.target['spawn_key'])
            self.assertNotEqual(born['wire_id'],self.target['wire_id'])
            self.assertEqual((born['x'],born['y'],born['hp']),(4304,3696,40))
            self.assertTrue(any(c['wire_id']==self.target['wire_id'] for c in self.state['corpses']))

    def test_map_transition_and_rescue_clear_old_movement_and_attacks(self):
        with self.running():
            self.fire();self.advance(3)
            self.ok('travel',destination='L12',kind='entry',local=True,direction=0)
            before=self.snapshot();self.tick(10)
            self.assertEqual(self.snapshot(),before)
            self.packet(READY);self.assertEqual(self.state['character']['map'],'L12')
            self.assertTrue(all(e['map']=='L12' for e in self.state['targets']))
            self.ok('travel',destination='K07',kind='entry',local=True,direction=0);self.packet(READY)
            self.assertEqual(self.target_state()['x'],4304)
        self.sql('UPDATE characters SET hp=1,x=4304,y=3744')
        with self.running():
            self.tick(.1);self.tick(.351)
            self.assertFalse(self.state['ready'])
            self.assertEqual((self.state['character']['map'],self.state['character']['x'],self.state['character']['y']),('K07',4208,3696))
            self.packet(READY);snapshot=self.snapshot();self.tick(.5)
            self.assertEqual(self.snapshot(),snapshot)

    def test_l12_home_placement_survives_movement_disconnect_and_reentry(self):
        with self.running():
            self.ok('travel',destination='L12',kind='entry',local=True,direction=0);self.packet(READY)
            self.target=next(e for e in self.state['targets'] if e['definition_id']==205)
            self.pose(4624,3136);self.fire();self.advance(3.5)
            live=self.target_state();self.assertLess(live['x'],4752)
            damaged=self.target_hp()
            self.assertEqual(self.sql("SELECT x,y FROM encounters WHERE spawn_key='L12/fowl/01'"),[(4752,3136)])
        with self.running():
            self.assertEqual(self.state['character']['map'],'L12')
            self.assertEqual(self.target_state()['x'],4752)
            self.assertEqual(self.target_hp(),damaged)

    def test_homing_hits_moving_target_and_melee_uses_current_position(self):
        with self.running():
            self.fire();self.advance(2.5)
            self.pose(4144,3696);self.fire()
            start=self.target_state()['x'];hp=self.target_hp();self.advance(2.2)
            self.assertLess(self.target_state()['x'],start)
            self.assertLess(self.target_hp(),hp)
            live=self.target_state();self.pose(live['x']-32,live['y'])
            self.tick(.8);before=self.state['character']['hp'];hp=self.target_hp()
            self.ok('attack',target=self.target['wire_id'])
            self.assertLess(self.target_hp(),hp)
            self.assertEqual(self.state['character']['hp'],before)

    def test_blocked_ground_and_height_refuse_cast_without_mp_and_huge_tick_is_bounded(self):
        with self.running():
            self.pose(4176,3600)  # A blocked cell in the fixed K07 navigation evidence.
            mp=self.state['character']['mp'];self.fire();self.advance(1)
            self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['character']['mp'],mp)
            self.pose(4208,3696,64);self.fire();self.advance(1)
            self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['character']['mp'],mp)
            self.pose(4208,3696);self.fire();self.advance(2)
            before=self.target_state()['x'];hp=self.state['character']['hp']
            self.tick(60)
            self.assertLessEqual(abs(self.target_state()['x']-before),8)
            self.assertEqual(self.state['character']['hp'],hp)

    def test_homing_debit_survives_expiry_disconnect_and_target_generation_change(self):
        with self.running():
            self.fire();self.advance(.7)
            self.assertEqual(self.state['projectiles'],1)
            charged=self.state['character']['mp'];hp=self.target_hp()
            self.tick(6.1)
            self.assertEqual(self.state['projectiles'],0)
            self.assertEqual(self.target_hp(),hp)
            self.assertEqual(self.state['character']['mp'],charged)
            self.fire();self.advance(.7)
            self.assertEqual(self.state['projectiles'],1)
        with self.running():
            self.assertEqual(self.state['projectiles'],0)
            self.assertEqual(self.state['character']['mp'],charged-10)
            self.fire();self.advance(.7)
            before=self.snapshot()
            self.sql('UPDATE encounters SET generation=generation+1,revision=revision+1 WHERE wire_id=?',(self.target['wire_id'],))
            # The diagnostic keeps an intentionally stale population. Storage
            # still refuses the old generation and cannot grant damage/XP.
            found=False
            for _ in range(15):
                self.now+=.1;result=self.request('tick')
                if 'error' in result:found=True;break
            self.assertTrue(found)
            self.assertEqual(self.target_hp(),hp)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=3')[0][0],100)

    def test_server_path_drives_original_creature_and_ends_at_same_goal(self):
        from arcane.arcane_protocol import FrameReader
        from arcane.world_protocol import parse_action
        from test_monster_movement import prepared,prepare_movement_field
        with self.running():
            self.fire();frames=[]
            for _ in range(30):frames+=self.tick(.1)['frames']
            movements=[]
            for wire in frames:
                for marker,body in FrameReader().feed(bytes.fromhex(wire)):
                    if marker==b'#' and body[:4]==struct.pack('<I',0x1203) and body[8:10]==b'\x01\0':
                        event=body[10:]
                        if event[:5]==struct.pack('<IB',self.target['wire_id'],0x14):movements.append(event)
            self.assertTrue(movements)
            event=movements[0];parsed=parse_action(struct.pack('<I',0x231)+event[5:])
            self.assertTrue(parsed['path'])
            c,player,animal,owner,target=prepared(205)
            c.put(target+4,parsed['x']);c.put(target+8,parsed['y'])
            animal.update(x=parsed['x'],y=parsed['y'])
            prepare_movement_field(c,animal,owner,target)
            c.capture_transport()
            # Only replace fixture object identity; retain all production
            # action bytes/coordinates and execute the native dispatcher.
            c.dispatch(player['object_id'],[struct.pack('<I',animal['object_id'])+event[4:]])
            c.reading=False
            for _ in range(120):c.call(0x484b00,target,[0])
            self.assertEqual(struct.unpack('<3i',c.uc.mem_read(target+4,12)),(*parsed['path'][-1],0))
            self.assertEqual(c.get(target+0x3ca0),0)

    def test_kill_sql_failure_keeps_live_target_home_loot_and_growth_atomic(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.pose(4272,3696)
            self.sql("CREATE TRIGGER fail_corpse AFTER INSERT ON corpses BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();failed=self.request('attack',target=self.target['wire_id'])
            self.assertIn('error',failed);self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_corpse')
            self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.sql('SELECT count(*) FROM corpses')[0][0],1)

    def test_monster_hit_interrupts_unpaid_windup(self):
        with self.running():
            self.pose(4304,3744);self.tick(.1);self.fire()
            self.assertEqual(self.state['casting_target'],self.target['wire_id'])
            mp=self.state['character']['mp'];self.tick(.351)
            self.assertIsNone(self.state['casting_target'])
            self.tick(.4)
            self.assertEqual(self.state['projectiles'],0)
            self.assertEqual(self.state['character']['mp'],mp)

if __name__=='__main__':unittest.main()
