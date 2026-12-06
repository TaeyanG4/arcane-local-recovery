"""Actual movement position reports in isolated original x86; no game/save I/O."""
import functools
import hashlib
import struct
import unittest

from arcane import client_position_patch as patch
from test_client_potion_patch import build_potion_runtime
from test_client_arrival import ArrivalCodec, TraceMixin, TracedArrivalCodec, movement_result
from native_codec import STACK
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_ESP


@functools.lru_cache(maxsize=1)
def build_position_runtime():
    data=bytearray(build_potion_runtime())
    def replace(offset,old,new,reason):
        if data[offset:offset+len(old)] != old or len(old)!=len(new): raise AssertionError(reason)
        data[offset:offset+len(old)]=new
    patch.apply_position_patch(data,replace)
    return bytes(data)


class PositionCodec(ArrivalCodec):
    instances=[]
    def __init__(self):
        super().__init__()
        self.instances.append(self)
        runtime=build_position_runtime()
        self.uc.mem_map(patch.CODE_VA,2*patch.SECTION_SIZE)
        self.uc.mem_write(patch.CODE_VA,runtime[patch.CODE_RAW:])
        for site,old,_ in patch.SITES:
            self.uc.mem_write(site,runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])
        # The old arrival fixture stubs transport without a socket/session.
        # Supply the actual connection fields the new scope predicate reads.
        self.put(0x58CC8C,0x140F000)
        self.put(0x58CC94,7)
        self.reports=[]
        self.report_ticks=[];self.tick=0
        self.uc.hook_add(UC_HOOK_CODE,self.start_tick,begin=0x484B00,end=0x484B00)
        self.uc.hook_add(UC_HOOK_CODE,self.capture,begin=0x432900,end=0x432900)

    def start_tick(self,uc,pc,size,unused):
        self.tick+=1

    def capture(self,uc,pc,size,unused):
        sp=uc.reg_read(UC_X86_REG_ESP)
        buf=self.get(sp+4);size=self.get(sp+8)
        raw=bytes(uc.mem_read(buf,size))
        if size==16 and raw[:4]==b'\x39\x02\0\0':
            owner=self.get(0x58CCC0)
            point=struct.unpack('<3i',uc.mem_read(owner+4,12))
            self.reports.append((raw,point))
            self.report_ticks.append(self.tick)

    def code(self,uc,addr,size,unused):
        if patch.CODE_VA<=addr<patch.STATE_VA:return
        super().code(uc,addr,size,unused)


class TracedPositionCodec(TraceMixin,PositionCodec):
    instances=[]
    trace_points=TraceMixin.trace_points|{0x484B6F,0x484B74}


class ClientPositionTests(unittest.TestCase):
    def test_builder_default_rollback_and_arrival_verifier(self):
        from prepare_runtime import SOURCE, build_client
        from arcane.client_arrival_patch import verify_arrival_patch
        original=(SOURCE/'Main.exe').read_bytes()
        data,manifest=build_client(original,projectiles=False)
        self.assertEqual(data,build_position_runtime())
        self.assertEqual(hashlib.sha256(data).hexdigest(),patch.POSITION_SHA256)
        self.assertTrue(manifest['positions'])
        verify_arrival_patch(data,require_fingerprint=True)
        previous,manifest=build_client(original,positions=False)
        self.assertEqual(previous,build_potion_runtime())
        self.assertFalse(manifest['positions'])
        with self.assertRaises(ValueError):build_client(original,potions=False,positions=True)

    def run_path(self,scenario='normal',**kwargs):
        PositionCodec.instances.clear()
        result=movement_result(scenario,idle_ticks=16,codec_cls=PositionCodec,**kwargs)
        return result,PositionCodec.instances[-1]

    def test_every_movement_report_is_actual_position_and_final_is_not_duplicated(self):
        result,codec=self.run_path()
        packets=[bytes.fromhex(p) for p in result['outbound_hex']]
        positions=[struct.unpack_from('<3i',p,4) for p in packets if p[:4]==b'\x39\x02\0\0']
        self.assertEqual(result['arrival_tick'],24)
        self.assertGreater(len(positions),10)
        self.assertEqual(positions[-1],tuple(result['final_position']))
        # Native movement reaches its last coordinate before action cleanup.
        # Keep the original final239 on that later update; the bridge must not
        # emit another identical position within the same update.
        self.assertEqual(len(positions),len(set(zip(codec.report_ticks,positions))))
        self.assertEqual(result['outbound_after_arrival'],[])
        self.assertEqual([position for raw,position in codec.reports],positions)
        for raw,position in codec.reports:self.assertEqual(struct.unpack_from('<3i',raw,4),position)
        self.assertNotEqual(positions[0],positions[-1])
        self.assertEqual(codec.get(patch.STATE_VA+patch.BUSY),0)

    def test_collision_reroute_cancel_and_zero_end_at_actual_position(self):
        expected={'collision':[4276,3732,0],'reroute':[4268,3700,0],
                  'cancel':[4244,3732,0],'zero':[4208,3696,0],
                  'target-clear':[4276,3764,0]}
        for scenario,position in expected.items():
            with self.subTest(scenario=scenario):
                result,codec=self.run_path(scenario)
                self.assertEqual(result['final_position'],position)
                self.assertEqual(list(codec.reports[-1][1]),position)
                self.assertEqual(len(codec.reports),len(set(zip(codec.report_ticks,
                    (p for raw,p in codec.reports)))))
                self.assertEqual(result['outbound_after_arrival'],[])
                for raw,point in codec.reports:self.assertEqual(struct.unpack_from('<3i',raw,4),point)
                if scenario=='zero':self.assertEqual(len(codec.reports),1)

    def test_failed_transport_is_not_cached_and_idle_retries(self):
        class Failing(PositionCodec):
            def __init__(self):
                super().__init__();self.attempts=0
                self.uc.hook_add(UC_HOOK_CODE,self.fail,begin=patch.position_code()[1]['observe'],
                                 end=patch.position_code()[1]['observe'])
            def fail(self,uc,pc,size,unused):
                self.attempts+=1
                if self.attempts<=2:uc.reg_write(UC_X86_REG_EAX,0)
        Failing.instances.clear()
        result=movement_result('zero',16,codec_cls=Failing)
        c=Failing.instances[-1]
        self.assertEqual(c.attempts,3)
        self.assertEqual(len(c.reports),3)
        self.assertEqual(c.get(patch.STATE_VA+patch.VALID),1)
        self.assertEqual(result['final_position'],[4208,3696,0])

    def test_scope_changes_force_fresh_report_and_invalid_owner_is_silent(self):
        result,c=self.run_path('zero');actor=c.get(0x58CCC0)
        report=patch.position_code()[1]['report']
        for address in (0x58CC94,0x58CC8C):
            before=len(c.reports)
            c.put(address,c.get(address)+1)
            c.call(report,actor)
            self.assertEqual(len(c.reports),before+1)
            c.call(report,actor)
            self.assertEqual(len(c.reports),before+1)
        for address,value,width in ((0x58CCA8,0,4),(0x58CCC0,0,4),(0x58CCE4,0,4),
                                    (0x533510,0x7fffffff,4),(actor+0x34,0,4),
                                    (actor+0x66,0,2),(actor+0x3D0D,1,1),
                                    (0x58CC8C,0,4),(0x58CC94,0,4),
                                    (actor+4,0xffffffff,4),(actor+8,8160,4),
                                    (actor+12,65536,4)):
            with self.subTest(address=hex(address)):
                saved=bytes(c.uc.mem_read(address,width));before=len(c.reports)
                c.put(patch.STATE_VA+patch.VALID,0)
                c.put(address,value,width)
                # The offline original484ba0 uses game-only structures; its
                # delegate is checked separately in the ABI test below.
                if address==0x58CCA8:
                    c.uc.mem_write(0x484BA0,b'\xc3')
                c.call(report,actor)
                self.assertEqual(len(c.reports),before)
                c.uc.mem_write(address,saved)
        # Sending must not recursively enter the same reporting bridge.
        c.put(patch.STATE_VA+patch.BUSY,1)
        before=len(c.reports);c.call(report,actor)
        self.assertEqual(len(c.reports),before)

    def test_original_arrival_abi_and_movement_are_preserved(self):
        class Baseline(TracedArrivalCodec):
            instances=[]
            trace_points=TraceMixin.trace_points|{0x484B6F,0x484B74}
        for scenario in ('normal','collision'):
            with self.subTest(scenario=scenario):
                Baseline.instances.clear();TracedPositionCodec.instances.clear()
                before=movement_result(scenario,4,codec_cls=Baseline)
                after=movement_result(scenario,4,codec_cls=TracedPositionCodec)
                self.assertEqual(before['tick_changes'],after['tick_changes'])
                self.assertEqual(Baseline.instances[-1].snapshots,TracedPositionCodec.instances[-1].snapshots)

    def test_exact_base_sections_and_tamper_rejection(self):
        runtime=build_position_runtime();patch.verify_position_patch(runtime)
        self.assertEqual(len(runtime),patch.STATE_RAW+patch.SECTION_SIZE)
        pe=struct.unpack_from('<I',runtime,0x3C)[0]
        for offset in (patch.CODE_RAW,patch.CODE_RAW+700,patch.STATE_RAW,
                       patch.STATE_RAW+patch.SECTION_SIZE-1,patch.SECTION_HEADER,
                       patch.SECTION_HEADER+40,pe+6,pe+28,pe+32,pe+80,0xb25ed,
                       *(site-patch.IMAGE_BASE for site,_,_ in patch.SITES)):
            with self.subTest(offset=hex(offset)):
                bad=bytearray(runtime);bad[offset]^=1
                with self.assertRaises((ValueError,struct.error)):patch.verify_position_patch(bad)
        for bad in (runtime[:-1],runtime+b'\0',build_potion_runtime()):
            with self.assertRaises(ValueError):patch.verify_position_patch(bad)
        with self.assertRaises(ValueError):patch.apply_position_patch(bytearray(runtime),lambda *args:None)


if __name__=='__main__':unittest.main()
