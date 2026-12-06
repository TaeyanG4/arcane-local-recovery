"""Kelly native one-offer purchase, durable wallet and failure boundaries."""
import sqlite3
import socket
import struct
import tempfile
import unittest
from pathlib import Path

from arcane.arcane_protocol import FrameReader, ProtocolError, frame
from arcane.character_store import CharacterStore, POTION_ID
from arcane.local_world import LocalWorld
from arcane.local_probe import Handler, create_server
from native_codec import NativeCodec, OBJ
from arcane.shop_protocol import (MAGIC, RECORD, POLICY, control, stock_body,
                           stock_snapshot, clear_stock)
from test_local_world import APPEARANCE
from test_native_menu import READY, body_request
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import target_action
from arcane.world_protocol import serialize_player
from test_named_npcs import place_for_npc


def buy_wire(stock,quantity,npc,definition=POTION_ID,color=0):
    return struct.pack('<IB6I',0x221,0,stock,0,definition,quantity,npc,color)


def frames(blob):
    return list(FrameReader().feed(blob))


class NativeShopWorldTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'shop.sqlite3'
        self.store=CharacterStore(self.path)
        c=self.store.create(0,'NativeShop',APPEARANCE)
        c=self.store.claim_grant(c['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
            db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=?',
                       (c['id'],POTION_ID))
        c=place_for_npc(self.store,c['id'],'K07/pharmacist')
        self.sent=[];self.logs=[];self.now=0.0
        self.world=LocalWorld(c,self.store,self.sent.append,self.logs.append,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now,
                              native_dialogue=True,native_shop=True,session_id=7)
        self.world.enter();self.world.packet(0x370,READY)
        self.assertEqual(RECORD.unpack(frames(self.sent[-1])[0][1])[0],MAGIC)
        self.sent.clear()
        self.kelly=next(row['wire_id'] for row in self.world.npc_rows
                        if row['npc_key']=='K07/pharmacist')

    def open_offer(self):
        self.world.open_native(self.kelly)
        self.assertEqual(self.world.native['action_key'],'포션 구입')
        self.world.native_body_request(body_request('포션 구입'))
        self.assertIn(b'DoBuy();',self.sent[-1])
        self.assertEqual(self.world.shop['state'],'OPEN_PENDING')
        self.world.native_shop_request(struct.pack('<II',0x32c,self.kelly))
        return self.world.shop

    def test_stock_writer_exact_original_and_close_order(self):
        owner=self.kelly
        stock=70_000_001
        writer=NativeCodec()
        values={8:owner,0x380:0x513AE0,0x0c:stock,0x108:(191,2),
                0xB4:(3,2),0x15C:(0,1),0x384:OBJ+0x7000,
                0x388:42,0x38C:42}
        for slot in range(42):
            values[0x7000+4*slot]=writer.get(0x55C1BC)
        self.assertEqual(stock_body(owner,stock,3),
                         writer.player(values,address=0x457B00))
        empty=NativeCodec().player({8:owner,0x380:0x513AE0},address=0x457B00)
        self.assertEqual(stock_body(owner),empty)
        self.assertEqual(len(stock_body(owner,stock,3)),763)
        self.assertEqual(len(stock_body(owner)),721)
        offer=self.open_offer()
        self.assertEqual(offer['maximum'],3)
        self.assertNotIn(offer['stock_wire_id'],
                         {self.world.player_id,self.kelly}|
                         {item['wire_id'] for item in self.world.character['items']}|
                         {row['wire_id'] for row in self.world.npc_rows})
        open_frames=frames(self.sent[-1])
        self.assertEqual([len(payload) for _,payload in open_frames],[52,len(stock_snapshot(
            self.world.player_id,self.kelly,offer['stock_wire_id'],3))-5])
        self.assertEqual(RECORD.unpack(open_frames[0][1])[10],offer['stock_wire_id'])
        self.assertEqual(open_frames[1][1].count(struct.pack('<I',offer['stock_wire_id'])),1)
        self.sent.clear()
        self.world.native_buy_request(buy_wire(offer['stock_wire_id'],2,self.kelly))
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],450)
        self.assertEqual(next(i for i in saved['items'] if i['definition_id']==191)['quantity'],4)
        receipt=self.store.trade_receipt(saved['id'],offer['request_key'])
        self.assertEqual((receipt['quantity'],receipt['unit_price'],receipt['gold_delta'],
                          receipt['stock_wire_id']),(2,25,-50,offer['stock_wire_id']))
        close_frames=frames(self.sent[-1])
        self.assertEqual(RECORD.unpack(close_frames[0][1])[6:8],(saved['revision'],450))
        self.assertEqual(RECORD.unpack(close_frames[0][1])[2],2)
        self.assertIn(clear_stock(self.world.player_id,self.kelly)[5:],close_frames[1][1])
        self.assertEqual(self.world.shop['state'],'CLOSED')
        committed=self.store.get(0)
        count=len(self.sent)
        self.world.native_buy_request(buy_wire(offer['stock_wire_id'],2,self.kelly))
        self.assertEqual(self.store.get(0),committed)
        self.assertEqual(len(self.sent),count)

    def test_maximum_zero_and_old_stock_do_not_mutate(self):
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=24 WHERE id=?',
                       (self.world.character['id'],))
        self.world.publish(self.store.get(0))
        self.sent.clear()
        first=self.open_offer()
        self.assertEqual(first['state'],'CLOSED')
        self.assertTrue(first['stock_wire_id'])
        output=frames(self.sent[-1])
        self.assertEqual(RECORD.unpack(output[0][1])[2],2)
        self.assertEqual(self.store.get(0)['gold'],24)
        self.world.native_close_ack(struct.pack('<I',0x383))
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',
                       (self.world.character['id'],))
        self.world.publish(self.store.get(0))
        self.sent.clear()
        second=self.open_offer()
        self.assertNotEqual(second['stock_wire_id'],first['stock_wire_id'])
        before=self.store.get(0)
        self.world.native_buy_request(buy_wire(first['stock_wire_id'],1,self.kelly))
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.shop['state'],'ISSUED')

    def test_invalid_current_offer_and_rollback(self):
        offer=self.open_offer();before=self.store.get(0)
        self.sent.clear()
        self.world.native_buy_request(buy_wire(offer['stock_wire_id'],1,self.kelly,
                                              definition=0x10000+POTION_ID))
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.shop['state'],'CLOSED')
        self.world.native_close_ack(struct.pack('<I',0x383))
        self.sent.clear();offer=self.open_offer()
        with self.store.connect() as db:
            db.execute('''CREATE TRIGGER shop_abort BEFORE INSERT ON trade_receipts
                          BEGIN SELECT RAISE(ABORT,'shop-rollback'); END''')
        before=self.store.get(0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.world.native_buy_request(buy_wire(offer['stock_wire_id'],1,self.kelly))
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.store.trade_receipt(before['id'],offer['request_key']))

    def test_commit_survives_response_failure_and_reconnect_wallet(self):
        offer=self.open_offer()
        def broken(_): raise OSError('post-commit send failed')
        self.world.send=broken
        with self.assertRaises(OSError):
            self.world.native_buy_request(buy_wire(offer['stock_wire_id'],1,self.kelly))
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],475)
        self.assertIsNotNone(self.store.trade_receipt(saved['id'],offer['request_key']))
        self.world.save(notify=False)
        saved=self.store.get(0)
        replay=[]
        fresh=LocalWorld(saved,self.store,replay.append,lambda _:None,
                         native_dialogue=True,native_shop=True,session_id=8)
        fresh.enter();fresh.packet(0x370,READY)
        wallet=RECORD.unpack(frames(replay[-1])[0][1])
        self.assertEqual((wallet[4],wallet[5],wallet[7]),(8,saved['object_id'],475))

    def test_foreign_fields_overmaximum_and_external_revision_reject(self):
        for change in ('flag','reserved','definition_high','quantity','npc','color'):
            with self.subTest(change=change):
                self.world.native=None;self.world.shop=None
                offer=self.open_offer();before=self.store.get(0)
                values=dict(stock=offer['stock_wire_id'],quantity=1,npc=self.kelly,
                            definition=POTION_ID,color=0)
                flag=reserved=0
                if change=='flag':flag=1
                elif change=='reserved':reserved=1
                elif change=='definition_high':values['definition']+=0x10000
                elif change=='quantity':values['quantity']=offer['maximum']+1
                elif change=='npc':values['npc']+=1
                else:values['color']=1
                wire=struct.pack('<IB6I',0x221,flag,values['stock'],reserved,
                    values['definition'],values['quantity'],values['npc'],values['color'])
                self.world.native_buy_request(wire)
                self.assertEqual(self.store.get(0),before)
                self.assertEqual(self.world.shop['state'],'CLOSED')
                self.world.native_close_ack(struct.pack('<I',0x383))
        self.world.native=None;self.world.shop=None
        offer=self.open_offer()
        with self.store.connect() as db:
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',
                       (self.world.character['id'],))
        before=self.store.get(0)
        self.world.native_buy_request(buy_wire(offer['stock_wire_id'],1,self.kelly))
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.shop['state'],'CLOSED')

    def test_full_potion_stack_has_no_native_offer(self):
        with self.store.connect() as db:
            db.execute('UPDATE items SET quantity=5 WHERE owner_id=? AND definition_id=191',
                       (self.world.character['id'],))
        self.world.publish(self.store.get(0))
        quote=self.open_offer()
        self.assertEqual(quote['state'],'CLOSED')
        self.assertNotIn('maximum',quote)
        self.assertEqual(self.store.get(0)['gold'],500)


class NativeShopTcpFailureTests(unittest.TestCase):
    def test_server_shop_off_has_guide_menu_and_command_trade(self):
        with tempfile.TemporaryDirectory() as folder:
            store=CharacterStore(Path(folder)/'off.sqlite3')
            c=store.claim_grant(store.create(0,'ShopOff',APPEARANCE)['id'])
            with store.connect() as db:
                db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
                db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',
                           (c['id'],))
            sent=[]
            world=LocalWorld(place_for_npc(store,c['id'],'K07/pharmacist'),store,sent.append,lambda _:None,
                             native_dialogue=True,native_shop=False)
            world.enter();world.packet(0x370,READY)
            self.assertFalse(any(payload[:4]==struct.pack('<I',MAGIC)
                                 for wire in sent for _,payload in frames(wire)))
            kelly=next(row['wire_id'] for row in world.npc_rows
                       if row['npc_key']=='K07/pharmacist')
            world.open_native(kelly)
            self.assertEqual(world.native['action_key'],'포션 거래 안내')
            world.native_body_request(body_request('포션 거래 안내'))
            self.assertNotIn(b'DoBuy();',sent[-1])
            self.assertFalse(world.packet(0x32C,struct.pack('<II',0x32C,kelly)))
            world.native_close_ack(struct.pack('<I',0x383))
            world.command('!talk 켈리')
            world.command('!shop 켈리')
            quote=world.interaction['quote']
            world.command(f'!buy {quote["token"]} 1')
            self.assertEqual(store.get(0)['gold'],475)

    def test_quote_and_result_first_or_partial_send_reconnect(self):
        for opcode in (0x32C,0x221):
            for mode in ('first','partial'):
                with self.subTest(opcode=hex(opcode),mode=mode),\
                     tempfile.TemporaryDirectory() as folder:
                    path=Path(folder)/'shop-failure.sqlite3'
                    store=CharacterStore(path)
                    c=store.claim_grant(store.create(0,'ShopFail',APPEARANCE)['id'])
                    with store.connect() as db:
                        db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
                        db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',
                                   (c['id'],))
                    c=place_for_npc(store,c['id'],'K07/pharmacist')
                    kelly=next(row['wire_id'] for row in store.ensure_npcs(c['id'],'K07')
                               if row['npc_key']=='K07/pharmacist')
                    server=create_server(port=0,logger=lambda _:None,save_path=path,
                                         native_dialogue=True,native_shop=True)
                    class FailingHandler(Handler):
                        def game_packet(self,payload):
                            if (self.world is not None and
                                    struct.unpack_from('<I',payload)[0]==opcode):
                                def fail(wire):
                                    if mode=='partial':self.request.sendall(wire[:7])
                                    raise OSError('injected shop send failure')
                                self.world.send=fail
                            return super().game_packet(payload)
                    server.RequestHandlerClass=FailingHandler
                    sock=None
                    try:
                        sock=socket.create_connection(server.server_address,timeout=3)
                        receive_wire(sock)
                        sock.sendall(LOGIN_WIRE);receive_wire(sock)
                        sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                        receive_wire(sock);receive_wire(sock)
                        sock.sendall(frame(b'#',READY));receive_wire(sock)
                        sock.sendall(frame(b'#',target_action(2,kelly)))
                        receive_wire(sock)
                        sock.sendall(frame(b'#',body_request('포션 구입')))
                        self.assertIn(b'DoBuy();',receive_wire(sock))
                        sock.sendall(frame(b'#',struct.pack('<II',0x32C,kelly)))
                        if opcode==0x221:
                            quote=receive_wire(sock)
                            receive_wire(sock)
                            stock=RECORD.unpack(quote[5:])[10]
                            sock.sendall(frame(b'#',buy_wire(stock,1,kelly)))
                        while sock.recv(65536):pass
                    finally:
                        if sock is not None:sock.close()
                        server.shutdown();server.server_close()
                    saved=store.get(0)
                    self.assertEqual(saved['gold'],475 if opcode==0x221 else 500)
                    with store.connect() as db:
                        self.assertEqual(db.execute('SELECT COUNT(*) FROM trade_receipts').fetchone()[0],
                                         1 if opcode==0x221 else 0)
                    server=create_server(port=0,logger=lambda _:None,save_path=path,
                                         native_dialogue=True,native_shop=True)
                    sock=None
                    try:
                        sock=socket.create_connection(server.server_address,timeout=3)
                        receive_wire(sock)
                        sock.sendall(LOGIN_WIRE);receive_wire(sock)
                        sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                        entry=receive_wire(sock);receive_wire(sock)
                        self.assertIn(serialize_player(saved),entry)
                        sock.sendall(frame(b'#',READY))
                        wallet=RECORD.unpack(receive_wire(sock)[5:])
                        self.assertEqual(wallet[7],saved['gold'])
                    finally:
                        if sock is not None:sock.close()
                        server.shutdown();server.server_close()

    def test_commit_uncertainty_closes_and_reconnect_reads_receipt(self):
        self.check_commit_uncertainty('K07/pharmacist')

    def test_jamie_commit_uncertainty_and_full_reconnect_over_tcp(self):
        self.check_commit_uncertainty('L12/jamie')

    def check_commit_uncertainty(self,npc_key):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'shop-uncertain.sqlite3'
            store=CharacterStore(path)
            c=store.claim_grant(store.create(0,'Uncertain',APPEARANCE)['id'])
            with store.connect() as db:
                db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
                db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',
                           (c['id'],))
            if npc_key=='L12/jamie':
                with store.connect() as db: db.execute("UPDATE characters SET map='L12'")
            c=place_for_npc(store,c['id'],npc_key)
            kelly=next(row['wire_id'] for row in store.ensure_npcs(c['id'],c['map'])
                       if row['npc_key']==npc_key)
            server=create_server(port=0,logger=lambda _:None,save_path=path,
                                 native_dialogue=True,native_shop=True)
            actual_buy=server.store.buy_potion
            def uncertain(*args,**kwargs):
                actual_buy(*args,**kwargs)
                raise sqlite3.OperationalError('injected unknown commit outcome')
            server.store.buy_potion=uncertain
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                receive_wire(sock);receive_wire(sock)
                sock.sendall(frame(b'#',READY));receive_wire(sock)
                sock.sendall(frame(b'#',target_action(2,kelly)))
                receive_wire(sock)
                sock.sendall(frame(b'#',body_request('포션 구입')))
                receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<II',0x32C,kelly)))
                quote=receive_wire(sock)
                receive_wire(sock)
                stock=RECORD.unpack(quote[5:])[10]
                sock.sendall(frame(b'#',buy_wire(stock,1,kelly)))
                while sock.recv(65536):pass
            finally:
                if sock is not None:sock.close()
                server.shutdown();server.server_close()
            saved=store.get(0)
            self.assertEqual(saved['gold'],475)
            self.assertEqual(next(item['quantity'] for item in saved['items']
                                  if item['definition_id']==191),3)
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM trade_receipts').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT npc_key FROM trade_receipts').fetchone()[0],npc_key)
            server=create_server(port=0,logger=lambda _:None,save_path=path,
                                 native_dialogue=True,native_shop=True)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                entry=receive_wire(sock);receive_wire(sock)
                self.assertIn(serialize_player(saved),entry)
                sock.sendall(frame(b'#',READY))
                self.assertEqual(RECORD.unpack(receive_wire(sock)[5:])[7],475)
            finally:
                if sock is not None:sock.close()
                server.shutdown();server.server_close()


if __name__=='__main__': unittest.main()
