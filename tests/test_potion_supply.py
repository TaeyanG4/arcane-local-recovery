"""Version 1.0.0: additional potion stacks in guarded modern trading.
Disposable stores and original inventory code; legacy quotes stay single-stack.
"""
import json,struct,unittest
import test_fireball as fireball
import test_magic_potion as potion
import test_higher_potions as higher
import test_mana_recovery as recovery
import test_native_protocol as protocol
from test_rust_world import READY
from test_local_world import target_action
from test_native_menu import body_request
from test_native_shop import buy_wire
from arcane.arcane_protocol import frame
from probe_skill_integration import prepared

PRICES={191:25,193:35,**{d:s[1] for d,s in higher.POTIONS.items()}}

class PotionStackNativeTests(unittest.TestCase):
    setUpClass=higher.HigherPotionNativeTests.__dict__['setUpClass']
    rust=higher.HigherPotionNativeTests.rust
    def test_ten_potion_types_native_second_stack_live_add_and_full_reload(self):
        for definition in PRICES:
            with self.subTest(definition=definition):
                ch=protocol.NativeProtocolTests().character()
                first=dict(wire_id=110000001,definition_id=definition,quantity=5,container=0,slot=0,color=0)
                second=dict(first,wire_id=110000002,slot=1)
                ch['items']=[first]
                raw=bytes.fromhex(self.rust([dict(op='player',character=ch,preview=False)])[0])
                codec,_=prepared(ch,raw)
                event=bytes.fromhex(self.rust([dict(op='live_item_add',player=ch['object_id'],item=second)])[0])
                codec.dispatch(ch['object_id'],[event]);ch['items'].append(second)
                final=bytes.fromhex(self.rust([dict(op='player',character=ch,preview=False)])[0])
                self.assertEqual(codec.write_actor(),final)
                fresh,_=prepared(ch,final);self.assertEqual(fresh.write_actor(),final)

class PotionStackStoreTests(unittest.TestCase):
    setUpClass=potion.MagicPotionStoreTests.__dict__['setUpClass']
    setUp=potion.MagicPotionStoreTests.setUp
    sql=potion.MagicPotionStoreTests.sql
    snapshot=potion.MagicPotionStoreTests.snapshot
    run_store=potion.MagicPotionStoreTests.run_store
    get=potion.MagicPotionStoreTests.get
    request=potion.MagicPotionStoreTests.request
    def buy(self,trade):return self.run_store([dict(op='buy_potion_stacks',trade=trade)])[0]
    def test_ten_types_preserve_full_stacks_create_new_and_replay_once(self):
        self.sql('UPDATE characters SET gold=10000')
        for definition,price in PRICES.items():
            with self.subTest(definition=definition):
                if definition!=191:
                    seeded=self.buy(dict(self.request(),definition_id=definition,quantity=5,request_key='first'+str(definition)))
                    self.assertIn('ok',seeded,seeded)
                before=self.get();old=[i for i in before['items'] if i['definition_id']==definition]
                request=dict(self.request(),definition_id=definition,quantity=5,request_key='next'+str(definition))
                result=self.buy(request);self.assertIn('ok',result,result)
                c,effect,duplicate=result['ok'];self.assertFalse(duplicate)
                self.assertEqual(c['gold'],before['gold']-price*5)
                stacks=[i for i in c['items'] if i['definition_id']==definition]
                self.assertEqual([i['quantity'] for i in stacks],[5,5])
                self.assertTrue(all(i in stacks for i in old))
                self.assertEqual(effect['kind'],'new')
                self.assertNotIn(effect['wire_id'],[i['wire_id'] for i in old])
                snapshot=self.snapshot();self.assertTrue(self.buy(request)['ok'][2])
                self.assertEqual(self.snapshot(),snapshot)
    def test_partial_precedence_stale_target_and_legacy_policy(self):
        self.sql('INSERT INTO items VALUES(110000090,1,193,2,2,20,0,NULL)')
        request=dict(self.request(),quantity=3,target_wire_id=None)
        before=self.snapshot();self.assertIn('error',self.buy(request));self.assertEqual(self.snapshot(),before)
        request['target_wire_id']=110000090
        self.assertIn('ok',self.buy(request))
        request=dict(self.request(),quantity=2,request_key='second',target_wire_id=None)
        before=self.snapshot()
        legacy=self.run_store([dict(op='buy',trade=request)])[0]
        self.assertIn('error',legacy);self.assertEqual(self.snapshot(),before)
        c,_,_=self.buy(request)['ok']
        self.assertEqual(sorted((i['container'],i['quantity']) for i in c['items'] if i['definition_id']==193),[(0,2),(2,5)])
    def test_full_bag_and_receipt_failure_leave_money_items_allocator_unchanged(self):
        request=dict(self.request(),definition_id=191,quantity=5,request_key='newhp')
        self.sql("CREATE TRIGGER fail_multi AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'multi'); END")
        before=self.snapshot();self.assertIn('error',self.buy(request));self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_multi')
        occupied={r[0] for r in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-occupied:
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)',(111000000+slot,slot))
        before=self.snapshot();self.assertIn('error',self.buy(request));self.assertEqual(self.snapshot(),before)

class PotionStackWorldTests(unittest.TestCase):
    setUpClass=potion.MagicPotionShopTests.__dict__['setUpClass']
    setUp=potion.MagicPotionShopTests.setUp
    sql=potion.MagicPotionShopTests.sql
    snapshot=potion.MagicPotionShopTests.snapshot
    ok=potion.MagicPotionShopTests.ok
    packet=potion.MagicPotionShopTests.packet
    tick=potion.MagicPotionShopTests.tick
    offer=potion.MagicPotionShopTests.offer
    purchase=potion.MagicPotionShopTests.purchase
    ack=potion.MagicPotionShopTests.ack
    def running(self,modern=True):
        flags=['--native-dialogue','--native-shop','--native-sell','--native-potions','--session','7']
        if modern:flags.append('--stack-transfers')
        return fireball.FireballTests.running(self,flags)
    def test_refill_then_new_stack_stale_purchase_and_reload(self):
        with self.running():
            q,_=self.offer();self.purchase(q,definition=191,quantity=3);self.ack()
            q,_=self.offer();self.assertEqual((q['maximum'],q['target_wire_id']),(5,None))
            out=self.purchase(q,definition=191,quantity=5)
            self.assertEqual(self.state['character']['gold'],300)
            self.assertEqual(self.sql('SELECT quantity FROM items WHERE definition_id=191 ORDER BY wire_id'),[(5,),(5,)])
            before=self.snapshot();self.purchase(q,definition=191,quantity=5);self.assertEqual(self.snapshot(),before)
            self.ack();saved=self.state['character']
        with self.running():
            for key in ('items','gold'):self.assertEqual(self.state['character'][key],saved[key])
    def test_quick_partial_before_new_bag_and_full_bag_refill_only(self):
        self.sql('UPDATE items SET quantity=5 WHERE definition_id=191')
        self.sql('INSERT INTO items VALUES(110000090,1,193,2,2,20,0,NULL)')
        occupied={r[0] for r in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-occupied:
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)',(111000000+slot,slot))
        with self.running():
            q,_=self.offer();self.assertEqual(q['maximum'],0)
            self.assertEqual((q['magic_offer']['maximum'],q['magic_offer']['target_wire_id']),(3,110000090))
            self.purchase(q,quantity=3);self.ack()
            q,_=self.offer();self.assertEqual(q['state'],'CLOSED')
    def test_legacy_full_stack_remains_single(self):
        self.sql('UPDATE items SET quantity=5 WHERE definition_id=191')
        with self.running(False):
            q,_=self.offer();self.assertEqual(q['maximum'],0)
            self.assertEqual(self.state['character']['gold'],500)

class HigherPotionStackWorldTests(unittest.TestCase):
    setUpClass=higher.HigherPotionWorldTests.__dict__['setUpClass']
    setUp=higher.HigherPotionWorldTests.setUp
    sql=higher.HigherPotionWorldTests.sql
    snapshot=higher.HigherPotionWorldTests.snapshot
    ok=higher.HigherPotionWorldTests.ok
    packet=higher.HigherPotionWorldTests.packet
    tick=higher.HigherPotionWorldTests.tick
    npc_id=higher.HigherPotionWorldTests.npc_id
    goto_shop=higher.HigherPotionWorldTests.goto_shop
    running=higher.HigherPotionWorldTests.running
    seed=higher.HigherPotionWorldTests.seed
    open=higher.HigherPotionWorldTests.open
    select=higher.HigherPotionWorldTests.select
    buy=higher.HigherPotionWorldTests.buy
    def test_full_higher_stacks_buy_additional_item_through_native_menu(self):
        for definition in higher.POTIONS:
            with self.subTest(definition=definition):
                self.setUp();self.seed(definition)
                with self.running():
                    self.goto_shop()
                    self.buy(definition)
                    self.assertEqual(sorted(r[0] for r in self.sql('SELECT quantity FROM items WHERE definition_id=?',(definition,))),[1,5])

class PotionStackTcpTests(unittest.TestCase):
    setUpClass=recovery.RecoveryTcpTests.__dict__['setUpClass']
    setUp=recovery.RecoveryTcpTests.setUp
    sql=fireball.FireballTests.sql
    server=recovery.RecoveryTcpTests.server
    connected=recovery.RecoveryTcpTests.connected
    enter=recovery.RecoveryTcpTests.enter
    exchange=recovery.RecoveryTcpTests.exchange
    def test_split_new_stacks_lost_reply_duplicate_and_restart(self):
        c=self.store.claim_grant(self.character['id'])
        npc=next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/pharmacist')
        self.sql('UPDATE characters SET gold=1000,x=?,y=?',(npc['x'],npc['y']))
        def quote(sock):
            self.exchange(sock,target_action(2,npc['wire_id'],npc['x'],npc['y']),body_request('포션 구입'))
            replies=self.exchange(sock,struct.pack('<II',0x32c,npc['wire_id']))
            control=next(w for w in replies if w[5:9]==b'SHOP' and len(w)>=69 and struct.unpack_from('<I',w,53)[0]==5)
            return buy_wire(struct.unpack_from('<I',control,41)[0],5,npc['wire_id'],definition=191)
        def state():
            return (self.sql('SELECT gold FROM characters'),self.sql('SELECT wire_id,quantity FROM items WHERE definition_id=191 ORDER BY wire_id'),self.sql('SELECT count(*) FROM trade_receipts'))
        with self.server(level=16):
            with self.connected() as sock:
                self.enter(sock);request=quote(sock)
                self.exchange(sock,request,request,fragmented=True)
                self.assertEqual(state()[0],[(875,)]);self.assertEqual(len(state()[1]),2)
                self.exchange(sock,struct.pack('<I',0x383));lost=quote(sock)
                sock.sendall(frame(b'#',lost));sock.shutdown(1)
                while sock.recv(65536):pass
            saved=state();self.assertEqual(saved[0],[(750,)]);self.assertEqual([q for _,q in saved[1]],[5,5,5])
            self.assertEqual(saved[2],[(2,)])
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);self.exchange(sock,lost,fragmented=True);self.assertEqual(state(),saved)

if __name__=='__main__':unittest.main()

