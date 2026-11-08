"""Regression for the real v4 failure: preview deletion unregisters live IDs."""
import struct
import unittest

from native_codec import NativeCodec, OBJ, ARC, BUF
import test_native_protocol
from arcane.world_protocol import UNASSIGNED_ID, batch, event, map_item_id, open_map, serialize_player


class ClientIdentityTests(unittest.TestCase):
    def test_selection_preview_has_no_live_object_ids(self):
        codec=NativeCodec()
        c=test_native_protocol.NativeProtocolTests().character()
        obj,_=codec.read_player(serialize_player(c,preview=True))
        self.assertEqual(struct.unpack_from('<I',obj,0x48)[0],UNASSIGNED_ID)
        self.assertEqual(codec.get(OBJ+0x40cc),0)
        array=codec.get(OBJ+0x41b0)
        for i in range(codec.get(OBJ+0x41b4)):
            item=codec.get(array+4*i)
            if item:self.assertEqual(codec.get(item+0x48),UNASSIGNED_ID)

    def registry_fixture(self,c=None):
        c=c if c is not None else NativeCodec(); c.reading=True
        # Original global CMap. Preallocate free entries so no OS/MFC allocator
        # runs. The virtual child enumerator is stubbed; each child is tested too.
        c.put(0x58cca8,1)
        c.put(0x58dd20,OBJ+0xa000); c.put(0x58dd24,17)
        c.put(0x58dd28,0); c.put(0x58dd2c,OBJ+0xb000)
        for i in range(16):c.put(OBJ+0xb000+i*16,OBJ+0xb010+i*16 if i<15 else 0)
        c.put(OBJ+0x9028,0x4754b0)  # Empty child enumeration; ret 4.
        return c

    def test_original_registry_reproduces_old_failure_and_preserves_fixed_ids(self):
        for preview_id in (1000001,UNASSIGNED_ID):
            c=self.registry_fixture()
            for addr,oid in ((OBJ,1000001),(OBJ+0x100,preview_id),(OBJ+0x200,50000001)):
                c.put(addr,OBJ+0x9000); c.put(addr+0x48,oid)
            c.call(0x4c2b00,0x58dd1c,[OBJ])
            c.call(0x4c2b00,0x58dd1c,[OBJ+0x200])
            self.assertEqual(c.call(0x4cca00,0x58cd28,[1000001]),OBJ)
            c.call(0x468810,OBJ+0x100)  # Selection preview destructor unregister.
            expected=0 if preview_id==1000001 else OBJ
            self.assertEqual(c.call(0x4cca00,0x58cd28,[1000001]),expected)
            self.assertEqual(c.call(0x4cca00,0x58cd28,[50000001]),OBJ+0x200)

    def test_original_map_dispatch_reaches_handler_only_after_identity_fix(self):
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_ESP
        for preview_id in (1000001,UNASSIGNED_ID):
            c=self.registry_fixture()
            for addr,oid in ((OBJ,1000001),(OBJ+0x100,preview_id)):
                c.put(addr,OBJ+0x9000); c.put(addr+0x48,oid)
            c.call(0x4c2b00,0x58dd1c,[OBJ])
            c.call(0x468810,OBJ+0x100)
            reached=[]
            def map_window(uc,address,size,unused):
                reached.append(c.get(uc.reg_read(UC_X86_REG_ESP)+8))
                c.ret(8)  # Only the UI window itself is stubbed.
            c.uc.hook_add(UC_HOOK_CODE,map_window,begin=0x448df0,end=0x448df0)
            # Dispatcher finishes by flushing dirty visual objects. Rendering
            # does not read the packet or decide whether to invoke the handler.
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=0x460e00,end=0x460e00)
            wire=open_map(1000001)[9:]  # Skip frame and batch opcode.
            c.uc.mem_write(BUF,wire)
            c.put(ARC+0x14,1); c.put(ARC+0x24,BUF); c.put(ARC+0x28,BUF+len(wire))
            c.call(0x437350,0x58cc88,[ARC,0x1203])
            self.assertEqual(c.get(ARC+0x24),BUF+len(wire))
            self.assertEqual(reached,[] if preview_id==1000001 else [OBJ])

    def test_original_handlers_pick_place_and_cancel_without_losing_map(self):
        from unicorn import UC_HOOK_CODE
        character=test_native_protocol.NativeProtocolTests().character()
        c=NativeCodec(); c.read_player(serialize_player(character))
        self.registry_fixture(c)
        bag=c.get(OBJ+0x40c8); quick=c.get(OBJ+0x4298); item=c.get(bag)
        ui=OBJ+0xc000; oid=map_item_id(character); player=character['object_id']
        # Reader fixture skips player construction. Restore the native container
        # vtables/owner links that the actual constructor/reader supply.
        for offset in (0x4048,0x4218):
            c.put(OBJ+offset,0x51010c); c.put(OBJ+offset+0x98,OBJ)
        c.put(item+0x98,OBJ+0x4048)
        # Resource type 5 maps to CItem class 5 (normally loaded at startup).
        c.put(0x58cd28+0x8f0+0x18,OBJ+0x8000)
        c.put(OBJ+0x8014,OBJ+0x8100); c.put(OBJ+0x8104,OBJ+0x8200)
        c.put(OBJ+0x8200,OBJ+0x8300); c.put(OBJ+0x8308,5)
        c.put(0x533510,player); c.put(0x58ccc0,OBJ); c.put(0x58cc84,ui)
        for address in (OBJ,item):c.call(0x4c2b00,0x58dd1c,[address])
        # Stub drawing, sound and the redundant outbound release request only.
        # Original registry, dispatcher, pickup, inventory mutation and cursor
        # ownership/flag cleanup all execute unchanged in isolated memory.
        for address,cleanup in ((0x460e00,0),(0x429420,0),(0x430df0,8),
                                (0x4030c0,4),(0x46f800,0),(0x449fb0,4)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=address,end=address)
        def dispatch(events):
            wire=batch(player,events)[9:]
            c.uc.mem_write(BUF,wire)
            c.put(ARC+0x14,1); c.put(ARC+0x24,BUF); c.put(ARC+0x28,BUF+len(wire))
            c.call(0x437350,0x58cc88,[ARC,0x1203])
            self.assertEqual(c.get(ARC+0x24),BUF+len(wire))
        def pickup():
            c.put(ui+0x1800,item)
            dispatch([event(player,0x20,struct.pack('<IIIII',oid,oid,803,1,player))])
            self.assertEqual(c.get(ui+0x12e8),item)
            self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,4)
        for destination,slot,source in ((2,10,1),(2,20,2),(0,0,2)):
            pickup()
            dispatch([event(player,0x0e,struct.pack('<IIBBBB',oid,UNASSIGNED_ID,0,destination,slot,source))])
            self.assertEqual(c.get((quick+slot*4) if destination==2 else bag),item)
            pointers=[c.get(bag+i*4) for i in range(42)]+[c.get(quick+i*4) for i in range(21)]
            self.assertEqual(pointers.count(item),1)
            self.assertEqual(c.get(ui+0x12e8),0)
            self.assertEqual(c.uc.mem_read(item+0x9c,2),b'\x01\0')
        pickup()
        dispatch([event(player,0x39,struct.pack('<II',oid,1)),
                  event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,803,1,player))])
        self.assertEqual(c.get(bag),item)
        self.assertEqual(c.get(ui+0x12e8),0)
        self.assertEqual(c.get(ui+0x1800),0)
        self.assertEqual(c.uc.mem_read(item+0x46,1)[0]&4,0)


if __name__=='__main__':unittest.main(verbosity=2)
