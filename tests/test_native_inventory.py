"""Version 1.5.0: original inventory lifetimes and partial-stack transfer."""
import struct
import unittest

from native_codec import NativeCodec, OBJ, ARC, BUF
import test_client_identity
import test_native_protocol
from arcane.world_protocol import UNASSIGNED_ID, batch, event, health, live_item_add, map_item_id, serialize_player


class NativeInventoryTests(unittest.TestCase):
    def fixture(self,container,slot,definition=191,quantity=1):
        from unicorn import UC_HOOK_CODE
        character=test_native_protocol.NativeProtocolTests().character()
        map_id=map_item_id(character); potion_id=100_000_000
        character['items']=[dict(wire_id=map_id,definition_id=803,quantity=1,
                                 container=0,slot=0),
                            dict(wire_id=potion_id,definition_id=definition,quantity=quantity,
                                 container=container,slot=slot)]
        if definition != 191:
            # The preserved Python v21 serializer deliberately predates MP
            # inventory. Read the production Rust wire into the original code.
            import json, os, subprocess
            from pathlib import Path
            binary=Path(__file__).resolve().parents[1]/'arcane/rust/target/debug/arcane-compat.exe'
            result=subprocess.run([str(binary)],input=json.dumps(dict(op='player',character=character,preview=False))+'\n',
                text=True,encoding='utf-8',capture_output=True,timeout=15,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(result.returncode,0,result.stderr)
            wire=bytes.fromhex(json.loads(result.stdout)['ok'])
        else:
            wire=serialize_player(character)
        c=NativeCodec(); c.read_player(wire)
        test_client_identity.ClientIdentityTests().registry_fixture(c)
        bag=c.get(OBJ+0x40c8); quick=c.get(OBJ+0x4298)
        item=c.get((bag if container==0 else quick)+slot*4)
        map_pointer=c.get(bag)
        self.assertNotEqual(item,0)
        ui=OBJ+0xc000; player=character['object_id']
        for offset in (0x4048,0x4218):
            c.put(OBJ+offset,0x51010c); c.put(OBJ+offset+0x98,OBJ)
        c.put(item+0x98,OBJ+(0x4048 if container==0 else 0x4218))
        c.put(map_pointer+0x98,OBJ+0x4048)
        c.put(OBJ+0x34,OBJ+0xd000)
        c.put(0x58cd28+0x8f0+0x18,OBJ+0x8000)
        c.put(OBJ+0x8014,OBJ+0x8100); c.put(OBJ+0x8104,OBJ+0x8200)
        c.put(OBJ+0x8200,OBJ+0x8300); c.put(OBJ+0x8308,5)
        c.put(0x533510,player); c.put(0x58ccc0,OBJ); c.put(0x58cc84,ui)
        for address in (OBJ,map_pointer,item):c.call(0x4c2b00,0x58dd1c,[address])
        for address,cleanup in ((0x460e00,0),(0x430df0,8),(0x4030c0,4),
                                (0x46f800,0),(0x449fb0,4)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=address,end=address)
        return c,player,ui,item,map_pointer,potion_id,bag,quick

    def dispatch(self,c,player,events):
        wire=batch(player,events)[9:]
        c.uc.mem_write(BUF,wire)
        c.put(ARC+0x14,1); c.put(ARC+0x24,BUF); c.put(ARC+0x28,BUF+len(wire))
        c.call(0x437350,0x58cc88,[ARC,0x1203])
        self.assertEqual(c.get(ARC+0x24),BUF+len(wire))

    def test_zero_count_is_not_deletion_but_event22_detaches_bag_and_quick(self):
        for container,slot in ((0,41),(2,20)):
            with self.subTest(container=container):
                c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(container,slot)
                array=bag if container==0 else quick
                self.dispatch(c,player,[event(player,0x39,struct.pack('<II',oid,0))])
                self.assertEqual(c.get(array+slot*4),item)
                self.assertEqual(c.call(0x4cca00,0x58cd28,[oid]),item)
                self.dispatch(c,player,[event(player,0x22,struct.pack('<I',oid))])
                self.assertEqual(c.get(array+slot*4),0)
                self.assertEqual(c.get(item+0x98),0)
                self.assertEqual(c.call(0x4cca00,0x58cd28,[oid]),0)
                self.assertEqual(c.get(bag),map_pointer)
                self.assertEqual(c.call(0x4cca00,0x58cd28,[player]),OBJ)
                self.dispatch(c,player,[event(player,0x22,struct.pack('<I',oid))])

    def test_cancel_clears_all_cursor_references_before_final_removal(self):
        from unicorn import UC_HOOK_MEM_READ
        from unicorn.x86_const import UC_X86_REG_EIP
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(0,41)
        c.put(ui+0x11a8,OBJ+0xe000); c.put(OBJ+0xe000,1)
        for offset in (0x12e8,0x12f0,0x1800):c.put(ui+offset,item)
        c.put(item+0x46,c.uc.mem_read(item+0x46,1)[0]|4,1)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                      UNASSIGNED_ID,191,1,player)),
                                event(player,0x22,struct.pack('<I',oid)),
                                health(player,65)])
        self.assertEqual(tuple(c.get(ui+offset) for offset in (0x12e8,0x12f0,0x1800)),(0,0,0))
        self.assertEqual(c.get(bag+41*4),0)
        reads=[]
        c.uc.hook_add(UC_HOOK_MEM_READ,
                      lambda uc,access,address,size,value,data:reads.append((address,uc.reg_read(UC_X86_REG_EIP))),
                      begin=item,end=item+0xe7)
        c.call(0x429f20,ui)
        self.assertEqual(reads,[])

    def test_nonzero_potion_decrement_keeps_registered_item(self):
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(2,20)
        c.put(item+0x9c,5,2)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                      UNASSIGNED_ID,191,5,player)),
                                event(player,0x39,struct.pack('<II',oid,4)),health(player,65)])
        self.assertEqual(c.get(quick+20*4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),4)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[oid]),item)

    def test_potion_refill_increases_native_count_without_new_object(self):
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(0,41)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                      UNASSIGNED_ID,191,1,player)),
                                event(player,0x39,struct.pack('<II',oid,3))])
        self.assertEqual(c.get(bag+41*4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),3)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[oid]),item)

    def test_new_potion_stack_auto_adds_only_when_no_old_stack_exists(self):
        from unicorn import UC_HOOK_CODE
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(0,41)
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=address,end=address)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                      UNASSIGNED_ID,191,1,player)),
                                event(player,0x22,struct.pack('<I',oid))])
        fresh=dict(wire_id=100_000_100,definition_id=191,quantity=2,container=0,slot=1,color=0)
        self.dispatch(c,player,[live_item_add(player,fresh)])
        pointer=c.get(bag+4)
        self.assertNotEqual(pointer,0)
        self.assertEqual(c.get(pointer+0x48),fresh['wire_id'])
        self.assertEqual(int.from_bytes(c.uc.mem_read(pointer+0x9c,2),'little'),2)
        self.assertEqual(c.get(bag+41*4),0)

    def test_original_whole_potion_stack_drag_between_bag_and_quick(self):
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(0,41)
        c.put(item+0x9c,5,2)
        for source,destination,slot,expected in ((1,2,20,quick+20*4),(2,0,0,bag+4)):
            with self.subTest(destination=destination):
                c.put(ui+0x1800,item)
                self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',oid,oid,191,5,player))])
                self.dispatch(c,player,[event(player,0x0e,struct.pack('<IIBBBB',oid,
                                    UNASSIGNED_ID,0,destination,slot,source))])
                self.assertEqual(c.get(expected),item)
                pointers=[c.get(bag+i*4) for i in range(42)]+[c.get(quick+i*4) for i in range(21)]
                self.assertEqual(pointers.count(item),1)
                self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)
                self.assertEqual(tuple(c.get(ui+offset) for offset in (0x12e8,0x12f0,0x1800)),(0,0,0))

    def test_gui_origin_byte_moves_whole_hp_and_mp_without_duplicates(self):
        for definition in (191,193):
            for quantity in range(1,6):
                with self.subTest(definition=definition,quantity=quantity):
                    c,player,ui,item,_,oid,bag,quick=self.fixture(0,41,definition,quantity)
                    for source,destination,slot,expected in ((1,2,1,quick+4),(2,0,0,bag+4)):
                        c.put(ui+0x1800,item)
                        self.dispatch(c,player,[event(player,0x20,struct.pack('<IIIII',oid,oid,definition,quantity,player))])
                        # Original429d10: UI+f4 is bag0/equipment1/quick2.
                        origin=0 if source==1 else 2
                        self.dispatch(c,player,[event(player,0x0e,struct.pack('<IIBBBB',oid,UNASSIGNED_ID,origin,destination,slot,source))])
                        self.assertEqual(c.get(expected),item)
                        pointers=[c.get(bag+i*4) for i in range(42)]+[c.get(quick+i*4) for i in range(21)]
                        self.assertEqual(pointers.count(item),1)
                        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),quantity)
                        self.assertEqual(tuple(c.get(ui+offset) for offset in (0x12e8,0x12f0,0x1800)),(0,0,0))

    def test_original_event21_adds_one_meat_without_changing_map_or_potion(self):
        from unicorn import UC_HOOK_CODE
        from native_codec import NativeCodec
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(2,20)
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=address,end=address)
        meat=dict(wire_id=100_000_100,definition_id=135,quantity=1,container=0,slot=1,color=0)
        self.assertEqual(NativeCodec().player({8:UNASSIGNED_ID,12:meat['wire_id'],
                         16:135,20:1,24:player,28:0},address=0x454370),
                         bytes([0x21])+struct.pack('<6I',UNASSIGNED_ID,meat['wire_id'],135,1,player,0))
        self.dispatch(c,player,[live_item_add(player,meat)])
        pointer=c.get(bag+4)
        self.assertNotEqual(pointer,0)
        self.assertEqual(c.get(pointer+0x48),meat['wire_id'])
        self.assertEqual(int.from_bytes(c.uc.mem_read(pointer+0x22,2),'little'),135)
        self.assertEqual(int.from_bytes(c.uc.mem_read(pointer+0x9c,2),'little'),1)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[meat['wire_id']]),pointer)
        self.assertEqual(c.get(bag),map_pointer)
        self.assertEqual(c.get(quick+20*4),item)

    def test_event21_full_bag_cannot_attach_new_item(self):
        from unicorn import UC_HOOK_CODE
        c,player,ui,item,map_pointer,oid,bag,quick=self.fixture(2,20)
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=address,end=address)
        for slot in range(1,42): c.put(bag+slot*4,map_pointer)
        meat=dict(wire_id=100_000_101,definition_id=135,quantity=1,container=0,slot=1,color=0)
        self.dispatch(c,player,[live_item_add(player,meat)])
        pointer=c.call(0x4cca00,0x58cd28,[meat['wire_id']])
        self.assertNotEqual(pointer,0)
        self.assertEqual(c.get(pointer+0x98),0)
        self.assertNotIn(pointer,[c.get(bag+slot*4) for slot in range(42)])


class StackTransferNativeTests(unittest.TestCase):
    fixture=NativeInventoryTests.fixture
    dispatch=NativeInventoryTests.dispatch

    def transport(self,c):
        import sys
        from pathlib import Path
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'inspection/astra-first-skill'))
        from probe_skill_integration import SkillCodec
        SkillCodec.capture_transport(c)

    def split(self,source_slot=41):
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_ESP
        c,player,ui,item,_,oid,bag,quick=self.fixture(0,source_slot,191,5)
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
        c.reading=False
        self.transport(c)
        trace=[]
        def entered(*_):
            p=c.get(c.uc.reg_read(UC_X86_REG_ESP)+4)
            trace.append([c.get(p+o) for o in (4,8,12,16,20,24,28)])
        c.uc.hook_add(UC_HOOK_CODE,entered,begin=0x448f90,end=0x448f90)
        fresh=100000100
        c.put(ui+0x1800,item)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',oid,fresh,191,2,player))])
        held=c.get(ui+0x12e8)
        self.assertNotEqual(held,item)
        self.assertEqual(c.get(held+0x48),fresh,dict(held=hex(held),source=hex(item),event_words=trace))
        self.assertEqual(c.get(ui+0x12f0),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),2)
        self.dispatch(c,player,[event(player,0x0e,struct.pack('<IIBBBB',fresh,oid,0,2,20,0))])
        self.assertEqual(c.get(quick+80),held)
        self.assertEqual(c.get(bag+source_slot*4),item)
        self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,0)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),3)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),2)
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))
        return c,player,ui,item,oid,held,fresh,bag,quick

    def test_original_quantity_request_and_partial_place_wire(self):
        c,player,ui,item,_,oid,bag,quick=self.fixture(0,41,191,5)
        self.transport(c)
        from unicorn import UC_HOOK_CODE
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
        c.reading=False
        c.put(OBJ,0x5101e0)
        c.call(0x449940,0x58cc88,[item,2])
        self.assertEqual(c.outbound[-1],struct.pack('<IB5I',0x23e,0,oid,oid,191,2,player))
        fresh=100000100
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',oid,fresh,191,2,player))])
        held=c.get(ui+0x12e8)
        c.call(0x4497b0,0x58cc88,[held,item,0,2,20])
        self.assertEqual(c.get(held+0x98),0)
        self.assertEqual(c.outbound[-1],struct.pack('<IBIIBBBB',0x232,0,fresh,oid,0,2,20,0))
        self.dispatch(c,player,[event(player,0x0e,c.outbound[-1][5:])])
        self.assertEqual(c.get(quick+80),held)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),3)

    def test_original_partial_pickup_keeps_source_then_places_new_stack(self):
        self.split()

    def test_original_whole_quick_stack_merges_into_existing_bag_stack(self):
        c,player,ui,item,oid,held,fresh,bag,quick=self.split(1)
        c.put(ui+0x1800,held)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',fresh,fresh,191,2,player))])
        self.dispatch(c,player,[event(player,0x0e,struct.pack('<IIBBBB',fresh,UNASSIGNED_ID,2,0,41,2))])
        self.assertEqual(c.outbound,[struct.pack('<IBII',0x230,0,UNASSIGNED_ID,0)])
        self.assertEqual(c.get(quick+80),0)
        self.assertEqual(c.get(bag+4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5,
            dict(bag=[(i,c.get(bag+i*4)) for i in range(42) if c.get(bag+i*4)],
                 source_color=c.uc.mem_read(item+0x9e,1).hex(),held_color=c.uc.mem_read(held+0x9e,1).hex()))
        self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),0)
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))

    def test_first_empty_bag_slot_precedes_a_later_matching_stack(self):
        c,player,ui,item,oid,held,fresh,bag,quick=self.split(41)
        c.put(ui+0x1800,held)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',fresh,fresh,191,2,player)),
                               event(player,0x0e,struct.pack('<IIBBBB',fresh,UNASSIGNED_ID,2,0,41,2))])
        self.assertEqual(c.get(bag+4),held);self.assertEqual(c.get(bag+41*4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),3)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),2)

    def test_native_bag_merge_caps_then_attaches_remainder_with_same_wire(self):
        c,player,ui,item,oid,held,fresh,bag,quick=self.split(1)
        self.dispatch(c,player,[event(player,0x39,struct.pack('<II',fresh,5))])
        c.put(ui+0x1800,held)
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',fresh,fresh,191,5,player)),
                               event(player,0x0e,struct.pack('<IIBBBB',fresh,UNASSIGNED_ID,2,0,0,2))])
        self.assertEqual(c.get(quick+80),0);self.assertEqual(c.get(bag+4),item)
        self.assertEqual(c.get(bag+8),held)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),3)

    def test_partial_quick_stack_merges_while_preserving_source_remainder(self):
        c,player,ui,item,oid,held,fresh,bag,quick=self.split(1)
        self.dispatch(c,player,[event(player,0x39,struct.pack('<II',fresh,5))])
        c.put(ui+0x1800,held);partial=100000200
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',fresh,partial,191,2,player)),
                               event(player,0x0e,struct.pack('<IIBBBB',partial,fresh,2,0,0,0))])
        self.assertEqual(c.get(quick+80),held);self.assertEqual(c.get(bag+4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),3)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[partial]),0)

    def test_original_partial_cancel_deletes_only_cursor_clone(self):
        from unicorn import UC_HOOK_CODE
        c,player,ui,item,_,oid,bag,quick=self.fixture(0,41,191,5)
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
        c.reading=False;c.put(ui+0x1800,item);fresh=100000100
        self.dispatch(c,player,[event(player,0x20,struct.pack('<5I',oid,fresh,191,2,player))])
        held=c.get(ui+0x12e8)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),held)
        self.dispatch(c,player,[event(player,0x39,struct.pack('<II',oid,5)),event(player,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,191,2,player))])
        self.assertEqual(c.get(bag+41*4),item)
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))
        self.dispatch(c,player,[event(player,0x22,struct.pack('<I',fresh))])
        self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),0)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),5)
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))
        self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,0)

class StackTransferWorldTests(unittest.TestCase):
    import test_fireball as fireball
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick

    def setUp(self):
        import test_archery as archery
        self.archery=archery
        self.archery.ArcheryTests.setUp(self)
        self.sql('DELETE FROM items WHERE definition_id IN (191,30)')
        self.sql('UPDATE characters SET battle_mode=0')

    def running(self,enabled=True):
        flags=(*self.archery.FLAGS,'--stack-transfers') if enabled else self.archery.FLAGS
        return self.fireball.FireballTests.running(self,flags)

    def source(self):
        return next(i for i in self.state['character']['items'] if i['wire_id']==140000081)

    def pick(self,count=2,item=None):
        from test_rust_world import pickup
        source=item or self.source()
        out=self.packet(pickup(source,self.state['character']['object_id'],count))
        return out

    def place_held(self,destination=2,slot=20,**overrides):
        from test_rust_world import place
        held=self.state['held_item']
        original=held.get('original')
        origin=original or held
        args=dict(destination=destination,slot=slot,
            source=0 if original else (1 if origin['container']==0 else 2),
            other=origin['wire_id'] if original else UNASSIGNED_ID,
            operation=origin['container'])
        args.update(overrides)
        return self.packet(place(held,**args))

    def quantities(self):
        return self.sql('SELECT wire_id,quantity,container,slot FROM items WHERE definition_id=70 ORDER BY wire_id')

    def native_fixture(self):
        from test_stiletto import StilettoTests
        from test_buckler_equipment import probe_equipment
        from unicorn import UC_HOOK_CODE
        raw=StilettoTests.compat(self,op='player',character=self.state['character'],preview=False)
        c,_,_,_,_,_,ui,bag,quick,eq=probe_equipment.fixture(raw,registry_capacity=64,strict_cancel=True)
        player=self.state['character']['object_id']
        c.put(0x533510,player);c.put(ui+0x11a8,OBJ+0xe000)
        c.reading=False
        for address in (0x468f70,0x468ad0):
            c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
        StackTransferNativeTests().transport(c)
        return c,ui,bag,quick

    def feed_native(self,c,out):
        from arcane.arcane_protocol import FrameReader
        for raw in out['frames']:
            for marker,body in FrameReader().feed(bytes.fromhex(raw)):
                if marker==b'#' and body[:4]==struct.pack('<I',0x1203):
                    payload=body[4:];c.uc.mem_write(BUF,payload)
                    c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(payload))
                    c.call(0x437350,0x58cc88,[ARC,0x1203])
                    self.assertEqual(c.get(ARC+0x24),BUF+len(payload))

    def test_rust_split_merge_and_cancel_equal_original_full_serialization(self):
        from test_stiletto import StilettoTests
        from test_buckler_equipment import probe_equipment
        from test_rust_world import pickup
        for definition,limit,origin in ((70,500,'local_yahya_arrow_v1'),(71,300,'local_yahya_bolt_v1'),
                                        (191,5,None),(193,5,None),(174,5,None),
                                        (473,20,None),(482,20,None),(485,20,None),(486,20,None),
                                        *((d,5,None) for d in (194,196,197,199,200,202,203,205))):
            with self.subTest(definition=definition):
                self.sql('UPDATE items SET definition_id=?,quantity=?,slot=1,origin_key=?,color=? WHERE wire_id=140000081',
                    (definition,limit,origin,0 if definition in (473,482,485,486,194,196,197,199,200,202,203,205) else 255))
                with self.running():
                    c,ui,bag,quick=self.native_fixture()
                    item=c.get(bag+4);c.put(ui+0x1800,item)
                    self.feed_native(c,self.pick(2))
                    held=self.state['held_item'];fresh=held['wire_id']
                    self.assertEqual(c.get(c.get(ui+0x12e8)+0x48),fresh)
                    self.feed_native(c,self.place_held())
                    def equal():
                        expected=StilettoTests.compat(self,op='player',character=self.state['character'],preview=False)
                        self.assertEqual(probe_equipment.native_player(c),expected)
                    equal()
                    source=next(i for i in self.state['character']['items'] if i['wire_id']==fresh)
                    c.put(ui+0x1800,c.get(quick+80))
                    self.feed_native(c,self.packet(pickup(source,self.state['character']['object_id'])))
                    self.feed_native(c,self.place_held(0,41))
                    self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),0)
                    equal()
                    c.put(ui+0x1800,item);self.feed_native(c,self.pick(2))
                    fresh=self.state['held_item']['wire_id']
                    # Original Escape clears local cursor first and requests
                    # cancellation by the original, not temporary, object ID.
                    c.call(0x429f90,ui)
                    self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0)),(0,0))
                    self.feed_native(c,self.packet(struct.pack('<IBI',0x229,0,140000081)))
                    self.assertEqual(c.call(0x4cca00,0x58cd28,[fresh]),0)
                    self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,0)
                    equal()

    def test_split_commits_at_place_only_and_reconnect_keeps_both(self):
        with self.running():
            before=self.quantities();revision=self.state['character']['revision']
            out=self.pick(2);held=self.state['held_item']
            self.assertEqual(self.quantities(),before)
            self.assertEqual(self.state['character']['revision'],revision)
            self.assertNotEqual(held['wire_id'],140000081)
            self.assertEqual(held['original']['wire_id'],140000081)
            self.place_held()
            expected=[(140000081,3,0,2),(held['wire_id'],2,2,20)]
            self.assertEqual(sorted(self.quantities()),sorted(expected));self.assertIsNone(self.state['held_item'])
        with self.running():
            self.assertEqual(sorted(self.quantities()),sorted(expected))
            self.assertIsNone(self.state['held_item'])

    def test_disconnect_reservation_does_not_debit_and_never_reuses_identity(self):
        with self.running():
            self.pick();first=self.state['held_item']['wire_id']
        self.assertEqual(self.quantities(),[(140000081,5,0,2)])
        with self.running():
            self.pick();self.assertGreater(self.state['held_item']['wire_id'],first)
            self.place_held()

    def test_cancel_restores_source_clears_clone_and_keeps_save_quantities(self):
        with self.running():
            self.pick();held=self.state['held_item'];before=self.snapshot()
            out=self.packet(struct.pack('<IBI',0x229,0,held['original']['wire_id']))
            wire=b''.join(bytes.fromhex(f) for f in out['frames'])
            player=self.state['character']['object_id']
            restore=struct.pack('<IBII',player,0x39,140000081,5)
            delete=struct.pack('<IBI',player,0x22,held['wire_id'])
            self.assertIn(restore,wire);self.assertIn(delete,wire)
            self.assertLess(wire.index(restore),wire.index(delete))
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])

    def test_partial_source_kind_and_identity_spoofs_cancel_without_debit(self):
        for wrong in ({'source':1},{'other':UNASSIGNED_ID},{'other':123},{'operation':1}):
            with self.subTest(wrong=wrong),self.running():
                self.pick();before=self.snapshot();self.place_held(**wrong)
                self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])

    def test_occupied_quick_slot_rolls_back_partial(self):
        self.sql("INSERT INTO items VALUES(150000001,1,191,1,2,20,0,'test')")
        with self.running():
            self.pick();before=self.snapshot();self.place_held()
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])

    def test_late_insert_failure_rolls_back_source_debit(self):
        self.sql("CREATE TRIGGER reject_split BEFORE INSERT ON items BEGIN SELECT RAISE(ABORT,'split'); END")
        with self.running():
            self.pick();before=self.snapshot();held=self.state['held_item']
            from test_rust_world import place
            wire=place(held,2,20,0,140000081,0)
            self.assertIn('error',self.request('packet',hex=wire.hex()))
            self.assertEqual(self.snapshot(),before)

    def test_partial_merges_into_source_after_native_debit(self):
        self.sql('UPDATE items SET slot=1 WHERE wire_id=140000081')
        with self.running():
            self.pick();self.place_held(0,41)
            self.assertEqual(self.quantities(),[(140000081,5,0,1)])

    def test_partial_returns_to_earlier_empty_bag_cell_as_distinct_stack(self):
        with self.running():
            self.pick();held=self.state['held_item']['wire_id'];self.place_held(0,41)
            self.assertEqual(sorted(self.quantities()),sorted([(140000081,3,0,2),(held,2,0,1)]))

    def test_whole_merge_caps_then_keeps_remainder_identity(self):
        self.sql('UPDATE items SET container=2,slot=20,quantity=20 WHERE wire_id=140000081')
        self.sql("INSERT INTO items VALUES(150000001,1,70,490,0,1,255,'local_yahya_arrow_v1@150000001')")
        with self.running():
            self.pick(20);self.place_held(0,41)
            self.assertEqual(sorted(self.quantities()),sorted([(140000081,10,0,2),(150000001,500,0,1)]))

    def test_full_merge_ack_does_not_cancel_a_new_pickup(self):
        self.sql('UPDATE items SET container=2,slot=20,quantity=10 WHERE wire_id=140000081')
        self.sql("INSERT INTO items VALUES(150000001,1,70,490,0,1,255,'local_yahya_arrow_v1@150000001')")
        with self.running():
            self.pick(10);self.place_held(0,0)
            self.assertEqual(self.quantities(),[(150000001,500,0,1)])
            source=next(i for i in self.state['character']['items'] if i['wire_id']==150000001)
            self.pick(2,source);held=self.state['held_item'];before=self.snapshot()
            out=self.packet(struct.pack('<IBII',0x230,0,UNASSIGNED_ID,0))
            self.assertEqual(out['frames'],[]);self.assertEqual(self.state['held_item'],held)
            self.assertEqual(self.snapshot(),before)

    def test_full_bag_partial_failure_preserves_all_quantities(self):
        self.sql('UPDATE items SET container=2,slot=20 WHERE wire_id=140000081')
        for slot in range(1,42):
            self.sql("INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)",(150000000+slot,slot))
        with self.running():
            self.pick();before=self.snapshot();self.place_held(0,0)
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])

    def test_legacy_partial_rejected_and_zero_count_means_whole(self):
        with self.running(False):
            before=self.snapshot();self.pick(2)
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])
        with self.running():
            self.pick(0);self.assertNotIn('original',self.state['held_item'])
            self.assertEqual(self.state['held_item']['quantity'],5);self.place_held()
            self.assertEqual(self.quantities(),[(140000081,5,2,20)])

    def test_replayed_placement_cannot_duplicate_committed_split(self):
        from test_rust_world import place
        with self.running():
            self.pick();held=self.state['held_item']
            wire=place(held,2,20,0,140000081,0)
            self.packet(wire);before=self.snapshot();self.packet(wire)
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(sum(r[1] for r in self.quantities()),5)

    def test_stale_cursor_cancel_does_not_release_a_later_partial_pickup(self):
        with self.running():
            self.pick();old=self.state['held_item']['wire_id']
            self.packet(struct.pack('<IBI',0x229,0,140000081))
            self.pick();held=self.state['held_item'];before=self.snapshot()
            self.packet(struct.pack('<IBI',0x229,0,old))
            self.assertEqual(self.state['held_item'],held);self.assertEqual(self.snapshot(),before)
            self.packet(struct.pack('<IBI',0x229,0,140000081))
            self.assertIsNone(self.state['held_item'])

    def test_split_potion_in_quick_slot_can_be_used_until_only_source_remains(self):
        from test_local_world import target_action
        self.sql("UPDATE items SET definition_id=191,origin_key=NULL WHERE wire_id=140000081")
        self.sql("UPDATE characters SET hp=1")
        with self.running():
            self.pick();held=self.state['held_item']['wire_id'];self.place_held()
            self.packet(target_action(4,held))
            stacks={i['wire_id']:i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191}
            self.assertEqual(stacks,{140000081:3,held:1})
            self.assertEqual(self.state['character']['hp'],65)
            self.packet(target_action(4,held))
            stacks={i['wire_id']:i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191}
            self.assertEqual(stacks,{140000081:3})
            self.assertGreater(self.state['character']['hp'],65)

    def test_source_changed_under_same_revision_is_rejected_atomically(self):
        from test_rust_world import place
        with self.running():
            self.pick();held=self.state['held_item']
            self.sql('UPDATE items SET quantity=4 WHERE wire_id=140000081')
            before=self.snapshot()
            result=self.request('packet',hex=place(held,2,20,0,140000081,0).hex())
            self.assertIn('error',result);self.assertEqual(self.snapshot(),before)

if __name__=='__main__':unittest.main(verbosity=2)
