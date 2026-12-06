"""Olga sale server contract; disposable saves only, no game GUI.

The production client wrapper is a separate gate. Explicit tagged packets in
this fixture are not evidence of a patched original UI's request generation.
"""
import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arcane.arcane_protocol import ProtocolError
from arcane.character_store import CharacterStore,SaveError,GOLD_LIMIT
from arcane.local_world import LocalWorld
from arcane.shop_protocol import RECORD,control,sell_control,parse_sell_intent
from test_local_world import APPEARANCE
from test_named_npcs import place_for_npc
from test_native_menu import READY,body_request
from test_native_shop import frames,buy_wire
from arcane.world_protocol import UNASSIGNED_ID,batch,event,health


def sell_wire(item,epoch,npc,*,flag=1,definition=135,quantity=1):
    if flag==2:item=definition=quantity=0
    return struct.pack('<IB5I',0x222,flag,item,epoch,definition,quantity,npc)


class NativeSellTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'olga.sqlite3'
        self.store=CharacterStore(self.path)
        c=self.store.create(0,'OlgaSale',APPEARANCE)
        c=self.store.claim_grant(c['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
            for slot in (2,3):
                wire=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,
                    container,slot,color,origin_key) VALUES(?,?,135,1,0,?,0,?)''',
                    (wire,c['id'],slot,f'sale-test:{slot}'))
        c=place_for_npc(self.store,c['id'],'K07/food')
        self.sent=[];self.now=0.0
        self.world=LocalWorld(c,self.store,self.sent.append,lambda _:None,
            clock=lambda:self.now,wall_clock=lambda:1000+self.now,
            native_dialogue=True,native_shop=True,native_sell=True,session_id=7)
        self.world.enter();self.world.packet(0x370,READY)
        self.olga=next(n['wire_id'] for n in self.world.npc_rows if n['npc_key']=='K07/food')
        self.foods=[i for i in self.world.character['items'] if i['definition_id']==135]
        self.sent.clear()

    def rows(self):
        with self.store.connect() as db:
            names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {name:tuple(tuple(r) for r in db.execute(f'SELECT * FROM "{name}" ORDER BY rowid')) for name in names}

    def offer(self,cached=False):
        self.assertTrue(self.world.open_native(self.olga))
        if not cached:
            self.world.native_body_request(body_request('닭고기 판매'))
            self.assertIn(b'DoSell();',self.sent[-1])
        self.world.native_shop_request(struct.pack('<II',0x32c,self.olga))
        return self.world.shop

    def ack(self):
        self.world.native_close_ack(struct.pack('<I',0x383))

    def request(self,quote,item=None,**kwargs):
        return sell_wire(self.foods[0]['wire_id'] if item is None else item,
                         quote['epoch'],self.olga,**kwargs)

    def test_control_and_intent_strict_wire(self):
        for kind in (1,2,3):
            blob=sell_control(7,1000007,10,500,kind=kind,epoch=31,npc=50000001)
            self.assertEqual(len(blob),57)
            record=RECORD.unpack(frames(blob)[0][1])
            self.assertEqual(record,(0x504f4853,2,kind,3 if kind==1 else 2,
                7,1000007,10,500,31,50000001,0,2,8 if kind==1 else 0,1 if kind==1 else 0))
        raw=sell_wire(100000100,31,50000001)
        self.assertEqual(parse_sell_intent(raw),(1,100000100,31,135,1,50000001))
        for bad in (raw[:-1],raw+b'\0',sell_wire(1,0,2),sell_wire(1,2**31,2),
                    sell_wire(1,1,0),sell_wire(1,1,2,flag=0),sell_wire(1,1,2,flag=3),
                    struct.pack('<IB5I',0x222,2,1,1,0,0,2)):
            with self.assertRaises(ProtocolError):parse_sell_intent(bad)
        # Existing v1 framing remains a distinct wallet/buy schema.
        self.assertEqual(RECORD.unpack(frames(control(7,1000007,10,500))[0][1])[1],1)

    def test_success_one_item_one_receipt_order_and_reconnect(self):
        before=self.store.get(0);q=self.offer()
        self.assertEqual(q['eligible'],{i['wire_id']:(i['slot'],1) for i in self.foods})
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(q['stock_wire_id'])
        request=self.request(q);self.sent.clear();self.world.native_sell_request(request)
        after=self.store.get(0);wire=self.foods[0]['wire_id']
        self.assertEqual(after['gold'],508)
        self.assertEqual(after['revision'],before['revision']+1)
        self.assertEqual([i for i in after['items'] if i['wire_id']!=wire],
                         [i for i in before['items'] if i['wire_id']!=wire])
        receipt=self.store.trade_receipt(after['id'],q['request_key'])
        self.assertEqual((receipt['npc_key'],receipt['verb'],receipt['definition_id'],
                          receipt['quantity'],receipt['unit_price'],receipt['gold_delta']),
                          ('K07/food','sell',135,1,8,8))
        self.assertEqual(json.loads(receipt['input_item_ids']),[wire])
        out=frames(self.sent[0]);self.assertEqual(RECORD.unpack(out[0][1])[2],2)
        expected=batch(self.world.player_id,[event(self.world.player_id,0x20,struct.pack('<IIIII',
            UNASSIGNED_ID,UNASSIGNED_ID,135,1,self.world.player_id)),event(self.world.player_id,0x22,struct.pack('<I',wire))])
        self.assertEqual(out[1][1],expected[5:])
        self.assertEqual(RECORD.unpack(out[2][1])[2],3)
        self.assertEqual(RECORD.unpack(out[2][1])[6:8],(after['revision'],508))
        old=self.rows();sent=len(self.sent)
        self.world.native_sell_request(request);self.world.native_sell_request(self.request(q,flag=2))
        self.assertEqual(self.rows(),old);self.assertEqual(len(self.sent),sent)
        self.assertEqual(CharacterStore(self.path).get(0),after)

    def test_cancel_same_item_reopen_cached_and_ignore_old_terminal_intents(self):
        old=self.rows();q=self.offer();cancel=self.request(q,flag=2);commit=self.request(q)
        self.sent.clear();self.world.native_sell_request(cancel)
        self.assertEqual(self.rows(),old)
        output=frames(self.sent[0]);body=output[1][1]
        counts=b''.join(event(self.world.player_id,0x39,struct.pack('<II',i['wire_id'],1)) for i in self.foods)
        self.assertIn(counts,body)
        self.assertLess(body.index(counts),body.index(event(self.world.player_id,0x20)))
        self.assertEqual(RECORD.unpack(output[2][1])[2],3)
        self.ack();new=self.offer(cached=True);self.assertGreater(new['epoch'],q['epoch'])
        before=self.rows();sent=len(self.sent)
        for raw in (cancel,commit):self.world.native_sell_request(raw)
        self.assertEqual(self.rows(),before);self.assertEqual(len(self.sent),sent)
        self.assertEqual(new['state'],'ISSUED')
        self.world.native_sell_request(self.request(new));self.assertEqual(self.store.get(0)['gold'],508)

    def test_bare_foreign_or_invalid_current_intent_never_sells(self):
        q=self.offer();old=self.rows()
        with self.assertRaises(ProtocolError):self.world.native_sell_request(self.request(q,flag=0))
        self.assertEqual(self.rows(),old)
        self.world.native_sell_request(sell_wire(self.foods[0]['wire_id'],q['epoch']+1,self.olga))
        self.assertEqual(q['state'],'ISSUED')
        self.world.native_sell_request(self.request(q,definition=135+65536))
        self.assertEqual(q['state'],'CLOSED');self.assertEqual(self.rows(),old)
        self.ack();q=self.offer()
        self.world.native_sell_request(sell_wire(self.foods[0]['wire_id'],q['epoch'],self.olga+1))
        self.assertEqual(q['state'],'CLOSED');self.assertEqual(self.rows(),old)

    def test_no_food_quick_only_duplicate_32c_and_epoch_exhaustion(self):
        with self.store.connect() as db:
            db.execute('UPDATE items SET container=2,slot=slot+5 WHERE definition_id=135')
        self.world.publish(self.store.get(0));before=self.rows();q=self.offer()
        self.assertEqual(q['state'],'CLOSED');self.assertEqual(self.rows(),before)
        self.assertEqual([RECORD.unpack(p)[2] for _,p in frames(self.sent[-1]) if len(p)==52],[2,3])
        self.ack()
        with self.store.connect() as db:
            db.execute('UPDATE items SET container=0,slot=slot-5 WHERE definition_id=135')
        self.world.publish(self.store.get(0));q=self.offer()
        high=self.world.shop_epoch
        self.world.native_shop_request(struct.pack('<II',0x32c,self.olga))
        self.assertEqual(q['state'],'CLOSED');self.assertEqual(self.world.shop_epoch,high)
        self.ack();self.world.shop_epoch=0x7fffffff
        self.world.open_native(self.olga)
        with self.assertRaises(ProtocolError):self.world.native_body_request(body_request('닭고기 판매'))

    def test_native_locked_slot_color_quantity_distance_and_gold_checks(self):
        c=self.world.character;item=self.foods[0]
        def sell(slot=item['slot']):
            return self.store.sell_item(c['id'],c['revision'],'c'*32,'K07/food',item['wire_id'],1,
                                        self.olga,native_slot=slot)
        for sql in ("UPDATE items SET container=2,slot=15 WHERE wire_id=?",
                    "UPDATE items SET slot=4 WHERE wire_id=?",
                    "UPDATE items SET color=1 WHERE wire_id=?",
                    "UPDATE items SET quantity=2 WHERE wire_id=?"):
            with self.subTest(sql=sql):
                with self.store.connect() as db:db.execute(sql,(item['wire_id'],))
                before=self.rows()
                with self.assertRaises(SaveError):sell()
                self.assertEqual(self.rows(),before)
                with self.store.connect() as db:db.execute('UPDATE items SET container=0,slot=?,color=0,quantity=1 WHERE wire_id=?',(item['slot'],item['wire_id']))
        for slot in (-1,42,True,'1'):
            with self.assertRaises(SaveError):sell(slot)
        for sql in (f'UPDATE characters SET gold={GOLD_LIMIT}',
                    'UPDATE characters SET x=1,y=1',
                    'UPDATE npc_instances SET config_revision=1 WHERE npc_key=\'K07/food\''):
            with self.subTest(sql=sql):
                with self.store.connect() as db:db.execute(sql)
                before=self.rows()
                with self.assertRaises(SaveError):sell()
                self.assertEqual(self.rows(),before)
                with self.store.connect() as db:
                    db.execute('UPDATE characters SET gold=?,x=?,y=?',(c['gold'],c['x'],c['y']))
                    db.execute("UPDATE npc_instances SET config_revision=2 WHERE npc_key='K07/food'")

    def test_sql_failure_rolls_back_item_wallet_revision_receipt(self):
        for table,verb in (('items','DELETE'),('characters','UPDATE'),('trade_receipts','INSERT')):
            with self.subTest(table=table):
                q=self.offer();before=self.rows()
                with self.store.connect() as db:
                    db.execute(f"CREATE TRIGGER fail_sale BEFORE {verb} ON {table} BEGIN SELECT RAISE(FAIL,'sale'); END")
                with self.assertRaises(sqlite3.DatabaseError):self.world.native_sell_request(self.request(q))
                with self.store.connect() as db:db.execute('DROP TRIGGER fail_sale')
                self.assertEqual(self.rows(),before)
                self.assertEqual(self.world.character,self.store.get(0))
                # A real handler disconnects on SQL errors. Explicit fresh view
                # below models that recovery, never retrying the old quote.
                self.world.native=None;self.world.shop=None

    def test_revision_change_heal_effect_and_pickup_close_before_new_events(self):
        c=self.world.character
        with self.store.connect() as db:db.execute('UPDATE characters SET hp=30')
        self.world.publish(self.store.get(0));q=self.offer();before=self.store.get(0)
        self.sent.clear();self.now=10;self.world.tick()
        self.assertEqual(q['state'],'CLOSED')
        self.assertEqual(self.store.get(0)['hp'],35)
        self.assertEqual(self.store.get(0)['gold'],before['gold'])
        self.assertEqual(RECORD.unpack(frames(self.sent[0])[0][1])[2],2)
        self.assertIn(health(self.world.player_id,35),self.sent[1])
        self.ack();q=self.offer();self.sent.clear()
        item=self.foods[0];pickup=struct.pack('<IB5I',0x23e,0,item['wire_id'],item['wire_id'],135,1,self.world.player_id)
        self.world.packet(0x23e,pickup)
        self.assertEqual(q['state'],'CLOSED')
        self.assertEqual(RECORD.unpack(frames(self.sent[0])[2][1])[2],3)
        self.assertEqual(self.world.held_item['wire_id'],item['wire_id'])

    def test_external_slot_change_requires_reconnect_and_no_wrong_count_restore(self):
        q=self.offer();self.sent.clear();item=self.foods[0]
        with self.store.connect() as db:db.execute('UPDATE items SET slot=4 WHERE wire_id=?',(item['wire_id'],))
        before=self.rows()
        with self.assertRaises(ProtocolError):self.world.native_sell_request(self.request(q))
        self.assertEqual(self.rows(),before);self.assertEqual(self.sent,[])

    def test_first_partial_send_failure_preserves_success_or_cancel(self):
        for cancel in (False,True):
            for partial in (False,True):
                with self.subTest(cancel=cancel,partial=partial):
                    q=self.offer();before=self.rows();c=self.store.get(0)
                    def fail(blob):
                        if partial:self.sent.append(blob[:61])
                        raise ConnectionError('injected sale output failure')
                    self.world.send=fail
                    with self.assertRaises(ConnectionError):self.world.native_sell_request(self.request(q,flag=2 if cancel else 1))
                    self.assertEqual(q['state'],'CLOSING')
                    self.world.send=self.sent.append
                    sent=len(self.sent);self.world._sell_close();self.assertEqual(len(self.sent),sent)
                    saved=self.store.get(0)
                    if cancel:self.assertEqual(self.rows(),before)
                    else:
                        self.assertEqual(saved['gold'],c['gold']+8)
                        self.assertIsNotNone(self.store.trade_receipt(c['id'],q['request_key']))
                    # Restore only the disposable fixture for the next failure.
                    with self.store.connect() as db:
                        if not cancel:
                            item=self.foods[0]
                            db.execute('INSERT INTO items VALUES(?,?,?,?,?,?,?,?)',tuple(item[k] for k in
                                ('wire_id','owner_id','definition_id','quantity','container','slot','color','origin_key')))
                    self.world.native=None;self.world.shop=None;self.world.publish(self.store.get(0))

    def test_shop_off_and_buy_packet_do_not_enable_sale(self):
        self.world.native_sell_enabled=False
        self.world.open_native(self.olga)
        self.assertEqual(self.world.native['action_key'],'재료 판매 안내')
        before=self.rows()
        with self.assertRaises(ProtocolError):self.world.packet(0x222,sell_wire(self.foods[0]['wire_id'],1,self.olga))
        self.assertEqual(self.rows(),before)
        self.world.native=None;self.world.native_sell_enabled=True;q=self.offer()
        self.world.native_buy_request(buy_wire(self.foods[0]['wire_id'],1,self.olga))
        self.assertEqual(self.rows(),before);self.assertEqual(q['state'],'ISSUED')

    def test_pending_sale_is_closed_before_portal_population(self):
        q=self.offer();before=self.store.get(0)
        self.sent.clear()
        self.world.command('travel OLD')
        controls=[RECORD.unpack(p)[2] for wire in self.sent for _,p in frames(wire) if len(p)==52]
        self.assertEqual(controls,[2,3])
        self.assertEqual(q['state'],'CLOSED')
        self.assertEqual(self.store.get(0),before)
        self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['map'],'OLD')
        self.assertEqual(self.store.get(0)['gold'],before['gold'])

    def test_commit_uncertainty_does_not_repeat_sale_after_reconnect(self):
        q=self.offer();before=self.store.get(0)
        actual=self.store.sell_item
        def uncertain(*args,**kwargs):
            actual(*args,**kwargs)
            raise sqlite3.OperationalError('unknown commit outcome')
        with mock.patch.object(self.store,'sell_item',side_effect=uncertain):
            with self.assertRaises(sqlite3.OperationalError):self.world.native_sell_request(self.request(q))
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],before['gold']+8)
        fresh=LocalWorld(saved,self.store,self.sent.append,lambda _:None,
            native_dialogue=True,native_shop=True,native_sell=True)
        fresh.enter();fresh.packet(0x370,READY)
        fresh.packet(0x222,self.request(q))
        self.assertEqual(self.store.get(0)['gold'],saved['gold'])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM trade_receipts').fetchone()[0],1)


if __name__=='__main__':unittest.main()
