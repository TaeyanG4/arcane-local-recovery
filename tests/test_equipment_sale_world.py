"""Version 1.0.0: equipment resale atomicity and original UI/server lifecycle."""
from contextlib import contextmanager
import contextlib
import io
import runpy
import struct
import unittest

import test_starter_clothing as clothing
import test_fireball as fireball
import test_city_supply as city
import test_equipment_sale as native
from arcane.arcane_protocol import FrameReader, frame
from arcane.arcane_protocol import ArchiveReader
from arcane.skill_rules import POINTS
from test_local_world import target_action
from test_native_menu import body_request
from test_native_sell import sell_wire
from test_rust_migration import snapshot

FLAGS = (*city.FLAGS, '--detect-enemy', '--archery', '--stack-transfers', '--equipment-sale')


class EquipmentSaleWorldTests(unittest.TestCase):
    setUpClass = classmethod(clothing.StarterClothingTests.setUpClass.__func__)
    run_command = clothing.StarterClothingTests.run_command
    run_store = clothing.StarterClothingTests.run_store
    one = clothing.StarterClothingTests.one
    create = clothing.StarterClothingTests.create
    saved = clothing.StarterClothingTests.saved
    sql = fireball.FireballTests.sql
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def setUp(self):
        clothing.StarterClothingTests.setUp(self)
        self.run_command('migrate-scouting-store');self.create()
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,gold=1000000")
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[100],))
        self.npc = next(n['wire_id'] for n in self.one(dict(op='npcs',owner=1,map='M07',city_supply=True))
                        if n['npc_key']=='M07/yahya')
        self.now = 100.0; self.sequence = 0

    def key(self):
        self.sequence += 1
        return f'{self.sequence:032x}'

    def buy(self, definition):
        op='buy_armor' if definition>=81 else 'buy_sword' if 47<=definition<=60 else 'buy_weapon'
        if definition==59: op='buy_stiletto'
        self.one(dict(op=op,owner=1,revision=self.saved()['revision'],definition=definition,
                      npc_wire_id=self.npc,request_key=self.key()))
        return next(i for i in self.saved()['items'] if i['definition_id']==definition)

    def trade(self,item,**changes):
        request=dict(owner=1,revision=self.saved()['revision'],request_key=self.key(),
            npc_key='M07/yahya',wire_id=item['wire_id'],expected_quantity=1,
            expected_definition=item['definition_id'],npc_wire_id=self.npc,native_slot=item['slot'])
        request.update(changes)
        return request

    @contextmanager
    def running(self,enabled=True):
        server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
        try:
            with fireball.FireballTests.running(self,FLAGS if enabled else FLAGS[:-1]):yield
        finally:self.binary=server

    def ack(self):self.packet(struct.pack('<I',0x383))

    def offer(self,pending=False):
        self.packet(target_action(2,self.npc))
        before=snapshot(self.path)
        reply=self.packet(body_request('장비 판매'))
        self.assertTrue(any(b'DoSell();' in bytes.fromhex(w) for w in reply['frames']))
        self.assertEqual(snapshot(self.path),before)
        if not pending:reply=self.packet(struct.pack('<II',0x32c,self.npc))
        return self.state['shop'],reply

    def request_sale(self,q,item,**changes):
        args=dict(item=item['wire_id'],epoch=q['epoch'],npc=self.npc,definition=item['definition_id'])
        args.update(changes);return sell_wire(**args)

    def test_all_69_real_purchases_native_price_sale_receipts_and_repurchase(self):
        prices=native.original_prices()
        for definition in native.stock_prices():
            with self.subTest(definition=definition):
                item=self.buy(definition);before=self.saved();request=self.trade(item)
                result=self.one(dict(op='sell',trade=request))
                self.assertFalse(result[2]);self.assertEqual(result[1]['wire_id'],item['wire_id'])
                current=self.saved();price=min(prices[definition]//25,1000)
                self.assertEqual(current['gold'],before['gold']+price)
                self.assertEqual(current['revision'],before['revision']+1)
                self.assertNotIn(item['wire_id'],[i['wire_id'] for i in current['items']])
                state=snapshot(self.path);duplicate=self.one(dict(op='sell',trade=request))
                self.assertTrue(duplicate[2]);self.assertEqual(snapshot(self.path),state)
                again=self.buy(definition);self.assertNotEqual(again['wire_id'],item['wire_id'])
                self.one(dict(op='sell',trade=self.trade(again)))
        self.assertEqual(self.sql("SELECT COUNT(*) FROM trade_receipts WHERE verb='sell'"),[(138,)])

    def test_last_statement_failure_and_invalid_selection_preserve_every_table(self):
        for definition in (59,91):
            item=self.buy(definition)
            for changes in (dict(native_slot=None),dict(native_slot=(item['slot']+1)%42),
                            dict(expected_definition=definition+1),dict(expected_quantity=2),
                            dict(revision=self.saved()['revision']-1),dict(npc_wire_id=self.npc+1)):
                request=self.trade(item,**changes);before=snapshot(self.path)
                self.assertIn('error',self.run_store([dict(op='sell',trade=request)])[0])
                self.assertEqual(snapshot(self.path),before)
            for table,verb in (('items','DELETE'),('characters','UPDATE'),('trade_receipts','INSERT')):
                self.sql(f"CREATE TRIGGER reject_sale BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'sale'); END")
                request=self.trade(item);before=snapshot(self.path)
                self.assertIn('error',self.run_store([dict(op='sell',trade=request)])[0])
                self.assertEqual(snapshot(self.path),before);self.sql('DROP TRIGGER reject_sale')
            self.one(dict(op='sell',trade=self.trade(item)))

    def test_original_ui_to_store_cancel_commit_and_stale_request(self):
        for definition in (59,91):
            item=self.buy(definition)
            with self.running():
                q,reply=self.offer();before=snapshot(self.path)
                h=native.EquipmentHarness(definition,item['wire_id'])
                h.identity(self.state['character']['object_id'],self.npc)
                h.c.call(0x4c2b00,0x58dd1c,[native.OBJ])
                h.wallet(self.state['character']['gold'],q['revision']);h.open_sale()
                for raw in reply['frames']:h.feed(bytes.fromhex(raw))
                h.select();h.confirm();request=h.requests[-1]
                self.assertEqual(request,self.request_sale(q,item))
                reply=self.packet(request)
                for marker,body in list(FrameReader().feed(b''.join(bytes.fromhex(w) for w in reply['frames'])))[:3]:
                    h.feed(frame(marker,body))
                self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(h.player_bag+8),0)
                self.assertEqual(self.state['character']['gold'],before['characters'][0]['gold']+min(native.original_prices()[definition]//25,1000))
                committed=snapshot(self.path);self.packet(request);self.assertEqual(snapshot(self.path),committed)
                self.ack()
            with self.running():self.assertNotIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']])

    def test_worn_battle_dead_distance_and_full_wallet_never_remove_equipment(self):
        item=self.buy(91);original=self.saved()
        for sql,restore in (("UPDATE items SET container=1,slot=4 WHERE definition_id=91",
                             f"UPDATE items SET container=0,slot={item['slot']} WHERE definition_id=91"),
                            ('UPDATE characters SET battle_mode=1','UPDATE characters SET battle_mode=0'),
                            ('UPDATE characters SET hp=0',f"UPDATE characters SET hp={original['hp']}"),
                            ('UPDATE characters SET x=1','UPDATE characters SET x=6323'),
                            ('UPDATE characters SET gold=2147483647','UPDATE characters SET gold=996000')):
            with self.subTest(sql=sql):
                self.sql(sql);before=snapshot(self.path)
                request=self.trade(item)
                self.assertIn('error',self.run_store([dict(op='sell',trade=request)])[0])
                self.assertEqual(snapshot(self.path),before);self.sql(restore)

    def test_visible_close_expiry_wrong_item_and_old_runtime_never_sell(self):
        item=self.buy(59)
        with self.running(enabled=False):
            self.packet(target_action(2,self.npc));before=snapshot(self.path)
            reply=self.packet(body_request('장비 판매'))
            self.assertFalse(any(b'DoSell();' in bytes.fromhex(w) for w in reply['frames']))
            self.assertEqual(snapshot(self.path),before)
        for mode in ('pending','selected','expire','wrong','cancel'):
            with self.subTest(mode=mode),self.running():
                q,_=self.offer(pending=mode=='pending');before=snapshot(self.path)
                request=self.request_sale(q,item)
                if mode in ('pending','selected'):self.packet(body_request('닫기'))
                elif mode=='expire':self.tick(31);self.packet(request)
                elif mode=='wrong':self.packet(self.request_sale(q,item,definition=91))
                else:self.packet(self.request_sale(q,item,flag=2))
                self.assertEqual(snapshot(self.path),before)
                self.assertEqual(self.state['shop']['state'],'CLOSED')
                self.ack();new,_=self.offer();self.packet(request)
                self.assertEqual(self.state['shop']['epoch'],new['epoch'])
                self.assertEqual(self.state['shop']['state'],'ISSUED')
                self.assertEqual(snapshot(self.path),before)

    def test_original_eight_row_menu_selects_equipment_sale_script(self):
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_ESP
        self.buy(59)
        with self.running():
            opening=self.packet(target_action(2,self.npc))
            listing=ArchiveReader(bytes.fromhex(opening['frames'][0])[20:])
            keys=[listing.cstring().decode('cp949') for _ in range(struct.unpack('<H',listing.read(2))[0])]
            with contextlib.chdir(native.ROOT),contextlib.redirect_stdout(io.StringIO()):
                scope=runpy.run_path(str(native.ROOT/'inspection/astra-native-economy/setevent_probe.py'))
            c,arc,buf=scope['c'],scope['ARC'],scope['BUF']
            player=self.state['character']['object_id']
            c.put(scope['PLAYER'],c.get(scope['NPC']))
            c.put(scope['PLAYER']+0x48,player);c.put(scope['PLAYER']+0x3cb0,self.npc)
            c.put(0x533510,player);c.put(scope['NPC']+0x48,self.npc)
            c.call(0x4c2b00,0x58dd1c,[scope['NPC']])
            def dispatch(frames):
                for raw in frames:
                    payload=bytes.fromhex(raw)[9:];c.uc.mem_write(buf,payload)
                    c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
                    c.call(0x437350,0x58cc88,[arc,0x1203],instruction_limit=2000000)
                    self.assertEqual(c.get(arc+0x24),buf+len(payload))
                c.call(0x48ac70,scope['UI'])
            scope['drawn'].clear();dispatch(opening['frames'][:1])
            table=c.get(scope['NPC']+0x3f84)
            enabled=[key for i,key in enumerate(keys) if key!='#init' and c.get(c.get(table+i*4)+8)]
            expected=['검','도끼','둔기·스태프','창','활·석궁','방어구','장비 판매','닫기']
            self.assertCountEqual(enabled,expected);self.assertEqual(c.get(scope['UI']+0x1c0),8)
            for key in expected:self.assertEqual(scope['drawn'].count(key.encode('cp949')),3)
            self.assertEqual(len(scope['drawn']),24)
            calls=[]
            def opened(uc,pc,size,unused):
                sp=uc.reg_read(UC_X86_REG_ESP)
                calls.append((c.get(sp+4),c.get(sp+8)));c.ret(8)
            # The menu/DoSell builtin and target resolver are original x86;
            # the shop UI boundary itself is exercised in EquipmentHarness.
            c.uc.hook_add(UC_HOOK_CODE,opened,begin=0x428660,end=0x428660)
            c.call(0x44b720)
            self.assertEqual(c.call(0x413220,scope['NPC']+0x3f7c,[keys.index('장비 판매'),0,0,player,self.npc]),0)
            self.assertEqual(scope['seen'][-1],'장비 판매')
            before=snapshot(self.path);dispatch(self.packet(body_request('장비 판매'))['frames'])
            self.assertEqual(calls,[(scope['NPC'],0)]);self.assertEqual(snapshot(self.path),before)
