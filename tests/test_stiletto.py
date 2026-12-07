"""Version 1.9.0: six armor categories and bounded native catalog; never GUI."""
import contextlib
import io
import runpy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

from arcane.skill_rules import POINTS
from arcane.skill_rules import EXPERIENCE
from arcane.local_world import LocalWorld
from arcane.world_protocol import serialize_player
import test_city_supply as city
import test_fireball as fireball
import test_dungeon_campaign as campaign
from test_local_world import target_action
from test_native_menu import body_request, intent_request
from test_rust_world import READY, pickup, place
from test_buckler_equipment import probe_equipment

ROOT=Path(__file__).resolve().parents[1]
KEY='스틸레토우 구입 (75골드)'


class StilettoTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    store=campaign.CampaignWorldTests.store

    def setUp(self):
        campaign.CampaignWorldTests.setUp(self)
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,gold=1000")
        rows=self.store(dict(op='npcs',owner=1,map='M07',city_supply=True))[0]['ok']
        self.npc=next(n for n in rows if n['npc_key']=='M07/yahya')

    def running(self):return fireball.FireballTests.running(self,city.FLAGS)
    def saved(self):return self.store(dict(op='get',slot=0))[0]['ok']
    def buy(self,**changes):
        request=dict(op='buy_stiletto',owner=1,revision=self.saved()['revision'],
                     npc_wire_id=self.npc['wire_id'],request_key='a'*32)
        request.update(changes)
        return self.store(request)[0]
    def select(self):
        self.packet(target_action(2,self.npc['wire_id']))
        self.assertEqual(self.state['native']['action_key'],KEY)
        before=self.snapshot()
        reply=self.packet(body_request(KEY))
        self.assertEqual(before,self.snapshot())
        self.assertTrue(any(b'SetEvent('.hex() in f for f in reply['frames']))
        return intent_request(self.state['native']['intent']['token'])
    def compat(self,**request):
        binary=ROOT/'arcane/rust/target/debug/arcane-compat.exe'
        r=subprocess.run([str(binary)],input=json.dumps(request)+'\n',capture_output=True,
                         encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
        return bytes.fromhex(json.loads(r.stdout)['ok'])

    def test_original_property_npc_role_and_native_wire(self):
        from resource_catalog import read_archive,tokenize
        from test_client_arrival import ArrivalCodec
        data=(ROOT/'runtime/Arcane.res').read_bytes()
        self.assertEqual(data,(ROOT/'inspection/extracted/Program_Executable_Files/Arcane.res').read_bytes())
        entries=read_archive(data)
        rows={r[0]['value']:r for r in tokenize(entries['property.inc']['raw']) if r}
        row=rows['II_WPN_SWD_STILETTO']
        self.assertEqual([row[i]['value'] for i in (1,5,6,23,26,43,44,50,58)],
                         ['스틸레토우','8','12','750','15','KNOW_SWORD','1','EQP_WEAPON','II_WPN_SWD_DAGGER'])
        definitions={r[1]['value']:r[2]['value'] for r in tokenize(entries['definearcane.h']['raw']) if len(r)==3 and r[0]['value']=='#define'}
        self.assertEqual(definitions['II_WPN_SWD_STILETTO'],'59')
        d=(ROOT/'runtime/field/M07.fld').read_bytes()
        self.assertEqual(hashlib.sha256(d).hexdigest(),'ec928fdfea0f80d7a132f23915ef9614decbae88b95755b94ff5d719e183c26c')
        self.assertEqual(d,(ROOT/'inspection/extracted/Program_Executable_Files/field/M07.fld').read_bytes())
        self.assertEqual(d[0x2e917:0x2e919],b'\x03\x80')
        self.assertEqual(struct.unpack_from('<HHBHHH',d,0x2e919),(115,30,0,6323,6935,0))
        pair=b'\x06'+'야흐야'.encode('cp949')+b'\x05yahya'
        self.assertEqual(d[0x2e990:0x2e99d],pair);self.assertEqual(d.count(pair),1)
        self.assertEqual(d[0x2e99d:0x2e9bf],bytes.fromhex('f0000000500000005000000050000000500000000100000000000100000000000000'))
        sys.path.insert(0,str(ROOT/'inspection/field-research'))
        from probe_objects import Reader,read_sign
        for offset in (0x223b0,0x223e1):
            sign=read_sign(Reader(d,offset+2))
            self.assertEqual(sign['sign_text'].decode('cp949'),'야흐야의 무구점')
        c=ArrivalCodec();c.construct();raw=serialize_player(LocalWorld.npc_snapshot(self.npc))
        c.read_into(raw);self.assertEqual(c.write_actor(),raw)
        saved,item=self.buy()['ok']
        for equipped in (False,True):
            if equipped:
                saved=self.store(dict(op='move',owner=1,revision=saved['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[1,16]))[0]['ok']
            raw=self.compat(op='player',character=saved,preview=False)
            c,*_=probe_equipment.fixture(raw,'equipment' if equipped else 'bag',16 if equipped else item['slot'])
            self.assertEqual(probe_equipment.native_player(c),raw)
            if equipped:
                selected=c.call(0x47c590,0x1000000)
                self.assertEqual(struct.unpack('<H',c.uc.mem_read(selected+0x22,2))[0],59)
            body=self.compat(op='equipment',item=item,preview=False)
            self.assertEqual(len(body),43);self.assertIn(body,raw)

    def test_native_purchase_drag_cancel_equip_timeout_and_reconnect(self):
        with self.running():
            request=self.select();reply=self.packet(request)
            self.assertEqual(self.state['character']['gold'],925)
            item=next(i for i in self.state['character']['items'] if i['definition_id']==59)
            marker=struct.pack('<IB6I',self.state['character']['object_id'],0x21,0x7fffffff,item['wire_id'],59,1,self.state['character']['object_id'],5)
            self.assertTrue(any(marker.hex() in f for f in reply['frames']))
            before=self.snapshot();self.packet(request);self.assertEqual(before,self.snapshot())
            # Lost close acknowledgement reloads the city without losing merchants.
            self.tick(5.1);self.packet(READY)
            self.packet(target_action(2,self.npc['wire_id']))
            self.assertEqual(self.state['native']['action_key'],KEY)
            self.packet(body_request('닫기'));self.packet(struct.pack('<I',0x383))
            player=self.state['character']['object_id']
            self.packet(pickup(item,player));self.packet(place(item,1,16,1))
            self.assertIn((59,1,16),self.sql('SELECT definition_id,container,slot FROM items'))
            self.packet(pickup(dict(item,container=1,slot=16),player))
            # Invalid destination cancels held state without moving the saved item.
            self.packet(place(item,2,0,3))
            self.assertIn((59,1,16),self.sql('SELECT definition_id,container,slot FROM items'))
        with self.running():
            self.assertEqual(self.state['character']['gold'],925)
            restored=next(i for i in self.state['character']['items'] if i['definition_id']==59)
            self.assertEqual((restored['wire_id'],restored['container'],restored['slot']),(item['wire_id'],1,16))
            before=self.snapshot();request=self.select();self.packet(request)
            self.assertEqual(before,self.snapshot())
        self.assertEqual(self.sql('SELECT definition_id,quantity,unit_price,gold_delta FROM trade_receipts'),[(59,1,75,-75)])

    def test_requirements_failures_occupied_slot_and_damage_growth(self):
        saved,item=self.buy()['ok']
        for strength,xp,valid in ((14,100,False),(15,99,False),(15,100,True)):
            self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(xp,))
            before=self.snapshot();c=self.saved()
            r=self.store(dict(op='move',owner=1,revision=c['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[1,16]))[0]
            if valid:self.assertIn('ok',r)
            else:self.assertEqual(r,{'error':'stiletto requirements not met'});self.assertEqual(before,self.snapshot())
        self.sql("UPDATE characters SET map='K07',x=4304,y=3696,battle_mode=1")
        target=self.store(dict(op='encounters',owner=1,map='K07'))[0]['ok'][0]
        self.sql('UPDATE characters SET x=?,y=?',(target['x'],target['y']))
        old=self.saved();hp=target['hp']
        r=self.store(dict(op='attack',owner=1,revision=old['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=1000000))[0]
        self.assertIn('ok',r)
        self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],))[0][0],hp-11)
        self.assertEqual(self.saved()['knowledge_xp'][18],110)
        # Losing the requirements after equipping must also reject combat atomically.
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[14],));before=self.snapshot()
        target=self.store(dict(op='encounters',owner=1,map='K07'))[0]['ok'][0]
        r=self.store(dict(op='attack',owner=1,revision=self.saved()['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=1001000))[0]
        self.assertEqual(r,{'error':'stiletto requirements not met'});self.assertEqual(before,self.snapshot())

    def test_purchase_guards_rollback_and_concurrent_retries(self):
        for change in ({'revision':-1},{'npc_wire_id':self.npc['wire_id']+1},{'owner':2},{'request_key':'bad'}):
            before=self.snapshot();self.assertIn('error',self.buy(**change));self.assertEqual(before,self.snapshot())
        for bad,restore in (("UPDATE characters SET gold=74","UPDATE characters SET gold=1000"),
                            ("UPDATE characters SET x=1","UPDATE characters SET x=6323"),
                            ("UPDATE characters SET battle_mode=1","UPDATE characters SET battle_mode=0"),
                            ("UPDATE npc_instances SET x=x+1 WHERE npc_key='M07/yahya'","UPDATE npc_instances SET x=x-1 WHERE npc_key='M07/yahya'")):
            self.sql(bad);before=self.snapshot();self.assertIn('error',self.buy());self.assertEqual(before,self.snapshot());self.sql(restore)
        for table,event in (('items','INSERT'),('trade_receipts','INSERT'),('characters','UPDATE'),('item_allocator','UPDATE')):
            self.sql(f'CREATE TRIGGER abort_buy BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT,"weapon"); END')
            before=self.snapshot();self.assertIn('error',self.buy());self.assertEqual(before,self.snapshot());self.sql('DROP TRIGGER abort_buy')
        revision=self.saved()['revision']
        def attempt(_):
            request=dict(op='buy_stiletto',owner=1,revision=revision,npc_wire_id=self.npc['wire_id'],request_key='b'*32)
            p=subprocess.run([str(campaign.SERVER),'check-store','--save',str(self.path)],
                input=json.dumps(request)+'\n',encoding='utf-8',capture_output=True,timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if p.returncode:
                self.assertIn('save is already in use',p.stderr)
                return {'error':'save lease rejected concurrent process'}
            return json.loads(p.stdout.splitlines()[1])
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(attempt,range(4)))
        self.assertEqual(sum('ok' in r for r in results),1)
        self.assertEqual(self.sql('SELECT gold FROM characters'),[(925,)])
        self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(1,)])

    def test_append_to_accepted_city_population_is_atomic_and_legacy_hidden(self):
        self.sql("DELETE FROM npc_instances WHERE npc_key='M07/yahya'")
        karim=self.sql("SELECT * FROM npc_instances WHERE npc_key='M07/karim'")
        self.sql('CREATE TRIGGER abort_npc BEFORE INSERT ON npc_instances BEGIN SELECT RAISE(ABORT,"weapon"); END')
        before=self.snapshot();r=self.store(dict(op='npcs',owner=1,map='M07',city_supply=True))[0]
        self.assertIn('error',r);self.assertEqual(before,self.snapshot());self.sql('DROP TRIGGER abort_npc')
        rows=self.store(dict(op='npcs',owner=1,map='M07',city_supply=True))[0]['ok'];self.assertEqual(len(rows),2)
        self.assertEqual(self.sql("SELECT * FROM npc_instances WHERE npc_key='M07/karim'"),karim)
        before=self.snapshot();self.assertEqual(self.store(dict(op='npcs',owner=1,map='M07'))[0]['ok'],[]);self.assertEqual(before,self.snapshot())
        self.sql("DELETE FROM npc_instances WHERE npc_key='M07/karim'")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='npcs',owner=1,map='M07',city_supply=True))[0]);self.assertEqual(before,self.snapshot())

    def test_cancelled_or_expired_native_choice_never_spends(self):
        with self.running():
            for command in ('tp 6339 6935','home'):
                request=self.select();before=self.state['character']['gold']
                self.ok('command',text=command);self.packet(READY);self.packet(request)
                self.assertEqual(self.state['character']['gold'],before)
                self.assertEqual(self.sql('SELECT count(*) FROM items WHERE definition_id=59'),[(0,)])
                self.ok('command',text='travel m07');self.packet(READY)
                self.ok('command',text='tp 6323 6935');self.packet(READY)

    def test_full_bag_occupied_weapon_and_tampered_saved_equipment(self):
        used={s for (s,) in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-used:
            self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,135,1,0,?)',(120000000+slot,slot))
        before=self.snapshot();self.assertEqual(self.buy(),{'error':'bag is full'});self.assertEqual(before,self.snapshot())
        self.sql('DELETE FROM items WHERE definition_id=135')
        saved,item=self.buy()['ok']
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(130000000,1,50,1,1,16,5,'local_quest_dagger_v1')")
        before=self.snapshot()
        r=self.store(dict(op='move',owner=1,revision=saved['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[1,16]))[0]
        self.assertEqual(r,{'error':'destination occupied'});self.assertEqual(before,self.snapshot())
        # Explicitly unequip the dagger first; swapping never destroys it.
        self.store(dict(op='move',owner=1,revision=saved['revision'],wire_id=130000000,source=[1,16],destination=[0,41]))
        c=self.saved()
        self.assertIn('ok',self.store(dict(op='move',owner=1,revision=c['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[1,16]))[0])
        self.assertEqual(self.sql('SELECT container,slot FROM items WHERE definition_id=50'),[(0,41)])
        for bad,restore in (("color=4","color=5"),("quantity=2","quantity=1"),("origin_key='wrong'","origin_key='local_yahya_stiletto_v1'"),("container=2,slot=0","container=1,slot=16")):
            self.sql('UPDATE items SET '+bad+' WHERE definition_id=59');before=self.snapshot()
            self.assertIn('error',self.store(dict(op='get',slot=0))[0]);self.assertEqual(before,self.snapshot())
            self.sql('UPDATE items SET '+restore+' WHERE definition_id=59')

    def test_disabled_native_trading_keeps_vendor_as_read_only_dialogue(self):
        with fireball.FireballTests.running(self,(*campaign.FLAGS,'--native-dialogue')):
            before=self.snapshot()
            self.packet(target_action(2,self.npc['wire_id']))
            self.assertEqual(self.state['native']['action_key'],'잡화상 안내')
            self.assertIsNone(self.state['native']['verb'])
            self.packet(body_request('잡화상 안내'))
            self.assertEqual(self.snapshot(),before)


class SwordFamilyTests(unittest.TestCase):
    """Source requirements, native VM and transactional boundaries for new stock."""
    sql=StilettoTests.sql
    snapshot=StilettoTests.snapshot
    store=StilettoTests.store
    saved=StilettoTests.saved
    compat=StilettoTests.compat
    running=StilettoTests.running
    packet=StilettoTests.packet
    ok=StilettoTests.ok
    tick=StilettoTests.tick
    ORDER=(59,55,58,57,54,53,56,48,51,47,49,60,52)

    @classmethod
    def setUpClass(cls):
        fireball.FireballTests.setUpClass.__func__(cls)
        from resource_catalog import read_archive,tokenize
        entries=read_archive((ROOT/'runtime/Arcane.res').read_bytes())
        symbols={r[1]['value']:r[2]['value'] for r in tokenize(entries['definearcane.h']['raw'])
                 if len(r)==3 and r[0]['value']=='#define'}
        cls.original={}
        for row in tokenize(entries['property.inc']['raw']):
            if len(row)==79 and row[0]['value'].startswith('II_WPN_SWD_') and row[51]['value'] in ('=','EQP_SHIELD'):
                definition=int(symbols[row[0]['value']])
                if definition==62:continue # Special Dragon Slayer remains outside ordinary stock.
                cls.original[definition]=dict(name=row[1]['value'],strength=int(row[26]['value']),
                    level=int(row[44]['value']),price=int(row[23]['value'])//10)

    def setUp(self):
        StilettoTests.setUp(self)
        self.sql('UPDATE characters SET gold=10000')
        appearance=json.loads(self.sql('SELECT appearance FROM characters')[0][0])
        appearance[10]=3 # Original Sword specialist; only this race reaches51/61.
        self.sql('UPDATE characters SET appearance=?',(json.dumps(appearance),))

    def key(self,definition):
        row=self.original[definition]
        suffix='' if definition==59 else f", 힘{row['strength']}/검술{row['level']}"
        return f"{row['name']} 구입 ({row['price']}골드{suffix})"

    def buy(self,definition=58,**changes):
        r=dict(op='buy_sword',owner=1,revision=self.saved()['revision'],definition=definition,
               npc_wire_id=self.npc['wire_id'],request_key=f'{definition:032x}')
        r.update(changes)
        return self.store(r)[0]

    def move(self,item,source,destination):
        return self.store(dict(op='move',owner=1,revision=self.saved()['revision'],wire_id=item['wire_id'],
                               source=source,destination=destination))[0]

    def test_all_source_requirements_native_item_layout_and_full_roundtrip(self):
        self.assertEqual(set(self.original),{47,48,49,50,51,52,53,54,55,56,57,58,59,60})
        from native_codec import NativeCodec,OBJ
        for definition in self.ORDER:
            with self.subTest(definition=definition):
                row=self.original[definition]
                saved,item=self.buy(definition)['ok']
                self.assertEqual(self.sql('SELECT unit_price FROM trade_receipts WHERE definition_id=?',(definition,)),[(row['price'],)])
                for strength,level,valid in ((row['strength']-1,row['level'],False),
                                            (row['strength'],row['level']-1,False),
                                            (row['strength'],row['level'],True)):
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
                    self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[level],))
                    before=self.snapshot();moved=self.move(item,[0,item['slot']],[1,16])
                    if not valid:
                        self.assertIn('error',moved);self.assertEqual(before,self.snapshot());continue
                    self.assertIn('ok',moved)
                    raw=self.compat(op='player',character=moved['ok'],preview=False)
                    codec,*_=probe_equipment.fixture(raw,'equipment',16)
                    self.assertEqual(probe_equipment.native_player(codec),raw)
                    selected=codec.call(0x47c590,OBJ)
                    self.assertEqual(int.from_bytes(codec.uc.mem_read(selected+0x22,2),'little'),definition)
                    native=NativeCodec().player({0x20:(5,2),0x22:(definition,2),0x48:item['wire_id'],
                        0x9c:(1,2),0x9e:(5,1),0xa0:(0xffff,2),0xa4:(1,2),
                        0xa6:(0xffff,2),0xa8:(0xffff,2)},address=0x46da20)
                    self.assertEqual(self.compat(op='equipment',item=item,preview=False),native)
                    self.assertEqual(len(native),43)
                self.assertIn('ok',self.move(item,[1,16],[0,item['slot']]))
                before=self.snapshot();self.assertIn('error',self.buy(definition));self.assertEqual(before,self.snapshot())
        self.assertEqual(self.saved()['gold'],10000-sum(self.original[i]['price'] for i in self.ORDER))

    def test_receipt_collision_late_failure_invalid_stock_and_owner_never_partially_debit(self):
        for changes in (dict(definition=50),dict(definition=62),dict(definition=999),
                        dict(owner=2),dict(npc_wire_id=self.npc['wire_id']+123),dict(request_key='invalid')):
            before=self.snapshot();self.assertIn('error',self.buy(**changes));self.assertEqual(before,self.snapshot())
        self.sql('CREATE TRIGGER abort_sword BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,"sword"); END')
        before=self.snapshot();self.assertIn('error',self.buy());self.assertEqual(before,self.snapshot())
        self.sql('DROP TRIGGER abort_sword');self.assertIn('ok',self.buy(request_key='b'*32))
        before=self.snapshot();self.assertIn('error',self.buy(57,request_key='b'*32));self.assertEqual(before,self.snapshot())
        slot=next(i for i in self.saved()['items'] if i['definition_id']==58)['slot']
        for bad,restore in (("origin_key='local_yahya_stiletto_v1'","origin_key='local_yahya_sword58_v1'"),
                            ('quantity=2','quantity=1'),('container=2,slot=3',f'container=0,slot={slot}')):
            self.sql('UPDATE items SET '+bad+' WHERE definition_id=58');before=self.snapshot()
            self.assertIn('error',self.store(dict(op='get',slot=0))[0]);self.assertEqual(before,self.snapshot())
            self.sql('UPDATE items SET '+restore+' WHERE definition_id=58')

    def test_all_stock_original_menu_choices_issue_exact_intent_and_purchase_once(self):
        categories={'입문 검':(59,55,58),'중급 검':(57,54,53),
                    '상급 검':(56,48,51,47),'양손검':(49,60,52)}
        self.check_native_catalog(categories, self.ORDER,
            lambda spec:f"{spec['price']}골드에 구입",
            lambda spec:f"{spec['name']}: {spec['price']}골드 / 착용 힘{spec['strength']}·검술{spec['level']}. 구입을 선택하면 가방에 지급됩니다.")

    def check_native_catalog(self, categories, order, confirmation_key, product_notice):
        from arcane.arcane_protocol import ArchiveReader
        with self.running():
            for definition in order:
                opening=self.packet(target_action(2,self.npc['wire_id']))
                listing=ArchiveReader(bytes.fromhex(opening['frames'][0])[20:])
                keys=[listing.cstring().decode('cp949') for _ in range(struct.unpack('<H',listing.read(2))[0])]
                self.assertEqual(len(keys),len(set(keys)))
                self.assertLessEqual(len(keys),192)
                before=self.snapshot()
                player=self.state['character']['object_id'];npc=self.npc['wire_id']
                with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
                    scope=runpy.run_path(str(ROOT/'inspection/astra-native-economy/setevent_probe.py'))
                codec=scope['c'];arc=scope['ARC'];buf=scope['BUF']
                # The old dialog-only fixture leaves PLAYER's vtable zero.
                # Live-row sweep calls CObj's original removed flag getter at
                # vtable+0x0c (4678d0 reads +0x30), as it does for the NPC.
                codec.put(scope['PLAYER'],codec.get(scope['NPC']))
                codec.put(scope['PLAYER']+0x48,player);codec.put(scope['PLAYER']+0x3cb0,npc)
                codec.put(0x533510,player);codec.put(scope['NPC']+0x48,npc)
                codec.call(0x4c2b00,0x58dd1c,[scope['NPC']])
                def dispatch(frames):
                    for frame_hex in frames:
                        payload=bytes.fromhex(frame_hex)[9:]
                        codec.uc.mem_write(buf,payload);codec.put(arc+0x14,1)
                        codec.put(arc+0x24,buf);codec.put(arc+0x28,buf+len(payload))
                        try:
                            codec.call(0x437350,0x58cc88,[arc,0x1203],instruction_limit=2000000)
                        except ValueError as exc:
                            from unicorn.x86_const import UC_X86_REG_EIP
                            self.fail(f'{exc}; pc={codec.uc.reg_read(UC_X86_REG_EIP):x}; heap={codec.heap:x}; trail={list(scope["trail"])}')
                        self.assertEqual(codec.get(arc+0x24),buf+len(payload))
                    codec.call(0x48ac70,scope['UI']) # Original per-frame removed-row sweep.
                def shown(expected,notice=None):
                    table=codec.get(scope['NPC']+0x3f84)
                    enabled=[key for i,key in enumerate(keys) if key!='#init' and codec.get(codec.get(table+i*4)+8)]
                    self.assertCountEqual(enabled,expected)
                    self.assertLessEqual(len(enabled),8)
                    self.assertEqual(codec.get(scope['UI']+0x1c0),len(expected))
                    # Each shadow triplet must contain the entire key: never
                    # rejoin wrapped lines to conceal a layout failure.
                    for key in expected:
                        self.assertEqual(scope['drawn'].count(key.encode('cp949')),3,
                                         (key,[s.decode('cp949') for s in scope['drawn']]))
                    drawing=list(scope['drawn'])
                    if notice:
                        for _ in range(3):drawing.remove(notice.encode('cp949'))
                    self.assertEqual(len(drawing),len(expected)*3,
                                     [v.decode('cp949') for v in drawing])
                def navigate(key,expected,cached=False):
                    scope['drawn'].clear();scope['order'].clear()
                    fetches=len(scope['seen'])
                    codec.call(0x44b720)
                    result=codec.call(0x413220,scope['NPC']+0x3f7c,[keys.index(key),0,0,player,npc])
                    self.assertEqual(result,1 if cached else 0)
                    if cached:
                        self.assertEqual(len(scope['seen']),fetches)
                        # Original mouse handler 4bce3c..4bcf1f refreshes rows
                        # after a cached script returns 1 without a new packet.
                        codec.call(0x413250,scope['NPC']+0x3f7c,[scope['UI'],scope['PLAYER']],instruction_limit=2000000)
                        codec.call(0x48bf10,scope['UI'],[scope['PLAYER'],1])
                        codec.call(0x48ac70,scope['UI'])
                    else:
                        self.assertEqual(scope['seen'][-1],key)
                        dispatch(self.packet(body_request(key))['frames'])
                    self.assertEqual(scope['order'],[])
                    self.assertEqual(before,self.snapshot())
                    self.assertIsNone(self.state['native']['intent'])
                    spec=next((r for r in self.original.values() if r['name']==key),None)
                    notice=product_notice(spec) if spec and not cached else None
                    shown(expected,notice)
                scope['drawn'].clear()
                dispatch(opening['frames'][:1])
                armor_categories=['가죽 방어구','스튜드 방어구','체인 방어구','밴디드 방어구','스케일 방어구','플레이트 방어구']
                has_armor=any(key in categories for key in armor_categories)
                root_keys=['검','도끼','둔기·스태프','창']+(['활·석궁'] if self.state.get('bow_projectiles') is not None else [])+(['방어구'] if has_armor else [])+['닫기']
                shown(root_keys)
                category=next(k for k,v in categories.items() if definition in v)
                family=('방어구' if category in armor_categories else '활·석궁' if category.endswith((' 활',' 석궁')) else '창' if category.endswith(' 창') else '둔기·스태프' if '둔기' in category or category=='지팡이' else '도끼' if '도끼' in category else '검')
                family_keys=(armor_categories if family=='방어구' else list(categories))+['장비 목록','닫기']
                if family=='활·석궁':family_keys[-2:-2]=['화살20개 20G','볼트20개 20G']
                if family:navigate(family,family_keys)
                products=[self.original[i]['name'] for i in categories[category]]+['장비 목록','닫기']
                name=self.original[definition]['name']
                confirm=confirmation_key(self.original[definition])
                confirmation=[confirm,category,'장비 목록','닫기']
                navigate(category,products)
                navigate(name,confirmation)
                navigate(category,products,cached=True)
                navigate('장비 목록',root_keys)
                if family:navigate(family,family_keys,cached=True)
                navigate(category,products,cached=True)
                navigate(name,confirmation,cached=True)
                # Duplicate/late replies cannot replace a cached navigation body.
                saved_rows=codec.get(scope['UI']+0x1c0)
                dispatch(self.packet(body_request(name))['frames'])
                self.assertEqual(codec.get(scope['UI']+0x1c0),saved_rows)
                self.assertEqual(codec.call(0x413220,scope['NPC']+0x3f7c,[keys.index(confirm),0,0,player,npc]),0)
                body=self.packet(body_request(confirm))
                self.assertEqual(before,self.snapshot())
                scope['order'].clear();dispatch(body['frames'])
                request=intent_request(self.state['native']['intent']['token'])
                self.assertEqual(scope['order'],[('wire',request.hex()),('exit383',)])
                self.packet(request);committed=self.snapshot();self.packet(request)
                self.assertEqual(committed,self.snapshot())
                self.assertIn(definition,[i['definition_id'] for i in self.state['character']['items']])
                self.packet(struct.pack('<I',0x383))
        self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(len(order),)])

    def test_catalog_reading_does_not_spend_and_purchase_intent_still_expires(self):
        with self.running():
            self.packet(target_action(2,self.npc['wire_id']))
            before=self.snapshot()
            self.packet(body_request('입문 검'))
            self.tick(90)
            self.packet(body_request('나이프'))
            self.assertIsNone(self.state['native']['intent'])
            self.assertEqual(before,self.snapshot())
            self.packet(body_request('21골드에 구입'))
            intent=dict(self.state['native']['intent'])
            self.assertAlmostEqual(intent['expires'],self.now+30)
            self.packet(body_request('양손검'))
            self.assertEqual(self.state['native']['intent'],intent)
            self.tick(31)
            self.packet(intent_request(intent['token']))
            self.assertEqual(before,self.snapshot())
            self.packet(struct.pack('<I',0x383))
            self.packet(target_action(2,self.npc['wire_id']))
            self.tick(301)
            self.packet(body_request('나이프'))
            self.assertFalse(self.state['native'] and self.state['native']['intent'])
            self.assertEqual(before,self.snapshot())

    def test_two_handed_shield_exclusion_in_both_orders_and_tampered_reload(self):
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[50],))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[40],))
        _,sword=self.buy(49)['ok']
        self.sql("INSERT INTO items VALUES(140000001,1,113,1,1,17,5,'local_quest_buckler_v1')")
        buckler=next(i for i in self.saved()['items'] if i['definition_id']==113)
        before=self.snapshot()
        self.assertEqual(self.move(sword,[0,sword['slot']],[1,16]),{'error':'two-handed sword excludes shield'})
        self.assertEqual(before,self.snapshot())
        self.assertIn('ok',self.move(buckler,[1,17],[0,41]))
        self.assertIn('ok',self.move(sword,[0,sword['slot']],[1,16]))
        before=self.snapshot()
        self.assertEqual(self.move(buckler,[0,41],[1,17]),{'error':'two-handed sword excludes shield'})
        self.assertEqual(before,self.snapshot())
        self.sql('UPDATE items SET container=1,slot=17 WHERE definition_id=113')
        before=self.snapshot()
        self.assertEqual(self.store(dict(op='get',slot=0))[0],{'error':'two-handed sword excludes shield'})
        self.assertEqual(before,self.snapshot())
        self.sql('UPDATE items SET container=0,slot=41 WHERE definition_id=113')
        self.assertIn('ok',self.move(sword,[1,16],[0,sword['slot']]))
        self.assertIn('ok',self.move(buckler,[0,41],[1,17]))

    def test_two_handed_female_world_damage_growth_and_bag_recovery(self):
        appearance=json.loads(self.sql('SELECT appearance FROM characters')[0][0]);appearance[4]=1
        self.sql('UPDATE characters SET appearance=?',(json.dumps(appearance),))
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[50],))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[40],))
        _,sword=self.buy(49)['ok']
        with self.running():
            c=self.state['character']
            self.packet(pickup(sword,c['object_id']));self.packet(place(sword,1,16,1))
            self.ok('command',text='home');self.packet(READY)
            target=next(t for t in self.state['targets'] if t['definition_id']==205)
            self.assertGreater(target['hp'],39)
            self.ok('command',text=f"tp {target['x']} {target['y']}");self.packet(READY)
            before=self.state['character']['knowledge_xp'][18]
            self.ok('attack',target=target['wire_id'])
            self.assertEqual(self.state['character']['knowledge_xp'][18],before+10)
            remaining=next(t for t in self.state['targets'] if t['wire_id']==target['wire_id'])
            self.assertEqual(remaining['hp'],target['hp']-39)
            equipped=next(i for i in self.state['character']['items'] if i['definition_id']==49)
            self.packet(pickup(equipped,c['object_id']));self.packet(place(equipped,0,0,3))
        self.assertEqual(next(i for i in self.saved()['items'] if i['definition_id']==49)['container'],0)

    def test_two_handed_world_rejection_clears_cursor_and_preserves_both_items(self):
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[50],))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[40],))
        _,sword=self.buy(49)['ok']
        self.sql("INSERT INTO items VALUES(140000001,1,113,1,1,17,5,'local_quest_buckler_v1')")
        with self.running():
            c=self.state['character'];before=self.snapshot()
            self.packet(pickup(sword,c['object_id']));self.packet(place(sword,1,16,1))
            self.assertEqual(before,self.snapshot());self.assertIsNone(self.state['held_item'])
            buckler=next(i for i in self.state['character']['items'] if i['definition_id']==113)
            self.packet(pickup(buckler,c['object_id']));self.packet(place(buckler,0,0,3))
            self.packet(pickup(sword,c['object_id']));self.packet(place(sword,1,16,1))
            buckler=next(i for i in self.state['character']['items'] if i['definition_id']==113)
            before=self.snapshot()
            self.packet(pickup(buckler,c['object_id']));self.packet(place(buckler,1,17,1))
            self.assertEqual(before,self.snapshot());self.assertIsNone(self.state['held_item'])
        with self.running():
            self.assertIn((49,1,16),self.sql('SELECT definition_id,container,slot FROM items'))
            self.assertEqual(self.sql('SELECT container FROM items WHERE definition_id=113'),[(0,)])

    def test_specialist_knowledge_cap_blocks_two_handed_level_fifty_one(self):
        appearance=json.loads(self.sql('SELECT appearance FROM characters')[0][0]);appearance[10]=0
        self.sql('UPDATE characters SET appearance=?',(json.dumps(appearance),))
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[58],))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[50],))
        _,sword=self.buy(60)['ok'];before=self.snapshot()
        self.assertEqual(self.move(sword,[0,sword['slot']],[1,16]),{'error':'sword requirements not met'})
        self.assertEqual(before,self.snapshot())
        appearance[10]=3;self.sql('UPDATE characters SET appearance=?',(json.dumps(appearance),))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[51],))
        self.assertIn('ok',self.move(sword,[0,sword['slot']],[1,16]))

    def test_menu_selection_binds_definition_and_rejects_other_merchant_and_expired_intent(self):
        with self.running():
            self.packet(target_action(2,self.npc['wire_id']))
            self.packet(body_request(self.key(58)))
            chosen=dict(self.state['native']['intent'])
            before=self.snapshot()
            self.packet(body_request(self.key(57)))
            self.assertEqual(self.state['native']['intent'],chosen)
            self.assertEqual(before,self.snapshot())
            self.packet(intent_request(chosen['token']))
            self.assertEqual(self.sql('SELECT definition_id FROM trade_receipts'),[(58,)])
            self.packet(struct.pack('<I',0x383))
            self.packet(target_action(2,self.npc['wire_id']))
            self.packet(body_request(self.key(57)))
            expired=intent_request(self.state['native']['intent']['token'])
            self.ok('command',text='home');self.packet(READY)
            before=self.snapshot();self.packet(expired);self.assertEqual(before,self.snapshot())
            self.ok('command',text='tp 2683 4701');self.packet(READY)
            kelly=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/pharmacist'")[0][0]
            self.packet(target_action(2,kelly));before=self.snapshot()
            self.packet(body_request(self.key(57)))
            for key in ('입문 검','나이프','21골드에 구입'):
                self.packet(body_request(key))
            self.assertFalse(self.state['native']['intent'])
            self.assertEqual(before,self.snapshot())
            self.assertEqual(self.sql('SELECT definition_id FROM trade_receipts'),[(58,)])

    def test_new_sword_world_drag_cancel_equip_attack_level_recheck_and_reload(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[5],))
        with self.running():
            self.packet(target_action(2,self.npc['wire_id']));self.packet(body_request(self.key(58)))
            self.packet(intent_request(self.state['native']['intent']['token']));self.packet(struct.pack('<I',0x383))
            c=self.state['character'];item=next(i for i in c['items'] if i['definition_id']==58)
            self.packet(pickup(item,c['object_id']));self.packet(place(item,2,0,3))
            self.assertEqual(next(i for i in self.state['character']['items'] if i['wire_id']==item['wire_id'])['container'],0)
            self.packet(pickup(item,c['object_id']));self.packet(place(item,1,16,1))
            self.ok('command',text='home');self.packet(READY)
            self.ok('command',text='tp 4304 3696');self.packet(READY)
            target=next(t for t in self.state['targets'] if t['definition_id']==205)
            self.ok('command',text=f"tp {target['x']} {target['y']}");self.packet(READY)
            before=self.state['character']['knowledge_xp'][18]
            self.ok('attack',target=target['wire_id'])
            self.assertEqual(self.state['character']['knowledge_xp'][18],before+10)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(EXPERIENCE[4],))
        with self.running():
            self.assertEqual(next(i for i in self.state['character']['items'] if i['definition_id']==58)['container'],1)
            target=next(t for t in self.state['targets'] if t['definition_id']==205)
            self.ok('command',text=f"tp {target['x']} {target['y']}");self.packet(READY)
            before=self.snapshot();self.ok('attack',target=target['wire_id']);self.assertEqual(before,self.snapshot())
