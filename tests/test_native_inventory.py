"""Original x86 inventory deletion boundaries in isolated Unicorn memory."""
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
        if definition == 193:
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


if __name__=='__main__':unittest.main(verbosity=2)
