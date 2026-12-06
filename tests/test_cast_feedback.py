"""Version 1.0.0: unpaid cast interruption feedback through real Rust combat."""
from contextlib import contextmanager
import struct
import unittest

import test_fireball as fireball
import test_arrows as arrows

NOTICE = '피격으로 시전이 중단되었습니다. 거리를 벌린 뒤 다시 사용하세요.'


def notices(out):
    return sum(NOTICE.encode('cp949').hex() in frame for frame in out['frames'])


class CastFeedbackTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp = fireball.FireballTests.setUp
    sql = fireball.FireballTests.sql
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    cast = fireball.FireballTests.cast

    @contextmanager
    def running(self):
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        self.rat = self.sql('SELECT wire_id FROM encounters WHERE definition_id=209')[0][0]
        with fireball.FireballTests.running(self, ('--monster-ai', '--projectile-control')):
            yield

    def next_strike(self, *, cast=True):
        for _ in range(80):
            brain = self.state['monsters'][str(self.rat)]
            if brain['mode'] == 'windup':
                break
            self.tick(.05)
        else:
            self.fail('Rat did not prepare a hit')
        remaining = brain['deadline'] - self.now + .001
        self.assertGreater(remaining, 0)
        self.assertLess(remaining, .66)
        if cast:
            self.cast()
            self.assertIsNotNone(self.state['casting_target'])
        return self.tick(remaining)

    def test_actual_hits_cancel_free_cast_and_throttle_only_feedback(self):
        with self.running():
            mp = self.state['character']['mp']
            xp = self.state['character']['knowledge_xp']
            seen = []
            for _ in range(4):
                hp = self.state['character']['hp']
                out = self.next_strike()
                seen.append(notices(out))
                self.assertLess(self.state['character']['hp'], hp)
                self.assertIsNone(self.state['casting_target'])
                self.assertEqual(self.state['projectiles'], 0)
                self.assertEqual(self.state['character']['mp'], mp)
                self.assertEqual(self.state['character']['knowledge_xp'], xp)
            self.assertEqual(seen, [1, 0, 0, 1])
            self.assertEqual(notices(self.next_strike(cast=False)), 0)

    def test_fatal_hit_does_not_add_interruption_message(self):
        self.sql('UPDATE characters SET hp=1')
        with self.running():
            out = self.next_strike()
            self.assertIsNone(self.state['casting_target'])
            self.assertEqual(notices(out), 0)

    def test_movement_cancellation_does_not_claim_incoming_hit(self):
        with fireball.FireballTests.running(self):
            mp = self.state['character']['mp']
            self.cast()
            out = self.packet(struct.pack('<Iiii', 0x239, 4209, 3696, 0))
            self.assertEqual(notices(out), 0)
            self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['character']['mp'], mp)


class ArrowCastFeedbackTests(unittest.TestCase):
    setUpClass = classmethod(arrows.ArrowWorldTests.setUpClass.__func__)
    setUp = arrows.ArrowWorldTests.setUp
    sql = arrows.ArrowWorldTests.sql
    ok = arrows.ArrowWorldTests.ok
    packet = arrows.ArrowWorldTests.packet
    tick = arrows.ArrowWorldTests.tick
    brain = arrows.ArrowWorldTests.brain
    target_state = arrows.ArrowWorldTests.target_state
    running = arrows.ArrowWorldTests.running
    launch = arrows.ArrowWorldTests.launch

    def test_arrow_impact_interrupts_cast_without_charging_mp(self):
        with self.running():
            mp = self.state['character']['mp']
            self.launch()
            self.packet(fireball.action(self.target['wire_id']))
            self.assertIsNotNone(self.state['casting_target'])
            total = sum(notices(self.tick(.066)) for _ in range(9))
            self.assertEqual(total, 1)
            self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['character']['mp'], mp)
            self.assertEqual(self.state['projectiles'], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
