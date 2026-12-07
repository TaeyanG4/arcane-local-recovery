"""Version 1.3.0: axe/blunt/spear contracts, shield guards and live growth.

Temporary SQLite, loopback diagnostics and isolated original x86; no GUI.
"""
import json
from contextlib import closing
from pathlib import Path
import struct
import subprocess
import sys
import unittest

from arcane.skill_rules import POINTS, EXPERIENCE
from native_codec import OBJ
import test_stiletto as swords
from test_buckler_equipment import probe_equipment
from test_local_world import target_action
from arcane.world_protocol import event, health, mana

ROOT=Path(__file__).resolve().parents[1]


class MeleeFamilyChecks:
    sql=swords.StilettoTests.sql
    snapshot=swords.StilettoTests.snapshot
    store=swords.StilettoTests.store
    saved=swords.StilettoTests.saved
    compat=swords.StilettoTests.compat
    running=swords.StilettoTests.running
    packet=swords.StilettoTests.packet
    ok=swords.StilettoTests.ok
    tick=swords.StilettoTests.tick
    check_native_catalog=swords.SwordFamilyTests.check_native_catalog
    ORDER=(10,12,13,11,14,61)
    SKILL=4
    SPECIALIST=6
    START=10
    HIGH=11
    MIGRATION=12
    FAMILY='axe'
    KNOWLEDGE_NAME='도끼술'
    KEY_PREFIX='도끼'
    COEFFICIENTS=(7,0,0,3)
    BONUS=6
    CATEGORIES={'한손 도끼':(10,),'양손 도끼':(12,13,61),'상급 도끼':(11,14)}

    @classmethod
    def setUpClass(cls):
        swords.StilettoTests.setUpClass.__func__(cls)
        sys.path.insert(0,str(ROOT/'inspection/dagger-sword-research'))
        from probe_dagger_equipment import original_requirements
        cls.original={d:original_requirements(d) for d in cls.ORDER}
        for spec in cls.original.values():spec['price']=spec['original_price']//10

    def setUp(self):
        swords.StilettoTests.setUp(self)
        self.sql('UPDATE characters SET gold=10000')
        a=json.loads(self.sql('SELECT appearance FROM characters')[0][0]);a[10]=self.SPECIALIST
        self.sql('UPDATE characters SET appearance=?',(json.dumps(a),))

    def buy(self,definition,**changes):
        request=dict(op='buy_weapon',owner=1,revision=self.saved()['revision'],
                     npc_wire_id=self.npc['wire_id'],definition=definition,request_key=f'{definition:032x}')
        request.update(changes)
        return self.store(request)[0]

    def move(self,item,source,destination):
        return self.store(dict(op='move',owner=1,revision=self.saved()['revision'],
                               wire_id=item['wire_id'],source=source,destination=destination))[0]

    def test_all_axes_original_item_reader_requirements_and_reload(self):
        for definition in self.ORDER:
            with self.subTest(definition=definition):
                spec=self.original[definition];saved,item=self.buy(definition)['ok']
                for strength,level,valid in ((spec['strength']-1,spec['level'],False),
                                              (spec['strength'],spec['level']-1,False),
                                              (spec['strength'],spec['level'],True)):
                    self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
                    self.sql(f'UPDATE knowledge_progress SET experience=? WHERE knowledge_id={self.SKILL}',(EXPERIENCE[level],))
                    before=self.snapshot();result=self.move(item,[0,item['slot']],[1,16])
                    if valid:self.assertIn('ok',result)
                    else:self.assertEqual(result,{'error':f'{self.FAMILY} requirements not met'});self.assertEqual(before,self.snapshot())
                raw=self.compat(op='player',character=self.saved(),preview=False)
                codec,*_=probe_equipment.fixture(raw,'equipment',16)
                self.assertEqual(probe_equipment.native_player(codec),raw)
                selected=codec.call(0x47c590,OBJ)
                self.assertEqual(struct.unpack('<H',codec.uc.mem_read(selected+0x22,2))[0],definition)
                self.assertEqual(codec.call(0x481680,OBJ,[selected]),1)
                body=self.compat(op='equipment',item=item,preview=False)
                self.assertEqual(len(body),43);self.assertIn(body,raw)
                self.assertIn('ok',self.move(item,[1,16],[0,item['slot']]))
        self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(len(self.ORDER),)])
        self.assertEqual(self.saved()['gold'],10000-sum(s['price'] for s in self.original.values()))

    def test_native_menu_six_products_cached_navigation_and_purchase_once(self):
        self.check_native_catalog(self.CATEGORIES,self.ORDER,
            lambda s:f"{self.KEY_PREFIX}{s['price']}G 구입",
            lambda s:f"{s['name']}: {s['price']}골드 / 착용 힘{s['strength']}·{self.KNOWLEDGE_NAME}{s['level']}. 구입을 선택하면 가방에 지급됩니다.")

    def test_melee_uses_axe_growth_and_rolls_back_late_failure(self):
        saved,item=self.buy(self.START)['ok']
        self.sql(f'UPDATE knowledge_progress SET experience=160 WHERE knowledge_id={self.SKILL}')
        self.assertIn('ok',self.move(item,[0,item['slot']],[1,16]))
        target=self.store(dict(op='encounters',owner=1,map='K07'))[0]['ok'][0]
        self.sql("UPDATE characters SET map='K07',x=?,y=?,battle_mode=1",(target['x'],target['y']))
        old=self.saved();before=self.snapshot()
        request=dict(op='attack',owner=1,revision=old['revision'],target_id=target['wire_id'],
                     target_revision=target['revision'],epoch_ms=1000000)
        self.sql('CREATE TRIGGER fail_axe BEFORE UPDATE ON encounters BEGIN SELECT RAISE(ABORT,"axe"); END')
        self.assertIn('error',self.store(request)[0]);self.assertEqual(before,self.snapshot())
        self.sql('DROP TRIGGER fail_axe')
        self.assertIn('ok',self.store(request)[0])
        new=self.saved();self.assertEqual(new['knowledge_xp'][self.SKILL],170)
        self.assertEqual(new['knowledge_xp'][18],old['knowledge_xp'][18])
        self.assertEqual(new['base_points'],[old['base_points'][i]+v for i,v in enumerate(self.COEFFICIENTS)])
        self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],))[0][0],
                         target['hp']-min(20,old['base_levels'][0]//2+self.BONUS))
        # Lower current STR after equipping: no damage, XP or save change.
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[9],))
        target=self.store(dict(op='encounters',owner=1,map='K07'))[0]['ok'][0]
        request.update(revision=self.saved()['revision'],target_revision=target['revision'])
        before=self.snapshot();self.assertEqual(self.store(request)[0],{'error':f'{self.FAMILY} requirements not met'})
        self.assertEqual(before,self.snapshot())

    def test_purchase_failure_preserves_receipt_allocator_and_inventory(self):
        for table,event in (('items','INSERT'),('trade_receipts','INSERT'),('characters','UPDATE'),('item_allocator','UPDATE')):
            self.sql(f'CREATE TRIGGER fail_axe_buy BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT,"axe"); END')
            before=self.snapshot();self.assertIn('error',self.buy(self.START));self.assertEqual(before,self.snapshot())
            self.sql('DROP TRIGGER fail_axe_buy')
        self.assertIn('ok',self.buy(self.START));before=self.snapshot()
        self.assertEqual(self.buy(self.START),{'error':f'{self.FAMILY} already owned'});self.assertEqual(before,self.snapshot())


    def test_shield_exclusion_both_orders_and_high_level_specialist(self):
        self.sql('UPDATE base_stat_progress SET str_points=?',(POINTS[70],))
        self.sql(f'UPDATE knowledge_progress SET experience=? WHERE knowledge_id={self.SKILL}',(EXPERIENCE[max(v['level'] for v in self.original.values())],))
        self.sql("INSERT INTO items VALUES(140000001,1,113,1,1,17,5,'local_quest_buckler_v1')")
        shield=next(i for i in self.saved()['items'] if i['definition_id']==113)
        for definition in self.ORDER:
            with self.subTest(definition=definition):
                _,item=self.buy(definition)['ok'];before=self.snapshot()
                result=self.move(item,[0,item['slot']],[1,16])
                if self.original[definition]['excluded_slot'] is None:
                    self.assertIn('ok',result)
                    self.assertIn('ok',self.move(item,[1,16],[0,item['slot']]))
                    continue
                self.assertEqual(result,{'error':'two-handed sword excludes shield'})
                self.assertEqual(before,self.snapshot())
                self.assertIn('ok',self.move(shield,[1,17],[0,41]))
                self.assertIn('ok',self.move(item,[0,item['slot']],[1,16]))
                before=self.snapshot();self.assertEqual(self.move(shield,[0,41],[1,17]),{'error':'two-handed sword excludes shield'})
                self.assertEqual(before,self.snapshot())
                self.sql('UPDATE items SET container=1,slot=17 WHERE definition_id=113')
                self.assertEqual(self.store(dict(op='get',slot=0))[0],{'error':'two-handed sword excludes shield'})
                self.sql('UPDATE items SET container=0,slot=41 WHERE definition_id=113')
                self.assertIn('ok',self.move(item,[1,16],[0,item['slot']]))
                self.assertIn('ok',self.move(shield,[0,41],[1,17]))
        self.assertIn('ok',self.move(shield,[1,17],[0,41]))
        high=next(i for i in self.saved()['items'] if i['definition_id']==self.HIGH)
        a=json.loads(self.sql('SELECT appearance FROM characters')[0][0]);a[10]=0
        self.sql('UPDATE characters SET appearance=?',(json.dumps(a),))
        self.sql(f'UPDATE knowledge_progress SET experience=? WHERE knowledge_id={self.SKILL}',(EXPERIENCE[50],))
        before=self.snapshot();self.assertEqual(self.move(high,[0,high['slot']],[1,16]),{'error':f'{self.FAMILY} requirements not met'})
        self.assertEqual(before,self.snapshot())

    def test_live_growth_response_reaches_native_actor_and_survives_restart(self):
        _,item=self.buy(self.START)['ok']
        self.sql(f'UPDATE knowledge_progress SET experience=160 WHERE knowledge_id={self.SKILL}')
        self.assertIn('ok',self.move(item,[0,item['slot']],[1,16]))
        target=self.store(dict(op='encounters',owner=1,map='K07'))[0]['ok'][0]
        self.sql("UPDATE characters SET map='K07',x=?,y=?,battle_mode=1",(target['x'],target['y']))
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared
        with self.running():
            before=self.state['character'];player=before['object_id']
            c,_=prepared(before,self.compat(op='player',character=before,preview=False))
            reply=self.packet(target_action(1,target['wire_id'],before['x'],before['y']))
            after=self.state['character']
            xp=event(player,0x59,struct.pack('<BI',self.SKILL,170))
            self.assertEqual(sum(bytes.fromhex(f).count(xp) for f in reply['frames']),1)
            self.assertEqual(after['knowledge_xp'][self.SKILL],170)
            # The world also publishes the consumed physical-power point.
            # Replay each resource event actually present on the wire; omitting
            # PP would compare an incomplete client update with the full save.
            pp=event(player,0x19,struct.pack('<Bh',0x25,after['nutrition']['pp']))
            updates=[pp,xp,health(player,after['hp']),mana(player,after['mp'])]
            received=b''.join(bytes.fromhex(f) for f in reply['frames'])
            for update in updates:self.assertIn(update,received)
            c.dispatch(player,updates)
            actual=c.write_actor();expected=self.compat(op='player',character=after,preview=False)
            self.assertEqual(actual,expected,[(i,a,b) for i,(a,b) in enumerate(zip(actual,expected)) if a!=b])
        with self.running():
            self.assertEqual(self.state['character']['knowledge_xp'],after['knowledge_xp'])
            self.assertEqual(self.state['character']['base_points'],after['base_points'])

    def test_legacy_weapon_color_migration_keeps_identity_and_verified_backup(self):
        _,item=self.buy(self.MIGRATION)['ok'];before=self.snapshot()
        server=ROOT/'arcane/rust/target/debug/arcane-server.exe'
        result=subprocess.run([str(server),'migrate-armor-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=20,check=True)
        report=json.loads(result.stdout)
        self.assertTrue(Path(report['backup']).is_file())
        import sqlite3
        with closing(sqlite3.connect(report['backup'])) as db:
            self.assertEqual(db.execute('SELECT * FROM items ORDER BY rowid').fetchall(),before['items'])
        restored=next(i for i in self.saved()['items'] if i['definition_id']==self.MIGRATION)
        self.assertEqual((restored['wire_id'],restored['color']),(item['wire_id'],255))
        self.assertEqual(self.saved()['gold'],10000-self.original[self.MIGRATION]['price'])

    def test_rust_growth_matches_original_native_axe_level_crossings(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared,base_points
        from test_native_protocol import NativeProtocolTests
        for race in (0,self.SPECIALIST):
            cap=100 if race==self.SPECIALIST else 50
            for stats in ([15,16,17,18],[90,90,90,80]):
                for level in (1,cap-1):
                    with self.subTest(race=race,stats=stats,level=level):
                        ch=NativeProtocolTests().character();ch['appearance'][:4]=stats;ch['appearance'][10]=race
                        ch['knowledge_xp']=[100]*21;ch['knowledge_xp'][self.SKILL]=EXPERIENCE[level+1]-10
                        c,ch=prepared(ch);points=base_points(c)
                        request=dict(op='melee_rules',race=race,knowledge=self.SKILL,points=list(map(int,points)),xp=ch['knowledge_xp'][self.SKILL])
                        result=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
                            input=json.dumps(request)+'\n',capture_output=True,text=True,encoding='utf-8',check=True)
                        answer=json.loads(result.stdout)['ok']
                        c.dispatch(ch['object_id'],[event(ch['object_id'],0x59,struct.pack('<BI',self.SKILL,EXPERIENCE[level+1]))])
                        self.assertEqual(answer,dict(cap=cap,growth=list(map(int,base_points(c))),advance=EXPERIENCE[level+1]))


class AxeTests(MeleeFamilyChecks,unittest.TestCase):
    pass


class BluntTests(MeleeFamilyChecks,unittest.TestCase):
    ORDER=(18,15,19,21,17,20,22,16,23,24,25)
    SKILL=5
    SPECIALIST=1
    START=18
    HIGH=16
    MIGRATION=24
    FAMILY='blunt'
    KNOWLEDGE_NAME='둔기술'
    KEY_PREFIX='둔기'
    COEFFICIENTS=(6,1,0,3)
    BONUS=3
    CATEGORIES={'한손 둔기':(18,15,19,21),'양손 둔기':(17,20),'상급 둔기':(22,16),'지팡이':(23,24,25)}


class SpearTests(MeleeFamilyChecks,unittest.TestCase):
    ORDER=(44,46,45,41,40,42,43)
    SKILL=15
    SPECIALIST=7
    START=44
    HIGH=43
    MIGRATION=46
    FAMILY='spear'
    KNOWLEDGE_NAME='창술'
    KEY_PREFIX='창'
    COEFFICIENTS=(3,0,0,7)
    BONUS=7
    CATEGORIES={'입문 창':(44,46),'중급 창':(45,41,40),'상급 창':(42,43)}


if __name__=='__main__':unittest.main()
