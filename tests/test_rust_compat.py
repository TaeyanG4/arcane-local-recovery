"""Rust/Python v21 differential contracts; temporary saves, never game GUI."""
import copy
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import unittest

from arcane import arcane_protocol as wire, world_protocol as world, skill_rules as rules, shop_protocol as shop
from arcane.character_store import CharacterStore

ROOT = Path(__file__).resolve().parents[1]
APPEARANCE = [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7]


class RustCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        default = ROOT / 'arcane/rust/target/debug' / ('arcane-compat.exe' if os.name == 'nt' else 'arcane-compat')
        cls.binary = Path(os.environ.get('ARCANE_RUST_COMPAT', default))
        if not cls.binary.is_file():
            raise unittest.SkipTest('Rust executable absent; run python tools/run_tests.py --suite rust')

    def compare(self, cases):
        requests = ''.join(json.dumps(request, ensure_ascii=True) + '\n' for request, _ in cases)
        process = subprocess.run([str(self.binary)], input=requests, text=True,
                                 encoding='utf-8', capture_output=True, timeout=60, check=True)
        self.assertEqual(process.stderr, '')
        results = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(len(results), len(cases))
        for index, ((request, expected), actual) in enumerate(zip(cases, results)):
            with self.subTest(index=index, operation=request['op']):
                if expected is None:
                    self.assertIn('error', actual)
                else:
                    self.assertEqual(actual, {'ok': expected})

    def test_utf8_internal_cp949_complete_bmp_encoding(self):
        supported = []
        for point in range(0x10000):
            text = chr(point)
            try:
                text.encode('cp949')
            except UnicodeEncodeError:
                continue
            supported.append(text)
        text = ''.join(supported)
        self.compare([({'op': 'encode', 'text': text}, text.encode('cp949').hex()),
                      ({'op': 'encode', 'text': '미지원🦀'}, None)])

    def test_cp949_decoder_all_single_bytes_and_double_byte_sequences(self):
        cases = []
        for raw in [bytes([a]) for a in range(256)] + [bytes([a,b]) for a in range(128,256) for b in range(256)]:
            try:
                expected = raw.decode('cp949')
            except UnicodeDecodeError:
                expected = None
            cases.append(({'op': 'decode', 'hex': raw.hex()}, expected))
        self.compare(cases)

    def test_mfc_strings_and_login_truncation(self):
        cases = []
        for text in ['제이미 약국', '', 'ASCII', '똠뷁힣', *['a'*n for n in (254,255,4096,4097,65533,65534)]]:
            data = wire.cstring(text)
            cases.append(({'op': 'cstring', 'text': text}, data.hex()))
            cases.append(({'op': 'read_string', 'hex': data.hex()}, text if len(text.encode('cp949'))<=4096 else None))
        payload = struct.pack('<I', wire.LOGIN)+wire.cstring('local')+wire.cstring('local')
        cases.extend(({'op': 'login', 'hex': payload[:cut].hex()}, None) for cut in range(len(payload)))
        cases.extend([({'op':'login','hex':payload.hex()}, True),
                      ({'op':'login','hex':(payload+b'\0').hex()}, None),
                      ({'op':'read_string','hex':'fffeff'}, None)])
        self.compare(cases)

    def test_tcp_fragmentation_coalescing_and_valid_prefix_before_error(self):
        rng = random.Random(20261204)
        cases = []
        for _ in range(100):
            payloads = [(rng.choice([b'#',b'%']),rng.randbytes(rng.randrange(1,300))) for _ in range(rng.randrange(1,20))]
            data = b''.join(wire.frame(marker,payload) for marker,payload in payloads)
            if rng.choice([False,True]): data += rng.choice([b'!',b'#\x05\0\0\0',b'#\xff\xff\xff\x7f',b'#\x09'])
            chunks = []
            while data:
                size = rng.randrange(1,90); chunks.append(data[:size]); data=data[size:]
            reader = wire.FrameReader(); frames = []; rejected = False
            for chunk in chunks:
                try:
                    for marker,payload in reader.feed(chunk): frames.append([marker[0],payload.hex()])
                except wire.ProtocolError:
                    rejected=True; break
            cases.append(({'op':'frames','chunks':[c.hex() for c in chunks]},
                          {'frames':frames,'pending':len(reader.buffer),'rejected':rejected}))
        for session in (0,1,2147483647,4294967295):
            cases.append(({'op':'handshake','session':session},wire.handshake(session).hex()))
        self.compare(cases)

    def test_growth_formulas_thresholds_plateaus_and_tie_order(self):
        rng = random.Random(18)
        cases = []
        samples = [[0]*4,[1200]*4,[rules.POINTS[90]]*4,[rules.POINTS[100],0,0,0]]
        samples.extend([rng.randrange(1201) for _ in range(4)] for _ in range(1000))
        for index,points in enumerate(samples):
            race=index%11; cap=rules.sword_cap(race)
            upper=rules.EXPERIENCE[51]-1 if cap==50 else rules.EXPERIENCE[100]
            xp=rng.randrange(upper+1)
            appearance=[rng.randrange(1,100) for _ in range(4)]
            expected=dict(levels=rules.stat_levels(points),mp=rules.maximum_mp(points,race),
                soul_cap=rules.soul_cap(race),sword_cap=cap,soul=rules.grow_soul_once(points),
                sword=rules.grow_sword_once(points),advance=rules.advance_sword(xp,race),
                initial=rules.initial_points(appearance))
            cases.append((dict(op='rules',points=points,race=race,xp=xp,appearance=appearance),json.loads(json.dumps(expected))))
        for level in range(101):
            for delta in (-1,0,1):
                xp=max(0,rules.EXPERIENCE[level]+delta); points=max(0,rules.POINTS[level]+delta)
                for cap in (50,100):
                    cases.append((dict(op='levels',xp=xp,points=points,cap=cap),
                        dict(experience=rules.level_for_experience(xp,cap),points=rules.level_for_points(points))))
        self.compare(cases)

    def test_player_npc_inventory_effects_and_preview_ids(self):
        cases=[]
        with tempfile.TemporaryDirectory() as directory:
            store=CharacterStore(Path(directory)/'compat.sqlite3')
            characters=[]
            for slot,race in enumerate((0,3,4,6,10)):
                appearance=APPEARANCE.copy(); appearance[10]=race; appearance[4]=slot%2
                c=store.create(slot,'복원'+str(slot),appearance); characters.append(c)
                cases.append((dict(op='player',character=c,preview=True),world.serialize_player(c,preview=True).hex()))
                for preview in (False,True):
                    cases.append((dict(op='player',character=c,preview=preview),world.serialize_player(c,preview).hex()))
                for direction in range(4):
                    cases.append((dict(op='map_change',character=c,direction=direction),world.map_change(c,direction).hex()))
            cases.append((dict(op='characters',characters=characters),world.character_list(characters).hex()))
            cases.append((dict(op='characters',characters=[]),world.character_list([]).hex()))
            c=copy.deepcopy(characters[0])
            c['items'] += [dict(wire_id=100000000+i,definition_id=d,quantity=q,container=box,slot=slot,color=5)
                for i,(d,q,box,slot) in enumerate([(191,5,0,41),(135,1,0,3),(113,1,0,4),(50,1,1,16),(191,1,2,20)])]
            c['active_effects']=[dict(ability_id=1270,state='ACTIVE')]
            for preview in (False,True):
                cases.append((dict(op='player',character=c,preview=preview),world.serialize_player(c,preview).hex()))
            for box in (0,2): cases.append((dict(op='inventory',character=c,container=box),world.map_inventory(c,box).hex()))
            for definition in (205,209,49,61,63,71):
                npc=copy.deepcopy(c); npc.update(npc=True,creature=definition,name='시험NPC',items=[],active_effects=[])
                for hp in (0,32):
                    npc['hp']=hp
                    cases.append((dict(op='player',character=copy.deepcopy(npc),preview=False),world.serialize_player(npc).hex()))
                    cases.append((dict(op='spawn',character=copy.deepcopy(npc),live=False),world.spawn(npc).hex()))
                    if definition in (205,209):
                        cases.append((dict(op='spawn',character=copy.deepcopy(npc),live=True),world.spawn(npc,live=True).hex()))
            for preview in (False,True):
                for definition,item in world.ITEMS.items():
                    row=dict(wire_id=100000009,definition_id=int(definition),quantity=1,container=1,slot=item['slot'],color=7)
                    cases.append((dict(op='equipment',item=row,preview=preview),world.equipment_item_body(row,preview).hex()))
        self.compare(cases)

    def test_invalid_actor_effects_and_inventory_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            c=CharacterStore(Path(directory)/'compat.sqlite3').create(0,'Invalid',APPEARANCE)
        cases=[]
        invalids=[dict(active_effects=[dict(ability_id=999,state='ACTIVE')]),dict(knowledge_xp=[100]*20),
                  dict(active_effects=[dict(ability_id=1270,state='EXPIRED')])]
        for change in invalids:
            bad=copy.deepcopy(c); bad.update(change)
            with self.assertRaises((ValueError,KeyError)): world.serialize_player(bad)
            cases.append((dict(op='player',character=bad,preview=False),None))
        for slot,quantity,definition in ((42,1,135),(3,6,191),(3,2,135),(3,1,999)):
            bad=copy.deepcopy(c); bad['items'].append(dict(wire_id=100000000,definition_id=definition,quantity=quantity,container=0,slot=slot,color=0))
            with self.assertRaises(ValueError): world.serialize_player(bad)
            cases.append((dict(op='player',character=bad,preview=False),None))
        self.compare(cases)

    def test_combat_resources_growth_and_item_responses_match_python(self):
        with tempfile.TemporaryDirectory() as directory:
            character=CharacterStore(Path(directory)/'response.sqlite3').create(0,'전투',APPEARANCE)
        cases=[]; player=character['object_id']; rng=random.Random(45)
        for op,fn in [('health',world.health),('mana',world.mana)]:
            for value in (-32769,-32768,-1,0,1,32767,32768):
                try: expected=fn(player,value).hex()
                except struct.error: expected=None
                cases.append((dict(op=op,object=player,value=value),expected))
        for delta in [-19,*range(-18,19),19,True,1.0]:
            try: expected=world.movement_speed_delta(player,delta).hex()
            except ValueError: expected=None
            cases.append((dict(op='speed',object=player,delta=delta),expected))
        for xp in (0,1,59,60,65535,2147483647,4294967295):
            for op,fn in [('soul',world.soul_experience),('sword',world.sword_experience)]:
                cases.append((dict(op=op,object=player,xp=xp),fn(player,xp).hex()))
        for kind in (0x1b,0x1c,0x1d,0x1e):
            try: expected=world.cat_effect(player,kind).hex()
            except ValueError: expected=None
            cases.append((dict(op='cat_effect',object=player,kind=kind),expected))
        for definition in (205,209,49,220):
            for npc in (False,True):
                c=dict(character,npc=npc,creature=definition,x=rng.randrange(65536),y=rng.randrange(65536),z=8192)
                try: expected=world.creature_attack(c,100000012).hex()
                except ValueError: expected=None
                cases.append((dict(op='creature_attack',character=c,target=100000012),expected))
                for before,damage in [(0,0),(0,65535),(65535,65535),(7,65535),(7,2)]:
                    for react in (False,True):
                        cases.append((dict(op='combat_hit',character=c,attacker=player,prior_hp=before,damage=damage,react=react),
                                      world.combat_hit(c,player,before,damage,react).hex()))
                cases.append((dict(op='combat_death',character=c,killer=player),world.combat_death(c,player).hex()))
        for definition in (135,191,113,50,803):
            for quantity in (0,1,5,6):
                for container in (0,1,2):
                    item=dict(wire_id=100000001,definition_id=definition,quantity=quantity,container=container,slot=0,color=3)
                    try: expected=world.live_item_add(player,item).hex()
                    except ValueError: expected=None
                    cases.append((dict(op='live_item_add',player=player,item=item),expected))
        cases.append((dict(op='open_map',player=player),world.open_map(player).hex()))
        self.compare(cases)

    def test_native_menu_scripts_tokens_and_order_match_python(self):
        cases=[]; player=1000001; npc=100000002
        keys=sorted(world.NATIVE_MENU_KEYS|{'#init','#close','닫기','unknown'})
        for key in keys:
            try: expected=world.native_menu_open(player,npc,key).hex()
            except ValueError: expected=None
            cases.append((dict(op='menu_open',player=player,npc=npc,key=key),expected))
            for token in (None,(1,2),(2147483647,2147483647),(0,2),(-1,2),(1,2147483648),(True,1),(1.0,2),(1,2,3)):
                for notice in (None,'저장된 보상입니다.'):
                    try: expected=world.native_menu_body(player,npc,key,token,notice).hex()
                    except ValueError: expected=None
                    cases.append((dict(op='menu_body',player=player,npc=npc,key=key,token=token,notice=notice),expected))
        for key,source in [('포션 구입','void main(){DoBuy();}'),('닭고기 판매','void main(){DoSell();}'),
                           ('포션 구입','void main(){DoSell();}'),('모험 안내','void main(){DoBuy();}')]:
            for token in (None,(1,2)):
                try: expected=world.native_menu_body(player,npc,key,token=token,source=source).hex()
                except ValueError: expected=None
                cases.append((dict(op='menu_body',player=player,npc=npc,key=key,source=source,token=token),expected))
        for source in ('',world.NATIVE_EXIT_SOURCE,'a'*1023,'a'*1024,'가'*511,'가'*512,'bad\0body','미지원🦀'):
            try: expected=world.native_script_body('#init',source).hex()
            except (ValueError,UnicodeError): expected=None
            cases.append((dict(op='menu_script',key='#init',source=source),expected))
        cases.append((dict(op='menu_close',player=player,npc=npc),world.native_menu_close(player,npc).hex()))
        for notice in (None,'','거래가 끝났습니다.'):
            cases.append((dict(op='menu_release',player=player,npc=npc,notice=notice),world.native_menu_release(player,npc,notice).hex()))
        self.compare(cases)

    def test_shop_wallet_quote_sale_and_stock_responses_match_python(self):
        cases=[]; base=dict(session=4294967295,owner=1000001,revision=9223372036854775807,gold=2147483647)
        def add_control(params,op='shop_control'):
            fn=shop.control if op=='shop_control' else shop.sell_control
            try: expected=fn(**params).hex()
            except (ValueError,struct.error): expected=None
            cases.append((dict(op=op,**params),expected))
        add_control(base)
        for kind in (0,1,2,3):
            for maximum in (0,1,5,6):
                add_control(dict(base,kind=kind,epoch=2147483647,npc=100000002,stock=100000003,maximum=maximum))
        for key,values in [('session',[0,1,4294967296]),('owner',[0,2147483646,2147483647]),
                           ('revision',[-1,0,9223372036854775808]),('gold',[-1,0,2147483648])]:
            for value in values: add_control(dict(base,**{key:value}))
        for kind in (0,1,2,3,4):
            for epoch in (0,1,2147483647,2147483648):
                for npc in (0,1,2147483646,2147483647):
                    add_control(dict(base,kind=kind,epoch=epoch,npc=npc),'sell_control')
        for npc in (0,1,2147483646,2147483647):
            for stock in (None,0,100000003,2147483647):
                for maximum in (0,1,5,6):
                    for definition in (191,135,50):
                        try: expected=shop.stock_body(npc,stock,maximum,definition).hex()
                        except ValueError: expected=None
                        cases.append((dict(op='stock_body',npc=npc,stock=stock,maximum=maximum,definition=definition),expected))
        for stock,maximum in [(None,0),(100000003,1),(100000003,5)]:
            cases.append((dict(op='stock_snapshot',player=1000001,npc=100000002,stock=stock,maximum=maximum),
                          shop.stock_snapshot(1000001,100000002,stock,maximum).hex()))
        cases.append((dict(op='clear_stock',player=1000001,npc=100000002),shop.clear_stock(1000001,100000002).hex()))
        self.compare(cases)

    def test_sale_intent_identity_cancel_and_all_truncations_match_python(self):
        cases=[]; valid=struct.pack('<IB5I',0x222,1,100000003,17,135,1,100000002)
        packets=[valid[:i] for i in range(len(valid))]+[valid+b'\0']
        for flag in (0,1,2,3):
            for item,definition,quantity in [(0,0,0),(100000003,135,1),(0,135,0),(0,0,1),(4294967295,4294967295,4294967295)]:
                for epoch,npc in [(0,1),(1,0),(2147483647,2147483646),(2147483648,1),(1,2147483647),(1,100000002)]:
                    packets.append(struct.pack('<IB5I',0x222,flag,item,epoch,definition,quantity,npc))
        packets.append(struct.pack('<I',0x221)+valid[4:])
        for raw in packets:
            try: expected=list(shop.parse_sell_intent(raw))
            except ValueError: expected=None
            cases.append((dict(op='sell_intent',hex=raw.hex()),expected))
        self.compare(cases)

    def test_creation_position_and_actions_with_malformed_variants(self):
        rng=random.Random(231); cases=[]
        creation=struct.pack('<IBB',0x21a,0,2)+b'\0'*5+wire.cstring('아케인')+bytes(APPEARANCE)
        for data in [creation]+[creation[:cut] for cut in range(len(creation))]+[creation+b'\0']:
            try:
                slot,name,appearance=world.parse_creation(data); expected=dict(slot=slot,name=name,appearance=appearance)
            except (ValueError,struct.error): expected=None
            cases.append((dict(op='creation',hex=data.hex()),expected))
        for extent in ((8160,8160),(4096,2048)):
            for _ in range(150):
                data=struct.pack('<IBHHHB',0x239,0,rng.randrange(9000),rng.randrange(9000),rng.randrange(8300),rng.randrange(33))
                try: expected=list(world.parse_position(data,extent))
                except ValueError: expected=None
                cases.append((dict(op='parse_position',hex=data.hex(),extent=extent),expected))
            for kind in range(33):
                args=b'' if kind==9 else b'\x05\x05Y'+struct.pack('<I',100000004)+b'\x06Y'+struct.pack('<HH',50,60)+b'\x07Y\x02\0\x00Y\xffY'
                data=struct.pack('<IHHB',0x231,100,100,0)+bytes([0x19,kind,ord('O')])+args+b'\x19\x01\x19'+struct.pack('<HH',200,200)
                variants=[data]+[data[:cut] for cut in range(len(data))]+[data+b'\0']
                for item in variants:
                    try:
                        expected=world.parse_action(item,extent); expected['body']=expected['body'].hex()
                        expected=json.loads(json.dumps(expected))
                    except (ValueError,struct.error): expected=None
                    cases.append((dict(op='action',hex=item.hex(),extent=extent),expected))
        self.compare(cases)


if __name__ == '__main__':
    unittest.main()
