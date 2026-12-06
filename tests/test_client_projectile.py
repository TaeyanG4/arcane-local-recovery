"""Native fireball creation/ticking and restoration-only cancellation; no GUI."""
import functools
import hashlib
import struct
import unittest

from arcane import client_projectile_patch as patch, client_shop_patch as shop
from arcane.arcane_protocol import FrameReader, frame
from arcane.world_protocol import event
from test_client_position import build_position_runtime
from test_monster_movement import prepared, prepare_movement_field
from native_codec import BUF, STOP
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBP, UC_X86_REG_EDX,
                               UC_X86_REG_EIP, UC_X86_REG_ESI, UC_X86_REG_ESP)


@functools.lru_cache(maxsize=1)
def build_projectile_runtime():
    data = bytearray(build_position_runtime())
    def replace(offset, old, new, reason):
        if data[offset:offset+len(old)]!=old or len(old)!=len(new): raise AssertionError(reason)
        data[offset:offset+len(old)]=new
    patch.apply_projectile_patch(data, replace)
    return bytes(data)


class ProjectileHarness:
    def __init__(self,creature=205):
        self.c,self.player,self.animal,self.owner,self.target=prepared(creature)
        self.raster=prepare_movement_field(self.c,self.animal,self.owner,self.target)
        c=self.c
        c.put(self.target+4,4496);self.animal['x']=4496
        c.load_fireball_sfx()
        runtime=build_projectile_runtime()
        c.extra_code_range=(shop.CODE_VA,patch.STATE_VA)
        c.uc.mem_map(shop.CODE_VA,patch.STATE_VA+patch.SECTION_SIZE-shop.CODE_VA)
        c.uc.mem_write(shop.CODE_VA,runtime[shop.CODE_RAW:])
        for site,old,_ in patch.SITES:
            c.uc.mem_write(site,runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])
        c.put(0x58CC8C,0x150F000);c.put(0x58CC94,7);c.put(0x58CCA8,1)
        self.closed=0;self.effects=[];self.reader=FrameReader()
        def boundary(uc,pc,size,unused):
            if pc==0x436E7D:uc.reg_write(UC_X86_REG_EIP,STOP)
            elif pc==0x4358F0:self.closed+=1;c.ret(0)
            elif pc==0x4032a0:c.ret(8)
            elif pc==0x45bc90:
                self.effects.append(c.get(uc.reg_read(UC_X86_REG_ESP)+4))
        for pc in (0x436E7D,0x4358F0,0x4032a0,0x45bc90):
            c.uc.hook_add(UC_HOOK_CODE,boundary,begin=pc,end=pc)

    def wire(self,op,token,target=None,session=7,owner=None):
        return frame(b'#',struct.pack('<4sHBB6I',b'PFX1',1,op,0,session,
            self.player['object_id'] if owner is None else owner,token,
            self.animal['object_id'] if target is None else target,1040,0))

    def feed(self,wire):
        c=self.c
        for marker,payload in self.reader.feed(wire):
            assert marker==b'#'
            stack=0x20E0000
            c.uc.mem_write(BUF,payload);c.uc.mem_write(stack,bytes(0x100))
            for off,value in ((0x60,BUF),(0x64,BUF+len(payload)),(0x50,1),
                              (0x60,BUF),(0x64,BUF+len(payload))):c.put(stack+off,value)
            for reg,value in ((UC_X86_REG_ESP,stack),(UC_X86_REG_EAX,BUF),
                              (UC_X86_REG_EDX,BUF+len(payload)),
                              (UC_X86_REG_ESI,0x58CC88),(UC_X86_REG_EBP,0)):
                c.uc.reg_write(reg,value)
            c.uc.emu_start(0x43608E,STOP,count=200000)
            assert c.uc.reg_read(UC_X86_REG_EIP)==STOP
            assert c.get(stack+0x60)==BUF+len(payload)

    def spawn(self,token=None):
        if token is not None:self.feed(self.wire(patch.ARM,token))
        payload=struct.pack('<III6h5I',148,self.animal['object_id'],self.player['object_id'],
            4496,3696,0,4208,3696,0,0,1040,0,0,0)
        self.c.dispatch(self.player['object_id'],[event(self.player['object_id'],0x18,payload)])
        return self.effects[-1]

    def tick(self,count=1):
        c=self.c;c.reading=False
        for _ in range(count):
            for p in list(self.effects):
                if c.get(p+0x30)&255 or not c.uc.mem_read(p+0x6a,1)[0]:continue
                c.call(c.get(c.get(p)+0x40),p,[0x8000,0,0])
                if c.get(p+0x30)&255:continue
                c.call(c.get(c.get(p)+0x3c),p,[1])

    def slots(self):
        return [struct.unpack('<3I',self.c.uc.mem_read(patch.STATE_VA+patch.SLOTS+i*12,12))
                for i in range(patch.SLOT_COUNT)]


class ClientProjectileTests(unittest.TestCase):
    def test_exact_base_layout_code_state_and_callsite_verification(self):
        runtime=build_projectile_runtime();patch.verify_projectile_patch(runtime)
        self.assertEqual(hashlib.sha256(runtime).hexdigest(),patch.PROJECTILE_SHA256)
        from prepare_runtime import SOURCE,build_client
        from arcane.client_arrival_patch import verify_arrival_patch
        original=(SOURCE/'Main.exe').read_bytes()
        current,manifest=build_client(original,arrows=False)
        self.assertEqual(current,runtime);self.assertTrue(manifest['projectiles'])
        verify_arrival_patch(current,require_fingerprint=True)
        old,manifest=build_client(original,projectiles=False)
        self.assertEqual(old,build_position_runtime());self.assertFalse(manifest['projectiles'])
        with self.assertRaises(ValueError):build_client(original,positions=False,projectiles=True)
        pe=struct.unpack_from('<I',runtime,0x3c)[0]
        self.assertEqual(struct.unpack_from('<H',runtime,pe+6)[0],15)
        self.assertLess(len(patch.projectile_code()[0]),patch.SECTION_SIZE)
        for at in (patch.CODE_RAW,patch.STATE_RAW,patch.SECTION_HEADER,pe+6,
                   pe+80,patch.STATE_RAW+patch.SECTION_SIZE-1,
                   *(site-patch.IMAGE_BASE for site,_,_ in patch.SITES)):
            bad=bytearray(runtime);bad[at]^=1
            with self.subTest(at=at),self.assertRaises(ValueError):patch.verify_projectile_patch(bad)
        bad=bytearray(build_position_runtime());bad[0xb25ed]^=1
        with self.assertRaises(ValueError):patch.apply_projectile_patch(bad,lambda *a:None)

    def test_real_native_fireball_cancel_keeps_other_flights_and_has_no_explosion(self):
        h=ProjectileHarness();first=h.spawn(1);second=h.spawn(2);h.tick(3)
        self.assertEqual(h.slots()[:2],[(1,50000001,first),(2,50000001,second)])
        h.feed(h.wire(patch.CANCEL,1));h.feed(h.wire(patch.CANCEL,1))
        self.assertEqual(h.c.uc.mem_read(first+0x30,1),b'\1')
        self.assertEqual(h.c.uc.mem_read(second+0x30,1),b'\0')
        point=bytes(h.c.uc.mem_read(first+4,12));h.tick(48)
        self.assertEqual(bytes(h.c.uc.mem_read(first+4,12)),point)
        explosions=[p for p in h.effects if h.c.uc.mem_read(p+0x22,1)==b'\x25']
        self.assertEqual(len(explosions),1)
        self.assertEqual(h.closed,0)

    def test_retire_preserves_normal_impact_and_late_cancel_cannot_remove_new_cast(self):
        h=ProjectileHarness();first=h.spawn(10)
        h.feed(h.wire(patch.RETIRE,10));h.feed(h.wire(patch.CANCEL,10))
        self.assertEqual(h.c.uc.mem_read(first+0x30,1),b'\0')
        second=h.spawn(11)
        h.feed(h.wire(patch.ARM,10));h.feed(h.wire(patch.CANCEL,10))
        self.assertIn((11,50000001,second),h.slots())
        h.tick(48)
        self.assertEqual(len([p for p in h.effects if h.c.uc.mem_read(p+0x22,1)==b'\x25']),2)
        self.assertEqual(h.closed,0)

    def test_foreign_session_owner_target_and_new_scope_do_not_touch_effect(self):
        h=ProjectileHarness();p=h.spawn(1)
        for kw in (dict(session=6),dict(owner=1000008),dict(target=50000002)):
            h.feed(h.wire(patch.CANCEL,1,**kw))
            self.assertEqual(h.c.uc.mem_read(p+0x30,1),b'\0')
        h.c.put(0x58CC94,8)
        h.feed(h.wire(patch.CANCEL,1,session=7))
        self.assertFalse(any(s[0] for s in h.slots()))
        self.assertEqual(h.c.uc.mem_read(p+0x30,1),b'\0')

    def test_destructor_clears_binding_before_pointer_can_be_reused(self):
        h=ProjectileHarness();p=h.spawn(1)
        h.c.reading=False;h.c.call(0x4959e0,p,[1])
        self.assertFalse(any(s[0] for s in h.slots()))
        # The fixture allocator does not recycle memory. Recreate the prior
        # bytes at that address to exercise a real stale-pointer boundary.
        h.c.put(p,0x510658);h.c.put(p+0x30,0,1)
        h.feed(h.wire(patch.CANCEL,1))
        self.assertEqual(h.c.uc.mem_read(p+0x30,1),b'\0')

    def test_original_field_sweep_deletes_only_the_canceled_effect(self):
        h=ProjectileHarness();c=h.c;field=c.get(0x58CCE4)
        exception_slot=c.allocate(4)
        c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0,exception_slot),begin=0x4edf4c,end=0x4edf4c)
        first=h.spawn(1);second=h.spawn(2)
        h.feed(h.wire(patch.CANCEL,1));c.reading=False
        # Only MFC thread-local exception-slot lookup is isolated. Native
        # lifetime predicates, detach, virtual destructor and array erase run.
        c.call(0x45c410,field)
        members=[c.get(c.get(field+0x214)+i*4) for i in range(c.get(field+0x218))]
        self.assertNotIn(first,members);self.assertIn(second,members)
        self.assertFalse(any(s[2]==first for s in h.slots()))
        self.assertIn((2,50000001,second),h.slots())

    def test_unlisted_or_foreign_field_pointer_is_never_canceled_and_pending_can_end(self):
        h=ProjectileHarness();p=h.spawn(1);field=h.c.get(0x58CCE4)
        count=h.c.get(field+0x218);h.c.put(field+0x218,0)
        h.feed(h.wire(patch.CANCEL,1));h.c.put(field+0x218,count)
        self.assertEqual(h.c.uc.mem_read(p+0x30,1),b'\0')
        q=h.spawn(2);h.c.put(q+0x34,field+4)
        h.feed(h.wire(patch.CANCEL,2));self.assertEqual(h.c.uc.mem_read(q+0x30,1),b'\0')
        h.feed(h.wire(patch.ARM,3));h.feed(h.wire(patch.CANCEL,3))
        r=h.spawn(None);self.assertFalse(any(slot[2]==r for slot in h.slots()))
        self.assertEqual(h.closed,0)

    def test_fragmented_control_and_unarmed_effect_preserve_native_behavior(self):
        h=ProjectileHarness();wire=h.wire(patch.ARM,1)
        for byte in wire:h.feed(bytes([byte]))
        p=h.spawn(None);self.assertIn((1,50000001,p),h.slots())
        q=h.spawn(None);self.assertFalse(any(s[2]==q for s in h.slots()))
        h.feed(h.wire(patch.CANCEL,1)+h.wire(patch.CANCEL,1))
        h.tick(48)
        self.assertEqual(len([p for p in h.effects if h.c.uc.mem_read(p+0x22,1)==b'\x25']),1)
        self.assertEqual(h.closed,0)

    def test_bad_lengths_schema_ids_and_exhausted_slots_fail_closed(self):
        for offset,value in ((4,b'\2'),(6,b'\0'),(7,b'\1'),(16,bytes(4)),
                             (20,bytes(4)),(24,bytes(4)),(28,b'\1')):
            h=ProjectileHarness();body=bytearray(h.wire(patch.ARM,1)[5:])
            body[offset:offset+len(value)]=value
            h.feed(frame(b'#',body));self.assertEqual(h.closed,1,(offset,value))
        h=ProjectileHarness();body=h.wire(patch.ARM,1)[5:]
        h.feed(frame(b'#',body[:-1]));self.assertEqual(h.closed,1)
        h=ProjectileHarness()
        for i in range(1,patch.SLOT_COUNT+1):h.spawn(i)
        self.assertEqual(h.closed,0);h.spawn(patch.SLOT_COUNT+1)
        self.assertEqual(h.closed,1)
