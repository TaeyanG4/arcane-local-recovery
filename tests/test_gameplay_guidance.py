"""Version 1.0.0: visible guidance and quiet combat over real Rust world frames."""
import struct
import unittest

from arcane.arcane_protocol import ArchiveReader, FrameReader
import test_fireball as fireball
import test_creature_vitals as vitals
from test_rust_world import READY


def messages(reply):
    found = []
    reader = FrameReader()
    for value in reply['frames']:
        for marker, body in reader.feed(bytes.fromhex(value)):
            if (marker == b'#' and len(body) > 15 and
                    struct.unpack_from('<I', body)[0] == 0x1203 and
                    struct.unpack_from('<H', body, 8)[0] == 1 and body[14] == 0x3c):
                found.append(ArchiveReader(body[15:]).cstring().decode('cp949'))
    return found


class GameplayGuidanceTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def setUp(self):
        vitals.CreatureVitalsTests.setUp(self)
        self.replies = []

    def ok(self, op, **args):
        reply = fireball.FireballTests.ok(self, op, **args)
        self.replies.append(reply)
        return reply

    def running(self, modern=True):
        return fireball.FireballTests.running(self,
            ('--monster-ai', '--projectile-control', '--arrow-control') if modern else ())

    def test_entry_and_travel_guide_actual_services_without_developer_commands(self):
        with self.running():
            intro = ' '.join(messages(self.replies[0]))
            self.assertIn('수련 조교', intro)
            self.assertIn('왼쪽 클릭', intro)
            self.assertNotIn('!talk', intro)
            for destination, expected in [('L12', '제이미'), ('M07', '야흐야'),
                                          ('I09', '떠돌이 약장수'), ('OLD', '전투 모드'),
                                          ('A14', '지도')]:
                with self.subTest(destination=destination):
                    self.ok('command', text='travel '+destination)
                    text = ' '.join(messages(self.packet(READY)))
                    self.assertIn(expected, text)
                    for absent in ('수련 조교', '!talk', 'exits', '위치 저장 완료'):
                        self.assertNotIn(absent, text)
                    self.assertEqual(self.state['character']['map'], destination)
            self.ok('command', text='tp 2256 5552')
            self.assertIn('tp back', ' '.join(messages(self.packet(READY))))

    def test_hits_keep_damage_events_and_two_kills_show_loot_hint_only_once(self):
        self.sql('UPDATE characters SET x=?,y=?,battle_mode=1',
                 (self.target['x'], self.target['y']))
        self.sql('UPDATE encounters SET x=?,y=? WHERE definition_id=205',
                 (self.target['x'], self.target['y']))
        targets = self.sql('SELECT wire_id FROM encounters WHERE definition_id=205 ORDER BY wire_id')
        observed = []
        with self.running():
            before = self.state['character']['kills']
            for (target,) in targets:
                for _ in range(20):
                    prior = self.sql('SELECT hp FROM encounters WHERE wire_id=?', (target,))[0][0]
                    self.now += 1.0
                    result = self.ok('attack', target=target)
                    after = self.sql('SELECT hp FROM encounters WHERE wire_id=?', (target,))[0][0]
                    self.assertLess(after, prior)
                    self.assertTrue(any((struct.pack('<IB', target, 0x0b)).hex() in frame
                                        for frame in result['frames']))
                    text = messages(result)
                    self.assertFalse(any('상대 생명력' in line for line in text))
                    if after:
                        self.assertEqual(text, [])
                    observed.extend(text)
                    if not after:
                        break
                self.assertEqual(after, 0)
            self.assertEqual(self.state['character']['kills'], before+2)
            self.assertEqual(len(self.sql('SELECT * FROM corpses')), 2)
            self.assertEqual(sum('처치.' in line for line in observed), 2)
            self.assertEqual(sum('평화 모드' in line for line in observed), 1)
            self.assertTrue(any('시체를 왼쪽 클릭' in line for line in observed))

    def test_legacy_comparison_text_and_hit_feedback_remain_unchanged(self):
        self.sql('UPDATE characters SET x=?,y=?,battle_mode=1',
                 (self.target['x'], self.target['y']))
        with self.running(False):
            self.assertIn('!talk 조교', ' '.join(messages(self.replies[0])))
            hit = self.ok('attack', target=self.target['wire_id'])
            self.assertIn('상대 생명력', ' '.join(messages(hit)))
