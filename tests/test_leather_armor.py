"""Version 1.4.0: ordinary heavy armor progression and native bounded menus.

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
PROGRESSION = {87:('스튜드 레더 아머',30,4,380),93:('스튜드 레더 레깅',26,3,136),
               99:('스튜드 레더 건틀렛',24,8,96),82:('체인 헬름',32,15,120),
               88:('체인 메일',46,4,1328),94:('체인 레깅',40,3,516),
               100:('체인 건틀렛',36,8,156)}

HEAVY = {83: ('바이킹 헬름', 39, 15, 220), 84: ('오픈 헬름', 52, 15, 280), 85: ('풀 헬름', 61, 15, 400), 89: ('밴디드 메일', 57, 4, 2213), 90: ('스케일 메일', 75, 4, 3196), 91: ('플레이트 메일', 85, 4, 4000), 95: ('밴디드 레깅', 50, 3, 732), 96: ('스케일 레깅', 66, 3, 1410), 97: ('플레이트 레깅', 74, 3, 2232), 101: ('밴디드 건틀렛', 45, 8, 464), 102: ('스케일 건틀렛', 60, 8, 596), 103: ('플레이트 건틀렛', 68, 8, 980)}


class LeatherArmorTests(unittest.TestCase):
    specs = SPECS
    start_gold = 1000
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
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,gold=?",(self.start_gold,))
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[max(s[1] for s in self.specs.values())],))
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
            if len(row)!=79 or symbols.get(row[0]['value']) not in {str(i) for i in self.specs}:continue
            definition=int(symbols[row[0]['value']])
            self.assertEqual((row[1]['value'],int(row[26]['value']),int(symbols[row[50]['value']]),int(row[23]['value'])//10),self.specs[definition])
        for gender in (0,1):
            self.path=self.root/f'gender{gender}.sqlite3';self.prepare(gender=gender)
            for definition,(_,strength,slot,price) in self.specs.items():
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
                    if slot==3 and any(i['definition_id']==108 and i['container']==1 for i in c['items']):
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
                    c=self.saved()
                    free=next(s for s in range(42) if not any(i['container']==0 and i['slot']==s for i in c['items']))
                    c=self.move(c,item,[0,free])['ok']
                    self.assertEqual(self.saved(),c)
            self.assertEqual(self.saved()['gold'],self.start_gold-sum(s[3] for s in self.specs.values()))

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
    specs = SPECS
    start_gold = 1000
    categories = {'가죽 방어구':tuple(SPECS)}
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
            for definition,(name,strength,slot,price) in self.specs.items()}

    @contextmanager
    def running(self):
        server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
        try:
            with fireball.FireballTests.running(self,(*city.FLAGS,'--armor')):yield
        finally:self.binary=server

    def test_native_bounded_menu_all_prices_cached_back_and_exactly_once(self):
        self.check_native_catalog(self.categories,tuple(self.specs),
            lambda spec:f"{ {87:'스튜드상의',93:'스튜드하의',99:'스튜드장갑',103:'플레이트장갑'}.get(spec['definition'],spec['name'].removeprefix('레더 '))}{spec['price']}G 구입",
            lambda spec:f"{spec['name']}: {spec['price']}골드 / 착용 힘{spec['strength']}. 구입하면 가방에 지급됩니다."
                +(' 부츠를 먼저 벗으세요.' if self.specs[spec['definition']][2]==3 else ''))
        self.assertEqual(self.sql('SELECT gold FROM characters'),[(self.start_gold-sum(s[3] for s in self.specs.values()),)])
        self.assertEqual(self.sql('SELECT definition_id,unit_price FROM trade_receipts ORDER BY rowid'),
                         [(definition,spec[3]) for definition,spec in self.specs.items()])


class ArmorProgressionMenuTests(ArmorMenuTests):
    specs = PROGRESSION
    start_gold = 5000
    categories = {'스튜드 방어구':(87,93,99),'체인 방어구':(82,88,94,100)}


class ArmorProgressionTests(LeatherArmorTests):
    specs = PROGRESSION
    start_gold = 5000

    def test_new_leggings_exclude_boots_in_both_directions_and_on_reload(self):
        for definition in getattr(self,"leggings",(93,94)):
            with self.subTest(definition=definition):
                self.path=self.root/f'leggings-{definition}.sqlite3';self.prepare()
                c,legs=self.buy(definition)['ok']
                boots=next(i for i in c['items'] if i['definition_id']==108)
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

    def test_each_new_purchase_late_sql_failure_and_duplicate_preserve_every_table(self):
        for definition in self.specs:
            with self.subTest(definition=definition):
                self.path=self.root/f'atomic-{definition}.sqlite3';self.prepare()
                for table in ('items','trade_receipts','characters'):
                    operation='UPDATE' if table=='characters' else 'INSERT'
                    self.sql(f"CREATE TRIGGER refuse_armor AFTER {operation} ON {table} BEGIN SELECT RAISE(ABORT,'injected'); END")
                    before=snapshot(self.path,schema=True)
                    self.assertIn('error',self.buy(definition))
                    self.assertEqual(snapshot(self.path,schema=True),before)
                    self.sql('DROP TRIGGER refuse_armor')
                self.assertIn('ok',self.buy(definition));before=snapshot(self.path,schema=True)
                self.assertEqual(self.buy(definition),{'error':'armor already owned'})
                self.assertEqual(snapshot(self.path,schema=True),before)

    def test_chain_set_strength_loss_removes_only_ineligible_defense(self):
        # Synthetic prerequisite at original OLD spawn; balance/normal leveling
        # are outside this per-hit defensive contract.
        for strength,reduction in ((46,12),(45,8),(39,5),(35,2),(31,0)):
            for scheduled in (False,True):
                with self.subTest(strength=strength,scheduled=scheduled):
                    self.path=self.root/f'chain-{strength}-{scheduled}.sqlite3';self.prepare()
                    c=self.saved();boots=next(i for i in c['items'] if i['definition_id']==108)
                    self.move(c,boots,[0,41])
                    for definition in (82,88,94,100):
                        c,item=self.buy(definition)['ok']
                        self.assertIn('ok',self.move(c,item,[1,self.specs[definition][2]]))
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
                    self.sql('UPDATE character_nutrition SET pp=1')
                    rows=self.one(dict(op='ensure_encounters',owner=1,map='OLD'))
                    target=next(e for e in rows if e['definition_id']==161)
                    # A stationary actor overlapping the monster correctly
                    # triggers separation instead of an immediate windup.
                    self.sql("UPDATE characters SET map='OLD',x=?,y=?,z=?,battle_mode=1",(target['x']+48,target['y'],target['z']))
                    c=self.saved();hp=c['hp']
                    if not scheduled:
                        result=self.one(dict(op='attack',owner=1,revision=c['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=1000000))
                        # Original creature data does not establish server damage;
                        # use the configured local base for this contract.
                        expected=max(1,8-reduction)
                        self.assertEqual(result[1]['counter_damage'],expected)
                        self.assertEqual(result[0]['hp'],hp-expected)
                    else:
                        self.now=100.0;server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
                        try:
                            with fireball.FireballTests.running(self,('--monster-ai','--armor','--projectile-control','--arrow-control')):
                                self.tick(.1)
                                self.assertEqual(self.state['monsters'][str(target['wire_id'])]['mode'],'windup')
                                hp=self.state['character']['hp'];self.tick(.351)
                                self.assertEqual(self.state['character']['hp'],hp-max(1,8-reduction))
                        finally:self.binary=server


class HeavyArmorMenuTests(ArmorMenuTests):
    specs = HEAVY
    start_gold = 30000
    categories = {'밴디드 방어구':(83,89,95,101),'스케일 방어구':(84,90,96,102),'플레이트 방어구':(85,91,97,103)}

class HeavyArmorTests(unittest.TestCase):
    specs = HEAVY
    start_gold = 30000
    leggings = (95,96,97)
    setUpClass = classmethod(LeatherArmorTests.setUpClass.__func__)
    setUp = LeatherArmorTests.setUp
    prepare = LeatherArmorTests.prepare
    seed = LeatherArmorTests.seed
    run_command = LeatherArmorTests.run_command
    run_store = LeatherArmorTests.run_store
    one = LeatherArmorTests.one
    create = LeatherArmorTests.create
    saved = LeatherArmorTests.saved
    move = LeatherArmorTests.move
    compat = LeatherArmorTests.compat
    sql = LeatherArmorTests.sql
    buy = LeatherArmorTests.buy
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    test_source_requirements_both_genders_live_grants_and_native_full_roundtrip = LeatherArmorTests.test_source_requirements_both_genders_live_grants_and_native_full_roundtrip
    test_each_new_purchase_late_sql_failure_and_duplicate_preserve_every_table = ArmorProgressionTests.test_each_new_purchase_late_sql_failure_and_duplicate_preserve_every_table
    test_new_leggings_exclude_boots_in_both_directions_and_on_reload = ArmorProgressionTests.test_new_leggings_exclude_boots_in_both_directions_and_on_reload

    def test_malformed_ownership_color_quantity_and_origin_refuse_without_writes(self):
        for definition in self.specs:
            self.path=self.root/f'corrupt{definition}.sqlite3';self.prepare()
            c,item=self.buy(definition)['ok']
            for change,restore in (("color=5","color=255"),("quantity=2","quantity=1"),
                    ("origin_key='wrong'",f"origin_key='local_yahya_armor{definition}_v1'"),
                    ("container=2,slot=1",f"container=0,slot={item['slot']}")):
                self.sql('UPDATE items SET '+change+' WHERE definition_id=?',(definition,))
                before=snapshot(self.path,schema=True)
                self.assertIn('error',self.run_store([dict(op='get',slot=0)])[0])
                self.assertEqual(snapshot(self.path,schema=True),before)
                self.sql('UPDATE items SET '+restore+' WHERE definition_id=?',(definition,))

    def test_heavy_sets_strength_boundaries_inline_and_scheduled(self):
        # Synthetic prerequisites, original OLD encounter; no normal-leveling claim.
        sets=[((83,89,95,101),((57,16),(56,11),(49,7),(44,3),(38,0))),
              ((84,90,96,102),((75,19),(74,13),(65,8),(59,3),(51,0))),
              ((85,91,97,103),((85,23),(84,16),(73,10),(67,4),(60,0)))]
        for definitions,cases in sets:
            for strength,reduction in cases:
                for scheduled in (False,True):
                    with self.subTest(set=definitions,strength=strength,scheduled=scheduled):
                        self.path=self.root/f'heavy{definitions[0]}-{strength}-{scheduled}.sqlite3';self.prepare()
                        c=self.saved();boots=next(i for i in c['items'] if i['definition_id']==108)
                        self.move(c,boots,[0,41])
                        for definition in definitions:
                            c,item=self.buy(definition)['ok']
                            self.assertIn('ok',self.move(c,item,[1,self.specs[definition][2]]))
                        self.sql('UPDATE base_stat_progress SET str_points=?,sta_points=?',(POINTS[strength],POINTS[50]))
                        self.sql('UPDATE character_nutrition SET pp=1')
                        rows=self.one(dict(op='ensure_encounters',owner=1,map='OLD'))
                        target=next(e for e in rows if e['definition_id']==181)
                        self.sql("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=2000000 WHERE wire_id<>?",(target['wire_id'],))
                        self.sql("UPDATE characters SET map='OLD',x=?,y=?,z=?,battle_mode=1,hp=150",(target['x']+48,target['y'],target['z']))
                        c=self.saved();hp=c['hp'];expected=42-reduction
                        if not scheduled:
                            result=self.one(dict(op='attack',owner=1,revision=c['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=1000000))
                            self.assertEqual(result[1]['counter_damage'],expected);self.assertEqual(result[0]['hp'],hp-expected)
                        else:
                            self.now=100.0;server=self.binary;self.binary=server.with_name('arcane-world-check.exe')
                            try:
                                with fireball.FireballTests.running(self,('--monster-ai','--armor','--projectile-control','--arrow-control')):
                                    self.tick(.1);self.assertEqual(self.state['monsters'][str(target['wire_id'])]['mode'],'windup')
                                    hp=self.state['character']['hp'];self.tick(.351)
                                    self.assertEqual(self.state['character']['hp'],hp-expected)
                            finally:self.binary=server


if __name__=='__main__':unittest.main()
