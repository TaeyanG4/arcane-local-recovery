"""Original action receipt is a path replacement, not a local-movement ACK."""
import struct
import unittest

from native_codec import NativeCodec, OBJ, ARC, BUF
from test_local_world import move_action


class ClientMovementTests(unittest.TestCase):
    def test_self_echo_replaces_an_already_advanced_path_and_reissues_old_goal(self):
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_ESP
        c=NativeCodec(); c.reading=True
        player_id=1000001
        c.put(0x58cca8,1); c.put(0x533510,player_id); c.put(0x58ccc0,OBJ)
        c.put(OBJ+0x48,player_id); c.put(OBJ+0x20,220,2); c.put(OBJ+0x66,60,2)
        # Runtime resource mapping: body 220 is creature class 6.
        c.put(0x58cd28+0x8f0+0x18,OBJ+0x8000)
        c.put(OBJ+0x8000+220*4,OBJ+0x8400); c.put(OBJ+0x8404,OBJ+0x8500)
        c.put(OBJ+0x8500,OBJ+0x8600); c.put(OBJ+0x8608,6)
        c.call(0x451900,OBJ+0xc4)  # Actual queued-action constructor.
        c.put(OBJ+4,4300); c.put(OBJ+8,3800)
        # The owner has progressed and selected a newer destination already.
        active=[(4352,3904,0),(4608,4096,0)]
        c.uc.mem_write(OBJ+0x3d14,b''.join(struct.pack('<iii',*p) for p in active))
        c.put(OBJ+0x3e7c,2); c.put(OBJ+0x3e80,1)
        # A delayed v5 self-echo still carries the earlier, nearer target.
        old_path=[(4288,3776)]
        body=move_action(4256,3744,old_path)[4:]
        c.uc.mem_write(BUF,body)
        c.put(ARC+0x14,1); c.put(ARC+0x24,BUF); c.put(ARC+0x28,BUF+len(body))
        reissued=[]
        def movement_boundary(uc,address,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP)
            reissued.append(tuple(c.get(sp+4+i*4) for i in range(4)))
            c.ret(16,1)  # Stop at movement entry; don't simulate terrain/rendering.
        c.uc.hook_add(UC_HOOK_CODE,movement_boundary,begin=0x47aa30,end=0x47aa30)
        c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(4),begin=0x475350,end=0x475350)
        # Actual event-14 handler, queue reader, scheduler and path replacement.
        c.call(0x448670,0x58cc88,[ARC,OBJ])
        self.assertEqual(c.get(ARC+0x24),BUF+len(body))
        self.assertEqual(c.get(OBJ+0x3e7c),1)
        self.assertEqual(c.get(OBJ+0x3e80),0)
        self.assertEqual(struct.unpack('<iii',c.uc.mem_read(OBJ+0x3d14,12)),(4288,3776,0))
        self.assertEqual(reissued,[(4288,3776,0,1)])


if __name__=='__main__':unittest.main(verbosity=2)
