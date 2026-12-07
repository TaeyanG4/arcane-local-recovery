"""Version 1.2.0: original arrival ABI and every supported runtime layout."""

import contextlib
import io
import json
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools/pydeps'), str(ROOT/'inspection/movement-arrival-research'),
                str(ROOT/'inspection/astra-first-skill')]

import pefile
from unicorn import Uc, UcError, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX,
                               UC_X86_REG_EDX,
                               UC_X86_REG_EDI, UC_X86_REG_EFLAGS, UC_X86_REG_EIP,
                               UC_X86_REG_EBP, UC_X86_REG_ESI, UC_X86_REG_ESP)

from arcane.client_arrival_patch import (ACTOR, ANCHOR, ARRIVAL_SHA256, CODE_RVA, CODE_VA,
                                  CONSUMING, GEN, IMAGE_BASE, LAST_VALID, PENDING, PHASE,
                                  RETURN_CAP, RETURN_DEPTH, RETURN_SP,
                                  SECTION_SIZE, STATE_VA, SITES, arrival_code,
                                  verify_arrival_patch)
from arcane.client_shop_patch import SHOP_SHA256
from arcane.client_dialog_patch import verify_dialog_patch
from native_codec import OBJ, STACK, STOP
from arcane.arcane_protocol import cstring, frame
from arcane.character_store import CharacterStore
from arcane.local_probe import create_server
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE
from arcane.world_protocol import serialize_player
import probe_native_path


class ArrivalCodec(probe_native_path.SkillCodec):
    """Map the audited patched image over the original read-only x86 fixture."""

    def __init__(self):
        super().__init__()
        runtime = (ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        # Newer overlays preserve arrival code and validate the whole old
        # image through their strict reverse chain. Do not accept length alone.
        from arcane.client_frontier_patch import PASHAT_SHA256,verify_pashat_patch
        import hashlib
        if hashlib.sha256(runtime).hexdigest()==PASHAT_SHA256:
            verify_pashat_patch(runtime)
        else:
            verify_arrival_patch(runtime, require_fingerprint=True)
        image = pefile.PE(data=runtime).get_memory_mapped_image()
        self.uc.mem_map(CODE_VA, 2*SECTION_SIZE)
        self.uc.mem_write(CODE_VA, image[CODE_RVA:CODE_RVA+2*SECTION_SIZE])
        for site, _, _ in SITES:
            offset = site-IMAGE_BASE
            self.uc.mem_write(site, runtime[offset:offset+5])

    def code(self, uc, addr, size, unused):
        if CODE_VA <= addr < STATE_VA:
            return
        super().code(uc, addr, size, unused)


class TraceMixin:
    trace_points = {0x484B21,0x484B26,0x47F79D,0x47F7A2,
                    0x484B68,0x484B6D,0x47EBA5,0x47EBAA}
    instances = []

    def __init__(self):
        super().__init__()
        self.snapshots = []
        self.__class__.instances.append(self)
        self.uc.hook_add(UC_HOOK_CODE, self._snapshot)

    def _snapshot(self, uc, address, size, unused):
        if address in self.trace_points:
            registers = (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX,
                         UC_X86_REG_EBX, UC_X86_REG_ESP, UC_X86_REG_EBP,
                         UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EFLAGS)
            self.snapshots.append((address, tuple(uc.reg_read(reg) for reg in registers)))


class TracedArrivalCodec(TraceMixin, ArrivalCodec):
    instances = []


class TracedOriginalCodec(TraceMixin, probe_native_path.SkillCodec):
    instances = []


def movement_result(scenario='normal', idle_ticks=4, codec_cls=ArrivalCodec, start=None, goal=None,
                    speed_bonus=0):
    """Reuse the frozen research setup without overwriting its JSON evidence."""
    captured = []
    def capture(path, content, *args, **kwargs):
        if not path.name.startswith('native-path-'):
            raise AssertionError(f'unexpected fixture write: {path}')
        captured.append(content)
        return len(content)
    argv = ['probe_native_path', '--connected', '--npc-flag=0', '--full-reader',
            '--trace-boundary', '--enclosing', f'--scenario={scenario}',
            f'--idle-ticks={idle_ticks}']
    if start is not None: argv.append('--start='+','.join(map(str,start)))
    if goal is not None: argv.append('--goal='+','.join(map(str,goal)))
    original_call=probe_native_path.RasterProbe.call
    applied=False
    def with_speed(probe,address,this,args):
        nonlocal applied
        if address==0x47aa30 and not applied:
            applied=True
            if speed_bonus:
                from arcane.world_protocol import movement_speed_delta
                identity=probe.c.get(this+0x48)
                probe.c.actor=this
                # The path fixture has a local pointer but no ID registry.
                # An actual network event needs the original object lookup.
                view=probe.c.get(0x58cc84)
                probe.c.local_owner(identity)
                probe.c.put(0x58cc84,view)
                probe.c.dispatch(identity,[movement_speed_delta(identity,speed_bonus)])
                if probe.c.call(0x483400,this)!=3+speed_bonus:
                    raise AssertionError('speed event did not reach the moving actor')
        return original_call(probe,address,this,args)
    with (mock.patch.object(probe_native_path, 'SkillCodec', codec_cls),
          mock.patch.object(probe_native_path.RasterProbe, 'call', with_speed),
          mock.patch.object(Path, 'write_text', capture),
          mock.patch.object(sys, 'argv', argv),
          contextlib.redirect_stdout(io.StringIO())):
        probe_native_path.main()
    if len(captured) != 1:
        raise AssertionError('movement fixture did not produce one in-memory result')
    result = json.loads(captured[0])
    if result.get('error') or result.get('faults'):
        raise AssertionError((result.get('error'), result.get('halt_pc'),
                              result.get('recent'), result.get('faults')))
    return result


class ClientArrivalTests(unittest.TestCase):
    def test_speed_modifier_changes_travel_time_and_still_stops(self):
        samples=[movement_result(idle_ticks=16,speed_bonus=bonus) for bonus in (0,3,9)]
        for result in samples:
            packets=[bytes.fromhex(value) for value in result['outbound_hex']]
            self.assertEqual([struct.unpack_from('<I',p)[0] for p in packets],[0x231,0x239])
            self.assertEqual(result['final_position'],[4276,3764,0])
            self.assertEqual(result['idle_state_changes'],[])
        self.assertGreater(samples[0]['arrival_tick'],samples[1]['arrival_tick'])
        self.assertGreater(samples[1]['arrival_tick'],samples[2]['arrival_tick'])

    def test_native_path_arrival_is_inside_corrected_exit_strip(self):
        from arcane.field_catalog import FieldCatalog
        result=movement_result(start=(7888,6288),goal=(8032,6304),idle_ticks=8)
        self.assertIsNotNone(result['arrival_tick'])
        self.assertEqual(FieldCatalog().get('K07').edge(*result['final_position'][:2]),3)

    def test_runtime_sections_and_fingerprint(self):
        runtime = (ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        verify_dialog_patch(runtime)
        verify_arrival_patch(runtime, require_fingerprint=True)
        import hashlib
        from arcane.client_potion_patch import BASE_SHA256, POTION_SHA256, CODE_SIZE
        from arcane.client_position_patch import POSITION_SHA256
        from arcane.client_projectile_patch import PROJECTILE_SHA256
        from arcane.client_arrow_patch import ARROW_SHA256
        from arcane.client_loot_shop_patch import LOOT_SHA256, REGIONAL_SHA256
        from arcane.client_vitals_patch import VITALS_SHA256
        digest=hashlib.sha256(runtime).hexdigest()
        sections={BASE_SHA256:10,POTION_SHA256:11,POSITION_SHA256:13,
                  PROJECTILE_SHA256:15,ARROW_SHA256:17,LOOT_SHA256:18,REGIONAL_SHA256:18,
                  VITALS_SHA256:20}
        self.assertIn(digest,sections)
        pe = pefile.PE(data=runtime)
        self.assertEqual([(s.Name.rstrip(b'\0'), s.Characteristics) for s in pe.sections[8:10]],
                         [(b'.selc', 0x60000020), (b'.seld', 0xC0000040)])
        from arcane.client_sell_patch import STATE_RVA as SELL_STATE, STATE_SIZE
        extra=CODE_SIZE if digest!=BASE_SHA256 else 0
        extra+=max(0,sections[digest]-11)*SECTION_SIZE
        if digest in (LOOT_SHA256,REGIONAL_SHA256,VITALS_SHA256):extra+=SECTION_SIZE  # .lotc reserves two pages
        self.assertEqual(len(pe.sections),sections[digest])
        self.assertEqual(len(pe.get_memory_mapped_image()), SELL_STATE+STATE_SIZE+extra)

    def test_normal_arrival_and_idle_from_full_native_player(self):
        result = movement_result('normal', 64)
        packets = [bytes.fromhex(value) for value in result['outbound_hex']]
        self.assertEqual([struct.unpack_from('<I', value)[0] for value in packets],
                         [0x231, 0x239])
        self.assertEqual(packets[-1], struct.pack('<Iiii', 0x239, 4276, 3764, 0))
        self.assertEqual(result['arrival_tick'], 24)
        self.assertGreaterEqual(result['idle_ticks_observed'], 64)
        self.assertEqual(result['final_position'], [4276, 3764, 0])

    def test_short_prepared_named_npc_approaches_commit_before_selection(self):
        # Starts are prepared near preserved static-proxy approaches. This does
        # not model the entire route from birth or additional static actors.
        from arcane.local_world import LocalWorld
        from test_local_world import target_action
        for key,goal in (('K07/food',(2832,1536)),
                         ('K07/general_store',(2736,4480)),
                         ('K07/pharmacist',(2848,4752))):
            with self.subTest(npc=key),tempfile.TemporaryDirectory() as folder:
                start=(goal[0]+32,goal[1]+32)
                result=movement_result(start=start,goal=goal,idle_ticks=8)
                packets=[bytes.fromhex(value) for value in result['outbound_hex']]
                self.assertEqual([struct.unpack_from('<I',p)[0] for p in packets],[0x231,0x239])
                self.assertIsNotNone(result['arrival_tick'])
                self.assertGreaterEqual(result['idle_ticks_observed'],8)
                store=CharacterStore(Path(folder)/'approach.sqlite3')
                c=store.create(0,'Approach',APPEARANCE)
                c.update(x=start[0],y=start[1],z=0);store.save(c)
                world=LocalWorld(store.get(0),store,lambda _:None,lambda _:None,native_dialogue=True)
                world.enter();world.packet(0x370,struct.pack('<IH',0x370,0xffff))
                for packet in packets:world.packet(struct.unpack_from('<I',packet)[0],packet)
                saved=store.get(0)
                self.assertEqual([saved[k] for k in ('x','y','z')],result['final_position'])
                npc=next(row for row in world.npc_rows if row['npc_key']==key)
                world.packet(0x231,target_action(2,npc['wire_id']))
                self.assertEqual(world.native['npc_key'],key)
                revision=store.get(0)['revision']
                world.packet(0x239,packets[-1])
                self.assertEqual(store.get(0)['revision'],revision)
                self.assertEqual(world.native['npc_key'],key)

    def test_actual_original_call_results_stack_registers_and_flags(self):
        for scenario in ('normal','collision'):
            with self.subTest(scenario=scenario):
                TracedOriginalCodec.instances.clear()
                TracedArrivalCodec.instances.clear()
                movement_result(scenario, codec_cls=TracedOriginalCodec)
                movement_result(scenario, codec_cls=TracedArrivalCodec)
                original = TracedOriginalCodec.instances[0].snapshots
                patched = TracedArrivalCodec.instances[0].snapshots
                # The marker is unique to the completed action9 tick. Compare
                # the immediately enclosing original calls, including EFLAGS.
                def completion_slice(rows):
                    marker = next(i for i,row in enumerate(rows) if row[0]==0x47F79D)
                    before = [row for row in rows[:marker]
                              if row[0] in (0x484B21,0x484B26)][-2:]
                    after = [row for row in rows[marker:]
                             if row[0] in (0x47F79D,0x47F7A2,0x484B68,
                                           0x484B6D,0x47EBA5,0x47EBAA)]
                    return before + after[:6 if scenario=='collision' else 4]
                self.assertEqual(completion_slice(patched), completion_slice(original))

    def test_native_collision_sender_is_not_duplicated(self):
        result = movement_result('collision', 4)
        packets = [bytes.fromhex(value) for value in result['outbound_hex']]
        self.assertEqual([struct.unpack_from('<I', value)[0] for value in packets],
                         [0x231, 0x239])
        self.assertEqual(packets[-1], struct.pack('<Iiii', 0x239, 4276, 3732, 0))
        self.assertEqual(result['final_position'], [4276, 3732, 0])

    def test_zero_reroute_stop_and_target_clear(self):
        expected = {
            'zero': ([], [4208, 3696, 0]),
            'reroute': ([0x231, 0x231, 0x239], [4268, 3700, 0]),
            'cancel': ([0x231], [4244, 3732, 0]),
            'target-clear': ([0x231, 0x239], [4276, 3764, 0]),
        }
        for scenario, (opcodes, position) in expected.items():
            with self.subTest(scenario=scenario):
                result = movement_result(scenario)
                packets = [bytes.fromhex(value) for value in result['outbound_hex']]
                self.assertEqual([struct.unpack_from('<I', value)[0] for value in packets],
                                 opcodes)
                self.assertEqual(result['final_position'], position)

    def test_death_and_owner_teardown_suppress_arrival(self):
        for mutation in ('dead', 'owner', 'field', 'field_swap', 'id_swap'):
            with self.subTest(mutation=mutation):
                class BoundaryCodec(ArrivalCodec):
                    instances = []
                    def __init__(self):
                        super().__init__()
                        self.changed = False
                        self.original_field = None
                        self.swapped_actor = None
                        self.instances.append(self)
                        address=0x47EBB6 if mutation=='field_swap' else 0x484B68
                        self.uc.hook_add(UC_HOOK_CODE, self.boundary,
                                         begin=address,end=address)
                        if mutation=='field_swap':
                            self.uc.hook_add(UC_HOOK_CODE,self.restore_field,
                                             begin=0x484B6D,end=0x484B6D)

                    def restore_field(self, uc, address, size, unused):
                        if self.swapped_actor is not None:
                            self.put(0x58CCE4,self.original_field)
                            self.put(self.swapped_actor+0x34,self.original_field)
                            self.swapped_actor=None

                    def boundary(self, uc, address, size, unused):
                        state=CONSUMING if mutation=='field_swap' else PENDING
                        if self.changed or self.get(STATE_VA+state) != 1:
                            return
                        self.changed = True
                        actor = self.actor if mutation=='field_swap' else uc.reg_read(UC_X86_REG_ECX)
                        if mutation == 'dead':
                            self.put(actor+0x66, 0, 2)
                        elif mutation == 'owner':
                            self.put(0x58CCC0, 0)
                        elif mutation == 'field':
                            self.put(0x58CCE4, 0)
                        elif mutation == 'field_swap':
                            self.original_field=self.get(actor+0x34)
                            self.swapped_actor=actor
                            self.put(0x58CCE4, OBJ+0x9000)
                            self.put(actor+0x34, OBJ+0x9000)
                        else:
                            self.put(0x533510,1000008)
                            self.put(actor+0x48,1000008)

                result = movement_result('normal', codec_cls=BoundaryCodec)
                self.assertTrue(BoundaryCodec.instances[0].changed)
                self.assertEqual([struct.unpack_from('<I', bytes.fromhex(value))[0]
                                  for value in result['outbound_hex']], [0x231])

    def test_synthetic_last239_comparison_and_call_abi(self):
        """A mid-update 239 cannot hide a distinct final coordinate."""
        codec = ArrivalCodec()
        actor = OBJ
        codec.put(0x58CCA8, 1)
        codec.put(0x58CCC0, actor)
        codec.put(0x58CCE4, OBJ+0x9000)
        codec.put(0x533510, 1000007)
        codec.put(actor+0x34, OBJ+0x9000)
        codec.put(actor+0x48, 1000007)
        codec.put(actor+0x3D0D, 0, 1)
        codec.put(actor+0x66, 60, 2)
        codec.put(actor+4, 4276)
        codec.put(actor+8, 3764)
        codec.put(actor+12, 0)
        codec.put(actor+0x3CB0, 0x7FFFFFFF)
        labels = arrival_code()[1]
        packets = []
        def stub(uc, address, size, unused):
            if address == 0x4844C0:
                uc.reg_write(UC_X86_REG_EFLAGS, 0x246)
                codec.ret(0, 0x731)
            elif address == 0x483F50:
                for offset in (0x3CA0, 0x3E7C, 0x3E80): codec.put(actor+offset, 0)
                codec.put(actor+0xB4, 0, 1)
                uc.reg_write(UC_X86_REG_EFLAGS, 0x286)
                codec.ret(16, 0x732)
            elif address == 0x484AE0:
                codec.put(actor+8, 3768)
                uc.reg_write(UC_X86_REG_EFLAGS, 0x246)
                codec.ret(0, 1)  # EAX=1 alone cannot suppress a different final xyz.
            elif address == 0x447020:
                sp = uc.reg_read(UC_X86_REG_ESP)
                packets.append(tuple(codec.get(sp+offset) for offset in (4,8,12)))
                uc.reg_write(UC_X86_REG_EFLAGS, 0x202)
                codec.ret(12, 0x734)
        for address in (0x4844C0, 0x483F50, 0x484AE0, 0x447020):
            codec.uc.hook_add(UC_HOOK_CODE, stub, begin=address, end=address)
        def run(name, sp, args=()):
            codec.put(sp, STOP)
            for index, value in enumerate(args): codec.put(sp+4+index*4, value)
            codec.uc.reg_write(UC_X86_REG_ESP, sp)
            codec.uc.reg_write(UC_X86_REG_ECX, actor if name != 'observe_b' else 0x58CC88)
            codec.uc.reg_write(UC_X86_REG_ESI, actor)
            codec.uc.reg_write(UC_X86_REG_EBX, 0x11111111)
            codec.uc.reg_write(UC_X86_REG_EDI, 0x22222222)
            codec.uc.reg_write(UC_X86_REG_EBP, 0x33333333)
            codec.uc.reg_write(UC_X86_REG_EFLAGS, 0x202)
            codec.uc.emu_start(labels[name], STOP, count=20000)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_EIP), STOP)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_ESP), sp+4+4*len(args))
            self.assertEqual([codec.uc.reg_read(r) for r in
                              (UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)],
                             [0x11111111, actor, 0x22222222, 0x33333333])
            return (codec.uc.reg_read(UC_X86_REG_EAX),
                    codec.uc.reg_read(UC_X86_REG_EFLAGS) & 0x2C6)
        stage_sp = STACK+0xF0000
        self.assertEqual(run('stage', stage_sp), (0x731, 0x246))
        self.assertEqual((codec.get(STATE_VA+PHASE), codec.get(STATE_VA+ACTOR),
                          codec.get(STATE_VA+ANCHOR)), (1, actor, stage_sp+4))
        for offset, value in ((0x3CA0,1),(0x3E7C,1),(0x3E80,1)):
            codec.put(actor+offset, value)
        codec.put(actor+0xB4,1,1)
        self.assertEqual(run('marker', stage_sp-0x4C, (4272,3760,0,0)), (0x732, 0x286))
        self.assertEqual(codec.get(STATE_VA+PENDING), 1)
        self.assertEqual(run('observe_a', stage_sp-0x40, (4276,3760,0)), (0x734,0x202))
        self.assertEqual(run('observe_b', stage_sp-0x30, (4276,3764,0)), (0x734,0x202))
        self.assertEqual(codec.get(STATE_VA+LAST_VALID), 1)
        self.assertEqual(run('consumer', stage_sp), (1,0x246))
        self.assertEqual(packets, [(4276,3760,0),(4276,3764,0),(4276,3768,0)])
        self.assertEqual(codec.get(STATE_VA+PHASE), 0)
        self.assertEqual(codec.get(STATE_VA+RETURN_DEPTH), 0)

    def test_nested_stage_invalidates_outer_scope(self):
        codec = ArrivalCodec()
        actor = OBJ
        codec.put(0x58CCA8,1);codec.put(0x58CCC0,actor);codec.put(0x58CCE4,OBJ+0x9000)
        codec.put(0x533510,1000007);codec.put(actor+0x34,OBJ+0x9000)
        codec.put(actor+0x48,1000007);codec.put(actor+0x3D0D,0,1)
        def original(uc,address,size,unused): codec.ret(0,1)
        codec.uc.hook_add(UC_HOOK_CODE, original, begin=0x4844C0,end=0x4844C0)
        stage = arrival_code()[1]['stage']
        for sp in (STACK+0xF0000,STACK+0xEFF00):
            codec.put(sp,STOP)
            codec.uc.reg_write(UC_X86_REG_ESP,sp)
            codec.uc.reg_write(UC_X86_REG_ECX,actor)
            codec.uc.emu_start(stage,STOP,count=10000)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_EIP),STOP)
        self.assertEqual(codec.get(STATE_VA+PHASE),2)
        self.assertEqual(codec.get(STATE_VA+PENDING),0)

    def test_unwound_return_frame_is_discarded_before_next_sender(self):
        codec=ArrivalCodec()
        sent=[]
        def sender(uc,address,size,unused):
            sent.append(1)
            codec.ret(12,0x77)
        codec.uc.hook_add(UC_HOOK_CODE,sender,begin=0x447020,end=0x447020)
        sp=STACK+0xF0000
        codec.put(STATE_VA+RETURN_DEPTH,1)
        codec.put(STATE_VA+RETURN_SP,sp-0x100)
        codec.put(STATE_VA+PHASE,1)
        codec.put(STATE_VA+PENDING,1)
        codec.put(sp,STOP)
        for index,value in enumerate((4,5,6)):codec.put(sp+4+4*index,value)
        codec.uc.reg_write(UC_X86_REG_ESP,sp)
        codec.uc.reg_write(UC_X86_REG_ESI,OBJ)
        codec.uc.emu_start(arrival_code()[1]['observe_a'],STOP,count=10000)
        self.assertEqual(sent,[1])
        self.assertEqual(codec.uc.reg_read(UC_X86_REG_EAX),0x77)
        self.assertEqual(codec.uc.reg_read(UC_X86_REG_ESP),sp+16)
        self.assertEqual((codec.get(STATE_VA+PHASE),codec.get(STATE_VA+PENDING),
                          codec.get(STATE_VA+RETURN_DEPTH)),(0,0,0))

    def test_return_stack_capacity_tail_calls_original_sender(self):
        codec=ArrivalCodec()
        sent=[]
        def sender(uc,address,size,unused):
            sent.append(1)
            uc.reg_write(UC_X86_REG_EFLAGS,0x246)
            codec.ret(12,0x88)
        codec.uc.hook_add(UC_HOOK_CODE,sender,begin=0x447020,end=0x447020)
        sp=STACK+0xF0000
        codec.put(STATE_VA+RETURN_DEPTH,RETURN_CAP)
        codec.put(STATE_VA+RETURN_SP+4*(RETURN_CAP-1),sp+0x100)
        codec.put(STATE_VA+PHASE,1);codec.put(STATE_VA+PENDING,1)
        codec.put(sp,STOP)
        for index,value in enumerate((4,5,6)):codec.put(sp+4+4*index,value)
        codec.uc.reg_write(UC_X86_REG_ESP,sp)
        codec.uc.reg_write(UC_X86_REG_ESI,OBJ)
        codec.uc.emu_start(arrival_code()[1]['observe_a'],STOP,count=10000)
        self.assertEqual(sent,[1])
        self.assertEqual(codec.uc.reg_read(UC_X86_REG_EAX),0x88)
        self.assertEqual(codec.uc.reg_read(UC_X86_REG_EFLAGS)&0x2C6,0x246)
        self.assertEqual(codec.uc.reg_read(UC_X86_REG_ESP),sp+16)
        self.assertEqual((codec.get(STATE_VA+PHASE),codec.get(STATE_VA+PENDING),
                          codec.get(STATE_VA+RETURN_DEPTH)),(0,0,RETURN_CAP))

    def test_partial_unwind_preserves_outer_ret0_ret16_and_inner_ret12(self):
        runtime=(ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        verify_arrival_patch(runtime,require_fingerprint=True)
        image=pefile.PE(data=runtime).get_memory_mapped_image()
        labels=arrival_code()[1]
        def run(kind,unwind,wrapped,next_observer):
            uc=Uc(UC_ARCH_X86,UC_MODE_32)
            uc.mem_map(IMAGE_BASE,(len(image)+0xFFF)&~0xFFF)
            uc.mem_write(IMAGE_BASE,image)
            uc.mem_map(STACK,0x100000)
            uc.mem_map(STOP,0x1000)
            original=0x484AE0 if kind=='consumer' else 0x483F50
            cleanup=0 if kind=='consumer' else 16
            body=bytearray.fromhex('83 ec 40')
            continuations=[]
            for name in (('observe_a','observe_b') if next_observer else ('observe_a',)):
                body.extend(bytes.fromhex('6a 00 6a 05 6a 04'))
                site=original+len(body)
                target=labels[name] if wrapped else 0x447020
                body.extend(b'\xe8'+struct.pack('<i',target-site-5))
                continuations.append(site+5)
            body.extend(bytes.fromhex('83 c4 40 b8 55 00 00 00 f9'))
            body.extend(b'\xc3' if cleanup==0 else b'\xc2\x10\x00')
            uc.mem_write(original,bytes(body))
            get=lambda at:struct.unpack('<I',uc.mem_read(at,4))[0]
            put=lambda at,value:uc.mem_write(at,struct.pack('<I',value&0xFFFFFFFF))
            senders=[]
            def sender_hook(uc,address,size,unused):
                if address!=0x447020:return
                sp=uc.reg_read(UC_X86_REG_ESP)
                senders.append((sp,get(STATE_VA+RETURN_DEPTH)))
                target=(continuations[0] if unwind and len(senders)==1
                        else get(sp))
                uc.reg_write(UC_X86_REG_EAX,0x77)
                uc.reg_write(UC_X86_REG_ESP,sp+16)  # sender ret12
                uc.reg_write(UC_X86_REG_EIP,target)
            uc.hook_add(UC_HOOK_CODE,sender_hook)
            sp=STACK+0xF0000
            put(sp,STOP)
            for index in range(cleanup//4):put(sp+4+4*index,index+1)
            for reg,value in ((UC_X86_REG_EBX,0x11111111),(UC_X86_REG_ESI,0x22222222),
                              (UC_X86_REG_EDI,0x33333333),(UC_X86_REG_EBP,0x44444444)):
                uc.reg_write(reg,value)
            uc.reg_write(UC_X86_REG_ESP,sp)
            try:
                uc.emu_start(labels[kind] if wrapped else original,STOP,count=10000)
            except UcError as exc:
                self.fail(f'{kind=} {unwind=} {next_observer=}: {exc}')
            self.assertEqual(uc.reg_read(UC_X86_REG_EIP),STOP)
            self.assertEqual(uc.reg_read(UC_X86_REG_ESP),sp+4+cleanup)
            self.assertEqual(uc.reg_read(UC_X86_REG_EAX),0x55)
            self.assertEqual(get(STATE_VA+RETURN_DEPTH),0)
            self.assertEqual(len(senders),2 if next_observer else 1)
            self.assertEqual([uc.reg_read(r) for r in
                              (UC_X86_REG_EBX,UC_X86_REG_ESI,UC_X86_REG_EDI,UC_X86_REG_EBP)],
                             [0x11111111,0x22222222,0x33333333,0x44444444])
            return uc.reg_read(UC_X86_REG_EFLAGS)
        for kind in ('consumer','marker'):
            for next_observer in (False,True):
                with self.subTest(kind=kind,next_observer=next_observer):
                    baseline=run(kind,True,False,next_observer)
                    self.assertEqual(run(kind,False,True,next_observer),baseline)
                    self.assertEqual(run(kind,True,True,next_observer),baseline)

    def test_remote_npc_and_invalid_owner_keep_original_action(self):
        codec = ArrivalCodec()
        actor = OBJ
        remote = OBJ+0x4000
        calls = []
        def original(uc,address,size,unused):
            calls.append(uc.reg_read(UC_X86_REG_ECX))
            codec.ret(0,0x555)
        codec.uc.hook_add(UC_HOOK_CODE, original, begin=0x4844C0,end=0x4844C0)
        codec.put(actor+0x34,OBJ+0x9000)
        codec.put(actor+0x48,1000007)
        codec.put(actor+0x3D0D,0,1)
        codec.put(0x58CCA8,1)
        codec.put(0x58CCE4,OBJ+0x9000)
        codec.put(0x533510,1000007)
        codec.put(0x58CCC0,actor)
        stage = arrival_code()[1]['stage']
        def run(target):
            sp=STACK+0xF0000
            codec.put(sp,STOP)
            codec.uc.reg_write(UC_X86_REG_ESP,sp)
            codec.uc.reg_write(UC_X86_REG_ECX,target)
            codec.uc.emu_start(stage,STOP,count=10000)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_EIP),STOP)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_EAX),0x555)
            self.assertEqual(codec.uc.reg_read(UC_X86_REG_ESP),sp+4)
        invalid = (
            lambda: codec.put(0x58CCC0,0),
            lambda: codec.put(0x533510,0),
            lambda: codec.put(0x58CCE4,0),
            lambda: codec.put(actor+0x3D0D,1,1),
        )
        for modify in invalid:
            codec.put(STATE_VA+PHASE,0)
            codec.put(0x58CCC0,actor);codec.put(0x533510,1000007)
            codec.put(0x58CCE4,OBJ+0x9000);codec.put(actor+0x3D0D,0,1)
            modify()
            run(actor)
            self.assertEqual(codec.get(STATE_VA+PHASE),0)
        codec.put(0x58CCC0,actor);codec.put(0x533510,1000007)
        codec.put(0x58CCE4,OBJ+0x9000);codec.put(actor+0x3D0D,0,1)
        run(actor)
        self.assertEqual(codec.get(STATE_VA+PHASE),1)
        self.assertEqual(codec.get(STATE_VA+ACTOR),actor)
        run(remote)  # a remote actor in between must not take local scope
        self.assertEqual(codec.get(STATE_VA+PHASE),1)
        self.assertEqual(codec.get(STATE_VA+ACTOR),actor)
        self.assertEqual(calls,[actor]*5+[remote])

    def test_native_arrival_wire_persists_over_loopback_and_reconnect(self):
        result = movement_result('normal')
        packets = [bytes.fromhex(value) for value in result['outbound_hex']]
        self.assertEqual([struct.unpack_from('<I', value)[0] for value in packets],
                         [0x231, 0x239])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'arrival.sqlite3'
            store = CharacterStore(path)
            store.create(0, 'ArrivalTCP', APPEARANCE)
            logs = []
            server = create_server(port=0, logger=logs.append, save_path=path,
                                   native_dialogue=True)
            sock = None
            try:
                sock = socket.create_connection(server.server_address, timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                receive_wire(sock); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xFFFF)))
                sock.sendall(frame(b'#',packets[0]) +
                             frame(b'#',struct.pack('<I',0x320)+cstring('!where')))
                reply = receive_wire(sock)
                self.assertEqual(reply[19], 0x3C)  # no owner event7/14 echo
                after_action = server.store.get(0)
                self.assertEqual((after_action['x'],after_action['y']), (4208,3696))
                sock.sendall(frame(b'#',packets[1]) + frame(b'#',packets[1]) +
                             frame(b'#',struct.pack('<I',0x320)+cstring('!where')))
                reply = receive_wire(sock)
                self.assertEqual(reply[19], 0x3C)
                self.assertIn(b'K07 (4276, 3764, 0)', reply)
                saved = server.store.get(0)
                self.assertEqual((saved['x'],saved['y'],saved['z']), (4276,3764,0))
                self.assertEqual(saved['revision'], after_action['revision']+1)
                self.assertEqual((saved['gold'],saved['hp'],saved['mp'],saved['experience']),
                                 tuple(after_action[key] for key in
                                       ('gold','hp','mp','experience')))
            finally:
                if sock is not None: sock.close()
                server.shutdown(); server.server_close()
            server = create_server(port=0, logger=logs.append, save_path=path,
                                   native_dialogue=True)
            sock = None
            try:
                sock = socket.create_connection(server.server_address, timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                entry = receive_wire(sock)
                self.assertIn(serialize_player(saved), entry)
            finally:
                if sock is not None: sock.close()
                server.shutdown(); server.server_close()

    def test_partial_arrival_disconnect_keeps_last_committed_position(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'partial-arrival.sqlite3'
            store=CharacterStore(path)
            store.create(0,'PartialArrival',APPEARANCE)
            server=create_server(port=0,logger=lambda _message:None,save_path=path,
                                 native_dialogue=True)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                receive_wire(sock);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xFFFF)))
                sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!where')))
                receive_wire(sock)
                before=server.store.get(0)
                wire=frame(b'#',struct.pack('<Iiii',0x239,4276,3764,0))
                sock.sendall(wire[:-1])
            finally:
                if sock is not None: sock.close()
                server.shutdown();server.server_close()
            saved=CharacterStore(path).get(0)
            self.assertEqual({key:value for key,value in saved.items() if key!='revision'},
                             {key:value for key,value in before.items() if key!='revision'})
            self.assertEqual((saved['x'],saved['y'],saved['z']),(4208,3696,0))
            server = create_server(port=0, logger=lambda _message:None, save_path=path,
                                   native_dialogue=True)
            sock = None
            try:
                sock = socket.create_connection(server.server_address, timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                entry = receive_wire(sock)
                self.assertIn(serialize_player(saved), entry)
            finally:
                if sock is not None: sock.close()
                server.shutdown(); server.server_close()


if __name__ == '__main__':
    unittest.main()
