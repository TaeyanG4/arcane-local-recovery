"""Version 1.1.0: world differential tests plus explicit full-HP notice boundary.

Disposable DBs; no GUI. Python v21 keeps its historical potion exception.
"""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import queue
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from arcane.character_store import CharacterStore, LOCAL_EQUIPMENT
from arcane.field_catalog import FieldCatalog, FIELD_DIR, TravelError
from arcane.local_world import LocalWorld
from arcane.arcane_protocol import cstring
from arcane.shop_protocol import stock_body
from arcane.world_protocol import batch, event, message
from test_local_world import APPEARANCE, move_action, target_action
from test_native_menu import body_request, intent_request
from test_native_shop import buy_wire
from test_native_sell import sell_wire
from test_named_npcs import place_for_npc

ROOT=Path(__file__).resolve().parents[1]
READY=struct.pack('<IH',0x370,65535)

def pickup(item,owner,count=None):
    return struct.pack('<IB5I',0x23e,0,item['wire_id'],item['wire_id'],item['definition_id'],item['quantity'] if count is None else count,owner)
def place(item,destination,slot,source,other=0x7fffffff,operation=0):
    return struct.pack('<IBIIBBBB',0x232,0,item['wire_id'],other,operation,destination,slot,source)
def cat_action():
    return struct.pack('<IHHB',0x231,4208,3696,0)+b'\x19\x04O\x01\x07Y'+struct.pack('<H',1270)+b'\x19\0\x19'

class RustWorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-world-check.exe' if os.name=='nt' else 'arcane-world-check')
        if not cls.binary.is_file(): raise unittest.SkipTest('Rust world diagnostic absent; run --suite rust')
        if not (FIELD_DIR/'K07.fld').is_file(): raise unittest.SkipTest('preserved fields required for world integration')
        cls.catalog=FieldCatalog()

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.py_path=Path(self.temp.name)/'python.sqlite3'; self.rs_path=Path(self.temp.name)/'rust.sqlite3'
        self.store=CharacterStore(self.py_path)
        self.character=self.store.claim_grant(self.store.create(0,'월드검사',APPEARANCE)['id'])
        self.monotonic=100.0; self.epoch_ms=1000000

    @contextmanager
    def running(self,native=False,deterministic=True,shop=False,sell=False,session=7):
        with closing(sqlite3.connect(self.py_path)) as source,closing(sqlite3.connect(self.rs_path)) as target: source.backup(target)
        self.out=[]
        self.world=LocalWorld(self.store.get(0),self.store,self.out.append,lambda _:None,
            clock=lambda:self.monotonic,wall_clock=lambda:self.epoch_ms/1000,catalog=self.catalog,
            native_dialogue=native,native_shop=shop,native_sell=sell,session_id=session)
        key_patch=None
        if native and deterministic:
            tokens=iter(range(1000,10000))
            self.world._native_token=lambda:(next(tokens),next(tokens))
        if deterministic:
            import secrets
            real_token_hex=secrets.token_hex;keys=iter(range(1,10000));chat_keys=iter(range(1,10000))
            key_patch=mock.patch('arcane.local_world.secrets.token_hex',side_effect=lambda n=None:
                f'{next(keys):032x}' if n==16 else f'{next(chat_keys):08x}' if n==4 else real_token_hex(n))
            key_patch.start()
        p=subprocess.Popen([str(self.binary),'--save',str(self.rs_path),'--fields',str(FIELD_DIR)]
            +(['--native-dialogue'] if native else [])+(['--deterministic-tokens'] if deterministic else [])
            +(['--native-shop'] if shop else [])+(['--native-sell'] if sell else [])+['--session',str(session)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        lines=queue.Queue()
        def read():
            for line in p.stdout: lines.put(line)
        reader=threading.Thread(target=read,daemon=True); reader.start()
        def request(data):
            p.stdin.write(json.dumps(dict(data,monotonic=self.monotonic,epoch_ms=self.epoch_ms))+'\n');p.stdin.flush()
            return json.loads(lines.get(timeout=10))
        self.request=request
        try:
            self.assertEqual(json.loads(lines.get(timeout=10)),{'ready':True})
            yield
            def snapshot(path):
                with closing(sqlite3.connect(path)) as db:
                    tables=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                    result={}
                    for table in tables:
                        cursor=db.execute('SELECT * FROM "'+table.replace('"','""')+'"')
                        columns=[d[0] for d in cursor.description]
                        def normalize(key,value):
                            if key=='completion_receipt' and value is not None:
                                self.assertRegex(value,r'^[0-9a-f]{24}$');return '<receipt>'
                            if key in ('accepted_at','completed_at') and value is not None:
                                self.assertRegex(value,r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$');return '<timestamp>'
                            return value
                        result[table]=sorted([tuple(normalize(key,value) for key,value in zip(columns,row) if key not in ('created_at','updated_at')) for row in cursor],key=repr)
                    return result
            self.assertEqual(snapshot(self.rs_path),snapshot(self.py_path))
        finally:
            if key_patch is not None:key_patch.stop()
            p.stdin.close()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill();p.wait();self.fail('world diagnostic did not close')
            reader.join(timeout=5);p.stdout.close()
            err=p.stderr.read();p.stderr.close();self.assertEqual(p.returncode,0,err)

    def check(self,op,expected_full_hp_notice=False,**args):
        self.out.clear(); error=None; handled=True
        try:
            if op=='enter':self.world.enter()
            elif op=='tick':self.world.tick()
            elif op=='attack':self.world.attack(args.get('target'))
            elif op=='heal':self.world.heal()
            elif op=='command':self.world.command(args['text'])
            elif op=='packet':
                raw=bytes.fromhex(args['hex']);handled=self.world.packet(struct.unpack_from('<I',raw)[0],raw)
            elif op=='travel':
                kind=args['kind']; keywords={}
                if kind=='entry':keywords['local']=args['local']
                elif kind=='edge':keywords['edge_transition']=True
                elif kind=='teleport':keywords.update(local=True,teleport_entry=tuple(args['point']))
                elif kind=='portal':keywords['portal']=next(p for p in self.catalog.portals(self.world.character['map']) if p.event_id==args['portal'])
                self.world.travel(self.catalog.get(args['destination']),args['direction'],**keywords)
            elif op!='state':raise AssertionError('unknown test operation')
        except Exception as exc: error=exc
        actual=self.request(dict(op=op,**args))
        if error is not None:
            if expected_full_hp_notice:
                # Current Rust intentionally reports a harmless no-op instead
                # of Python v21's exception. Every state/DB comparison below
                # still applies, including the live menu and item quantities.
                self.assertEqual(str(error),'생명력이 이미 가득 찼습니다.')
                self.assertIn('ok',actual);result=actual['ok'];state=result['state']
                self.assertTrue(result['handled'])
                self.assertEqual(result['frames'],[message(self.world.player_id,'HP가 가득 차 있어 힐링포션을 사용하지 않았습니다.').hex()])
            else:
                self.assertIn('error',actual,str(error));state=actual['state']
        else:
            self.assertFalse(expected_full_hp_notice,'legacy oracle did not reject a full-HP potion')
            self.assertIn('ok',actual);result=actual['ok'];state=result['state']
            expected = list(self.out)
            if op == 'packet' and len(raw) == 8 and raw[:4] == struct.pack('<I', 0x32c):
                corpse_id = struct.unpack_from('<I', raw, 4)[0]
                corpse = self.world.corpses.get(corpse_id)
                item = self.store.corpse_item(corpse) if corpse is not None else None
                if item is not None:
                    body = bytearray(stock_body(corpse_id, item['wire_id'], 1, 135))
                    legacy = batch(self.world.player_id, [event(corpse_id, 0x46, body[1:])])
                    # Python v21 remains frozen at palette00. Original event46
                    # copies this field to item+9e; the full reader uses ff for
                    # undyed food. Compare every byte against that native fix.
                    self.assertEqual(body[257], 0)
                    body[257] = 0xff
                    native = batch(self.world.player_id, [event(corpse_id, 0x46, body[1:])])
                    expected = [native if p == legacy else p for p in expected]
            self.assertEqual(result['frames'],[p.hex() for p in expected],op)
            if op=='packet': self.assertEqual(result['handled'],handled)
        c=self.world.character
        for key in ('id','slot','object_id','map','x','y','z','hp','mp','battle_mode','revision','gold','experience','kills','base_points','knowledge_xp'):
            self.assertEqual(state['character'][key],json.loads(json.dumps(c[key])),key)
        item_keys=('wire_id','definition_id','quantity','container','slot','color')
        self.assertEqual(state['character']['items'],[{key:item[key] for key in item_keys} for item in c['items']])
        self.assertEqual(state['ready'],self.world.ready)
        self.assertEqual(state['pending_map'],self.world.pending['field'].id if self.world.pending else None)
        self.assertEqual(state['portal_occupied'],sorted(self.world.portal_occupied))
        expected_origin=None if self.world.teleport_origin is None else [self.world.teleport_origin[0],list(self.world.teleport_origin[1:])]
        self.assertEqual(state['teleport_origin'],expected_origin)
        self.assertEqual(state['client_effects'],{str(k):v for k,v in self.world.client_effects.items()})
        held=self.world.held_item
        expected_held=None if held is None else {k:held[k] for k in item_keys}
        if held and 'corpse_id' in held:expected_held['corpse_id']=held['corpse_id']
        self.assertEqual(state['held_item'],expected_held)
        self.assertEqual(state['open_corpse_id'],self.world.open_corpse_id)
        self.assertEqual(state['native'],json.loads(json.dumps(self.world.native,default=lambda v:sorted(v))))
        self.assertEqual(state['shop'],json.loads(json.dumps(self.world.shop)))
        self.assertEqual(state['interaction'],json.loads(json.dumps(self.world.interaction)))
        for key in ('motion_mode','speed_multiplier','speed_bonus'):self.assertEqual(state[key],getattr(self.world,key),key)
        for actual_rows,target in [(state['targets'],list(self.world.targets.values())),(state['corpses'],list(self.world.corpses.values()))]:
            self.assertEqual({r['wire_id'] for r in actual_rows},{r['wire_id'] for r in target})
            for row in actual_rows:
                expected=next(r for r in target if r['wire_id']==row['wire_id'])
                self.assertEqual(row,{k:expected[k] for k in row})
        return actual

    def packet(self,payload,**expected):return self.check('packet',hex=payload.hex(),**expected)
    def chat(self,text,opcode=0x320):return self.packet(struct.pack('<I',opcode)+cstring(text))
    def enter(self):self.check('enter');self.packet(READY)
    def arrival(self,x,y,z=0):return self.packet(struct.pack('<Iiii',0x239,x,y,z))
    def travel(self,destination,kind='entry',**args):
        return self.check('travel',destination=destination,direction=args.pop('direction',0),kind=kind,
                          **(dict(local=False) if kind=='entry' else {}),**args)

    def advance(self,seconds,wall=True):
        self.monotonic+=seconds
        if wall:self.epoch_ms+=round(seconds*1000)

    def approach(self):
        target=min(self.world.targets.values(),key=lambda r:r['spawn_key'])
        self.arrival(target['x'],target['y'],target['z'])
        return target['wire_id']

    def kill(self,target):
        while target in self.world.targets:
            self.advance(1);self.check('attack',target=target)
        return self.world.corpses[target]

    def menu_open(self,key='K07/instructor'):
        npc=next(n for n in self.world.npc_rows if n['npc_key']==key)
        self.packet(target_action(2,npc['wire_id']))
        return self.world.native

    def menu_choose(self,key):
        self.packet(body_request(key))
        return self.world.native['intent']['token']

    def menu_ack(self):self.packet(struct.pack('<I',0x383))

    def test_chat_packet_echo_help_aliases_whitespace_and_malformed(self):
        with self.running():
            self.enter()
            for i,text in enumerate(('help','/HELP','!!!where','//기록',' \t위치 \r\n','\x1cwhere\x1f',
                                     'hello world','가'*140,'','/unsupported','! help','stats extra')):
                self.chat(text,0x320 if i%2 else 0x228)
            self.assertEqual(len(self.out),1)
            for raw in (struct.pack('<I',0x320),struct.pack('<I',0x228)+b'\x01\x81',
                        struct.pack('<I',0x320)+cstring('where')+b'x'):
                self.assertIn('error',self.packet(raw))

    def test_chat_before_ready_and_during_map_load_cannot_mutate(self):
        with self.running():
            self.check('enter');revision=self.world.character['revision']
            for command in ('talk instructor','quest','shop','buy token 1','sell meat','attack','heal','home',
                            'speed 4','tp 4000 3000','jump e','go s','travel l12','train','loot'):
                self.chat(command);self.assertEqual(self.world.character['revision'],revision)
            for command in ('where','stats','help','map'):self.chat(command)
            self.packet(READY);self.chat('travel l12');self.assertIsNotNone(self.world.pending)
            revision=self.world.character['revision']
            for command in ('save','home','buy 00000001 1','speed 4','where'):
                self.chat(command);self.check('command',text=command);self.assertFalse(self.out)
            self.assertEqual(self.world.character['revision'],revision);self.packet(READY)

    def test_chat_legacy_npc_click_opens_conversation_and_distance_guard(self):
        with self.running():
            self.enter();npc=next(n['wire_id'] for n in self.world.npc_rows if n['npc_key']=='K07/instructor')
            self.packet(target_action(2,npc));self.assertEqual(self.world.interaction['open_epoch'],1)
            self.chat('talk 수련 조교');self.assertEqual(self.world.interaction['open_epoch'],2)
            self.chat('talk jamie');self.assertEqual(self.world.interaction['open_epoch'],2)
            self.arrival(4500,3900);self.assertIsNone(self.world.interaction)
            self.chat('talk instructor');self.assertIsNone(self.world.interaction)
            self.chat('quest accept');self.assertIsNone(self.store.quest_status(self.character['id'])[0])

    def test_chat_full_quest_and_rewards_use_same_atomic_services(self):
        with self.store.connect() as db:
            for slot in (2,3,4):
                identity=self.store._allocate_wire_id(db)
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',(identity,self.character['id'],slot))
        with self.running(native=True,shop=True):
            self.enter();self.chat('quest');self.chat('talk instructor')
            for command in ('quest reward','quest dagger','quest turnin','quest unknown','quest accept',
                            'quest accept','quest turnin','quest','quest reward','quest reward','quest dagger','quest dagger','quest status'):
                self.chat(command)
            self.assertEqual(self.world.character['gold'],750)
            self.assertTrue({113,50}<={i['definition_id'] for i in self.world.character['items']})

    def test_chat_quest_missing_meat_and_save_revision(self):
        with self.running():
            self.enter();self.chat('talk instructor');self.chat('quest accept');self.chat('quest turnin')
            revision=self.world.character['revision'];self.chat('save')
            self.assertEqual(self.world.character['revision'],revision+1)
            self.assertIsNotNone(self.world.interaction);self.chat('quest status')

    def test_chat_buy_quote_invalid_requests_replay_and_old_token(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();self.chat('talk KELLY');self.chat('shop kelly');q=self.world.interaction['quote'];token=q['token']
            for text in ('buy','buy x','buy x １','buy x -1','buy x 001','buy x 1',f'buy {token} 0',f'buy {token} 4'):
                self.chat(text);self.assertEqual(self.world.character['gold'],500)
            self.chat(f'buy {token} 2');self.assertEqual(self.world.character['gold'],450)
            self.assertIsNone(self.world.interaction['quote']);self.chat('shop');new=self.world.interaction['quote']
            self.chat(f'buy {token} 2');self.assertEqual(self.world.interaction['quote'],new)
            self.chat(f'buy {new["token"]} 1');self.assertEqual(self.world.character['gold'],425)
            self.chat('shop');self.assertIsNone(self.world.interaction['quote'])

    def test_chat_buy_new_stack_quick_refill_and_potion_sale(self):
        self.shop_setup(quantity=0)
        with self.running():
            self.enter();self.chat('talk kelly');self.chat('shop');q=self.world.interaction['quote']
            self.chat(f'buy {q["token"]} 3')
            item=next(i for i in self.world.character['items'] if i['definition_id']==191)
            self.packet(pickup(item,self.world.player_id));self.packet(place(item,2,5,1))
            self.chat('talk kelly');self.chat('shop');q=self.world.interaction['quote']
            self.chat(f'buy {q["token"]} 2');self.assertEqual(self.world.character['gold'],375)
            self.chat('sell POTION');q=self.world.interaction['quote'];self.assertEqual(q['quantity'],5)
            self.chat(f'sell {q["token"]}');self.assertEqual(self.world.character['gold'],425)
            self.chat(f'sell {q["token"]}');self.assertEqual(self.world.character['gold'],425)

    def test_chat_sell_meat_quote_stale_replay_and_reselect(self):
        self.shop_setup(sell=True)
        with self.running():
            self.enter();self.chat('talk olga');self.chat('shop olga');self.chat('sell potion');self.chat('sell meat')
            q=self.world.interaction['quote'];self.chat('sell invalid');self.assertEqual(self.world.interaction['quote'],q)
            self.chat(f'sell {q["token"]}');self.assertEqual(self.world.character['gold'],508)
            self.chat('sell meat');new=self.world.interaction['quote'];self.chat(f'sell {q["token"]}')
            self.assertEqual(self.world.interaction['quote'],new)
            self.chat(f'sell {new["token"]}');self.assertEqual(self.world.character['gold'],516)
            self.chat('sell meat')

    def test_chat_quote_movement_save_reselection_and_timeout(self):
        self.shop_setup()
        with self.running():
            self.enter();self.chat('talk kelly');self.chat('shop');q=self.world.interaction['quote']
            self.arrival(self.world.character['x']+8,self.world.character['y'])
            self.assertIsNotNone(self.world.interaction);self.assertIsNone(self.world.interaction['quote'])
            self.chat(f'buy {q["token"]} 1');self.chat('shop');q=self.world.interaction['quote']
            self.chat('save');self.assertEqual(self.world.interaction['quote'],q)
            self.chat(f'buy {q["token"]} 1');self.assertEqual(self.world.character['gold'],500)
            self.chat('talk kelly');self.assertIsNone(self.world.interaction['quote']);self.chat('shop');q=self.world.interaction['quote']
            self.advance(30);self.chat(f'buy {q["token"]} 1');self.assertIsNone(self.world.interaction)
            self.chat('talk kelly');self.advance(30);self.check('tick');self.assertIsNone(self.world.interaction)

    def test_chat_native_window_conflict_then_clean_reopen(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();self.chat('talk kelly');self.chat('shop');self.assertIsNotNone(self.world.interaction)
            self.menu_open('K07/pharmacist');self.assertIsNone(self.world.interaction)
            self.chat('shop kelly');self.assertEqual(self.world.native['state'],'CLOSING')
            self.chat('talk kelly');self.assertIsNone(self.world.interaction);self.menu_ack()
            self.chat('talk kelly');self.assertIsNotNone(self.world.interaction)
            self.menu_open('K07/pharmacist');self.chat('quest status');self.assertEqual(self.world.native['state'],'OPEN')
            self.chat('quest accept');self.assertEqual(self.world.native['state'],'CLOSING')

    def test_chat_inventory_map_and_equipment_guards(self):
        self.shop_setup()
        with self.running():
            self.enter();self.chat('talk kelly');self.chat('shop')
            item=next(i for i in self.world.character['items'] if i['definition_id']==803)
            self.packet(pickup(item,self.world.player_id));self.assertIsNone(self.world.interaction)
            self.chat('buy invalid 1');self.assertIsNone(self.world.held_item)
            self.chat('talk kelly');self.chat('map');self.assertIsNone(self.world.interaction)
            self.chat('talk kelly');self.chat('home');self.assertIsNone(self.world.interaction)

    def test_chat_held_equipment_blocks_commands_without_cancelling_drag(self):
        self.equipment_fixture()
        with self.running():
            self.enter();item=next(i for i in self.world.character['items'] if i['definition_id']==113)
            self.packet(pickup(item,self.world.player_id));revision=self.world.character['revision']
            for command in ('shop','buy token 1','sell meat','quest accept','go s','travel l12','tp 4000 3000','home','heal','map','loot','attack'):
                self.chat(command);self.assertIsNotNone(self.world.held_item)
                self.assertEqual(self.world.character['revision'],revision);self.assertIsNone(self.world.pending)
            self.packet(struct.pack('<IBII',0x230,0,item['wire_id'],1));self.assertIsNone(self.world.held_item)

    def test_chat_system_entropy_quote_tokens_are_unique_read_only(self):
        self.shop_setup(sell=True)
        with self.running(deterministic=False):
            self.enter();keys=set();revision=self.world.character['revision']
            self.request({'op':'command','text':'talk olga'})
            for _ in range(8):
                reply=self.request({'op':'command','text':'sell meat'})['ok']
                key=reply['state']['interaction']['quote']['token']
                self.assertRegex(key,r'^[0-9a-f]{8}$');self.assertNotIn(key,keys);keys.add(key)
                self.assertEqual(reply['state']['character']['revision'],revision)

    def test_auto_travel_database_failure_remains_fatal_and_keeps_position(self):
        with self.running():
            self.enter();self.both_sql('ALTER TABLE npc_instances RENAME TO hidden_npc_instances')
            self.assertIn('error',self.arrival(4208,8032));self.assertIsNone(self.world.pending)
            self.assertEqual((self.world.character['map'],self.world.character['y']),('K07',8032))
            self.both_sql('ALTER TABLE hidden_npc_instances RENAME TO npc_instances')
            self.arrival(4208,7600);self.arrival(4208,8032);self.assertIsNotNone(self.world.pending)
            self.packet(READY)

    def test_chat_buy_and_sell_sql_failure_no_partial_commit(self):
        self.shop_setup()
        with self.running():
            self.enter();self.chat('talk kelly');self.chat('shop');q=self.world.interaction['quote']
            self.both_sql("CREATE TRIGGER fail_trade BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
            self.assertIn('error',self.chat(f'buy {q["token"]} 1'));self.assertEqual(self.world.character['gold'],500)
            self.assertEqual(self.world.interaction['quote'],q);self.both_sql('DROP TRIGGER fail_trade')
            self.chat(f'buy {q["token"]} 1');self.chat('sell potion');q=self.world.interaction['quote']
            self.both_sql("CREATE TRIGGER fail_trade BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
            self.assertIn('error',self.chat(f'sell {q["token"]}'));self.assertEqual(self.world.character['gold'],475)
            self.both_sql('DROP TRIGGER fail_trade');self.chat(f'sell {q["token"]}');self.assertEqual(self.world.character['gold'],505)

    def test_chat_external_revision_cancels_quote_without_mutation(self):
        self.shop_setup()
        with self.running():
            self.enter();self.chat('talk kelly');self.chat('shop');q=self.world.interaction['quote']
            self.both_sql('UPDATE characters SET revision=revision+1')
            self.chat(f'buy {q["token"]} 1');self.assertIsNone(self.world.interaction['quote'])
            self.assertEqual(self.world.character['gold'],500)

    def test_chat_maps_portals_exits_and_invalid_travel(self):
        with self.running():
            self.enter()
            for text in ('maps','maps outdoor 2','maps special 1','maps special 3','maps other','maps outdoor 0',
                         'maps outdoor 100','maps outdoor １','maps outdoor 1 extra','exits','portals','go','go old','go k07',
                         'travel','travel unknown','travel ../bad','train','loot'):
                self.chat(text)
            self.chat('go s');self.assertIsNotNone(self.world.pending);self.packet(READY)
            self.chat('home');self.packet(READY);self.assertEqual(self.world.character['map'],'K07')

    def test_chat_teleport_jump_bounds_return_and_ready_barrier(self):
        with self.running():
            self.enter()
            for text in ('tp back','tp','tp -1 1','tp １ 1','tp 1 2 3 4','tp 99999 1','tp 4208 3696','jump',
                         'jump diagonal','jump e 0','jump e 99999','jump e １','jump e 1 extra'):
                self.chat(text);self.assertIsNone(self.world.pending)
            before=tuple(self.world.character[k] for k in ('x','y','z'))
            self.chat('jump e');self.assertEqual(tuple(self.world.character[k] for k in ('x','y','z')),before)
            self.packet(READY);self.assertEqual(self.world.character['x'],before[0]+256)
            self.chat('tp back');self.packet(READY);self.assertEqual(tuple(self.world.character[k] for k in ('x','y','z')),before)
            self.chat('tp 4300 3700 100');self.packet(READY);self.assertEqual(self.world.character['z'],100)
            self.chat('home');self.assertEqual(self.world.character['z'],0)

    def test_chat_speed_motion_transition_and_reconnect_reset(self):
        with self.running():
            self.enter()
            for text in ('speed','speed 0','speed 5','speed 01','speed ２','speed 2','speed 2'):
                self.chat(text)
            self.assertEqual(self.world.speed_multiplier,2)
            self.packet(struct.pack('<IBB',0x21e,0,1));self.assertEqual(self.world.speed_bonus,6)
            self.chat('speed 4');self.assertEqual(self.world.speed_bonus,18)
            self.packet(struct.pack('<IBB',0x21e,0,0));self.assertEqual(self.world.speed_bonus,9)
            self.chat('travel l12');self.packet(READY);self.assertEqual(self.world.speed_bonus,9)
            self.chat('speed RESET');self.assertEqual(self.world.speed_bonus,0)
            self.chat('speed 3')
        with self.running():
            self.enter();self.assertEqual(self.world.speed_multiplier,1);self.chat('speed')

    def test_chat_attack_heal_and_home_use_normal_world_state(self):
        with self.running():
            self.enter();self.approach();self.chat('attack');self.chat('stats');self.chat('heal')
            self.chat('home');self.assertEqual((self.world.character['x'],self.world.character['y']),(4208,3696))
            self.chat('save');self.chat('where');self.chat('train')

    def test_chat_jamie_purchase_and_olga_alias_not_in_munt(self):
        self.shop_setup()
        with self.store.connect() as db:db.execute("UPDATE characters SET map='L12',x=3440,y=1872,z=0")
        with self.running():
            self.enter();self.chat('talk jamie');self.chat('shop kelly');self.chat('shop JAMIE')
            q=self.world.interaction['quote'];self.chat(f'buy {q["token"]} 1');self.assertEqual(self.world.character['gold'],475)
            self.chat('sell potion');self.chat('talk olga');self.assertEqual(self.world.interaction['npc_key'],'L12/jamie')

    def shop_setup(self,sell=False,quantity=2,gold=500,meats=2):
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=?',(gold,))
            if quantity:
                db.execute('UPDATE items SET quantity=? WHERE definition_id=191',(quantity,))
            else:db.execute('DELETE FROM items WHERE definition_id=191')
            if sell:
                for slot in range(2,2+meats):
                    identity=self.store._allocate_wire_id(db)
                    db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?,?,135,1,0,?,0,?)',
                        (identity,self.character['id'],slot,f'sale-test:{slot}'))
        self.character=place_for_npc(self.store,self.character['id'],'K07/food' if sell else 'K07/pharmacist')

    def shop_offer(self,sell=False,cached=False):
        context=self.menu_open('K07/food' if sell else 'K07/pharmacist')
        if not cached:
            self.packet(body_request(context['action_key']))
            self.assertEqual(self.world.shop['state'],'OPEN_PENDING')
        self.packet(struct.pack('<II',0x32c,context['wire_id']))
        return self.world.shop

    def both_sql(self,sql,params=()):
        for path in (self.py_path,self.rs_path):
            with closing(sqlite3.connect(path)) as db:db.execute(sql,params);db.commit()

    def test_shop_buy_refill_once_old_stock_cannot_close_new_offer(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer();self.assertEqual(q['maximum'],3)
            raw=buy_wire(q['stock_wire_id'],2,q['npc_wire_id'])
            self.menu_ack();self.assertEqual(self.world.native['phase'],'SHOP')
            self.packet(raw);self.assertEqual(self.world.character['gold'],450)
            self.assertEqual(len(self.out),1);self.assertEqual(q['state'],'CLOSED')
            self.packet(raw);self.assertEqual(self.world.character['gold'],450)
            self.menu_ack();new=self.shop_offer();self.assertEqual(new['maximum'],1)
            self.packet(raw);self.assertEqual(new['state'],'ISSUED');self.assertFalse(self.out)
            self.packet(buy_wire(new['stock_wire_id'],1,new['npc_wire_id']))
            self.assertEqual(self.world.character['gold'],425)

    def test_shop_buy_new_stack_and_reconnect_persist(self):
        self.shop_setup(quantity=0)
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer();self.assertIsNone(q['target_wire_id'])
            self.packet(buy_wire(q['stock_wire_id'],5,q['npc_wire_id']))
            self.assertEqual(self.world.character['gold'],375)
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer();self.assertEqual(q['state'],'CLOSED')
            self.assertEqual(self.world.character['gold'],375)

    def test_shop_buy_quick_stack_selection(self):
        self.shop_setup()
        with self.store.connect() as db:db.execute('UPDATE items SET container=2,slot=3 WHERE definition_id=191')
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer();self.packet(buy_wire(q['stock_wire_id'],3,q['npc_wire_id']))
            potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
            self.assertEqual((potion['container'],potion['slot'],potion['quantity']),(2,3,5))

    def test_shop_no_gold_full_stack_and_full_bag(self):
        for kind in ('no_gold','full_stack','full_bag'):
            with self.subTest(kind=kind):
                self.shop_setup(quantity=0 if kind=='full_bag' else 5 if kind=='full_stack' else 2,gold=24 if kind=='no_gold' else 500)
                if kind=='full_bag':
                    with self.store.connect() as db:
                        used={r[0] for r in db.execute('SELECT slot FROM items WHERE container=0')}
                        for slot in set(range(42))-used:
                            identity=self.store._allocate_wire_id(db)
                            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',(identity,self.character['id'],slot))
                with self.running(native=True,shop=True):
                    self.enter();q=self.shop_offer();self.assertEqual(q['state'],'CLOSED')
                    self.assertIsNotNone(q['stock_wire_id']);self.assertNotIn('request_key',q)

    def test_shop_pending_cancel_burns_stock_and_cached_buy_rejected(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();c=self.menu_open('K07/pharmacist')
            self.assertIn('error',self.packet(struct.pack('<II',0x32c,c['wire_id'])))
            self.packet(body_request(c['action_key']));q=self.world.shop
            self.assertIsNone(q['stock_wire_id']);self.arrival(self.world.character['x']+8,self.world.character['y'])
            self.assertEqual(q['state'],'CLOSED');self.assertIsNotNone(q['stock_wire_id'])

    def test_shop_current_invalid_buy_closes_but_malformed_does_not(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter()
            for changes in ({'quantity':0},{'quantity':4},{'definition':135},{'color':1},{'npc':1}):
                q=self.shop_offer();args=dict(stock=q['stock_wire_id'],quantity=1,npc=q['npc_wire_id']);args.update(changes)
                raw=buy_wire(**args)
                self.assertIn('error',self.packet(raw[:-1]));self.assertEqual(q['state'],'ISSUED')
                self.packet(raw);self.assertEqual(q['state'],'CLOSED');self.menu_ack()
            self.assertEqual(self.world.character['gold'],500)

    def test_shop_wallet_change_pending_offer_and_timeout_recovery(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();self.arrival(self.world.character['x']+8,self.world.character['y'])
            self.assertEqual(len(self.out),1)  # Authoritative wallet after committed movement.
            q=self.shop_offer();self.advance(30);self.packet(struct.pack('<I',0xabcdef))
            self.assertEqual(q['state'],'CLOSED');self.advance(6);self.check('tick')
            self.assertFalse(self.world.ready);self.packet(READY);self.assertTrue(self.world.ready)
            q=self.shop_offer();self.packet(struct.pack('<II',0x32c,q['npc_wire_id']))
            self.assertEqual(q['state'],'CLOSED')

    def test_shop_buy_sql_abort_rolls_back_then_reconnect_can_retry(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer()
            self.both_sql("CREATE TRIGGER fail_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
            self.assertIn('error',self.packet(buy_wire(q['stock_wire_id'],2,q['npc_wire_id'])))
            self.assertEqual(q['state'],'PROCESSING');self.assertEqual(self.world.character['gold'],500)
            self.both_sql('DROP TRIGGER fail_receipt')
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer();self.packet(buy_wire(q['stock_wire_id'],2,q['npc_wire_id']))
            self.assertEqual(self.world.character['gold'],450)

    def test_shop_buy_external_revision_or_stack_change_is_rejected(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer()
            self.both_sql('UPDATE characters SET revision=revision+1')
            self.packet(buy_wire(q['stock_wire_id'],1,q['npc_wire_id']));self.assertEqual(q['state'],'CLOSED')
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer()
            self.both_sql('UPDATE items SET quantity=4 WHERE definition_id=191')
            self.packet(buy_wire(q['stock_wire_id'],2,q['npc_wire_id']));self.assertEqual(q['state'],'CLOSED')
            self.assertEqual(self.world.character['gold'],500)

    def test_shop_sell_cancel_reselect_same_item_then_old_epoch_ignored(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True);item=next(iter(q['eligible']))
            old=sell_wire(item,q['epoch'],q['npc_wire_id'])
            self.packet(sell_wire(item,q['epoch'],q['npc_wire_id'],flag=2));self.assertEqual(q['state'],'CLOSED')
            self.assertEqual(len(self.out),1);self.menu_ack();q=self.shop_offer(sell=True,cached=True)
            self.packet(old);self.assertEqual(q['state'],'ISSUED');self.assertFalse(self.out)
            self.menu_ack();self.assertEqual(self.world.native['state'],'OPEN')
            raw=sell_wire(item,q['epoch'],q['npc_wire_id']);self.packet(raw)
            self.assertEqual(self.world.character['gold'],508);self.assertEqual(len(self.out),1)
            self.packet(raw);self.assertEqual(self.world.character['gold'],508)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True);self.assertNotIn(item,q['eligible'])

    def test_shop_sell_cleanup_preserves_bag_order(self):
        self.shop_setup(sell=True)
        with self.store.connect() as db:
            db.execute('UPDATE items SET slot=4 WHERE definition_id=135 AND slot=2')
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.assertNotEqual(list(q['eligible']),sorted(q['eligible']))
            self.packet(sell_wire(0,q['epoch'],q['npc_wire_id'],flag=2));self.assertEqual(q['state'],'CLOSED')

    def test_shop_sell_requires_bag_meat_not_quick_or_colored(self):
        self.shop_setup(sell=True)
        with self.store.connect() as db:
            db.execute('UPDATE items SET container=2 WHERE definition_id=135 AND slot=2')
            db.execute('UPDATE items SET color=5 WHERE definition_id=135 AND slot=3')
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True);self.assertEqual(q['state'],'CLOSED');self.assertEqual(q['eligible'],{})

    def test_shop_sell_invalid_selection_and_repeated_stock_close(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter()
            for change in ({'definition':191},{'quantity':2},{'item':1},{'npc':1}):
                q=self.shop_offer(sell=True);args=dict(item=next(iter(q['eligible'])),epoch=q['epoch'],npc=q['npc_wire_id']);args.update(change)
                self.packet(sell_wire(**args));self.assertEqual(q['state'],'CLOSED');self.menu_ack()
            q=self.shop_offer(sell=True);self.packet(struct.pack('<II',0x32c,q['npc_wire_id']));self.assertEqual(q['state'],'CLOSED')

    def test_shop_sell_malformed_or_disabled_requests(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True);raw=sell_wire(next(iter(q['eligible'])),q['epoch'],q['npc_wire_id'])
            for bad in (raw[:-1],raw+b'x',raw[:4]+b'\0'+raw[5:],struct.pack('<IB5I',0x222,2,1,q['epoch'],0,0,q['npc_wire_id'])):
                self.assertIn('error',self.packet(bad));self.assertEqual(q['state'],'ISSUED')
        with self.running(native=True,shop=True):
            self.enter();self.assertIn('error',self.packet(raw))

    def test_shop_sell_cleanup_rejects_unrevisioned_origin_changes(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.both_sql("UPDATE items SET origin_key='external:' || wire_id WHERE definition_id=135")
            self.assertIn('error',self.packet(sell_wire(0,q['epoch'],q['npc_wire_id'],flag=2)))
            self.assertEqual(q['state'],'ISSUED');self.assertFalse(self.out)

    def test_shop_sell_sql_abort_rolls_back_and_retry_after_reconnect(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.both_sql("CREATE TRIGGER fail_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
            self.assertIn('error',self.packet(sell_wire(next(iter(q['eligible'])),q['epoch'],q['npc_wire_id'])))
            self.assertEqual(q['state'],'PROCESSING');self.assertEqual(self.world.character['gold'],500)
            self.both_sql('DROP TRIGGER fail_receipt')
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.packet(sell_wire(next(iter(q['eligible'])),q['epoch'],q['npc_wire_id']));self.assertEqual(self.world.character['gold'],508)

    def test_shop_sell_gold_limit_and_external_revision(self):
        self.shop_setup(sell=True,gold=0x7fffffff)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.packet(sell_wire(next(iter(q['eligible'])),q['epoch'],q['npc_wire_id']));self.assertEqual(q['state'],'CLOSED')
            self.menu_ack();q=self.shop_offer(sell=True)
            self.both_sql('UPDATE characters SET revision=revision+1')
            self.assertIn('error',self.packet(sell_wire(next(iter(q['eligible'])),q['epoch'],q['npc_wire_id'])))
            self.assertEqual(q['state'],'ISSUED')  # Never emit destructive cleanup from a stale snapshot.

    def test_shop_buy_committed_receipt_recovers_lost_result_without_charge(self):
        self.shop_setup()
        with self.running(native=True,shop=True):
            self.enter();q=self.shop_offer()
            for store in (self.store,CharacterStore(self.rs_path)):
                store.buy_potion(self.character['id'],q['revision'],q['request_key'],2,
                    q['target_wire_id'],q['stock_wire_id'],q['npc_wire_id'],npc_key=q['npc_key'])
            self.packet(buy_wire(q['stock_wire_id'],2,q['npc_wire_id']))
            self.assertEqual(self.world.character['gold'],450);self.assertEqual(q['state'],'CLOSED')
            self.assertEqual(len(self.out),1)

    def test_shop_sell_committed_receipt_requires_reconnect_without_replay(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True);item=next(iter(q['eligible']));slot,count=q['eligible'][item]
            for store in (self.store,CharacterStore(self.rs_path)):
                store.sell_item(self.character['id'],q['revision'],q['request_key'],q['npc_key'],
                    item,count,q['npc_wire_id'],native_slot=slot)
            self.assertIn('error',self.packet(sell_wire(item,q['epoch'],q['npc_wire_id'])))
            self.assertEqual(self.world.character['gold'],508);self.assertEqual(q['state'],'PROCESSING')
            self.assertFalse(self.out)
        with self.running(native=True,shop=True,sell=True):
            self.enter();self.assertFalse(any(i['wire_id']==item for i in self.world.character['items']))

    def test_shop_sell_state_change_drag_and_travel_close_before_reuse(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True):
            self.enter();q=self.shop_offer(sell=True)
            self.arrival(self.world.character['x']+8,self.world.character['y']);self.assertEqual(q['state'],'CLOSED')
            self.menu_ack();q=self.shop_offer(sell=True)
            item=next(i for i in self.world.character['items'] if i['definition_id']==135)
            self.packet(pickup(item,self.world.player_id));self.assertEqual(q['state'],'CLOSED')
            self.assertIsNone(self.world.native);self.packet(struct.pack('<IBII',0x230,0,item['wire_id'],1))
            q=self.shop_offer(sell=True);self.travel('L12');self.assertEqual(q['state'],'CLOSED')
            self.packet(READY);self.assertTrue(self.world.ready)

    def test_shop_system_entropy_keys_are_unique_and_offer_is_read_only(self):
        self.shop_setup(sell=True)
        with self.running(native=True,shop=True,sell=True,deterministic=False):
            self.enter();npc=next(n['wire_id'] for n in self.world.npc_rows if n['npc_key']=='K07/food')
            keys=set();revision=self.world.character['revision']
            for _ in range(8):
                self.request({'op':'packet','hex':target_action(2,npc).hex()})
                self.request({'op':'packet','hex':body_request('닭고기 판매').hex()})
                reply=self.request({'op':'packet','hex':struct.pack('<II',0x32c,npc).hex()})['ok']
                q=reply['state']['shop'];key=q['request_key']
                self.assertRegex(key,r'^[0-9a-f]{32}$');self.assertNotIn(key,keys);keys.add(key)
                self.assertEqual(reply['state']['character']['revision'],revision)
                self.request({'op':'packet','hex':sell_wire(0,q['epoch'],npc,flag=2).hex()})
                self.request({'op':'packet','hex':struct.pack('<I',0x383).hex()})

    def test_native_accept_once_duplicate_body_stale_intent_and_reopen(self):
        with self.running(native=True):
            self.enter();self.assertEqual(self.menu_open()['action_key'],'임무 수락')
            revision=self.world.character['revision'];token=self.menu_choose('임무 수락')
            self.assertEqual(self.world.character['revision'],revision)
            self.packet(body_request('임무 수락'));self.assertNotIn(b'SetEvent',b''.join(self.out))
            self.packet(intent_request((token[0]+1,token[1])));self.assertEqual(self.world.native['state'],'OPEN')
            self.packet(intent_request(token));self.assertEqual(self.world.character['revision'],revision+1)
            self.packet(intent_request(token));self.assertEqual(self.world.character['revision'],revision+1)
            self.menu_ack();self.assertEqual(self.menu_open()['action_key'],'임무 납품')
            new_token=self.menu_choose('임무 납품');self.assertNotEqual(token,new_token)
            self.packet(intent_request(token));self.assertEqual(self.world.native['state'],'OPEN')
            self.packet(intent_request(new_token));self.assertEqual(self.world.native['intent']['state'],'FAILED')
            self.assertEqual(self.world.character['revision'],revision+1)

    def test_native_full_quest_consumes_meat_then_rewards_equipment_once(self):
        with self.store.connect() as db:
            for slot in (2,3,4):
                identity=self.store._allocate_wire_id(db)
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',(identity,self.character['id'],slot))
        with self.running(native=True):
            self.enter()
            for key in ('임무 수락','임무 납품','버클러 보상','대거 보상'):
                self.assertEqual(self.menu_open()['action_key'],key)
                token=self.menu_choose(key);revision=self.world.character['revision']
                self.packet(intent_request(token));self.assertEqual(self.world.character['revision'],revision+1)
                self.packet(intent_request(token));self.assertEqual(self.world.character['revision'],revision+1)
                self.menu_ack()
            self.assertEqual(self.world.character['gold'],750)
            self.assertFalse(any(i['definition_id']==135 for i in self.world.character['items']))
            self.assertEqual({i['definition_id'] for i in self.world.character['items']},
                             {i['definition_id'] for i in self.character['items']}|{50,113})
            self.assertEqual(self.menu_open()['action_key'],'모험 안내')
            self.packet(body_request('모험 안내'));self.assertEqual(self.world.native['state'],'CLOSING')
            self.menu_ack()

    def test_native_malformed_unknown_late_body_and_close_request(self):
        with self.running(native=True):
            self.enter();self.menu_open();revision=self.world.character['revision']
            for key in ('#init','#close','미등록'):
                self.packet(body_request(key));self.assertEqual(self.world.native['phase'],'WAIT_SELECTION')
            for payload in (body_request('임무 수락',1),body_request('임무 수락')+b'x',
                            struct.pack('<IB',0x226,0)+b'\x03A\0B',struct.pack('<IB',0x226,0)+b'\x01\x81',
                            body_request('x'*65),body_request(''),intent_request((0,1)),intent_request((1,2))[:-1],
                            struct.pack('<II',0x383,0)):
                self.assertIn('error',self.packet(payload))
            self.packet(body_request('닫기'));self.assertEqual(self.world.native['state'],'CLOSING')
            self.packet(body_request('임무 수락'));self.assertNotIn(b'SetEvent',b''.join(self.out))
            self.menu_ack();self.packet(body_request('임무 수락'))
            self.assertEqual(self.world.character['revision'],revision)

    def test_native_movement_invalidates_intent_then_recovers_missing_close(self):
        with self.running(native=True):
            self.enter();self.menu_open();token=self.menu_choose('임무 수락')
            self.arrival(4224,3696);self.assertEqual(self.world.native['intent']['state'],'CANCELLED')
            self.advance(6);revision=self.world.character['revision']
            self.packet(READY);self.assertFalse(self.world.ready);self.assertIsNotNone(self.world.pending)
            self.assertEqual(self.world.character['revision'],revision)
            self.packet(READY);self.assertTrue(self.world.ready)
            self.packet(intent_request(token));self.assertIsNone(self.store.quest_status(self.character['id'])[0])
            self.assertEqual(self.world.character['revision'],revision)
            self.menu_open();self.packet(body_request('닫기'));self.advance(6);self.menu_ack()
            self.assertIsNone(self.world.pending)  # Close ACK wins at timeout.

    def test_native_expiry_on_unhandled_packet_keeps_close_frames(self):
        with self.running(native=True):
            self.enter();self.menu_open();self.advance(30)
            result=self.packet(struct.pack('<I',0xabcdef))
            self.assertFalse(result['ok']['handled']);self.assertEqual(len(self.out),2)
            self.advance(6);self.check('tick');self.assertIsNotNone(self.world.pending)
            self.packet(READY);self.assertTrue(self.world.ready)

    def test_native_heal_potion_cat_attack_and_drag_lifetimes(self):
        self.character['hp']=20;self.store.save(self.character)
        with self.running(native=True):
            self.enter();self.menu_open();self.menu_choose('임무 수락')
            self.packet(cat_action());self.assertEqual(self.world.native['state'],'OPEN')
            self.check('attack');self.assertEqual(self.world.native['state'],'CLOSING');self.menu_ack()
            self.menu_open();self.menu_choose('임무 수락');self.check('heal')
            self.assertEqual(self.world.native['intent']['state'],'CANCELLED');self.menu_ack()
            self.menu_open();potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
            # Full HP rejects consumption and leaves the menu untouched.
            self.assertIn('ok',self.packet(target_action(4,potion['wire_id']),expected_full_hp_notice=True))
            item=next(i for i in self.world.character['items'] if i['definition_id']==803)
            self.packet(pickup(item,self.world.player_id));self.assertIsNone(self.world.native)
            self.packet(struct.pack('<IBII',0x230,0,item['wire_id'],1))
            self.menu_open();self.packet(target_action(4,item['wire_id']));self.assertIsNone(self.world.native)

    def test_native_travel_discards_pending_menu(self):
        self.character['hp']=20;self.store.save(self.character)
        with self.running(native=True):
            self.enter();self.menu_open();self.menu_choose('임무 수락')
            # Passive recovery during an open menu deliberately differs from
            # frozen Python v21; its Rust-only regression covers D-A-094.
            self.travel('K08')
            self.assertIsNone(self.world.native);self.packet(READY)

    def test_native_guidance_distance_peaceful_and_held_guards(self):
        with self.running(native=True):
            self.enter();self.menu_open('K07/pharmacist');self.assertIsNone(self.world.native)
            for key,choice in (('K07/pharmacist','포션 거래 안내'),('K07/food','재료 판매 안내'),('K07/general_store','잡화상 안내')):
                npc=next(n for n in self.world.npc_rows if n['npc_key']==key)
                self.arrival(npc['x'],npc['y']);self.assertEqual(self.menu_open(key)['action_key'],choice)
                self.packet(body_request(choice));self.menu_ack()
            npc=next(n for n in self.world.npc_rows if n['npc_key']=='K07/instructor')
            self.arrival(npc['x'],npc['y'])
            self.packet(struct.pack('<IBHHHB',0x21c,0,npc['x'],npc['y'],0,1));self.menu_open();self.assertIsNone(self.world.native)
            self.packet(struct.pack('<IBHHHB',0x21c,0,npc['x'],npc['y'],0,0))
            item=self.world.character['items'][0];self.packet(pickup(item,self.world.player_id))
            self.menu_open();self.assertIsNone(self.world.native)

    def test_native_external_revision_rejects_and_sql_failure_stays_atomic(self):
        with self.running(native=True):
            self.enter();self.menu_open();token=self.menu_choose('임무 수락')
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TRIGGER fail_quest BEFORE INSERT ON quest_progress BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
            revision=self.world.character['revision'];self.assertIn('error',self.packet(intent_request(token)))
            self.assertEqual(self.world.character['revision'],revision)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_quest');db.commit()
            self.menu_ack();self.menu_open();token=self.menu_choose('임무 수락')
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('UPDATE characters SET revision=revision+1');db.commit()
            self.packet(intent_request(token));self.assertEqual(self.world.native['intent']['state'],'FAILED')
            self.assertIsNone(self.store.quest_status(self.character['id'])[0])

    def test_native_reselect_waits_for_close_and_potion_cancels_selection(self):
        self.character['hp']=1;self.store.save(self.character)
        with self.running(native=True):
            self.enter();self.menu_open();token=self.menu_choose('임무 수락')
            self.menu_open();self.assertEqual(self.world.native['intent']['state'],'CANCELLED')
            self.menu_open();self.assertEqual(len(self.out),1)
            self.menu_ack();self.menu_open();new_token=self.menu_choose('임무 수락')
            self.assertNotEqual(token,new_token)
            potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
            self.packet(target_action(4,potion['wire_id']))
            self.assertEqual(self.world.native['intent']['state'],'CANCELLED')
            self.assertEqual(len(self.out),3)
            self.packet(intent_request(new_token));self.assertIsNone(self.store.quest_status(self.character['id'])[0])

    def test_native_failed_reward_full_bag_then_retry_after_freeing_slot(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO quest_progress(owner_id,quest_key,state,completed_at,reward_gold,completion_receipt) VALUES(?,'local_chickenmeat_v1','completed',CURRENT_TIMESTAMP,750,?)",(self.character['id'],'a'*24))
            used={i['slot'] for i in self.character['items'] if i['container']==0}
            for slot in set(range(42))-used:
                identity=self.store._allocate_wire_id(db)
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',(identity,self.character['id'],slot))
        with self.running(native=True):
            self.enter();self.menu_open();token=self.menu_choose('버클러 보상')
            revision=self.world.character['revision'];self.packet(intent_request(token))
            self.assertEqual(self.world.native['intent']['state'],'FAILED');self.assertEqual(self.world.character['revision'],revision)
            self.menu_ack()
            item=next(i for i in self.world.character['items'] if i['definition_id']==135)
            self.packet(pickup(item,self.world.player_id));self.packet(place(item,2,20,1))
            self.menu_open();self.packet(intent_request(self.menu_choose('버클러 보상')))
            self.assertTrue(any(i['definition_id']==113 for i in self.world.character['items']))

    def test_native_system_entropy_tokens_are_valid_unique_and_read_only(self):
        with self.running(native=True,deterministic=False):
            self.enter();npc=next(n['wire_id'] for n in self.world.npc_rows if n['npc_key']=='K07/instructor')
            tokens=set();revision=self.world.character['revision']
            for _ in range(8):
                self.request({'op':'packet','hex':target_action(2,npc).hex()})
                reply=self.request({'op':'packet','hex':body_request('임무 수락').hex()})['ok']
                token=tuple(reply['state']['native']['intent']['token'])
                self.assertTrue(all(1<=n<=0x7fffffff for n in token));self.assertNotIn(token,tokens);tokens.add(token)
                self.assertEqual(reply['state']['character']['revision'],revision)
                self.request({'op':'packet','hex':struct.pack('<I',0x383).hex()})

    def test_attack_interval_delayed_counter_and_no_action_position_authority(self):
        with self.running():
            self.enter();target=self.approach()
            point=tuple(self.world.character[k] for k in ('x','y'))
            self.packet(target_action(1,target,x=100,y=100))
            self.assertEqual(tuple(self.world.character[k] for k in ('x','y')),point)
            hp=self.world.targets[target]['hp'];revision=self.world.character['revision']
            self.advance(.3);self.check('attack',target=target);self.check('tick')
            self.assertEqual(self.out,[]);self.assertEqual(self.world.character['revision'],revision)
            self.advance(.06);self.check('tick');self.assertEqual(len(self.out),1)
            self.check('tick');self.assertEqual(self.out,[])
            self.advance(.4);self.check('attack',target=target)
            self.assertLess(self.world.targets[target]['hp'],hp)
            self.advance(1);self.check('attack',target=target)
            self.check('tick');self.assertEqual(self.out,[])  # Previous revision's delayed counter is stale.
            self.advance(.36);self.check('tick');self.assertEqual(len(self.out),1)
            self.travel('K08');self.packet(READY)
            self.advance(.4);self.check('tick');self.assertEqual(self.out,[])

    def test_dagger_stationary_guard_growth_and_explicit_heal(self):
        self.equipment_fixture()
        with self.store.connect() as db:db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
        with self.running():
            self.enter();target=self.approach()
            dagger=next(i for i in self.world.character['items'] if i['definition_id']==50)
            self.packet(pickup(dagger,self.world.player_id));self.packet(place(dagger,1,16,1))
            moving=bytearray(target_action(1,target));moving[8]=1
            before=self.world.character['revision'];self.packet(moving)
            self.assertEqual(self.world.character['revision'],before)
            walking=target_action(1,target)[:-2]+b'\x01\x19'+struct.pack('<HH',4208,3696)
            self.packet(walking);self.assertEqual(self.world.character['revision'],before)
            self.packet(target_action(1,target));self.assertEqual(self.world.character['knowledge_xp'][18],170)
            self.check('heal');self.assertEqual(self.world.character['hp'],self.world.character['base_levels'][3]*4)
            dagger=next(i for i in self.world.character['items'] if i['definition_id']==50)
            self.packet(pickup(dagger,self.world.player_id));before=self.world.character['revision']
            self.advance(11);self.check('attack',target=target);self.check('heal');self.check('tick')
            self.assertEqual(self.world.character['revision'],before)

    def test_kill_respawn_new_identity_and_retained_manual_loot(self):
        with self.running():
            self.enter();target=self.approach();corpse=self.kill(target)
            kills=self.world.character['kills'];self.assertEqual(kills,1)
            self.check('tick');self.assertEqual(self.out,[])  # Dead target cannot counterattack.
            self.advance(7.9);self.check('tick');self.assertEqual(len(self.world.targets),2)
            self.advance(.2);self.check('tick');self.assertEqual(len(self.world.targets),3)
            self.assertNotIn(target,self.world.targets);self.assertIn(target,self.world.corpses)
            self.assertFalse(any(i['definition_id']==135 for i in self.world.character['items']))
            self.packet(struct.pack('<II',0x32c,target));item=self.store.corpse_item(corpse)
            self.packet(pickup(item,target));self.packet(place(item,0,0,1))
            self.assertEqual(self.world.character['kills'],kills)
            self.assertEqual(sum(i['wire_id']==item['wire_id'] for i in self.world.character['items']),1)
        with self.running():
            self.enter();self.assertNotIn(target,self.world.targets)
            self.assertEqual(self.world.character['kills'],kills)

    def test_munt_collapse_commits_return_before_ready_once(self):
        self.character.update(map='L12',x=4752,y=3136,hp=1,battle_mode=1)
        self.store.save(self.character)
        with self.running():
            self.enter();target=self.approach();self.check('attack',target=target)
            self.assertEqual(self.store.get(0)['map'],'K07');self.assertFalse(self.world.ready)
            revision=self.world.character['revision']
            self.arrival(4752,3136);self.check('attack',target=target);self.check('heal');self.check('tick')
            self.assertEqual(self.world.character['revision'],revision)
            self.packet(READY);self.assertEqual(self.world.character['revision'],revision)
            self.assertTrue(self.world.ready);self.packet(READY)
            self.assertEqual(self.world.character['revision'],revision)

    def test_regen_failure_preserves_due_respawn_then_retries(self):
        with self.running():
            self.enter();target=self.approach();self.kill(target)
            self.advance(11)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TRIGGER fail_heal BEFORE UPDATE OF hp ON characters BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
            self.assertIn('error',self.check('tick'));self.assertEqual(len(self.world.targets),2)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_heal');db.commit()
            hp=self.world.character['hp'];self.check('tick')
            self.assertEqual(self.world.character['hp'],hp+5);self.assertEqual(len(self.world.targets),3)
            revision=self.world.character['revision'];self.check('tick')
            self.assertEqual(self.world.character['revision'],revision)

    def test_respawn_monotonic_deadline_survives_wall_clock_rollback(self):
        with self.running():
            self.enter();target=self.approach();self.kill(target)
            self.epoch_ms-=100000;self.advance(8,wall=False);self.check('tick')
            self.assertEqual(len(self.world.targets),3);self.assertNotIn(target,self.world.targets)

    def test_empty_corpse_expiry_retained_while_panel_open(self):
        with self.running():
            self.enter();target=self.approach();corpse=self.kill(target)
            self.packet(struct.pack('<II',0x32c,target));item=self.store.corpse_item(corpse)
            self.packet(pickup(item,target));self.packet(place(item,0,0,1))
            self.advance(31);self.check('tick');self.assertIn(target,self.world.corpses)
            # Opening a new corpse releases the previous empty panel's retention.
            next_target=self.approach();self.check('heal');new_corpse=self.kill(next_target)
            self.packet(struct.pack('<II',0x32c,new_corpse['wire_id']));self.check('tick')
            self.assertNotIn(target,self.world.corpses)

    def test_diagnostic_rejects_malformed_attack_identity_without_mutation(self):
        with self.running():
            self.enter();self.approach();before=self.request({'op':'state'})['ok']['state']
            for target in ('wrong',True,-1,2**32,1.5,[],{}):
                result=self.request({'op':'attack','target':target})
                self.assertIn('error',result);self.assertEqual(result['state'],before)

    def test_failed_hit_keeps_live_target_and_immediate_retry(self):
        with self.running():
            self.enter();target=self.approach();before=dict(self.world.targets[target])
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TRIGGER fail_hit BEFORE UPDATE ON encounters BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
            revision=self.world.character['revision'];self.assertIn('error',self.check('attack',target=target))
            self.assertEqual(self.world.targets[target],before)
            self.assertEqual(self.world.character['revision'],revision)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_hit');db.commit()
            self.check('attack',target=target);self.assertLess(self.world.targets[target]['hp'],before['hp'])

    def test_attack_distance_nearest_target_and_effect_expiry(self):
        with self.running():
            self.enter();target=self.approach();row=self.world.targets[target]
            self.arrival(row['x']-193,row['y']);revision=self.world.character['revision']
            self.check('attack',target=target);self.assertEqual(self.world.character['revision'],revision)
            self.check('attack',target=4294967295);self.assertEqual(self.world.character['revision'],revision)
            self.arrival(row['x']-192,row['y']);self.packet(cat_action())
            self.advance(31);self.check('attack',target=target)
            self.assertFalse(self.world.character['active_effects'])
            self.assertLess(self.world.targets[target]['hp'],row['hp'])
            self.assertEqual(len(self.out),3)  # Effect removal precedes combat and message.
            c=self.world.character
            nearest=min(self.world.targets.values(),key=lambda r:((r['x']-c['x'])**2+(r['y']-c['y'])**2,r['spawn_key']))
            self.advance(1);self.check('attack')
            self.assertLess(self.world.targets[nearest['wire_id']]['hp'],nearest['hp'])

    def test_entry_ready_actual_arrival_duplicate_and_no_owner_echo(self):
        with self.running():
            self.check('enter')
            self.packet(move_action(4320,3800,[(4900,4000)]))
            self.packet(struct.pack('<IH',0x370,5));self.assertFalse(self.world.ready)
            self.packet(READY)
            before=self.world.character['revision']
            self.packet(move_action(4320,3800,[(4900,4000)]))
            self.assertEqual((self.world.character['x'],self.world.character['y']),(4320,3800))
            self.assertEqual(self.world.character['revision'],before+1);self.assertEqual(self.out,[])
            self.arrival(4888,3992);revision=self.world.character['revision']
            self.arrival(4888,3992);self.assertEqual(self.world.character['revision'],revision)
            self.packet(struct.pack('<IBHHHB',0x21c,0,4888,3992,0,1))
            self.packet(struct.pack('<IBB',0x21e,0,1));self.packet(struct.pack('<IBB',0x238,0,1))
            self.packet(READY)
            for raw in (READY[:-1],READY+b'\0',struct.pack('<Iiii',0x239,-1,4000,0),struct.pack('<IBB',0x21e,0,2)):
                self.assertIn('error',self.packet(raw))

    def test_native_inventory_drag_self_stack_cancel_and_item_use(self):
        self.character['hp']=1;self.store.save(self.character)
        with self.running():
            self.enter();player=self.world.player_id
            map_item=next(i for i in self.world.character['items'] if i['definition_id']==803)
            potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
            self.packet(pickup(map_item,player,0));self.packet(place(map_item,2,20,1))
            map_item=next(i for i in self.world.character['items'] if i['definition_id']==803)
            self.packet(pickup(map_item,player));self.packet(place(map_item,2,20,2,other=map_item['wire_id']))
            self.assertIsNone(self.world.held_item)
            self.packet(pickup(potion,player));self.packet(target_action(4,potion['wire_id']))
            self.assertIsNone(self.world.held_item);self.assertEqual(self.world.character['hp'],1)
            self.packet(target_action(4,potion['wire_id']));self.assertEqual(self.world.character['hp'],65)
            self.packet(target_action(4,potion['wire_id']));self.assertEqual(self.world.character['hp'],72)
            self.assertIn('ok',self.packet(target_action(4,potion['wire_id']),expected_full_hp_notice=True))
            self.packet(pickup(map_item,player));self.packet(target_action(4,map_item['wire_id']))
            self.assertIsNone(self.world.held_item)
            for raw in (pickup(map_item,player)[:-1],place(map_item,0,0,2)+b'\0'):
                self.assertIn('error',self.packet(raw))
            self.packet(struct.pack('<IBII',0x230,0,map_item['wire_id'],4294967295))
            self.packet(target_action(4,999999))

    def test_final_potion_consumption_detaches_item_and_clears_cursor_first(self):
        self.character['hp']=1;self.store.save(self.character)
        with self.store.connect() as db:db.execute('UPDATE items SET quantity=1 WHERE definition_id=191')
        with self.running():
            self.enter();potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
            self.packet(target_action(4,potion['wire_id']))
            self.assertFalse(any(i['definition_id']==191 for i in self.world.character['items']))
            self.packet(target_action(4,potion['wire_id']))

    def test_cat_action_growth_duplicate_and_expiry_retry_with_held_item(self):
        with self.running():
            self.enter();map_item=next(i for i in self.world.character['items'] if i['definition_id']==803)
            self.packet(pickup(map_item,self.world.player_id));self.packet(cat_action())
            self.assertFalse(self.world.character['active_effects'])
            self.packet(struct.pack('<IBII',0x230,0,map_item['wire_id'],1))
            self.packet(cat_action());mp=self.world.character['mp'];self.packet(cat_action())
            self.assertEqual(self.world.character['mp'],mp)
            self.monotonic+=31;self.epoch_ms+=31000
            self.packet(cat_action());self.assertFalse(self.world.character['active_effects'])
            self.packet(cat_action());self.assertTrue(self.world.character['active_effects'])
            self.assertEqual(self.world.character['active_effects'][0]['generation'],2)

    def equipment_fixture(self):
        with self.store.connect() as db:
            for identity,definition,slot in ((100000100,113,2),(100000101,50,3)):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?,?,?,1,0,?,5,?)',
                           (identity,self.character['id'],definition,slot,LOCAL_EQUIPMENT[definition][1]))

    def test_equipment_held_guards_cancel_restore_and_atomic_move_failure(self):
        self.equipment_fixture()
        with self.running():
            self.enter();player=self.world.player_id
            for definition,slot in ((113,17),(50,16)):
                item=next(i for i in self.world.character['items'] if i['definition_id']==definition)
                self.packet(pickup(item,player));self.packet(place(item,1,slot,1))
                item=next(i for i in self.world.character['items'] if i['definition_id']==definition)
                self.packet(pickup(item,player));self.travel('K08');self.packet(cat_action())
                self.assertIsNone(self.world.pending);self.assertIsNotNone(self.world.held_item)
                self.packet(place(item,1,slot,3));self.assertIsNone(self.world.held_item)
                for path in (self.py_path,self.rs_path):
                    with closing(sqlite3.connect(path)) as db:
                        db.execute("CREATE TRIGGER fail_equipment BEFORE UPDATE ON items BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
                self.packet(pickup(item,player));self.packet(place(item,0,0,3));self.assertIsNone(self.world.held_item)
                for path in (self.py_path,self.rs_path):
                    with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_equipment');db.commit()
                self.packet(pickup(item,player));self.packet(place(item,0,0,3))
            self.assertFalse(any(i['container']==1 and i['definition_id'] in (50,113) for i in self.world.character['items']))

    def test_corpse_native_stock_drag_failed_sql_then_single_manual_loot(self):
        row=self.store.ensure_encounters(self.character['id'],'K07')[0]
        while row['state']=='alive':
            self.character,row,_,_,_=self.store.resolve_attack(self.character['id'],self.character['revision'],row['wire_id'],row['revision'],self.epoch_ms)
        corpse=self.store.load_corpses(self.character['id'],'K07',self.epoch_ms)[0]
        item=self.store.corpse_item(corpse)
        with self.running():
            self.enter();self.packet(struct.pack('<II',0x32c,corpse['wire_id']))
            self.packet(pickup(item,corpse['wire_id']))
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TRIGGER fail_loot BEFORE INSERT ON items WHEN NEW.definition_id=135 BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
            self.packet(place(item,0,0,1));self.assertIsNone(self.world.held_item)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_loot');db.commit()
            self.packet(pickup(item,corpse['wire_id']));self.packet(place(item,2,20,1))
            self.packet(place(item,2,20,1))
            self.assertEqual(sum(i['wire_id']==item['wire_id'] for i in self.world.character['items']),1)
            self.packet(struct.pack('<II',0x32c,corpse['wire_id']))

    def test_pending_travel_ignores_old_packets_and_commits_only_on_ready(self):
        with self.running():
            self.check('enter');self.travel('K08');self.packet(READY)
            self.travel('K08',direction=1)
            self.assertEqual(self.store.get(0)['map'],'K07')
            self.arrival(6000,6000);self.packet(move_action(5000,5000));self.packet(struct.pack('<I',0x21e))
            self.packet(struct.pack('<IH',0x370,0));self.assertEqual(self.store.get(0)['map'],'K07')
            self.packet(READY);self.assertEqual(self.store.get(0)['map'],'K08')
            rev=self.world.character['revision'];self.packet(READY);self.assertEqual(self.world.character['revision'],rev)
            self.travel('K08','teleport',point=[5200,4000,0]);self.packet(READY)
            self.assertEqual(self.world.teleport_origin[0],'K08')

    def test_sql_abort_keeps_pending_and_previous_location_until_retry(self):
        with self.running():
            self.enter();self.travel('K08',direction=1)
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TRIGGER fail_travel BEFORE UPDATE OF map ON characters BEGIN SELECT RAISE(ABORT,'injected'); END");db.commit()
            self.assertIn('error',self.packet(READY));self.assertEqual(self.store.get(0)['map'],'K07')
            for path in (self.py_path,self.rs_path):
                with closing(sqlite3.connect(path)) as db:db.execute('DROP TRIGGER fail_travel');db.commit()
            self.packet(READY);self.assertEqual(self.store.get(0)['map'],'K08')

    def test_timeout_disconnect_retains_committed_location(self):
        with self.running():
            self.enter();self.arrival(4400,3900);self.travel('K08',direction=1)
            self.monotonic+=60
            self.assertIn('error',self.packet(READY))
        self.assertEqual(CharacterStore(self.rs_path).get(0)['map'],'K07')
        self.assertEqual(CharacterStore(self.rs_path).get(0)['x'],4400)

    def test_monotonic_effect_expiry_across_population_and_duplicate_ready(self):
        self.character,_,_=self.store.cast_cat(self.character['id'],self.character['revision'],self.epoch_ms)
        with self.running():
            self.enter();self.monotonic+=10
            self.travel('K08',direction=1)
            self.monotonic+=21  # Wall clock frozen; original generation must still expire.
            self.packet(READY);self.assertFalse(self.world.character['active_effects'])
            self.assertEqual(len(self.out),2)  # Arrival text then one effect removal.
            self.packet(READY);self.assertEqual(self.out,[])

    def test_effect_expiring_before_first_ready_removes_once_without_reset(self):
        self.character,_,_=self.store.cast_cat(self.character['id'],self.character['revision'],self.epoch_ms)
        with self.running():
            self.check('enter');self.monotonic+=31;self.epoch_ms+=31000
            self.packet(READY);self.assertEqual(len(self.out),1)
            self.assertFalse(self.world.character['active_effects'])
            self.packet(READY);self.assertEqual(self.out,[])

    def test_refused_edge_keeps_committed_effect_removal_before_notice(self):
        self.character,_,_=self.store.cast_cat(self.character['id'],self.character['revision'],self.epoch_ms)
        with self.assertRaises(TravelError):self.catalog.crossing_point('H10','H09',0,240,128)
        with self.running():
            self.enter();self.travel('H10');self.packet(READY)
            self.monotonic+=31;self.epoch_ms+=31000
            self.arrival(240,128)
            self.assertIsNone(self.world.pending);self.assertFalse(self.world.character['active_effects'])
            self.assertEqual(len(self.out),2)
            self.travel('h10');self.assertIsNone(self.world.pending)

    def test_reconnecting_inside_portal_suppresses_trigger_until_leaving(self):
        portal=next(p for map_id in self.catalog.fields for p in self.catalog.portals(map_id) if p.destination==p.map_id)
        left,top,_,_=portal.rectangle
        self.character.update(map=portal.map_id,x=left,y=top,z=0)
        self.store.save(self.character)
        with self.running():
            self.enter();self.arrival(left,top);self.assertIsNone(self.world.pending)
            self.arrival(left-1,top);self.arrival(left,top)
            self.assertIsNotNone(self.world.pending);self.packet(READY)
            self.assertEqual(tuple(self.world.character[k] for k in ('x','y','z')),portal.point)

    def test_auto_edge_landing_and_portal_reentry_latch(self):
        with self.running():
            self.enter();self.arrival(4208,8032)
            self.assertIsNotNone(self.world.pending);self.packet(READY)
            self.assertEqual((self.world.character['x'],self.world.character['y']),(4208,240))
            portal=next(p for map_id in self.catalog.fields for p in self.catalog.portals(map_id) if p.destination==p.map_id)
            self.travel(portal.map_id);self.packet(READY)
            left,top,right,bottom=portal.rectangle
            self.travel(portal.map_id,'teleport',point=[left,top,0]);self.packet(READY)
            self.arrival(left,top);self.assertIsNone(self.world.pending)  # Arrival inside cannot retrigger.
            self.arrival(left-1,top)
            self.arrival(left,top);self.assertIsNotNone(self.world.pending)
            self.packet(READY);self.assertEqual(tuple(self.world.character[k] for k in ('x','y','z')),portal.point)

if __name__=='__main__':unittest.main()
