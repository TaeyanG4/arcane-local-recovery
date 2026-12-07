"""Version 1.2.0: native HP/MP stack and equipped-item pickup origin."""
import struct
import unittest

from native_codec import OBJ
import test_native_inventory
from test_client_vitals import build_vitals_runtime
from arcane import client_vitals_patch as patch
from arcane.client_inventory_patch import PICKUP_SITE, PICKUP_ORIGINAL
from arcane.world_protocol import event, UNASSIGNED_ID


class PickupContextTests(unittest.TestCase):
    def fixture(self, container=0, slot=41, quantity=5, definition=191):
        self.native = test_native_inventory.NativeInventoryTests()
        result = self.native.fixture(container,slot,definition,quantity)
        c=result[0]; runtime=build_vitals_runtime()
        c.uc.mem_map(patch.CODE_VA, 2*patch.SECTION_SIZE)
        c.uc.mem_write(patch.CODE_VA,runtime[patch.CODE_RAW:])
        c.extra_code_range=(patch.CODE_VA,patch.STATE_VA)
        c.uc.mem_write(PICKUP_SITE,runtime[PICKUP_SITE-0x400000:PICKUP_SITE-0x400000+len(PICKUP_ORIGINAL)])
        c.uc.ctl_remove_cache(PICKUP_SITE,PICKUP_SITE+len(PICKUP_ORIGINAL))
        return result

    def pickup(self,c,player,ui,item,oid,definition,quantity):
        c.put(ui+0x1800,item)
        self.native.dispatch(c,player,[event(player,0x20,struct.pack('<5I',oid,oid,definition,quantity,player))])

    def test_original_empty_quick_click_sets_container_not_quantity(self):
        c,player,ui,item,_,oid,bag,quick=self.fixture()
        c.call(0x429d10,ui,[OBJ,2,0])
        self.assertEqual(c.get(ui+0xf4),2)
        self.pickup(c,player,ui,item,oid,191,5)
        self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(0,41))
        self.assertEqual(c.get(ui+0x12e8),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)

    def test_whole_hp_stacks_restore_bag_and_quick_context_then_move_once(self):
        for quantity in range(1,6):
            for container,slot,destination,dest_slot in ((0,41,2,20),(2,20,0,0)):
                with self.subTest(quantity=quantity,container=container):
                    c,player,ui,item,_,oid,bag,quick=self.fixture(container,slot,quantity)
                    c.put(ui+0xf4,2 if container==0 else 1);c.put(ui+0xf8,0)
                    self.pickup(c,player,ui,item,oid,191,quantity)
                    self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(container,slot))
                    self.native.dispatch(c,player,[event(player,0x0e,struct.pack('<IIBBBB',oid,UNASSIGNED_ID,container,destination,dest_slot,1 if container==0 else 2))])
                    expected=quick+80 if destination==2 else bag+4
                    self.assertEqual(c.get(expected),item)
                    pointers=[c.get(bag+i*4) for i in range(42)]+[c.get(quick+i*4) for i in range(21)]
                    self.assertEqual(pointers.count(item),1)
                    self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),quantity)
                    self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))

    def test_foreign_or_missing_array_does_not_invent_an_origin(self):
        for mutation in ('foreign_owner','missing_array','missing_pointer','owner_identity'):
            with self.subTest(mutation=mutation):
                c,player,ui,item,_,oid,bag,quick=self.fixture()
                c.put(ui+0xf4,2);c.put(ui+0xf8,7)
                if mutation=='foreign_owner':c.put(item+0x98,OBJ+0x6000)
                if mutation=='missing_array':c.put(OBJ+0x40c8,0)
                if mutation=='missing_pointer':c.put(bag+41*4,0)
                if mutation=='owner_identity':c.put(0x58ccc0,0)
                self.pickup(c,player,ui,item,oid,191,5)
                self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(2,7))

    def test_magic_stacks_restore_bag_and_quick_origin_without_quantity_changes(self):
        for quantity in range(1,6):
            for container,slot in ((0,41),(2,20)):
                with self.subTest(quantity=quantity,container=container):
                    c,player,ui,item,_,oid,_,_=self.fixture(container,slot,quantity,193)
                    c.put(ui+0xf4,1);c.put(ui+0xf8,0)
                    self.pickup(c,player,ui,item,oid,193,quantity)
                    self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(container,slot))
                    self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),quantity)

    def test_equipped_owner_array_restores_last_slot_context(self):
        c,player,ui,item,_,oid,bag,_=self.fixture(quantity=1)
        equipment=c.get(OBJ+0x41b0)
        self.assertNotEqual(equipment,0)
        self.assertEqual(c.get(equipment+17*4),0)
        c.put(bag+41*4,0)
        c.put(equipment+17*4,item);c.put(item+0x98,OBJ+0x4130)
        c.put(ui+0xf4,2);c.put(ui+0xf8,0)
        self.pickup(c,player,ui,item,oid,191,1)
        self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(1,17))

    def test_cancel_keeps_native_cursor_cleanup(self):
        c,player,ui,item,_,oid,_,_=self.fixture()
        self.pickup(c,player,ui,item,oid,191,5)
        self.native.dispatch(c,player,[event(player,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,191,5,player))])
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))


    def test_partial_stack_origin_is_read_from_original_owning_array(self):
        from unicorn import UC_HOOK_CODE
        for definition,limit in ((191,5),(193,5),(70,500),(71,300)):
            for container,slot in ((0,41),(2,20)):
                with self.subTest(definition=definition,container=container):
                    c,player,ui,item,_,oid,bag,quick=self.fixture(container,slot,limit,definition)
                    for address in (0x468f70,0x468ad0):
                        c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
                    c.reading=False
                    c.put(ui+0xf4,1);c.put(ui+0xf8,7);c.put(ui+0x1800,item)
                    fresh=100000100
                    self.native.dispatch(c,player,[event(player,0x20,struct.pack('<5I',oid,fresh,definition,limit-1,player))])
                    held=c.get(ui+0x12e8)
                    self.assertNotEqual(held,item)
                    self.assertEqual(c.get(held+0x98),0)
                    self.assertEqual(c.get(ui+0x12f0),item)
                    self.assertEqual((c.get(ui+0xf4),c.get(ui+0xf8)),(container,slot))
                    self.native.dispatch(c,player,[event(player,0x39,struct.pack('<II',oid,limit)),
                        event(player,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,definition,limit-1,player)),
                        event(player,0x22,struct.pack('<I',fresh))])
                    self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,0)
                    self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),limit)
                    self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),0)
                    self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))
