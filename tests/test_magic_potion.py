"""Rust MP replenishment contracts using disposable saves; no game GUI.

193/stack 5 and native MP update are original evidence. Price 35 and recovery
56 are explicit local policies; Python is only used to seed legacy saves.
"""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
import struct
import subprocess
import tempfile
from pathlib import Path
import unittest

from arcane.character_store import CharacterStore
from arcane.world_protocol import batch
import test_fireball as fireball
import test_rust_store as rust_store
from test_rust_world import pickup, place

ROOT = Path(__file__).resolve().parents[1]


def use_item(wire_id, x=4208, y=3696):
    return (struct.pack('<IHHB', 0x231, x, y, 0) + b'\x19\x04O\x01\x05Y'
            + struct.pack('<I', wire_id) + b'\x19\0\x19')


class MagicPotionStoreTests(unittest.TestCase):
    run_store = rust_store.RustStoreTests.run_store
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot

    @classmethod
    def setUpClass(cls):
        cls.binary = ROOT/'arcane/rust/target/debug'/('arcane-server.exe' if os.name == 'nt' else 'arcane-server')
        if not cls.binary.is_file():
            raise unittest.SkipTest('Rust server must be built')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'potions.sqlite3'
        store = CharacterStore(self.path)
        c = store.claim_grant(store.create(0, '보급검사', rust_store.APPEARANCE)['id'])
        npcs = store.ensure_npcs(c['id'], 'K07') + store.ensure_npcs(c['id'], 'L12')
        self.npcs = {n['npc_key']: n for n in npcs}
        self.npc = self.npcs['K07/pharmacist']
        self.sql('UPDATE characters SET gold=1000,x=?,y=?', (self.npc['x'], self.npc['y']))
        self.character = self.get()

    def get(self):
        return self.run_store([dict(op='get', slot=0)])[0]['ok']

    def request(self, **changes):
        c = self.get()
        return dict(owner=c['id'], revision=c['revision'], request_key='magicbuy',
                    quantity=2, definition_id=193, target_wire_id=None, stock_wire_id=110000000,
                    npc_key=self.npc['npc_key'], npc_wire_id=self.npc['wire_id'], **changes)

    def buy(self, trade=None):
        return self.run_store([dict(op='buy', trade=trade or self.request())])[0]

    def consume(self, c, wire_id):
        return self.run_store([dict(op='potion', owner=c['id'], revision=c['revision'], wire_id=wire_id)])[0]

    def magic(self, c):
        return next(i for i in c['items'] if i['definition_id'] == 193)

    def test_separate_stacks_price_receipt_and_lost_reply_retry(self):
        trade = self.request(); c, effect, duplicate = self.buy(trade)['ok']
        mp = self.magic(c); hp = next(i for i in c['items'] if i['definition_id'] == 191)
        self.assertEqual((c['gold'], mp['quantity'], hp['quantity'], duplicate), (930, 2, 5, False))
        self.assertNotEqual(mp['wire_id'], hp['wire_id'])
        self.assertEqual(effect, dict(mp, kind='new'))
        receipt = self.run_store([dict(op='receipt', owner=c['id'], request_key=trade['request_key'])])[0]['ok']
        self.assertEqual((receipt['definition_id'], receipt['quantity'], receipt['unit_price'], receipt['gold_delta']), (193, 2, 35, -70))
        self.sql("UPDATE characters SET map='L12',x=1,y=1")
        before = self.snapshot()
        self.assertEqual(self.buy(trade)['ok'][1:], [None, True])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.sql('PRAGMA user_version'), [(7,)])
        self.assertEqual(self.sql('PRAGMA integrity_check'), [('ok',)])
        self.assertEqual(self.sql('PRAGMA foreign_key_check'), [])

    def test_jamie_and_legacy_health_default(self):
        self.sql('UPDATE items SET quantity=2 WHERE definition_id=191')
        hp = next(i for i in self.get()['items'] if i['definition_id'] == 191)
        legacy = dict(self.request(), target_wire_id=hp['wire_id']); legacy.pop('definition_id')
        c = self.buy(legacy)['ok'][0]
        self.assertEqual(c['gold'], 950)
        self.npc = self.npcs['L12/jamie']
        self.sql("UPDATE characters SET map='L12',x=?,y=?", (self.npc['x'], self.npc['y']))
        trade = dict(self.request(), request_key='jamiemagic', quantity=5)
        c = self.buy(trade)['ok'][0]
        self.assertEqual((c['gold'], self.magic(c)['quantity']), (775, 5))

    def test_quick_slot_refill_and_wrong_definition_target(self):
        c = self.buy()['ok'][0]; item = self.magic(c)
        c = self.run_store([dict(op='move', owner=c['id'], revision=c['revision'], wire_id=item['wire_id'],
                                source=[0, item['slot']], destination=[2, 20])])[0]['ok']
        hp = next(i for i in c['items'] if i['definition_id'] == 191)
        trade = dict(self.request(), request_key='refill', quantity=3, target_wire_id=hp['wire_id'])
        before = self.snapshot(); self.assertIn('error', self.buy(trade)); self.assertEqual(self.snapshot(), before)
        trade['target_wire_id'] = item['wire_id']
        c, effect, _ = self.buy(trade)['ok']
        self.assertEqual((c['gold'], self.magic(c)['quantity'], self.magic(c)['container']), (825, 5, 2))
        self.assertEqual(effect, dict(kind='refill', wire_id=item['wire_id'], before=2, after=5))
        trade.update(request_key='overflow', revision=c['revision'], quantity=1)
        before = self.snapshot(); self.assertIn('error', self.buy(trade)); self.assertEqual(self.snapshot(), before)

    def test_bad_purchase_identity_revision_funds_and_capacity_are_atomic(self):
        trade = self.request()
        for change in (dict(definition_id=192), dict(quantity=0), dict(quantity=6), dict(owner=999),
                       dict(revision=trade['revision']+1), dict(npc_wire_id=123),
                       dict(npc_key='K07/food', npc_wire_id=self.npcs['K07/food']['wire_id']),
                       dict(target_wire_id=next(i['wire_id'] for i in self.character['items'] if i['definition_id']==191))):
            with self.subTest(change=change):
                before = self.snapshot(); self.assertIn('error', self.buy(dict(trade, **change))); self.assertEqual(self.snapshot(), before)
        for sql in ('UPDATE characters SET gold=34', 'UPDATE characters SET gold=1000,x=1,y=1'):
            self.sql(sql); before = self.snapshot()
            self.assertIn('error', self.buy(dict(trade, quantity=1))); self.assertEqual(self.snapshot(), before)
        self.sql('UPDATE characters SET x=?,y=?', (self.npc['x'], self.npc['y']))
        for slot in range(2, 42):
            self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',
                     (111000000+slot, trade['owner'], slot))
        before = self.snapshot(); self.assertIn('error', self.buy(trade)); self.assertEqual(self.snapshot(), before)

    def test_late_receipt_failure_rolls_back_new_item_refill_gold_and_allocator(self):
        for refill in (False, True):
            with self.subTest(refill=refill):
                if refill:
                    c = self.buy()['ok'][0]; target = self.magic(c)['wire_id']
                else:
                    target = None
                trade = dict(self.request(), request_key='late', target_wire_id=target)
                self.sql("CREATE TRIGGER fail_receipt AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
                before = self.snapshot(); self.assertEqual(self.buy(trade), {'error': 'SQLite operation failed'})
                self.assertEqual(self.snapshot(), before)
                self.sql('DROP TRIGGER fail_receipt')

    def test_recovery_full_mp_no_use_and_last_item_removal(self):
        c = self.buy()['ok'][0]; item = self.magic(c)
        before = self.snapshot()
        self.assertEqual(self.consume(c, item['wire_id']), {'error': 'MP already full'})
        self.assertEqual(self.snapshot(), before)
        self.sql('UPDATE characters SET mp=0,hp=7')
        c, remaining = self.consume(self.get(), item['wire_id'])['ok']
        self.assertEqual((c['mp'], c['hp'], remaining), (min(56, c['max_mp']), 7, 1))
        self.sql('UPDATE characters SET mp=max(0,mp-1)')
        c, remaining = self.consume(self.get(), item['wire_id'])['ok']
        self.assertEqual((c['mp'], c['hp'], remaining), (c['max_mp'], 7, 0))
        self.assertFalse(any(i['wire_id'] == item['wire_id'] for i in c['items']))
        before = self.snapshot(); self.assertIn('error', self.consume(c, item['wire_id']))
        self.assertEqual(self.snapshot(), before)

    def test_recovery_56_and_late_revision_failure_roll_back_decrement_and_delete(self):
        c = self.buy()['ok'][0]; item = self.magic(c)
        self.sql('UPDATE base_stat_progress SET int_points=100')
        for quantity in (2, 1):
            with self.subTest(quantity=quantity):
                self.sql('UPDATE characters SET mp=0,hp=7')
                self.sql('UPDATE items SET quantity=? WHERE wire_id=?', (quantity, item['wire_id']))
                c = self.get(); self.assertGreater(c['max_mp'], 56)
                self.sql("CREATE TRIGGER fail_potion AFTER UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
                before = self.snapshot()
                self.assertEqual(self.consume(c, item['wire_id']), {'error': 'SQLite operation failed'})
                self.assertEqual(self.snapshot(), before)
                self.sql('DROP TRIGGER fail_potion')
                c, remaining = self.consume(c, item['wire_id'])['ok']
                self.assertEqual((c['mp'], c['hp'], remaining), (56, 7, quantity-1))

    def test_stale_or_foreign_consumption_is_rejected(self):
        c = self.buy()['ok'][0]; item = self.magic(c); self.sql('UPDATE characters SET mp=0')
        request = dict(op='potion', owner=c['id'], revision=c['revision'], wire_id=item['wire_id'])
        for change in (dict(owner=999), dict(revision=c['revision']+1), dict(wire_id=item['wire_id']+1)):
            before = self.snapshot(); self.assertIn('error', self.run_store([dict(request, **change)])[0]); self.assertEqual(self.snapshot(), before)

    def test_process_contention_and_retry_commit_once(self):
        def race(request):
            def once(_):
                result = subprocess.run([str(self.binary), 'check-store', '--save', str(self.path)],
                    input=json.dumps(request)+'\n', text=True, encoding='utf-8', capture_output=True,
                    timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode:
                    self.assertIn('save is already in use', result.stderr)
                    return {'busy': True}
                return json.loads(result.stdout.splitlines()[-1])
            with ThreadPoolExecutor(max_workers=6) as pool:
                return list(pool.map(once, range(6)))
        trade = self.request()
        results = race(dict(op='buy', trade=trade))
        self.assertTrue(all('ok' in result or 'busy' in result for result in results), results)
        self.assertEqual(sum('ok' in result and not result['ok'][2] for result in results), 1)
        self.assertEqual(self.buy(trade)['ok'][1:], [None, True])
        c = self.get(); item = self.magic(c)
        self.assertEqual((c['gold'], item['quantity']), (930, 2))
        self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'), [(1,)])
        self.sql('UPDATE characters SET mp=0')
        results = race(dict(op='potion', owner=c['id'], revision=c['revision'], wire_id=item['wire_id']))
        self.assertEqual(sum('ok' in result for result in results), 1)
        c = self.get(); self.assertEqual((c['mp'], self.magic(c)['quantity']), (c['max_mp'], 1))


class MagicPotionWorldTests(unittest.TestCase):
    # Reuse the existing isolated Rust-world fixture without inheriting its tests.
    setUp = fireball.FireballTests.setUp
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    running = fireball.FireballTests.running
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    cast = fireball.FireballTests.cast
    launch = fireball.FireballTests.launch

    @classmethod
    def setUpClass(cls):
        fireball.FireballTests.setUpClass.__func__(cls)

    def seed(self, quantity=2, container=0, slot=2):
        self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(110000000,?,193,?,?,?,0)',
                 (self.character['id'], quantity, container, slot))

    def magic(self):
        return next(i for i in self.state['character']['items'] if i['definition_id'] == 193)

    def test_native_use_response_order_clamp_and_reconnect(self):
        for container, slot in ((0, 2), (2, 20)):
            with self.subTest(container=container):
                self.seed(container=container, slot=slot); self.sql('UPDATE characters SET mp=0')
                with self.running():
                    c = self.state['character']; item = self.magic(); player = c['object_id']
                    result = self.packet(use_item(item['wire_id']))
                    event = lambda kind, body: struct.pack('<IB', player, kind) + body
                    events = [event(0x20, struct.pack('<5I', 0x7fffffff, 0x7fffffff, 193, 2, player)),
                              event(0x39, struct.pack('<II', item['wire_id'], 1)),
                              event(0x19, struct.pack('<Bh', 0x24, min(56, c['max_mp'])))]
                    self.assertEqual(result['frames'], [batch(player, events).hex()])
                    self.assertEqual(self.state['character']['hp'], c['hp'])
                    before = self.snapshot(); self.packet(use_item(item['wire_id'])); self.assertEqual(self.snapshot(), before)
                    self.assertIsNone(self.state['held_item'])
                self.sql('UPDATE characters SET mp=0')
                with self.running():
                    self.assertEqual((self.magic()['container'], self.magic()['slot']), (container, slot))
                    result = self.packet(use_item(item['wire_id']))
                    self.assertIn(event(0x22, struct.pack('<I', item['wire_id'])).hex(), ''.join(result['frames']))
                    self.assertFalse(any(i['definition_id']==193 for i in self.state['character']['items']))

    def test_gui_origin_byte_moves_whole_stacks_and_rejects_partial_pickup(self):
        self.seed(quantity=2)
        flags = ['--native-dialogue', '--native-shop', '--native-sell', '--native-potions']
        with self.running(flags):
            player = self.state['character']['object_id']
            for definition in (191, 193):
                item = next(i for i in self.state['character']['items'] if i['definition_id'] == definition)
                quantity = item['quantity']
                self.assertGreater(quantity, 1)
                before = self.snapshot()
                partial=bytearray(pickup(item, player))
                struct.pack_into('<I',partial,17,quantity-1)
                self.packet(bytes(partial))
                self.assertEqual(self.snapshot(), before)
                self.assertIsNone(self.state['held_item'])
                self.packet(pickup(item, player))
                self.packet(place(item, 2, 1, 1, operation=3))
                self.assertEqual(self.snapshot(),before)
                self.assertIsNone(self.state['held_item'])
                self.packet(pickup(item, player))
                wire = place(item, 2, 1, 1, operation=0)
                self.packet(wire)
                current = next(i for i in self.state['character']['items'] if i['wire_id'] == item['wire_id'])
                self.assertEqual((current['container'], current['slot'], current['quantity']), (2, 1, quantity))
                after = self.snapshot()
                self.packet(wire)
                self.assertEqual(self.snapshot(), after)
                self.packet(pickup(current, player))
                self.packet(place(current, 0, 0, 2, operation=2))
                restored = next(i for i in self.state['character']['items'] if i['wire_id'] == item['wire_id'])
                self.assertEqual((restored['container'], restored['quantity']), (0, quantity))
        with self.running(flags):
            for definition, quantity in ((191, 5), (193, 2)):
                rows = [i for i in self.state['character']['items'] if i['definition_id'] == definition]
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0]['container'], rows[0]['quantity']), (0, quantity))

    def test_hp_and_mp_can_share_inventory_and_held_use_only_cancels(self):
        self.seed(); self.sql('UPDATE characters SET mp=0')
        with self.running():
            item = self.magic(); c = self.state['character']; before = self.snapshot()
            self.packet(pickup(item, c['object_id'])); self.assertIsNotNone(self.state['held_item'])
            self.packet(use_item(item['wire_id']))
            self.assertIsNone(self.state['held_item']); self.assertEqual(self.snapshot(), before)
            self.packet(pickup(item, c['object_id'])); self.packet(place(item, 2, 20, 1))
            self.assertEqual((self.magic()['container'], self.magic()['slot']), (2, 20))
            self.packet(pickup(self.magic(), c['object_id'])); self.packet(place(self.magic(), 0, 41, 2))
            self.assertEqual((self.magic()['container'], self.magic()['slot']), (0, 2))
            self.packet(use_item(item['wire_id']))
            self.assertGreater(self.state['character']['mp'], 0)
            self.assertEqual(next(i for i in self.state['character']['items'] if i['definition_id']==191)['quantity'], 5)

    def test_mp_depletion_potion_and_fireball_again_without_heal(self):
        self.seed(quantity=1); self.sql('UPDATE characters SET mp=10')
        with self.running():
            self.launch(); self.tick(2); self.assertEqual(self.state['character']['mp'], 0)
            self.cast(); self.tick(1); self.assertIsNone(self.state['casting_target'])
            self.assertEqual(self.state['projectiles'], 0)
            self.packet(use_item(self.magic()['wire_id']))
            restored = self.state['character']['mp']; self.assertGreaterEqual(restored, 10)
            self.launch(); self.assertEqual(self.state['character']['mp'], restored-10)
            self.tick(2); self.assertEqual(self.state['character']['knowledge_xp'][3], 102)

    def test_consumption_sql_failure_preserves_world_and_item(self):
        self.seed(quantity=1); self.sql('UPDATE characters SET mp=0')
        with self.running():
            item = self.magic(); prior = self.state['character']
            self.sql("CREATE TRIGGER fail_potion AFTER UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            before = self.snapshot()
            self.assertEqual(self.request('packet', hex=use_item(item['wire_id']).hex())['error'], 'SQLite operation failed')
            self.assertEqual(self.snapshot(), before)
            self.ok('state'); self.assertEqual(self.state['character'], prior)
            self.sql('DROP TRIGGER fail_potion'); self.packet(use_item(item['wire_id']))
            self.assertGreater(self.state['character']['mp'], 0)


class MagicPotionNativeStockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = ROOT/'arcane/rust/target/debug'/('arcane-compat.exe' if os.name == 'nt' else 'arcane-compat')
        if not cls.binary.is_file() or not (ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').is_file():
            raise unittest.SkipTest('Rust diagnostic and preserved executable required')

    def test_two_product_bytes_match_original_writer_including_empty_slots(self):
        import sys
        sys.path.insert(0, str(ROOT/'inspection/shop-protocol-research'))
        from shop_refresh_probe import stock_wire_rows, OWNER, STOCK_ID, OTHER_ID
        cases = [(None, None), ((STOCK_ID, 2), (OTHER_ID, 5)),
                 ((STOCK_ID, 5), None), (None, (OTHER_ID, 3))]
        requests = [dict(op='potion_stock_body', npc=OWNER, health=hp, magic=mp) for hp, mp in cases]
        bad = [dict(requests[1], **change) for change in
               (dict(npc=0), dict(npc=0x7fffffff), dict(health=[OTHER_ID, 2]),
                dict(magic=[0, 2]), dict(magic=[0x7fffffff, 2]), dict(magic=[OTHER_ID, 0]),
                dict(magic=[OTHER_ID, 6]))]
        result = subprocess.run([str(self.binary)], input=''.join(json.dumps(r)+'\n' for r in requests+bad),
                                text=True, encoding='utf-8', capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(outputs), len(requests+bad))
        for (hp, mp), output in zip(cases, outputs):
            rows = [(slot, row[0], definition, row[1], 255)
                    for slot, definition, row in ((0, 191, hp), (1, 193, mp)) if row]
            self.assertEqual(output, dict(ok=stock_wire_rows(rows).hex()))
        self.assertTrue(all('error' in output for output in outputs[len(cases):]))

    def test_rust_control_contract_and_x86_reader(self):
        from test_client_potion_patch import PotionHarness, build_potion_runtime, HEALTH_ID, MAGIC_ID
        h = PotionHarness(build_potion_runtime())
        base = dict(op='potion_control', session=7, owner=h.player, revision=1, gold=750,
                    kind=1, epoch=1,
                    health_stock=HEALTH_ID, health_maximum=3, magic_stock=MAGIC_ID, magic_maximum=5)
        # Use the shared original fixture's exact NPC identity.
        from shop_refresh_probe import NPC
        base['npc'] = h.c.get(NPC+0x48)
        valid = [base, dict(base, health_maximum=0), dict(base, magic_maximum=0),
                 dict(base, kind=2, health_maximum=0, magic_maximum=0)]
        invalid = [dict(base, **change) for change in (
            dict(session=0), dict(owner=0x7fffffff), dict(revision=1<<63), dict(gold=1<<31),
            dict(kind=0), dict(kind=2), dict(epoch=0x7fffffff), dict(npc=0),
            dict(magic_stock=HEALTH_ID), dict(health_stock=0), dict(magic_stock=0x7fffffff),
            dict(health_maximum=6), dict(magic_maximum=6), dict(health_maximum=0, magic_maximum=0))]
        result = subprocess.run([str(self.binary)], input=''.join(json.dumps(r)+'\n' for r in valid+invalid),
            text=True, encoding='utf-8', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        for r, reply in zip(valid, replies):
            expected = h.record(kind=r['kind'], health=r['health_maximum'], magic=r['magic_maximum'])
            self.assertEqual(reply, {'ok': expected.hex()})
        self.assertTrue(all('error' in r for r in replies[len(valid):]))
        h.wallet(); h.open(); h.feed(bytes.fromhex(replies[0]['ok']), full_cleanup=True)
        self.assertEqual(h.phase(), 2)


class MagicPotionShopTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    launch = fireball.FireballTests.launch
    tick = fireball.FireballTests.tick

    def setUp(self):
        fireball.FireballTests.setUp(self)
        store = CharacterStore(self.path)
        npcs = store.ensure_npcs(self.character['id'], 'K07')
        self.npc = next(n for n in npcs if n['npc_key']=='K07/pharmacist')
        self.sql('UPDATE characters SET x=?,y=?,gold=500,mp=0', (self.npc['x'], self.npc['y']))
        self.sql('UPDATE items SET quantity=2 WHERE definition_id=191')

    def running(self):
        return fireball.FireballTests.running(self, ['--native-dialogue', '--native-shop',
            '--native-sell', '--native-potions', '--session', '7'])

    def cast(self):
        c = self.state['character']
        return self.packet(fireball.action(self.target['wire_id'], c['x'], c['y']))

    def offer(self, *, pending=False):
        from test_local_world import target_action
        from test_native_menu import body_request
        self.packet(target_action(2, self.npc['wire_id']))
        self.packet(body_request(self.state['native']['action_key']))
        if not pending:
            result = self.packet(struct.pack('<II', 0x32c, self.npc['wire_id']))
        else:
            result = None
        return self.state['shop'], result

    def purchase(self, q, *, definition=193, quantity=1, **changes):
        from test_native_shop import buy_wire
        stock = q['magic_offer']['stock_wire_id'] if definition==193 else q['stock_wire_id']
        args = dict(stock=stock, quantity=quantity, npc=q['npc_wire_id'], definition=definition)
        args.update(changes)
        return self.packet(buy_wire(**args))

    def ack(self):
        self.packet(struct.pack('<I', 0x383))

    def test_visible_menu_close_cancels_pending_and_open_purchase(self):
        from test_native_menu import body_request
        for pending,via_x in ((True,False),(False,False),(True,True),(False,True)):
            with self.subTest(pending=pending,via_x=via_x),self.running():
                q,reply=self.offer(pending=pending)
                before=self.state['character']
                request=body_request('닫기')
                if via_x:
                    from test_client_potion_patch import PotionHarness,build_potion_runtime
                    from test_trade_close_button import install_close_bridge,TradeCloseButtonTests
                    h=install_close_bridge(PotionHarness(build_potion_runtime()))
                    h.identity(before['object_id'],self.npc['wire_id'])
                    h.wallet(500,q['revision']);h.open()
                    if not pending:
                        for raw in reply['frames']:h.feed(bytes.fromhex(raw))
                    h.requests.clear();TradeCloseButtonTests().click(h,14)
                    self.assertEqual(h.requests,[request])
                    request=h.requests[0]
                closed=self.packet(request)
                if via_x:
                    # The SHOP close arrives before the native menu's close.
                    h.feed(bytes.fromhex(closed['frames'][0]))
                    self.assertEqual(h.phase(),0)
                self.assertEqual(self.state['shop']['state'],'CLOSED')
                self.assertEqual(self.state['native']['state'],'CLOSING')
                self.assertEqual(self.state['character'],before)
                self.assertEqual(self.sql('SELECT COUNT(*) FROM trade_receipts'),[(0,)])
                self.packet(body_request('닫기'))
                self.assertEqual(self.state['character'],before)
                self.ack();self.offer()
                self.assertEqual(self.state['shop']['state'],'ISSUED')

    def test_native_x86_buy_then_consume_and_fireball(self):
        from test_client_potion_patch import PotionHarness, build_potion_runtime
        # Test actor/target are moved together only inside this disposable DB.
        self.sql('UPDATE encounters SET x=?,y=? WHERE wire_id=?',
                 (self.npc['x']+80, self.npc['y'], self.target['wire_id']))
        with self.running():
            q, reply = self.offer()
            h = PotionHarness(build_potion_runtime())
            h.identity(self.state['character']['object_id'], self.npc['wire_id'])
            h.wallet(500, q['revision']); h.open()
            for raw in reply['frames']: h.feed(bytes.fromhex(raw))
            self.assertEqual(h.phase(), 2)
            from shop_refresh_probe import BAG
            for slot in (0, 1):
                pointer = h.c.get(BAG + slot * 4)
                self.assertEqual(h.c.uc.mem_read(pointer + 0x9e, 1), b'\xff')
            h.select_potion(1, 2); h.confirm_potion()
            self.assertEqual(struct.unpack_from('<I', h.requests[-1], 25)[0], 0xffffffff)
            reply = self.packet(h.requests[-1])
            self.assertEqual(self.state['character']['gold'], 430)
            self.assertEqual(self.state['shop']['state'], 'CLOSED')
            # This shop fixture has no native dialogue renderer. Its close and
            # cursor/stock frames execute here; menu release and item state are
            # verified by the world and dedicated native inventory tests.
            from arcane.arcane_protocol import FrameReader, frame
            responses = [frame(mark, body) for mark, body in FrameReader().feed(
                b''.join(bytes.fromhex(raw) for raw in reply['frames']))]
            self.assertGreaterEqual(len(responses), 4)
            for raw in responses[:2]: h.feed(raw)
            self.assertEqual(h.phase(), 0)
            before = self.snapshot(); self.packet(h.requests[-1]); self.assertEqual(self.snapshot(), before)
            self.ack()
            item = next(i for i in self.state['character']['items'] if i['definition_id']==193)
            self.assertEqual(item['quantity'], 2)
            self.assertEqual(item['color'], 0, 'wire palette does not dye the saved item')
            grant = struct.pack('<B6I', 0x21, 0x7fffffff, item['wire_id'], 193, 2,
                                self.state['character']['object_id'], 255)
            self.assertTrue(any(grant in bytes.fromhex(raw) for raw in reply['frames']))
            self.packet(use_item(item['wire_id'], self.npc['x'], self.npc['y']))
            restored = self.state['character']['mp']; self.assertGreaterEqual(restored, 10)
            self.launch(); self.tick(2)
            self.assertEqual(self.state['character']['mp'], restored-10)
            self.assertEqual(self.state['character']['knowledge_xp'][3], 101)
            self.assertEqual(self.sql('SELECT definition_id,quantity,unit_price FROM trade_receipts'), [(193,2,35)])
            self.assertEqual(self.sql('SELECT quantity FROM items WHERE definition_id=191'), [(2,)])

    def test_hp_and_mp_capacity_price_and_single_quote(self):
        with self.running():
            q, _ = self.offer()
            self.assertEqual((q['maximum'], q['magic_offer']['maximum']), (3, 5))
            self.assertNotEqual(q['stock_wire_id'], q['magic_offer']['stock_wire_id'])
            self.purchase(q, definition=191, quantity=3)
            self.assertEqual(self.state['character']['gold'], 425)
            before = self.snapshot(); self.purchase(q); self.assertEqual(self.snapshot(), before)
            self.ack(); new, _ = self.offer()
            self.assertEqual((new['maximum'], new['magic_offer']['maximum']), (0, 5))
            self.purchase(q)
            self.assertEqual(self.state['shop']['state'], 'ISSUED')
            self.purchase(new, quantity=5)
            self.assertEqual(self.state['character']['gold'], 250)
            self.ack(); full, _ = self.offer()
            self.assertEqual(full['state'], 'CLOSED')

    def test_jamie_uses_the_same_native_purchase_in_munt(self):
        store = CharacterStore(self.path)
        self.npc = next(n for n in store.ensure_npcs(self.character['id'], 'L12') if n['npc_key']=='L12/jamie')
        self.sql("UPDATE characters SET map='L12',x=?,y=?", (self.npc['x'],self.npc['y']))
        with self.running():
            q, _ = self.offer()
            self.assertEqual(q['npc_key'], 'L12/jamie')
            self.purchase(q, quantity=2)
            self.assertEqual(self.state['character']['gold'], 430)
            self.assertEqual(self.sql('SELECT npc_key,definition_id FROM trade_receipts'), [('L12/jamie',193)])

    def test_quick_magic_refill_and_no_gold_full_bag_or_full_stacks(self):
        self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(110000000,?,193,2,2,20,0)', (self.character['id'],))
        with self.running():
            q, _ = self.offer()
            self.assertEqual((q['magic_offer']['maximum'], q['magic_offer']['target_wire_id']), (3,110000000))
            self.purchase(q, quantity=3)
            self.assertEqual(self.sql('SELECT quantity,container,slot FROM items WHERE definition_id=193'), [(5,2,20)])
        self.sql('DELETE FROM items WHERE definition_id IN (191,193)')
        for slot in range(1,42):
            self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)', (111000000+slot,self.character['id'],slot))
        with self.running():
            q, _ = self.offer(); self.assertEqual(q['state'], 'CLOSED')
        self.sql('DELETE FROM items WHERE definition_id=135'); self.sql('UPDATE characters SET gold=34')
        with self.running():
            q, _ = self.offer()
            self.assertEqual((q['maximum'], q['magic_offer']['maximum']), (1,0))
            self.purchase(q, definition=191)
            self.ack(); q, _ = self.offer(); self.assertEqual(q['state'], 'CLOSED')

    def test_wrong_definition_zero_cap_and_identity_close_without_payment(self):
        with self.running():
            for changes in (dict(definition=191), dict(quantity=0), dict(quantity=6),
                            dict(color=1), dict(color=254), dict(color=255), dict(npc=123)):
                q, _ = self.offer()
                from test_native_shop import buy_wire
                args = dict(stock=q['magic_offer']['stock_wire_id'], definition=193, quantity=1, npc=q['npc_wire_id'])
                args.update(changes)
                before = self.snapshot(); self.packet(buy_wire(**args))
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.state['shop']['state'], 'CLOSED'); self.ack()
        self.sql('UPDATE items SET quantity=5 WHERE definition_id=191')
        with self.running():
            q, _ = self.offer(); before = self.snapshot()
            self.purchase(q, definition=191); self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.state['shop']['state'], 'CLOSED')

    def test_pending_cancel_timeout_and_revision_close_both_products(self):
        with self.running():
            q, _ = self.offer(pending=True)
            self.assertIsNone(q['stock_wire_id'])
            self.packet(struct.pack('<Iiii',0x239,self.npc['x']+8,self.npc['y'],0))
            self.assertEqual(self.state['shop']['state'], 'CLOSED')
            self.assertIsNotNone(self.state['shop']['magic_offer']['stock_wire_id'])
            self.ack(); self.offer(); self.tick(31)
            self.assertEqual(self.state['shop']['state'], 'CLOSED')

    def test_sql_failure_rolls_back_and_reconnect_gets_new_stock(self):
        with self.running():
            q, _ = self.offer(); before = self.snapshot()
            self.sql("CREATE TRIGGER fail_buy AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
            from test_native_shop import buy_wire
            raw = buy_wire(q['magic_offer']['stock_wire_id'], 2, q['npc_wire_id'], definition=193)
            self.assertEqual(self.request('packet', hex=raw.hex())['error'], 'SQLite operation failed')
            self.assertEqual(self.snapshot(), before)
            self.sql('DROP TRIGGER fail_buy')
        with self.running():
            new, _ = self.offer()
            self.assertNotEqual(q['magic_offer']['stock_wire_id'], new['magic_offer']['stock_wire_id'])
            self.packet(raw); self.assertEqual(self.state['shop']['state'], 'ISSUED')
            self.purchase(new, quantity=2); self.assertEqual(self.state['character']['gold'], 430)
