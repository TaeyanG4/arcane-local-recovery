"""Version 1.1.0: player bow/ammunition authority, native menus and recovery."""
from contextlib import contextmanager
import json
from pathlib import Path
import struct
import subprocess
import unittest
import test_fireball as fireball
import test_city_supply as city
import test_axes as melee
from arcane.arcane_protocol import FrameReader
from arcane.skill_rules import POINTS,EXPERIENCE
from test_local_world import target_action
from test_native_menu import body_request,intent_request
from test_rust_world import READY

ROOT=Path(__file__).resolve().parents[1]
FLAGS=(*city.FLAGS,'--regional-hunt','--debuffs','--archery','--creature-vitals')

def controls(frames):
    return [struct.unpack('<4sHBB7I',body) for raw in frames
            for marker,body in FrameReader().feed(bytes.fromhex(raw)) if marker==b'#' and body[:4]==b'PFX3']

class BowEquipmentTests(unittest.TestCase):
    setUpClass=classmethod(melee.MeleeFamilyChecks.setUpClass.__func__)
    setUp=melee.MeleeFamilyChecks.setUp
    sql=melee.MeleeFamilyChecks.sql
    snapshot=melee.MeleeFamilyChecks.snapshot
    store=melee.MeleeFamilyChecks.store
    saved=melee.MeleeFamilyChecks.saved
    compat=melee.MeleeFamilyChecks.compat
    buy=melee.MeleeFamilyChecks.buy
    move=melee.MeleeFamilyChecks.move
    ok=melee.MeleeFamilyChecks.ok
    packet=melee.MeleeFamilyChecks.packet
    tick=melee.MeleeFamilyChecks.tick
    check_native_catalog=melee.MeleeFamilyChecks.check_native_catalog
    ORDER=(30,28,27,29,26,32,31,33,34)
    SKILL=6;SPECIALIST=2;START=30;HIGH=26;MIGRATION=32;FAMILY='bow'
    KNOWLEDGE_NAME='양궁';KEY_PREFIX='활';COEFFICIENTS=(4,3,0,3)
    CATEGORIES={'입문 활':(30,28,27),'상급 활':(29,26),'입문 석궁':(32,31),'상급 석궁':(33,34)}
    def running(self):return fireball.FireballTests.running(self,(*city.FLAGS,'--archery'))
    test_all_bows_native_equipment_and_requirements=melee.MeleeFamilyChecks.test_all_axes_original_item_reader_requirements_and_reload
    test_bow_native_cached_product_menus=melee.MeleeFamilyChecks.test_native_menu_six_products_cached_navigation_and_purchase_once
    test_native_growth_caps_and_base_progress=melee.MeleeFamilyChecks.test_rust_growth_matches_original_native_axe_level_crossings
    test_shield_exclusion_and_specialist_requirement=melee.MeleeFamilyChecks.test_shield_exclusion_both_orders_and_high_level_specialist

class ArcheryTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    target_hp=fireball.FireballTests.target_hp
    def setUp(self):
        fireball.FireballTests.setUp(self)
        subprocess.run([str(self.binary.with_name('arcane-server.exe')),'migrate-debuff-store','--save',str(self.path)],
            check=True,capture_output=True,text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW)
        self.sql("UPDATE characters SET x=4208,y=3696,z=0,battle_mode=1,gold=1000")
        self.sql("UPDATE encounters SET x=4240,y=3696,z=0 WHERE wire_id=?",(self.target['wire_id'],))
        self.sql("INSERT INTO items VALUES(140000080,1,30,1,1,16,255,'local_yahya_bow30_v1')")
        self.sql("INSERT INTO items VALUES(140000081,1,70,5,0,2,255,'local_yahya_arrow_v1')")
        self.sql('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=6')
    @contextmanager
    def running(self,archery=True):
        with fireball.FireballTests.running(self,FLAGS if archery else tuple(f for f in FLAGS if f!='--archery')):yield
    def shoot(self,**kwargs):
        c=self.state['character']
        return self.packet(target_action(1,self.target['wire_id'],kwargs.get('x',c['x']),kwargs.get('y',c['y'])))
    def quantity(self):
        rows=self.sql('SELECT quantity FROM items WHERE wire_id=140000081');return rows[0][0] if rows else 0
    def launch(self):
        self.shoot();out=self.tick(.397);self.assertEqual(len(controls(out['frames'])),1,out)
        return out
    def advance(self,n=12):
        result=[]
        for _ in range(n):result.extend(self.tick(.066)['frames'])
        return result
    def test_normal_click_debits_only_at_launch_and_grows_only_at_impact(self):
        with self.running():
            prior=self.state['character'];self.shoot();self.shoot();self.tick(.395)
            self.assertEqual(self.quantity(),5);self.assertEqual(self.target_hp(),40)
            out=self.tick(.002);self.assertEqual(self.quantity(),4);self.assertEqual(self.target_hp(),40)
            self.assertEqual(controls(out['frames'])[0][1:4],(3,1,0))
            self.assertEqual(self.state['character']['knowledge_xp'][6],160)
            self.advance(5);self.assertLess(self.target_hp(),40)
            after=self.state['character'];self.assertEqual(after['knowledge_xp'][6],170)
            self.assertEqual(after['knowledge_xp'][18],prior['knowledge_xp'][18])
            self.assertEqual(after['base_points'],[p+g for p,g in zip(prior['base_points'],(4,3,0,3))])
            self.assertEqual(self.quantity(),4)
    def test_last_arrow_deletes_item_and_reconnect_does_not_replay(self):
        self.sql('UPDATE items SET quantity=1 WHERE wire_id=140000081')
        with self.running():
            out=self.launch();self.assertEqual(self.quantity(),0)
            deleted=struct.pack('<IBI',self.character['object_id'],0x22,140000081).hex()
            self.assertTrue(any(deleted in f for f in out['frames']))
        hp=self.target_hp()
        with self.running():
            self.advance(20);self.assertEqual(self.target_hp(),hp)
            self.shoot();self.tick(1);self.assertEqual(self.quantity(),0)
            self.assertEqual(self.state['character']['knowledge_xp'][6],160)
    def test_windup_disconnect_and_move_cost_nothing(self):
        with self.running():self.shoot();self.tick(.2)
        self.assertEqual(self.quantity(),5)
        with self.running():
            self.shoot();self.ok('command',text='jump e');self.tick(.5)
            self.assertEqual(self.quantity(),5);self.assertEqual(self.target_hp(),40)
    def test_missing_wrong_quick_ammo_low_strength_and_legacy_are_rejected(self):
        self.sql('UPDATE character_nutrition SET pp=1')
        for change in ("UPDATE items SET container=2,slot=0 WHERE wire_id=140000081",
                       "UPDATE items SET definition_id=71,origin_key='local_yahya_bolt_v1' WHERE wire_id=140000081",
                       f"UPDATE base_stat_progress SET str_points={POINTS[9]}"):
            with self.subTest(change=change):
                self.sql(change)
                with self.running():
                    hp=self.target_hp();self.shoot();self.tick(.5)
                    self.assertEqual(self.quantity(),5);self.assertEqual(self.target_hp(),hp)
                self.sql("UPDATE items SET definition_id=70,container=0,slot=2,origin_key='local_yahya_arrow_v1' WHERE wire_id=140000081")
                self.sql(f'UPDATE base_stat_progress SET str_points={POINTS[15]}')
        with self.running(False):self.shoot();self.tick(.5);self.assertEqual(self.quantity(),5)
    def test_crossbow_requires_bolts_and_uses_original_bolt_effect(self):
        self.sql("UPDATE items SET definition_id=32,origin_key='local_yahya_bow32_v1' WHERE wire_id=140000080")
        self.sql(f'UPDATE base_stat_progress SET str_points={POINTS[15]}')
        with self.running():self.shoot();self.tick(.5);self.assertEqual(self.quantity(),5)
        self.sql("UPDATE items SET definition_id=71,origin_key='local_yahya_bolt_v1' WHERE wire_id=140000081")
        with self.running():
            out=self.launch();self.assertEqual(self.quantity(),4)
            signature=struct.pack('<IBIII',self.character['object_id'],0x18,2,self.target['wire_id'],self.character['object_id']).hex()
            self.assertTrue(any(signature in f for f in out['frames']));self.advance(5)
            self.assertLess(self.target_hp(),40)
    def test_spoofed_origin_and_far_target_do_not_spend(self):
        with self.running():
            self.shoot(x=4300);self.tick(.5);self.assertEqual(self.quantity(),5)
        self.sql('UPDATE encounters SET x=4800 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():self.shoot();self.tick(.5);self.assertEqual(self.quantity(),5)
    def test_launch_failure_rolls_back_ammunition(self):
        self.sql('CREATE TRIGGER reject_arrow BEFORE DELETE ON items BEGIN SELECT RAISE(ABORT,"ammo"); END')
        self.sql('UPDATE items SET quantity=1 WHERE wire_id=140000081')
        with self.running():
            self.shoot();self.now+=.397;reply=self.request('tick');self.assertIn('error',reply)
            self.assertEqual(self.quantity(),1);self.assertEqual(self.target_hp(),40)
    def test_normal_npc_ammunition_purchase_refill_and_duplicate_intent(self):
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,battle_mode=0")
        with self.running():
            npc={'wire_id':self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]}
            for expected in (25,45):
                self.packet(target_action(2,npc['wire_id']))
                self.packet(body_request('화살20개 20G'))
                wire=intent_request(self.state['native']['intent']['token'])
                self.packet(wire);self.assertEqual(self.quantity(),expected)
                after=self.snapshot();self.packet(wire);self.assertEqual(self.snapshot(),after)
                self.packet(struct.pack('<I',0x383))
            self.assertEqual(self.state['character']['gold'],960)

    def test_ammunition_overflow_publishes_refills_before_new_remainder(self):
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,battle_mode=0")
        self.sql('DELETE FROM items WHERE definition_id=191')
        self.sql('UPDATE items SET quantity=490,slot=1 WHERE wire_id=140000081')
        with self.running():
            from test_native_inventory import StackTransferWorldTests
            c,ui,bag,quick=StackTransferWorldTests.native_fixture(self)
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
            self.packet(target_action(2,npc));self.packet(body_request('화살20개 20G'))
            out=self.packet(intent_request(self.state['native']['intent']['token']))
            # Consume the exact server inventory events. Chat text and menu
            # release are outside this item-only native fixture.
            from test_native_inventory import NativeInventoryTests
            from arcane.world_protocol import event
            body=next(body for raw in out['frames'] for marker,body in FrameReader().feed(bytes.fromhex(raw))
                if marker==b'#' and body[:4]==struct.pack('<I',0x1203)
                and body[10:15]==struct.pack('<IB',self.state['character']['object_id'],0x39))
            self.assertEqual(struct.unpack_from('<H',body,8)[0],4)
            self.assertEqual(body[27],0x21)
            NativeInventoryTests().dispatch(c,self.state['character']['object_id'],[body[10:23],body[23:52]])
            self.assertEqual(int.from_bytes(c.uc.mem_read(c.get(bag+4)+0x9c,2),'little'),500)
            self.assertEqual(int.from_bytes(c.uc.mem_read(c.get(bag+8)+0x9c,2),'little'),10)
            stacks=[i for i in self.state['character']['items'] if i['definition_id']==70]
            self.assertEqual([(i['quantity'],i['slot']) for i in stacks],[(500,1),(10,2)])
            wire=b''.join(bytes.fromhex(f) for f in out['frames'])
            player=self.state['character']['object_id']
            refill=struct.pack('<IBII',player,0x39,140000081,500)
            added=struct.pack('<IB',player,0x21)
            self.assertIn(refill,wire);self.assertIn(added,wire)
            self.assertLess(wire.index(refill),wire.index(added))
            self.assertEqual(self.state['character']['gold'],980)
        with self.running():
            self.assertEqual(sum(i['quantity'] for i in self.state['character']['items'] if i['definition_id']==70),510)

    def test_ammunition_multi_stack_capacity_and_receipt_are_atomic(self):
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,battle_mode=0")
        self.sql('UPDATE items SET quantity=495 WHERE wire_id=140000081')
        self.sql("INSERT INTO items VALUES(150000001,1,70,490,0,3,255,'local_yahya_arrow_v1@150000001')")
        used={r[0] for r in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-used:
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)',(160000000+slot,slot))
        with self.running():
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
            self.packet(target_action(2,npc));self.packet(body_request('화살20개 20G'))
            before=self.snapshot();self.packet(intent_request(self.state['native']['intent']['token']))
            self.assertEqual(self.snapshot(),before)
        self.sql('DELETE FROM items WHERE wire_id=160000004')
        with self.running():
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
            self.packet(target_action(2,npc));self.packet(body_request('화살20개 20G'))
            self.packet(intent_request(self.state['native']['intent']['token']))
            stacks=[i for i in self.state['character']['items'] if i['definition_id']==70]
            self.assertEqual([(i['slot'],i['quantity']) for i in stacks],[(2,500),(3,500),(4,5)])
            self.assertEqual(self.state['character']['gold'],980)

    def test_moving_target_evades_fixed_aim_without_refund_or_growth(self):
        self.sql('UPDATE encounters SET x=4528,y=3696 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.launch();frames=self.advance(18)
            target=next(t for t in self.state['targets'] if t['wire_id']==self.target['wire_id'])
            self.assertGreater((target['x']-4528)**2+(target['y']-3696)**2,24**2,target)
            self.assertEqual([r[2] for r in controls(frames)],[3])
            self.assertEqual(self.target_hp(),40);self.assertEqual(self.quantity(),4)
            self.assertEqual(self.state['character']['knowledge_xp'][6],160)

    def test_travel_and_expiry_cancel_once_after_paid_launch(self):
        with self.running():
            self.launch();expired=self.tick(6.1)
            self.assertEqual([r[2] for r in controls(expired['frames'])],[2])
            self.assertEqual(self.quantity(),4);self.assertEqual(self.target_hp(),40)
        with self.running():
            self.launch();changed=self.ok('command',text='travel L12')
            self.assertEqual([r[2] for r in controls(changed['frames'])],[2])
            self.assertEqual(changed['frames'][0][10:18],b'PFX3'.hex())
            self.assertEqual(self.quantity(),3);self.assertEqual(self.state['bow_projectiles'],0)

    def test_native_whole_ammunition_stacks_move_between_bag_and_quick(self):
        from test_rust_world import pickup,place
        for definition,quantity,origin in ((70,500,'local_yahya_arrow_v1'),(71,300,'local_yahya_bolt_v1')):
            self.sql('UPDATE items SET definition_id=?,quantity=?,origin_key=?,container=0,slot=2 WHERE wire_id=140000081',(definition,quantity,origin))
            with self.running():
                item=next(i for i in self.state['character']['items'] if i['wire_id']==140000081)
                player=self.state['character']['object_id']
                self.packet(pickup(item,player));self.assertIsNotNone(self.state['held_item'])
                self.packet(place(item,2,0,1,operation=0))
                self.assertEqual(self.sql('SELECT container,slot,quantity FROM items WHERE wire_id=140000081'),[(2,0,quantity)])
                self.shoot();self.tick(.5);self.assertEqual(self.quantity(),quantity)
                self.packet(pickup(item,player));self.packet(place(item,0,3,2,operation=2))
                self.assertEqual(self.sql('SELECT container,slot,quantity FROM items WHERE wire_id=140000081'),[(0,2,quantity)])

    def test_impact_failure_rolls_back_damage_growth_and_does_not_replay(self):
        self.sql('CREATE TRIGGER reject_growth BEFORE UPDATE ON knowledge_progress BEGIN SELECT RAISE(ABORT,"growth"); END')
        with self.running():
            self.launch();self.tick(.066);self.tick(.066);self.now+=.066
            self.assertIn('error',self.request('tick'))
            self.assertEqual(self.target_hp(),40);self.assertEqual(self.quantity(),4)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=6'),[(160,)])
            self.sql('DROP TRIGGER reject_growth');self.advance(5)
            self.assertEqual(self.target_hp(),40);self.assertEqual(self.state['bow_projectiles'],0)

    def test_actual_server_frames_bind_and_cancel_original_arrow(self):
        from test_client_archery import BowHarness
        with self.running():
            h=BowHarness();c=h.c;player=self.state['character']['object_id'];target=self.target['wire_id']
            h.player['object_id']=player;c.put(h.owner+0x48,player);c.put(0x533510,player)
            h.animal['object_id']=target;c.put(h.target+0x48,target)
            c.put(h.target+4,4240);c.put(h.target+8,3696)
            for p in (h.owner,h.target):c.call(0x4c2b00,0x58dd1c,[p])
            marker=struct.pack('<IBI',player,0x18,1)
            launched=self.launch()
            for raw in launched['frames']:
                if controls([raw]) or marker in bytes.fromhex(raw):h.feed(bytes.fromhex(raw))
            self.assertEqual(len(h.effects),1);pointer=h.effects[0]
            self.assertIn((1,player,target,pointer),h.slots())
            self.assertEqual(c.get(pointer),0x5104d8)
            for raw in self.ok('command',text='travel L12')['frames']:
                if controls([raw]):h.feed(bytes.fromhex(raw))
            self.assertTrue(h.removed(pointer));self.assertEqual(h.closed,0)

    def test_ammo_full_bag_gold_and_late_receipt_failure_preserve_save(self):
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,z=0,battle_mode=0,gold=19")
        self.sql('UPDATE items SET quantity=500 WHERE wire_id=140000081')
        used={r[0] for r in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-used:
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)',(150000000+slot,slot))
        def purchase():
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
            self.packet(target_action(2,npc));self.packet(body_request('화살20개 20G'))
            before=self.snapshot();out=self.packet(intent_request(self.state['native']['intent']['token']))
            self.assertEqual(self.snapshot(),before);return out
        with self.running():
            out=purchase();self.assertIn('20골드'.encode('cp949'),b''.join(bytes.fromhex(f) for f in out['frames']))
        self.sql('UPDATE characters SET gold=1000')
        with self.running():purchase()
        self.sql('DELETE FROM items WHERE wire_id=150000003')
        self.sql('CREATE TRIGGER reject_receipt BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,"receipt"); END')
        with self.running():
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
            self.packet(target_action(2,npc));self.packet(body_request('화살20개 20G'))
            before=self.snapshot();wire=intent_request(self.state['native']['intent']['token'])
            self.assertIn('error',self.request('packet',hex=wire.hex()));self.assertEqual(self.snapshot(),before)

    def test_original_ammunition_full_reader_writer_and_stack_boundaries(self):
        from test_stiletto import StilettoTests
        from test_buckler_equipment import probe_equipment
        from arcane.world_protocol import event
        for definition,limit,origin in ((70,500,'local_yahya_arrow_v1'),(71,300,'local_yahya_bolt_v1')):
            self.sql('UPDATE items SET definition_id=?,quantity=?,origin_key=? WHERE wire_id=140000081',(definition,limit,origin))
            with self.running():
                before=self.state['character']
                raw=StilettoTests.compat(self,op='player',character=before,preview=False)
                c,_,player,_,_,_,_,bag,_,_=probe_equipment.fixture(raw)
                from native_codec import OBJ
                player=c.get(OBJ+0x48)
                self.assertEqual(probe_equipment.native_player(c),raw)
                item=c.get(bag+2*4)
                self.assertEqual(c.get(item+0x48),140000081)
                self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),limit)
                self.assertEqual(bytes(c.uc.mem_read(item+0x9e,1)),b'\xff')
                from unicorn import UC_HOOK_CODE
                c.reading=False
                for address in (0x468f70,0x468ad0):
                    c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
                probe_equipment.dispatch(c,player,[event(player,0x39,struct.pack('<II',140000081,1))])
                self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),1)
                probe_equipment.dispatch(c,player,[event(player,0x22,struct.pack('<I',140000081))])
                self.assertEqual(c.get(bag+2*4),0)
                saved=next(i for i in before['items'] if i['wire_id']==140000081)
                grant=StilettoTests.compat(self,op='live_item_add',player=player,item=saved)
                probe_equipment.dispatch(c,player,[grant])
                restored=c.get(bag+2*4)
                self.assertEqual(bytes(c.uc.mem_read(restored+0x9e,1)),b'\xff')
                self.assertEqual(probe_equipment.native_player(c),raw)

if __name__=='__main__':unittest.main()
