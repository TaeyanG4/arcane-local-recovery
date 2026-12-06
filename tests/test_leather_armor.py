"""Version 1.2.0: compare migration state separately from wall-clock timestamps.

Disposable saves and original x86 fixtures only; no game GUI or actual saves.
"""
import copy
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import shutil
import struct
import unittest

import test_starter_clothing as clothing
import test_fireball as fireball
import test_stiletto as swords
import test_city_supply as city
from test_rust_migration import snapshot
from arcane.skill_rules import POINTS
from test_buckler_equipment import probe_equipment
from native_codec import NativeCodec, OBJ

ROOT = Path(__file__).resolve().parents[1]
SPECS = {81:('캡',15,15,50),86:('레더 아머',25,4,85),
         92:('레더 레깅',21,3,75),98:('레더 건틀렛',19,8,50)}


class LeatherArmorTests(unittest.TestCase):
    setUpClass = classmethod(clothing.StarterClothingTests.setUpClass.__func__)
    seed = clothing.StarterClothingTests.seed
    run_command = clothing.StarterClothingTests.run_command
    run_store = clothing.StarterClothingTests.run_store
    check_backup = clothing.StarterClothingTests.check_backup
    one = clothing.StarterClothingTests.one
    create = clothing.StarterClothingTests.create
    saved = clothing.StarterClothingTests.saved
    move = clothing.StarterClothingTests.move
    compat = clothing.StarterClothingTests.compat
    sql = fireball.FireballTests.sql

    def setUp(self):
        clothing.StarterClothingTests.setUp(self)
        self.prepare()

    def prepare(self,version=17,gender=0):
        self.run_command('migrate-armor-store' if version==17 else 'migrate-equipment-color-store')
        self.create(gender=gender)
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,gold=1000")
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[25],))
        rows=self.one(dict(op='npcs',owner=1,map='M07',city_supply=True))
        self.npc=next(n['wire_id'] for n in rows if n['npc_key']=='M07/yahya')

    def buy(self,definition_id,**changes):
        request=dict(op='buy_armor',owner=1,revision=self.saved()['revision'],
                     npc_wire_id=self.npc,request_key=f'{definition_id:032x}',definition=definition_id)
        request.update(changes)
        return self.run_store([request])[0]

    def test_v16_migration_preserves_every_table_and_older_mode_refuses_new_items(self):
        self.path=self.root/'old.sqlite3';self.prepare(16)
        before=snapshot(self.path,schema=True)
        self.assertEqual(self.buy(81),{'error':'armor requires schema17'})
        self.assertEqual(snapshot(self.path,schema=True),before)
        report=self.run_command('migrate-armor-store')
        self.check_backup(report['backup'],before)
        expected=copy.deepcopy(before);expected['user_version']=17
        self.assertEqual(snapshot(self.path,schema=True),expected)
        self.assertEqual(self.run_command('migrate-armor-store'),
            dict(from_version=17,to_version=17,backup=None,npc_owners=[]))
        self.path=self.root/'tampered-v16.sqlite3';self.prepare(16)
        self.sql("INSERT INTO items VALUES(120000001,1,81,1,0,1,255,'local_yahya_armor81_v1')")
        before=snapshot(self.path,schema=True)
        self.run_command('migrate-armor-store',success=False)
        self.assertEqual(snapshot(self.path,schema=True),before)

    def test_older_saves_direct_upgrade_matches_validated_intermediate_upgrade(self):
        for version in (1,7,14,15):
            with self.subTest(version=version):
                self.path=self.root/f'direct{version}'/'save.sqlite3'
                if version<=7:self.seed(version,owners=1)
                else:
                    self.run_command('migrate-resource-store' if version==14 else 'migrate-wearable-store')
                    self.create()
                before=snapshot(self.path,schema=True)
                report=self.run_command('migrate-armor-store')
                self.assertEqual((report['from_version'],report['to_version']),(version,17))
                self.check_backup(report['backup'],before)
                direct=snapshot(self.path,schema=True)
                self.path=self.root/f'via16-{version}'/'save.sqlite3'
                self.path.parent.mkdir()
                shutil.copyfile(report['backup'],self.path)
                self.run_command('migrate-equipment-color-store')
                self.run_command('migrate-armor-store')
                via=snapshot(self.path,schema=True)
                # Both legitimate migration paths stamp CURRENT_TIMESTAMP.
                # Preserve the exact backup assertion above and compare every
                # schema/state value except this independently elapsed clock.
                for result in (direct,via):
                    for row in result['characters']:
                        datetime.strptime(row.pop('updated_at'),'%Y-%m-%d %H:%M:%S')
                self.assertEqual(via,direct)

    def test_source_requirements_both_genders_live_grants_and_native_full_roundtrip(self):
        from resource_catalog import read_archive,tokenize
        entries=read_archive((ROOT/'runtime/Arcane.res').read_bytes())
        symbols={r[1]['value']:r[2]['value'] for r in tokenize(entries['definearcane.h']['raw'])
                 if len(r)==3 and r[0]['value']=='#define'}
        for row in tokenize(entries['property.inc']['raw']):
            if len(row)!=79 or symbols.get(row[0]['value']) not in {str(i) for i in SPECS}:continue
            definition=int(symbols[row[0]['value']])
            self.assertEqual((row[1]['value'],int(row[26]['value']),int(symbols[row[50]['value']]),int(row[23]['value'])//10),SPECS[definition])
        for gender in (0,1):
            self.path=self.root/f'gender{gender}.sqlite3';self.prepare(gender=gender)
            for definition,(_,strength,slot,price) in SPECS.items():
                with self.subTest(gender=gender,definition=definition):
                    prior=self.saved();raw=self.compat(op='player',character=prior,preview=False)
                    codec,_,_,_,_,_,_,bag,_,_=probe_equipment.fixture(raw)
                    player=prior['object_id'];codec.put(0x533510,player)
                    # Same visual-effect boundaries as the existing shield grant fixture.
                    from unicorn import UC_HOOK_CODE
                    for address in (0x468f70,0x468ad0):
                        codec.uc.hook_add(UC_HOOK_CODE,lambda *args:codec.ret(0),
                                         begin=address,end=address)
                    c,item=self.buy(definition)['ok']
                    live=self.compat(op='live_item_add',player=player,item=item)
                    probe_equipment.dispatch(codec,player,[live])
                    self.assertEqual(probe_equipment.native_player(codec),self.compat(op='player',character=c,preview=False))
                    self.assertEqual((item['color'],item['quantity']),(255,1))
                    body=self.compat(op='equipment',item=item,preview=False)
                    native=NativeCodec().player({0x20:(5,2),0x22:(definition,2),0x48:item['wire_id'],
                        0x9c:(1,2),0x9e:(255,1),0xa6:(0xffff,2),0xa8:(0xffff,2)},address=0x46da20)
                    self.assertEqual(body,native);self.assertEqual(len(body),29)
                    if definition==92:
                        boots=next(i for i in c['items'] if i['definition_id']==108)
                        c=self.move(c,boots,[0,41])['ok']
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength-1],))
                    self.sql('UPDATE character_nutrition SET pp=1')
                    before=snapshot(self.path,schema=True)
                    self.assertEqual(self.move(self.saved(),item,[1,slot]),{'error':'armor requirements not met'})
                    self.assertEqual(snapshot(self.path,schema=True),before)
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
                    self.sql('UPDATE character_nutrition SET pp=1')
                    c=self.move(self.saved(),item,[1,slot])['ok']
                    raw=self.compat(op='player',character=c,preview=False)
                    codec,_,_,_,pointer,_,ui,bag,_,eq=probe_equipment.fixture(raw,'equipment',slot)
                    codec.put(0x533510,player)
                    self.assertEqual(probe_equipment.native_player(codec),raw)
                    self.assertTrue(codec.call(0x481680,OBJ,[pointer]))
                    codec.put(OBJ+0x45f8,strength-1)
                    self.assertFalse(codec.call(0x481680,OBJ,[pointer]))
                    # Removing equipment remains possible below its requirement.
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength-1],))
                    item=next(i for i in c['items'] if i['definition_id']==definition)
                    c=self.move(self.saved(),item,[0,item['definition_id']%20+10])['ok']
                    self.assertEqual(self.saved(),c)
            self.assertEqual(self.saved()['gold'],740)

    def test_leg_and_boots_exclusion_in_both_directions_and_reload(self):
        c,legs=self.buy(92)['ok'];boots=next(i for i in c['items'] if i['definition_id']==108)
        before=snapshot(self.path,schema=True)
        self.assertEqual(self.move(c,legs,[1,3]),{'error':'leggings exclude boots'})
        self.assertEqual(snapshot(self.path,schema=True),before)
        c=self.move(c,boots,[0,41])['ok'];c=self.move(c,legs,[1,3])['ok']
        boots=next(i for i in c['items'] if i['definition_id']==108)
        before=snapshot(self.path,schema=True)
        self.assertEqual(self.move(c,boots,[1,9]),{'error':'leggings exclude boots'})
        self.assertEqual(snapshot(self.path,schema=True),before)
        self.sql('UPDATE items SET container=1,slot=9 WHERE definition_id=108')
        self.assertEqual(self.run_store([dict(op='get',slot=0)])[0],{'error':'leggings exclude boots'})

    def test_purchase_guards_late_receipt_failure_and_corrupt_items_are_atomic(self):
        for changes in (dict(owner=2),dict(revision=-1),dict(npc_wire_id=self.npc+1),
                        dict(request_key='bad'),dict(definition=113)):
            before=snapshot(self.path,schema=True)
            self.assertIn('error',self.buy(81,**changes))
            self.assertEqual(snapshot(self.path,schema=True),before)
        for change,restore in (("gold=49","gold=1000"),("battle_mode=1","battle_mode=0"),
                               ("x=1","x=6323")):
            self.sql('UPDATE characters SET '+change);before=snapshot(self.path,schema=True)
            self.assertIn('error',self.buy(81));self.assertEqual(snapshot(self.path,schema=True),before)
            self.sql('UPDATE characters SET '+restore)
        self.sql("CREATE TRIGGER fail_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'test'); END")
        before=snapshot(self.path,schema=True)
        self.assertIn('error',self.buy(81));self.assertEqual(snapshot(self.path,schema=True),before)
        self.sql('DROP TRIGGER fail_receipt')
        c,item=self.buy(81)['ok'];before=snapshot(self.path,schema=True)
        self.assertEqual(self.buy(81),{'error':'armor already owned'})
        self.assertEqual(snapshot(self.path,schema=True),before)
        for change,restore in (("color=5","color=255"),("quantity=2","quantity=1"),
                ("origin_key='wrong'","origin_key='local_yahya_armor81_v1'"),
                ("container=2,slot=1",f"container=0,slot={item['slot']}")):
            self.sql('UPDATE items SET '+change+' WHERE definition_id=81')
            before=snapshot(self.path,schema=True)
            self.assertIn('error',self.run_store([dict(op='get',slot=0)])[0])
            self.assertEqual(snapshot(self.path,schema=True),before)
            self.sql('UPDATE items SET '+restore+' WHERE definition_id=81')

    def test_inline_and_scheduled_hits_use_same_strength_checked_reduction(self):
        for definition,strength,expected in ((81,15,2),(81,14,3),(86,25,1),(86,24,3),(0,25,1),(0,14,3)):
            for scheduled in (False,True):
                with self.subTest(definition=definition,strength=strength,scheduled=scheduled):
                    self.path=self.root/f'combat{definition}-{strength}-{scheduled}.sqlite3';self.prepare()
                    for selected in ([definition] if definition else SPECS):
                        c,item=self.buy(selected)['ok']
                        if selected==92:
                            boots=next(i for i in c['items'] if i['definition_id']==108)
                            c=self.move(c,boots,[0,41])['ok']
                        self.assertIn('ok',self.move(c,item,[1,SPECS[selected][2]]))
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
                    self.sql("UPDATE characters SET map='K07',x=4304,y=3744,battle_mode=1")
                    self.sql('UPDATE character_nutrition SET pp=1')
                    encounters=self.one(dict(op='ensure_encounters',owner=1,map='K07'))
                    rat=next(e for e in encounters if e['definition_id']==209 and e['x']==4304)
                    if not scheduled:
                        c=self.saved();hp=c['hp']
                        result=self.one(dict(op='attack',owner=1,revision=c['revision'],target_id=rat['wire_id'],
                            target_revision=rat['revision'],epoch_ms=1000000))
                        self.assertEqual(result[1]['counter_damage'],expected)
                        self.assertEqual(result[0]['hp'],hp-expected)
                    else:
                        self.now=100.0
                        server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
                        try:
                            with fireball.FireballTests.running(self,('--monster-ai','--armor')):
                                self.tick(.1);hp=self.state['character']['hp'];self.tick(.351)
                                self.assertEqual(self.state['character']['hp'],hp-expected)
                        finally:self.binary=server

    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick


class ArmorMenuTests(unittest.TestCase):
    setUpClass=classmethod(LeatherArmorTests.setUpClass.__func__)
    prepare=LeatherArmorTests.prepare
    run_command=LeatherArmorTests.run_command
    run_store=LeatherArmorTests.run_store
    create=LeatherArmorTests.create
    one=LeatherArmorTests.one
    sql=LeatherArmorTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    check_native_catalog=swords.SwordFamilyTests.check_native_catalog

    def setUp(self):
        LeatherArmorTests.setUp(self)
        self.npc={'wire_id':self.npc}
        self.now=100.0
        self.original={definition:dict(definition=definition,name=name,strength=strength,price=price)
            for definition,(name,strength,slot,price) in SPECS.items()}

    @contextmanager
    def running(self):
        server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
        try:
            with fireball.FireballTests.running(self,(*city.FLAGS,'--armor')):yield
        finally:self.binary=server

    def test_native_bounded_menu_all_four_prices_cached_back_and_exactly_once(self):
        categories={'입문 검':(59,55,58),'중급 검':(57,54,53),
                    '상급 검':(56,48,51,47),'양손검':(49,60,52),'가죽 방어구':tuple(SPECS)}
        self.check_native_catalog(categories,tuple(SPECS),
            lambda spec:f"{spec['name'].removeprefix('레더 ')}{spec['price']}G 구입",
            lambda spec:f"{spec['name']}: {spec['price']}골드 / 착용 힘{spec['strength']}. 구입하면 가방에 지급됩니다."
                +(' 레깅은 부츠를 벗은 뒤 장착하세요.' if spec['definition']==92 else ''))
        self.assertEqual(self.sql('SELECT gold FROM characters'),[(740,)])
        self.assertEqual(self.sql('SELECT definition_id,unit_price FROM trade_receipts ORDER BY rowid'),
                         [(definition,spec[3]) for definition,spec in SPECS.items()])


if __name__=='__main__':unittest.main()
