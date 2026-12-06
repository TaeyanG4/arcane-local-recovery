"""James loot sale: native selection, Rust transactions and disposable saves."""
import struct
import unittest

from arcane.arcane_protocol import FrameReader, frame
from arcane.world_protocol import event
from test_local_world import target_action
from test_native_menu import body_request
from test_native_sell import sell_wire
from test_rust_world import READY, pickup
import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_magic_potion as potions
import test_client_loot_shop as native
from native_codec import OBJ

FLAGS = (*campaign.FLAGS, '--native-dialogue', '--native-shop', '--native-sell',
         '--native-potions', '--loot-shop', '--session', '7')


class LootEconomyTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    store = campaign.CampaignWorldTests.store
    choose = campaign.CampaignWorldTests.choose
    corpse = campaign.CampaignWorldTests.corpse
    take = campaign.CampaignWorldTests.take
    ack = potions.MagicPotionShopTests.ack
    purchase = potions.MagicPotionShopTests.purchase

    def setUp(self):
        campaign.CampaignWorldTests.setUp(self)
        rows = self.store(dict(op='npcs', owner=1, map='K07'))[0]['ok']
        self.npcs = {r['npc_key']: r for r in rows}
        self.npc = self.npcs['K07/general_store']
        self.sql('UPDATE characters SET x=?,y=?,gold=100', (self.npc['x'], self.npc['y']))
        for slot, definition in ((2, 2031), (3, 2054)):
            self.sql('INSERT INTO items VALUES(?,?,?,1,0,?,0,?)',
                     (100000198+slot, 1, definition, slot, f'loot-sale:{slot}'))

    def running(self, enabled=True):
        return fireball.FireballTests.running(self, FLAGS if enabled else FLAGS[:-3]+('--session', '7'))

    def offer(self, pending=False):
        self.packet(target_action(2, self.npc['wire_id']))
        self.assertEqual(self.state['native']['action_key'], '전리품 판매')
        reply = self.packet(body_request('전리품 판매'))
        self.assertTrue(any(b'DoSell();' in bytes.fromhex(r) for r in reply['frames']))
        if pending:
            return self.state['shop'], reply
        reply = self.packet(struct.pack('<II', 0x32c, self.npc['wire_id']))
        return self.state['shop'], reply

    def request_sale(self, quote, definition=2031, **changes):
        item = next(i for i in self.state['character']['items'] if i['definition_id']==definition)
        args = dict(item=item['wire_id'], epoch=quote['epoch'], npc=self.npc['wire_id'],
                    definition=definition)
        args.update(changes)
        return sell_wire(**args)

    def test_original_selection_to_atomic_sale_cleanup_and_replay(self):
        with self.running():
            for definition, price in ((2031,7), (2054,25)):
                q, reply = self.offer()
                item = next(i for i in self.state['character']['items'] if i['definition_id']==definition)
                h = native.LootHarness(definition)
                h.c.put(h.loot+0x48, item['wire_id'])
                h.c.call(0x4c2b00, 0x58dd1c, [h.loot])
                h.identity(self.state['character']['object_id'], self.npc['wire_id'])
                h.c.call(0x4c2b00, 0x58dd1c, [OBJ])
                gold = self.state['character']['gold']
                h.wallet(gold, q['revision']); h.open_sale()
                for raw in reply['frames']: h.feed(bytes.fromhex(raw))
                h.select(); h.confirm(); request = h.requests[-1]
                self.assertEqual(request, self.request_sale(q, definition))
                reply = self.packet(request)
                self.assertEqual(self.state['character']['gold'], gold+price)
                responses = [frame(m,b) for m,b in FrameReader().feed(b''.join(bytes.fromhex(r) for r in reply['frames']))]
                for raw in responses[:3]: h.feed(raw)
                self.assertEqual(h.phase(), 0)
                self.assertEqual(h.c.get(h.player_bag+8), 0)
                self.assertEqual(h.c.get(native.buy.STATE_VA+native.buy.GOLD), gold+price)
                before = self.snapshot(); self.packet(request); self.assertEqual(self.snapshot(), before)
                self.ack()
        self.assertEqual(self.sql('SELECT definition_id,unit_price,gold_delta FROM trade_receipts ORDER BY rowid'),
                         [(2031,7,7),(2054,25,25)])
        with self.running():
            self.assertEqual(self.state['character']['gold'],132)
            self.assertFalse(any(i['definition_id'] in (2031,2054) for i in self.state['character']['items']))

    def test_cancel_reopen_stale_and_forged_definition_preserve_inventory(self):
        with self.running():
            before = self.snapshot(); q, _ = self.offer()
            cancel = self.request_sale(q, flag=2)
            reply = self.packet(cancel); self.assertEqual(self.snapshot(), before)
            wire = b''.join(bytes.fromhex(r) for r in reply['frames'])
            self.assertIn(event(self.state['character']['object_id'],0x39,struct.pack('<II',100000200,1)),wire)
            self.ack(); new, _ = self.offer()
            self.packet(cancel); self.assertEqual(self.state['shop']['state'],'ISSUED')
            raw = self.request_sale(new, item=100000201)  # blood ID claiming bone
            self.packet(raw); self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['shop']['state'],'CLOSED')

    def test_visible_menu_close_cancels_pending_and_selected_sale(self):
        for pending,via_x in ((True,False),(False,False),(True,True),(False,True)):
            with self.subTest(pending=pending,via_x=via_x),self.running():
                before=self.snapshot();q,reply=self.offer(pending=pending)
                h=native.LootHarness()
                h.identity(self.state['character']['object_id'],self.npc['wire_id'])
                h.wallet(100,q['revision']);h.open_sale()
                if not pending:
                    for raw in reply['frames']:h.feed(bytes.fromhex(raw))
                    h.select()
                stale=self.request_sale(q)
                request=body_request('닫기')
                if via_x:
                    from test_trade_close_button import install_close_bridge,TradeCloseButtonTests
                    install_close_bridge(h);h.requests.clear()
                    TradeCloseButtonTests().click(h,18)
                    self.assertEqual(h.requests,[request])
                    request=h.requests[0]
                reply=self.packet(request)
                self.assertEqual(self.state['shop']['state'],'CLOSED')
                self.assertEqual(self.state['native']['state'],'CLOSING')
                self.assertEqual(self.snapshot(),before)
                responses=list(FrameReader().feed(b''.join(bytes.fromhex(r) for r in reply['frames'])))
                for marker,body in responses[:3]:h.feed(frame(marker,body))
                self.assertEqual(h.phase(),0)
                self.assertEqual(h.c.get(h.player_bag+8),h.loot)
                self.assertEqual(bytes(h.c.uc.mem_read(h.loot+0x9c,2)),b'\x01\0')
                for off in (0x12e8,0x12f0,0x1800):self.assertEqual(h.c.get(h.ui+off),0)
                self.packet(stale);self.packet(body_request('닫기'))
                self.assertEqual(self.snapshot(),before)
                self.ack();self.offer()
                self.assertEqual(self.state['shop']['state'],'ISSUED')

    def test_wrong_npc_quantity_expiry_and_held_item_do_not_sell(self):
        with self.running():
            for changes in (dict(npc=self.npcs['K07/food']['wire_id']), dict(quantity=2)):
                q, _ = self.offer(); before=self.snapshot()
                self.packet(self.request_sale(q, **changes)); self.assertEqual(self.snapshot(),before); self.ack()
            q, _ = self.offer(); before=self.snapshot()
            self.tick(31); self.packet(self.request_sale(q)); self.assertEqual(self.snapshot(),before)
            self.ack()
            item=next(i for i in self.state['character']['items'] if i['definition_id']==2031)
            self.packet(pickup(item,self.state['character']['object_id']))
            self.packet(target_action(2,self.npc['wire_id']))
            self.assertIsNone(self.state['native']); self.assertEqual(self.snapshot(),before)

    def test_store_rejects_identity_and_rolls_back_late_receipt_failure(self):
        c=self.store(dict(op='get',slot=0))[0]['ok']
        trade=dict(owner=1,revision=c['revision'],request_key='bonesale',npc_key=self.npc['npc_key'],
                   wire_id=100000200,expected_quantity=1,expected_definition=2031,
                   npc_wire_id=self.npc['wire_id'],native_slot=2)
        for change in (dict(expected_definition=2054),dict(native_slot=3),dict(expected_quantity=2),
                       dict(revision=c['revision']+1),dict(npc_wire_id=99),dict(owner=99)):
            before=self.snapshot()
            self.assertIn('error',self.store(dict(op='sell',trade=dict(trade,**change)))[0])
            self.assertEqual(self.snapshot(),before)
        self.sql('CREATE TRIGGER reject_loot_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,"receipt"); END')
        before=self.snapshot();self.assertIn('error',self.store(dict(op='sell',trade=trade))[0]);self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER reject_loot_receipt')
        c,sold,duplicate=self.store(dict(op='sell',trade=trade))[0]['ok']
        self.assertEqual((c['gold'],sold['definition_id'],duplicate),(107,2031,False))
        before=self.snapshot();self.assertEqual(self.store(dict(op='sell',trade=trade))[0]['ok'][1:],[None,True]);self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.sql('PRAGMA integrity_check'),[('ok',)])

    def test_gold_cap_and_native_sql_failure_leave_saved_loot_unchanged(self):
        self.sql('UPDATE characters SET gold=2147483647')
        with self.running():
            q,_=self.offer();before=self.snapshot();self.packet(self.request_sale(q));self.assertEqual(self.snapshot(),before)
        self.sql('UPDATE characters SET gold=100')
        with self.running():
            q,_=self.offer()
            self.sql('CREATE TRIGGER reject_loot_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,"receipt"); END')
            before=self.snapshot();self.assertIn('error',self.request('packet',hex=self.request_sale(q).hex()));self.assertEqual(self.snapshot(),before)

    def test_old_runtime_retains_guidance_and_chat_sale_is_feature_gated(self):
        with self.running(enabled=False):
            self.packet(target_action(2,self.npc['wire_id']))
            self.assertEqual(self.state['native']['action_key'],'잡화상 안내')
        with self.running():
            self.ok('command',text='talk james');self.ok('command',text='sell bone')
            quote=self.state['interaction']['quote'];self.assertEqual(quote['wire_id'],100000200)
            self.ok('command',text='sell '+quote['token'])
            self.assertEqual(self.state['character']['gold'],107)

    def test_dungeon_kill_manual_loot_home_james_sale_then_potion(self):
        self.sql('DELETE FROM items WHERE definition_id IN (2031,2054)')
        self.sql('UPDATE items SET quantity=4 WHERE definition_id=191')
        self.choose(161,1)
        with self.running():
            self.ok('attack',target=self.target['wire_id']);wire=self.take(2031)
            self.ok('command',text='home');self.packet(READY)
            self.ok('command',text=f"tp {self.npc['x']} {self.npc['y']} 0");self.packet(READY)
            q,_=self.offer();self.packet(self.request_sale(q,item=wire));self.ack()
            self.assertEqual(self.state['character']['gold'],107)
            self.npc=self.npcs['K07/pharmacist']
            self.ok('command',text=f"tp {self.npc['x']} {self.npc['y']} 0");self.packet(READY)
            q,_=potions.MagicPotionShopTests.offer(self)
            self.purchase(q,definition=191);self.ack()
            q,_=potions.MagicPotionShopTests.offer(self)
            self.purchase(q,definition=193)
            self.assertEqual(self.state['character']['gold'],47)
            self.assertEqual(self.sql('SELECT definition_id,unit_price FROM trade_receipts ORDER BY rowid'),[(2031,7),(191,25),(193,35)])


if __name__=='__main__':unittest.main()
