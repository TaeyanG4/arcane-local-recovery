"""Interrupted inventory/menu interactions must not survive a rescue map reload.

Artificial low-HP fixtures reproduce the GUI-discovered interruption in disposable
databases. These checks do not count as normal GUI quest completion.
"""
from contextlib import contextmanager
import struct
import unittest

import test_fireball as fireball
from test_local_world import target_action
from test_magic_potion import use_item
from test_native_menu import body_request, intent_request
from test_rust_world import READY, pickup


class RescueInteractionTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE characters SET hp=1,x=4304,y=3744')

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self, (
                '--monster-ai', '--native-dialogue', '--native-shop', '--native-sell', '--native-potions',
                '--deterministic-tokens')):
            yield

    def collapse(self):
        self.tick(.1)
        result = self.tick(.351)
        self.assertFalse(self.state['ready'])
        self.assertEqual(self.state['pending_map'], 'K07')
        self.assertEqual((self.state['character']['x'], self.state['character']['y']), (4208, 3696))
        return result

    def recover_and_drink(self):
        self.assertIsNone(self.state['held_item'])
        self.assertIsNone(self.state['open_corpse_id'])
        self.packet(READY)
        potion = next(i for i in self.state['character']['items'] if i['definition_id'] == 191)
        hp = self.state['character']['hp']
        self.packet(use_item(potion['wire_id']))
        current = next(i for i in self.state['character']['items'] if i['wire_id'] == potion['wire_id'])
        self.assertGreater(self.state['character']['hp'], hp)
        self.assertEqual(current['quantity'], potion['quantity'] - 1)

    def test_held_corpse_rescue_preserves_loot_and_first_potion_works(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?', (self.target['wire_id'],))
        with self.running():
            self.ok('attack', target=self.target['wire_id'])
            corpse = next(c for c in self.state['corpses'] if c['wire_id'] == self.target['wire_id'])
            loot = dict(wire_id=corpse['loot_wire_id'], definition_id=135, quantity=1)
            self.packet(struct.pack('<II', 0x32c, corpse['wire_id']))
            self.packet(pickup(loot, corpse['wire_id']))
            self.assertEqual(self.state['held_item']['corpse_id'], corpse['wire_id'])
            before = self.sql('SELECT * FROM kill_claims')
            self.collapse()
            self.assertEqual(self.sql('SELECT * FROM kill_claims'), before)
            self.assertEqual(self.sql('SELECT count(*) FROM items WHERE wire_id=?', (loot['wire_id'],)), [(0,)])
            self.recover_and_drink()
        with self.running():
            self.assertIsNone(self.state['held_item'])
            self.assertEqual(self.sql('SELECT * FROM kill_claims'), before)
            current = next(c for c in self.state['corpses'] if c['wire_id'] == corpse['wire_id'])
            self.assertEqual(current['loot_wire_id'], loot['wire_id'])

    def test_held_bag_item_rescue_keeps_slot_and_quantity(self):
        with self.running():
            item = next(i for i in self.state['character']['items'] if i['definition_id'] == 803)
            self.packet(pickup(item, self.state['character']['object_id']))
            self.assertIsNotNone(self.state['held_item'])
            before = self.sql('SELECT * FROM items ORDER BY wire_id')
            self.collapse()
            self.assertEqual(self.sql('SELECT * FROM items ORDER BY wire_id'), before)
            self.recover_and_drink()

    def test_open_quest_menu_rescue_discards_old_intent_and_allows_new_dialogue(self):
        # A hostile actor can interrupt a dialogue; move only this test's rat
        # to the safe entry area to make that timing deterministic.
        self.sql('UPDATE characters SET x=4208,y=3696')
        self.sql("UPDATE encounters SET x=4208,y=3744 WHERE definition_id=209")
        with self.running():
            npc = self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/instructor'")[0][0]
            self.packet(target_action(2, npc))
            self.packet(body_request(self.state['native']['action_key']))
            old = intent_request(self.state['native']['intent']['token'])
            self.collapse()
            self.assertIsNone(self.state['native'])
            self.assertIsNone(self.state['interaction'])
            self.packet(READY)
            before = self.snapshot()
            self.packet(old)
            self.assertEqual(self.snapshot(), before)
            self.packet(target_action(2, npc))
            self.assertEqual(self.state['native']['state'], 'OPEN')


class PassiveRecoveryMenuTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE characters SET hp=50,battle_mode=0,x=4208,y=3696')

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self, (
                '--native-dialogue', '--native-shop', '--native-sell',
                '--native-potions', '--deterministic-tokens')):
            yield

    def open_npc(self, key):
        npc = self.sql('SELECT wire_id FROM npc_instances WHERE npc_key=?', (key,))[0][0]
        self.packet(target_action(2, npc))
        self.assertEqual(self.state['native']['state'], 'OPEN')
        return npc

    def test_passive_heal_waits_for_quest_commit_without_invalidating_token(self):
        with self.running():
            self.open_npc('K07/instructor')
            revision = self.state['character']['revision']
            self.tick(10.01)
            self.assertEqual(self.state['native']['state'], 'OPEN')
            self.assertEqual((self.state['character']['hp'], self.state['character']['revision']), (50, revision))
            self.packet(body_request(self.state['native']['action_key']))
            request = intent_request(self.state['native']['intent']['token'])
            self.packet(request)
            self.assertEqual(self.sql('SELECT state FROM quest_progress')[0][0], 'active')
            before = self.snapshot()
            self.packet(request)
            self.assertEqual(self.snapshot(), before)
            self.tick(.01)
            self.assertEqual(self.state['character']['hp'], 55)
            self.tick(.01)
            self.assertEqual(self.state['character']['hp'], 55)

    def test_expiry_still_closes_menu_and_resumes_only_one_heal(self):
        with self.running():
            self.open_npc('K07/instructor')
            self.packet(body_request(self.state['native']['action_key']))
            old = intent_request(self.state['native']['intent']['token'])
            self.tick(40)
            self.assertEqual(self.state['native']['state'], 'CLOSING')
            self.assertEqual(self.state['character']['hp'], 55)
            before = self.snapshot()
            self.packet(old)
            self.assertEqual(self.snapshot(), before)

    def test_passive_heal_waits_for_shop_purchase(self):
        from test_native_shop import buy_wire
        self.sql('UPDATE characters SET gold=500,x=2683,y=4701')
        with self.running():
            npc = self.open_npc('K07/pharmacist')
            self.packet(body_request('포션 구입'))
            self.packet(struct.pack('<II', 0x32c, npc))
            quote = self.state['shop']
            self.tick(10.01)
            self.assertEqual(self.state['native']['state'], 'OPEN')
            self.assertEqual(self.state['shop'], quote)
            self.assertEqual(self.state['character']['hp'], 50)
            stock = quote['magic_offer']
            request = buy_wire(stock['stock_wire_id'], 2, npc, definition=193)
            self.packet(request)
            self.assertEqual(self.state['character']['gold'], 430)
            self.assertEqual(next(i['quantity'] for i in self.state['character']['items'] if i['definition_id'] == 193), 2)
            before = self.snapshot()
            self.packet(request)
            self.assertEqual(self.snapshot(), before)
            self.tick(.01)
            self.assertEqual(self.state['character']['hp'], 55)


if __name__ == '__main__':
    unittest.main()
