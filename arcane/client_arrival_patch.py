"""Exact-byte normal-arrival bridge for the audited local x86 client.

The original action, cleanup, collision and position sender remain in control.
The bridge owns two PE sections: executable wrappers and private writable state.
It operates only on a runtime copy after the input and dialog patches.
"""

import hashlib
import struct

from arcane.client_dialog_patch import GUARDED_SHA256


IMAGE_BASE = 0x400000
CODE_RVA = 0x1A4000
STATE_RVA = 0x1A5000
CODE_VA = IMAGE_BASE + CODE_RVA
STATE_VA = IMAGE_BASE + STATE_RVA
CODE_RAW = 0x169000
STATE_RAW = 0x16A000
SECTION_SIZE = 0x1000
SECTION_HEADER = 0x290
ARRIVAL_SHA256 = '2efacfb5a968bb7b56f75641c9c0f8a8c8f6461f8ad2a5291fc823ada06e8add'

PHASE = 0x00       # 0 idle, 1 active, 2 invalidated by nesting
PENDING = 0x04
ACTOR = 0x08
OWNER_ID = 0x0C
FIELD = 0x10
ANCHOR = 0x14
GEN = 0x18
MARKER_GEN = 0x1C
PENDING_GEN = 0x20
CONSUMING = 0x24
CONSUME_GEN = 0x28
LAST_VALID = 0x2C
LAST_GEN = 0x30
LAST_X = 0x34
LAST_Y = 0x38
LAST_Z = 0x3C
RETURN_DEPTH = 0x40
RETURN_BASE = 0x100
RETURN_X = 0x3D0
RETURN_Y = 0x6A0
RETURN_Z = 0x970
RETURN_SP = 0xC40
RETURN_CAP = 180
STATE_VSIZE = 0xF10

SITES = (
    (0x484B21, bytes.fromhex('e89af9ffff'), 'stage'),
    (0x47F79D, bytes.fromhex('e8ae470000'), 'marker'),
    (0x484B68, bytes.fromhex('e873ffffff'), 'consumer'),
    (0x47B2FB, bytes.fromhex('e820bdfcff'), 'observe_a'),
    (0x47EBA5, bytes.fromhex('e87684fcff'), 'observe_b'),
)


def _u32(value):
    return struct.pack('<I', value)


class X86:
    def __init__(self, base):
        self.base = base
        self.data = bytearray()
        self.labels = {}
        self.fixups = []
        self.absolute_fixups = []

    def emit(self, value):
        self.data.extend(bytes.fromhex(value))

    def word(self, value):
        self.data.extend(_u32(value))

    def label(self, name):
        if name in self.labels:
            raise ValueError(f'duplicate x86 label: {name}')
        self.labels[name] = self.base + len(self.data)

    def branch(self, opcode, destination):
        self.emit(opcode)
        self.fixups.append((len(self.data), destination))
        self.data.extend(bytes(4))

    def address(self, destination):
        self.absolute_fixups.append((len(self.data), destination))
        self.data.extend(bytes(4))

    def finish(self):
        for offset, destination in self.fixups:
            target = self.labels[destination] if isinstance(destination, str) else destination
            displacement = target - (self.base + offset + 4)
            struct.pack_into('<i', self.data, offset, displacement)
        for offset, destination in self.absolute_fixups:
            target = self.labels[destination] if isinstance(destination, str) else destination
            struct.pack_into('<I', self.data, offset, target)
        return bytes(self.data)


def _abs(a, opcode, address):
    a.emit(opcode)
    a.word(address)


def _state(a, opcode, offset):
    _abs(a, opcode, STATE_VA + offset)


def _set(a, offset, value):
    _state(a, 'c7 05', offset)
    a.word(value)


def _cmp(a, offset, value):
    _state(a, '83 3d', offset)
    a.emit(f'{value:02x}')


def _clear_scope(a):
    for offset in (PHASE, PENDING, MARKER_GEN, CONSUMING, LAST_VALID):
        _set(a, offset, 0)


def _same_scope_owner(a, reject):
    """Reject actor reuse after a local ID or field transition."""
    _abs(a, 'a1', 0x533510)
    _state(a, '39 05', OWNER_ID)
    a.branch('0f 85', reject)
    _abs(a, 'a1', 0x58CCE4)
    _state(a, '39 05', FIELD)
    a.branch('0f 85', reject)


def _handoff(a, post, original, overflow, capture_xyz=False):
    """Enter the original call with its exact incoming ESP and arguments.

    A private bounded return stack keeps the original caller address while
    the original ret/ret12/ret16 returns to a wrapper postlude. No call frame
    is added to the original routine. On pathological depth overflow, drop
    notification state and tail-call the original routine directly.
    """
    _state(a, '8b 15', RETURN_DEPTH)
    a.label(post + '_prune_loop')
    a.emit('85 d2'); a.branch('0f 84', post + '_prune_done')
    a.emit('8b c2 48')
    a.emit('8b 04 85'); a.word(STATE_VA+RETURN_SP)
    a.emit('8d 4c 24 24 39 c1')  # current wrapper SP below live parent
    a.branch('0f 82', post + '_prune_done')
    a.emit('4a')  # discard only the unwound child
    a.branch('e9', post + '_prune_loop')
    a.label(post + '_prune_done')
    _state(a, '3b 15', RETURN_DEPTH)  # cmp edx,[depth]
    a.branch('0f 84', post + '_depth_ready')
    _clear_scope(a)
    _state(a, '89 15', RETURN_DEPTH)
    a.label(post + '_depth_ready')
    a.emit('81 fa'); a.word(RETURN_CAP)
    a.branch('0f 83', overflow)
    a.emit('8b 44 24 24')  # saved caller return address
    a.emit('89 04 95'); a.word(STATE_VA+RETURN_BASE)
    a.emit('8d 44 24 24')
    a.emit('89 04 95'); a.word(STATE_VA+RETURN_SP)
    if capture_xyz:
        for stack_offset, state_offset in ((0x28,RETURN_X),(0x2C,RETURN_Y),(0x30,RETURN_Z)):
            a.emit('8b 44 24'); a.emit(f'{stack_offset:02x}')
            a.emit('89 04 95'); a.word(STATE_VA+state_offset)
    a.emit('42')
    _state(a, '89 15', RETURN_DEPTH)
    a.emit('c7 44 24 24'); a.address(post)
    a.emit('61 9d')
    a.branch('e9', original)


def _select_return_frame(a, name, original_sp_offset):
    """Find this postlude's frame and discard only unwound child frames."""
    a.emit('8d 4c 24'); a.emit(f'{original_sp_offset:02x}')
    _state(a, '8b 15', RETURN_DEPTH)
    a.label(name + '_find_frame')
    a.emit('85 d2'); a.branch('0f 84', name + '_missing_frame')
    a.emit('4a')
    a.emit('8b 04 95'); a.word(STATE_VA+RETURN_SP)
    a.emit('39 c8')  # cmp eax,ecx
    a.branch('0f 84', name + '_found_frame')
    a.branch('0f 82', name + '_find_frame')  # stale inner frame
    a.label(name + '_missing_frame')
    _clear_scope(a)
    a.emit('0f 0b')  # impossible without a corrupted return stack
    a.label(name + '_found_frame')
    _state(a, 'a1', RETURN_DEPTH)
    a.emit('8d 5a 01 39 d8')  # ebx=selected index+1; cmp eax,ebx
    a.branch('0f 84', name + '_frame_ready')
    _clear_scope(a)
    a.label(name + '_frame_ready')
    _state(a, '89 1d', RETURN_DEPTH)
    a.emit('89 54 24 0c')  # selected index in pushad's ignored ESP slot


def _finish_return(a):
    """Restore original output registers/flags and jump with original ESP."""
    a.emit('8b 54 24 0c')
    _state(a, '89 15', RETURN_DEPTH)
    a.emit('8b 04 95'); a.word(STATE_VA+RETURN_BASE)
    a.emit('89 44 24 0c')  # pushad's ignored saved-ESP slot
    a.emit('61 9d')
    a.emit('52 8b 54 24 ec 87 14 24 c3')  # xchg saves EDX; ret restores ESP


def arrival_code():
    """Build the five wrappers and owner predicate in one RX section."""
    a = X86(CODE_VA)

    a.label('stage')
    a.emit('9c 60 8b 74 24 18')  # pushfd/pushad; esi=entry ecx
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'stage_done')
    _cmp(a, PHASE, 0); a.branch('0f 84', 'stage_reset')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'stage_reset')
    a.emit('8d 54 24 28')  # enclosing callsite ESP
    _state(a, '39 15', ANCHOR); a.branch('0f 84', 'stage_reset')
    _set(a, PHASE, 2)
    for offset in (PENDING, MARKER_GEN, CONSUMING, LAST_VALID):
        _set(a, offset, 0)
    a.branch('e9', 'stage_done')
    a.label('stage_reset')
    _set(a, PHASE, 1)
    _state(a, '89 35', ACTOR)       # actor=esi
    _abs(a, '8b 15', 0x533510)    # edx=local wire ID
    _state(a, '89 15', OWNER_ID)
    _abs(a, '8b 15', 0x58CCE4)    # edx=current field
    _state(a, '89 15', FIELD)
    a.emit('8d 54 24 28')
    _state(a, '89 15', ANCHOR)
    _state(a, 'a1', GEN)
    a.emit('40'); a.branch('0f 85', 'stage_gen_ok')  # inc eax, skip zero
    a.emit('40')
    a.label('stage_gen_ok')
    _state(a, 'a3', GEN)
    for offset in (PENDING, MARKER_GEN, CONSUMING, LAST_VALID):
        _set(a, offset, 0)
    a.label('stage_done')
    a.emit('61 9d')
    a.branch('e9', 0x4844C0)    # tail call preserves original return ABI

    a.label('marker')
    a.emit('9c 60 8b 74 24 18')
    _cmp(a, PHASE, 1); a.branch('0f 85', 'marker_pre_done')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'marker_pre_done')
    a.emit('8d 54 24 74')  # fixed 0x484b00 -> 0x47f79d stack anchor
    _state(a, '39 15', ANCHOR); a.branch('0f 85', 'marker_pre_done')
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'marker_pre_done')
    _same_scope_owner(a, 'marker_pre_done')
    a.emit('8b 86 7c 3e 00 00 85 c0')  # path count > 0
    a.branch('0f 84', 'marker_pre_done')
    a.emit('39 86 80 3e 00 00')  # path index >= count
    a.branch('0f 82', 'marker_pre_done')
    a.emit('83 be a0 3c 00 00 01')  # exactly one queued action
    a.branch('0f 85', 'marker_pre_done')
    a.emit('80 be b4 00 00 00 01')  # moving before cleanup
    a.branch('0f 85', 'marker_pre_done')
    a.emit('81 be b0 3c 00 00 ff ff ff 7f')  # plain action9
    a.branch('0f 85', 'marker_pre_done')
    a.emit('66 83 7e 66 00')  # alive
    a.branch('0f 84', 'marker_pre_done')
    _state(a, 'a1', GEN)
    _state(a, 'a3', MARKER_GEN)
    a.label('marker_pre_done')
    _handoff(a, 'marker_post', 0x483F50, 'marker_overflow')
    a.label('marker_overflow')
    _clear_scope(a)
    a.emit('61 9d')
    a.branch('e9', 0x483F50)
    a.label('marker_post')
    a.emit('9c 60')
    _select_return_frame(a, 'marker_post', 0x10)  # ret16: SP0=P-20
    a.emit('8b 74 24 04')  # esi=callee-saved original esi
    _cmp(a, PHASE, 1); a.branch('0f 85', 'marker_post_done')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'marker_post_done')
    a.emit('8d 54 24 60')  # ret16 consumed original 16-byte args
    _state(a, '39 15', ANCHOR); a.branch('0f 85', 'marker_post_done')
    _state(a, 'a1', GEN)
    _state(a, '39 05', MARKER_GEN); a.branch('0f 85', 'marker_post_done')
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'marker_post_done')
    _same_scope_owner(a, 'marker_post_done')
    for offset in (0x3CA0, 0x3E7C, 0x3E80):
        a.emit('83 be'); a.word(offset); a.emit('00')
        a.branch('0f 85', 'marker_post_done')
    a.emit('80 be b4 00 00 00 00')
    a.branch('0f 85', 'marker_post_done')
    a.emit('66 83 7e 66 00')
    a.branch('0f 84', 'marker_post_done')
    _set(a, PENDING, 1)
    _state(a, 'a1', GEN)
    _state(a, 'a3', PENDING_GEN)
    a.label('marker_post_done')
    _set(a, MARKER_GEN, 0)
    _finish_return(a)

    a.label('consumer')
    a.emit('9c 60 8b 74 24 18')
    _cmp(a, PHASE, 1); a.branch('0f 85', 'consumer_pre_done')
    _cmp(a, PENDING, 1); a.branch('0f 85', 'consumer_pre_done')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'consumer_pre_done')
    a.emit('8d 54 24 28')
    _state(a, '39 15', ANCHOR); a.branch('0f 85', 'consumer_pre_done')
    _state(a, 'a1', GEN)
    _state(a, '39 05', PENDING_GEN); a.branch('0f 85', 'consumer_pre_done')
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'consumer_pre_done')
    _same_scope_owner(a, 'consumer_pre_done')
    _set(a, PENDING, 0)  # one-shot before original collision/239 sender
    _set(a, CONSUMING, 1)
    _state(a, 'a1', GEN)
    _state(a, 'a3', CONSUME_GEN)
    a.label('consumer_pre_done')
    _handoff(a, 'consumer_post', 0x484AE0, 'consumer_overflow')
    a.label('consumer_overflow')
    _clear_scope(a)
    a.emit('61 9d')
    a.branch('e9', 0x484AE0)
    a.label('consumer_post')
    a.emit('9c 60')
    _select_return_frame(a, 'consumer_post', 0x20)  # ret0: SP0=P-4
    a.emit('8b 74 24 04')
    _cmp(a, PHASE, 1); a.branch('0f 85', 'consumer_clear')
    _cmp(a, CONSUMING, 1); a.branch('0f 85', 'consumer_clear')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'consumer_clear')
    a.emit('8d 54 24 24')  # ret consumed original return address
    _state(a, '39 15', ANCHOR); a.branch('0f 85', 'consumer_clear')
    _state(a, 'a1', GEN)
    _state(a, '39 05', CONSUME_GEN); a.branch('0f 85', 'consumer_clear')
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'consumer_clear')
    _same_scope_owner(a, 'consumer_clear')
    for offset in (0x3CA0, 0x3E7C, 0x3E80):
        a.emit('83 be'); a.word(offset); a.emit('00')
        a.branch('0f 85', 'consumer_clear')
    a.emit('80 be b4 00 00 00 00')
    a.branch('0f 85', 'consumer_clear')
    a.emit('66 83 7e 66 00')
    a.branch('0f 84', 'consumer_clear')
    _cmp(a, LAST_VALID, 1); a.branch('0f 85', 'consumer_send')
    _state(a, 'a1', GEN)
    _state(a, '39 05', LAST_GEN); a.branch('0f 85', 'consumer_send')
    for actor_offset, state_offset in ((4, LAST_X), (8, LAST_Y), (12, LAST_Z)):
        a.emit('8b 86'); a.word(actor_offset)
        _state(a, '39 05', state_offset)
        a.branch('0f 85', 'consumer_send')
    a.branch('e9', 'consumer_clear')
    a.label('consumer_send')
    _clear_scope(a)  # sender reentry cannot reuse this arrival
    a.emit('ff 76 0c ff 76 08 ff 76 04 b9 88 cc 58 00')
    a.branch('e8', 0x447020)
    a.branch('e9', 'consumer_done')
    a.label('consumer_clear')
    _clear_scope(a)
    a.label('consumer_done')
    _finish_return(a)

    # Both observed original calls have the same ret12 signature. A record is
    # scoped to the current owner and to a stack frame below its update anchor.
    for name in ('observe_a', 'observe_b'):
        a.label(name)
        a.emit('9c 60')
        _handoff(a, name + '_post', 0x447020, name + '_overflow', capture_xyz=True)
        a.label(name + '_overflow')
        _clear_scope(a)
        a.emit('61 9d')
        a.branch('e9', 0x447020)
        a.label(name + '_post')
        a.emit('9c 60')
        _select_return_frame(a, name + '_post', 0x14)  # ret12: SP0=P-16
        a.emit('8b 74 24 04')
        _cmp(a, PHASE, 1); a.branch('0f 85', name + '_done')
        _state(a, '39 35', ACTOR); a.branch('0f 85', name + '_done')
        a.branch('e8', 'owner')
        a.emit('85 c0'); a.branch('0f 84', name + '_done')
        _same_scope_owner(a, name + '_done')
        _state(a, '8b 15', ANCHOR)
        a.emit('8d 44 24 14 39 d0')  # original sender ESP below anchor
        a.branch('0f 83', name + '_done')
        a.emit('29 c2 81 fa 00 04 00 00')  # bound nested stack distance
        a.branch('0f 87', name + '_done')
        a.emit('8b 54 24 0c')  # selected frame, not a stale child
        for return_offset, state_offset in ((RETURN_X, LAST_X), (RETURN_Y, LAST_Y),
                                            (RETURN_Z, LAST_Z)):
            a.emit('8b 04 95'); a.word(STATE_VA+return_offset)
            _state(a, 'a3', state_offset)
        _state(a, 'a1', GEN)
        _state(a, 'a3', LAST_GEN)
        _set(a, LAST_VALID, 1)
        a.label(name + '_done')
        _finish_return(a)

    a.label('owner')
    _abs(a, 'a1', 0x58CCA8)  # online mode
    a.emit('83 f8 01'); a.branch('0f 85', 'owner_no')
    a.emit('85 f6'); a.branch('0f 84', 'owner_no')
    _abs(a, '39 35', 0x58CCC0)  # current local actor, before dereference
    a.branch('0f 85', 'owner_no')
    _abs(a, '8b 15', 0x58CCE4)
    a.emit('85 d2'); a.branch('0f 84', 'owner_no')
    a.emit('39 56 34'); a.branch('0f 85', 'owner_no')
    _abs(a, '8b 15', 0x533510)
    a.emit('85 d2'); a.branch('0f 84', 'owner_no')
    a.emit('81 fa ff ff ff 7f'); a.branch('0f 84', 'owner_no')
    a.emit('83 fa ff'); a.branch('0f 84', 'owner_no')
    a.emit('39 56 48'); a.branch('0f 85', 'owner_no')
    a.emit('80 be 0d 3d 00 00 00'); a.branch('0f 85', 'owner_no')
    a.emit('b8 01 00 00 00 c3')
    a.label('owner_no')
    a.emit('31 c0 c3')
    return a.finish(), {name: address for name, address in a.labels.items()
                        if name in {'stage', 'marker', 'consumer', 'observe_a', 'observe_b'}}


def _call(site, destination):
    return b'\xe8' + struct.pack('<i', destination - (site + 5))


def _pe_header(data):
    if len(data) != CODE_RAW or data[:2] != b'MZ':
        raise ValueError('Unexpected guarded runtime length or DOS signature')
    pe = struct.unpack_from('<I', data, 0x3C)[0]
    if data[pe:pe+4] != b'PE\0\0' or struct.unpack_from('<H', data, pe+6)[0] != 4:
        raise ValueError('Unexpected PE signature or section count')
    optional = pe + 24
    size_optional = struct.unpack_from('<H', data, pe+20)[0]
    if (struct.unpack_from('<H', data, optional)[0] != 0x10B or
            struct.unpack_from('<I', data, optional+28)[0] != IMAGE_BASE or
            struct.unpack_from('<II', data, optional+32) != (0x1000, 0x1000) or
            struct.unpack_from('<I', data, optional+56)[0] != CODE_RVA or
            struct.unpack_from('<I', data, optional+60)[0] != 0x1000):
        raise ValueError('Unexpected guarded PE geometry')
    header = optional + size_optional
    if header+4*40 != SECTION_HEADER or data[SECTION_HEADER:SECTION_HEADER+80] != bytes(80):
        raise ValueError('No audited space for arrival section headers')
    last = header + 3*40
    if (data[last:last+8] != b'.rsrc\0\0\0' or
            struct.unpack_from('<IIII', data, last+8) != (0x96B8, 0x19A000, 0xA000, 0x15F000)):
        raise ValueError('Unexpected last PE section')
    if struct.unpack_from('<II', data, optional+96+5*8) != (0, 0):
        raise ValueError('Relocations unexpectedly present')
    return pe, optional


def _section(name, virtual_size, rva, raw):
    return struct.pack('<8sIIIIIIHHI', name, virtual_size, rva, SECTION_SIZE,
                       raw, 0, 0, 0, 0,
                       0x60000020 if name == b'.arrc\0\0\0' else 0xC0000040)


def apply_arrival_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != GUARDED_SHA256:
        raise ValueError('Arrival patch requires exact Batch09 guarded runtime')
    pe, optional = _pe_header(data)
    code, labels = arrival_code()
    if len(code) > SECTION_SIZE or len(code) == 0:
        raise ValueError('Arrival wrapper section overflow')
    for site, old, _ in SITES:
        offset = site - IMAGE_BASE
        if data[offset:offset+5] != old:
            raise ValueError(f'Arrival callsite mismatch at {site:#x}')
    data.extend(bytes(2*SECTION_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Five arrival wrappers and owner predicate in private RX section')
    patch(SECTION_HEADER, bytes(40), _section(b'.arrc\0\0\0', len(code), CODE_RVA, CODE_RAW),
          'Add arrival executable section')
    patch(SECTION_HEADER+40, bytes(40), _section(b'.arrd\0\0\0', STATE_VSIZE, STATE_RVA, STATE_RAW),
          'Add arrival writable state section')
    patch(pe+6, struct.pack('<H', 4), struct.pack('<H', 6), 'Register two arrival sections')
    patch(optional+4, data[optional+4:optional+8],
          _u32(struct.unpack_from('<I', data, optional+4)[0]+SECTION_SIZE), 'Update PE code size')
    patch(optional+8, data[optional+8:optional+12],
          _u32(struct.unpack_from('<I', data, optional+8)[0]+SECTION_SIZE), 'Update PE initialized data size')
    patch(optional+56, _u32(CODE_RVA), _u32(STATE_RVA+SECTION_SIZE), 'Map arrival sections in PE image')
    for site, old, name in SITES:
        offset = site-IMAGE_BASE
        patch(offset, old, _call(site, labels[name]), f'Wrap original {name} call')
    verify_arrival_patch(data)
    return {'code_bytes': len(code), 'code_va': hex(CODE_VA), 'state_va': hex(STATE_VA)}


def verify_arrival_patch(data, require_fingerprint=False):
    from arcane.client_vitals_patch import STATE_RAW as VITALS_RAW, SECTION_SIZE as VITALS_SIZE, verify_vitals_patch
    if len(data) == VITALS_RAW + VITALS_SIZE:
        verify_vitals_patch(data)
        return
    from arcane.client_loot_shop_patch import CODE_RAW as LOOT_RAW, CODE_SIZE as LOOT_SIZE, REGIONAL_SHA256, verify_loot_shop_patch
    if len(data) == LOOT_RAW + LOOT_SIZE:
        verify_loot_shop_patch(data,regional=hashlib.sha256(data).hexdigest()==REGIONAL_SHA256)
        return
    from arcane.client_arrow_patch import STATE_RAW as ARROW_RAW, SECTION_SIZE as ARROW_SIZE, verify_arrow_patch
    if len(data) == ARROW_RAW + ARROW_SIZE:
        verify_arrow_patch(data)
        return
    from arcane.client_projectile_patch import STATE_RAW as PROJECTILE_RAW, SECTION_SIZE as PROJECTILE_SIZE, verify_projectile_patch
    if len(data) == PROJECTILE_RAW + PROJECTILE_SIZE:
        verify_projectile_patch(data)
        return
    from arcane.client_position_patch import STATE_RAW as POSITION_RAW, SECTION_SIZE as POSITION_SIZE, verify_position_patch
    if len(data) == POSITION_RAW + POSITION_SIZE:
        verify_position_patch(data)
        return
    # The MP extension preserves the arrival bridge but adds a PE section.
    # Verify and reconstruct its exact accepted base before checking arrival;
    # accepting only a length or the unchanged wrapper bytes is insufficient.
    from arcane.client_potion_patch import CODE_RAW as POTION_RAW, CODE_SIZE as POTION_SIZE, verify_potion_patch
    if len(data) == POTION_RAW + POTION_SIZE:
        verify_potion_patch(data)
        return
    # Sale extends the exact shop image. Its verifier reconstructs and hashes
    # that base, including every arrival byte; do not relax the PE checks below.
    if len(data)>STATE_RAW+3*SECTION_SIZE:
        from arcane.client_sell_patch import verify_sell_patch
        verify_sell_patch(data)
        return
    code, labels = arrival_code()
    pe = struct.unpack_from('<I', data, 0x3C)[0]
    optional = pe+24
    extended=len(data)>STATE_RAW+SECTION_SIZE
    if (len(data) not in (STATE_RAW+SECTION_SIZE, STATE_RAW+3*SECTION_SIZE) or
            struct.unpack_from('<H', data, pe+6)[0] != (8 if extended else 6) or
            struct.unpack_from('<I', data, optional+56)[0] != STATE_RVA+(3 if extended else 1)*SECTION_SIZE or
            data[SECTION_HEADER:SECTION_HEADER+40] != _section(b'.arrc\0\0\0', len(code), CODE_RVA, CODE_RAW) or
            data[SECTION_HEADER+40:SECTION_HEADER+80] != _section(b'.arrd\0\0\0', STATE_VSIZE, STATE_RVA, STATE_RAW) or
            data[CODE_RAW:CODE_RAW+len(code)] != code or
            data[CODE_RAW+len(code):STATE_RAW] != bytes(SECTION_SIZE-len(code)) or
            data[STATE_RAW:STATE_RAW+SECTION_SIZE] != bytes(SECTION_SIZE)):
        raise ValueError('Arrival section or private state mismatch')
    for site, _, name in SITES:
        if data[site-IMAGE_BASE:site-IMAGE_BASE+5] != _call(site, labels[name]):
            raise ValueError(f'Arrival wrapper call mismatch at {site:#x}')
    if extended:
        from arcane.client_shop_patch import verify_shop_patch
        verify_shop_patch(data,require_fingerprint=require_fingerprint)
    elif require_fingerprint and hashlib.sha256(data).hexdigest() != ARRIVAL_SHA256:
        raise ValueError('Arrival runtime fingerprint mismatch')


def verify_arrival_off(data):
    if hashlib.sha256(data).hexdigest() != GUARDED_SHA256:
        raise ValueError('Arrival OFF requires exact Batch09 guarded runtime')
