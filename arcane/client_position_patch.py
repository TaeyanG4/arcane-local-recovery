"""Actual-position reports after original movement/collision maintenance.

Version 1.1.0. Additive runtime-copy extension over the exact SHOP v3 image.
Original 239 serialization/transport is retained. A successful original send is
observed before its buffer is freed so final arrival/collision is not repeated.
"""
import hashlib
import struct

from arcane import client_potion_patch as base, client_shop_patch as shop
from arcane.client_arrival_patch import IMAGE_BASE, X86

CODE_RVA = base.CODE_RVA + base.CODE_SIZE
STATE_RVA = CODE_RVA + 0x1000
CODE_VA = IMAGE_BASE + CODE_RVA
STATE_VA = IMAGE_BASE + STATE_RVA
CODE_RAW = base.CODE_RAW + base.CODE_SIZE
STATE_RAW = CODE_RAW + 0x1000
SECTION_SIZE = 0x1000
SECTION_HEADER = base.SECTION_HEADER + 40
PRIVATE_SIZE = 0x28
POSITION_SHA256 = 'afcd175108048df525bd51777fcf2d3ef8f4bb7257460111224edfc547d7ff1e'

VALID, ACTOR, OWNER, FIELD, SOCKET, SESSION, X, Y, Z, BUSY = range(0, PRIVATE_SIZE, 4)
SITES = (
    (0x484B6F, bytes.fromhex('e82c000000'), 'report'),
    (0x4470EB, bytes.fromhex('e8c4130900'), 'observe'),
)


def _abs(a, opcode, address):
    a.emit(opcode); a.word(address)


def _state(a, opcode, offset):
    _abs(a, opcode, STATE_VA + offset)


def _set(a, offset, value):
    _state(a, 'c7 05', offset); a.word(value)


def position_code():
    a = X86(CODE_VA)
    a.label('report')
    a.emit('9c 60 8b 74 24 18')  # Preserve all inputs; esi=original ecx actor.
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'report_done')
    _state(a, '83 3d', BUSY); a.emit('00'); a.branch('0f 85', 'report_done')
    _state(a, '83 3d', VALID); a.emit('01'); a.branch('0f 85', 'send')
    _state(a, '39 35', ACTOR); a.branch('0f 85', 'send')
    for address, offset in ((0x533510, OWNER), (0x58CCE4, FIELD),
                            (0x58CC8C, SOCKET), (0x58CC94, SESSION)):
        _abs(a, 'a1', address)
        _state(a, '39 05', offset); a.branch('0f 85', 'send')
    for actor_offset, offset in ((4, X), (8, Y), (12, Z)):
        a.emit('8b 46'); a.emit(f'{actor_offset:02x}')
        _state(a, '39 05', offset); a.branch('0f 85', 'send')
    a.branch('e9', 'report_done')
    a.label('send')
    _set(a, BUSY, 1)
    a.emit('ff 76 0c ff 76 08 ff 76 04 b9 88 cc 58 00')
    a.branch('e8', 0x447020)  # Original writer, archive and socket sender.
    _set(a, BUSY, 0)
    a.label('report_done')
    a.emit('61 9d')
    a.branch('e9', 0x484BA0)  # Exact original call ABI, including flags/ESP.

    a.label('observe')
    a.emit('9c 60')
    # This call is after 447020's original socket send and before buffer free.
    # EAX is the bool returned by432900; EBP is the serialized length.
    a.emit('83 7c 24 1c 01'); a.branch('0f 85', 'observe_done')
    a.emit('83 7c 24 08 10'); a.branch('0f 85', 'observe_done')
    a.emit('81 3c 24 88 cc 58 00'); a.branch('0f 85', 'observe_done')
    a.emit('8b 7c 24 28 85 ff'); a.branch('0f 84', 'observe_done')
    a.emit('81 3f 39 02 00 00'); a.branch('0f 85', 'observe_done')
    _abs(a, '8b 35', 0x58CCC0)
    a.branch('e8', 'owner')
    a.emit('85 c0'); a.branch('0f 84', 'observe_done')
    # Only cache a report for the current live actor's actual coordinates.
    for offset in (4, 8, 12):
        a.emit('8b 47'); a.emit(f'{offset:02x}')
        a.emit('3b 46'); a.emit(f'{offset:02x}')
        a.branch('0f 85', 'observe_done')
    _set(a, VALID, 0)
    _state(a, '89 35', ACTOR)
    for address, offset in ((0x533510, OWNER), (0x58CCE4, FIELD),
                            (0x58CC8C, SOCKET), (0x58CC94, SESSION)):
        _abs(a, 'a1', address); _state(a, 'a3', offset)
    for actor_offset, offset in ((4, X), (8, Y), (12, Z)):
        a.emit('8b 46'); a.emit(f'{actor_offset:02x}'); _state(a, 'a3', offset)
    _set(a, VALID, 1)
    a.label('observe_done')
    a.emit('61 9d')
    a.branch('e9', 0x4D84B4)  # Original cdecl free, original arg/return stack.

    a.label('owner')
    _abs(a, 'a1', 0x58CCA8)
    a.emit('83 f8 01'); a.branch('0f 85', 'no_owner')
    a.emit('85 f6'); a.branch('0f 84', 'no_owner')
    _abs(a, '39 35', 0x58CCC0); a.branch('0f 85', 'no_owner')
    _abs(a, '8b 15', 0x58CCE4)
    a.emit('85 d2'); a.branch('0f 84', 'no_owner')
    a.emit('39 56 34'); a.branch('0f 85', 'no_owner')
    _abs(a, 'a1', 0x533510)
    a.emit('85 c0'); a.branch('0f 84', 'no_owner')
    a.emit('3d ff ff ff 7f'); a.branch('0f 84', 'no_owner')
    a.emit('83 f8 ff'); a.branch('0f 84', 'no_owner')
    a.emit('39 46 48'); a.branch('0f 85', 'no_owner')
    a.emit('80 be 0d 3d 00 00 00'); a.branch('0f 85', 'no_owner')
    a.emit('66 83 7e 66 00'); a.branch('0f 84', 'no_owner')
    for address in (0x58CC8C, 0x58CC94):
        _abs(a, '83 3d', address); a.emit('00'); a.branch('0f 84', 'no_owner')
    for actor_offset, field_offset in ((4, 0x198), (8, 0x19C)):
        a.emit('8b 46'); a.emit(f'{actor_offset:02x}')
        # Unsigned comparison rejects negative coordinates as well.
        a.emit('3b 82'); a.word(field_offset); a.branch('0f 83', 'no_owner')
    a.emit('81 7e 0c ff ff 00 00'); a.branch('0f 87', 'no_owner')
    a.emit('b8 01 00 00 00 c3')
    a.label('no_owner'); a.emit('31 c0 c3')
    return a.finish(), a.labels


def _header(name, size, rva, raw, flags):
    return struct.pack('<8sIIIIIIHHI', name, size, rva, SECTION_SIZE, raw, 0, 0, 0, 0, flags)


def apply_position_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != base.POTION_SHA256:
        raise ValueError('Position reports require exact accepted SHOP v3 image')
    base.verify_potion_patch(data)
    code, labels = position_code()
    if len(code) > SECTION_SIZE: raise ValueError('Position code overflow')
    pe = struct.unpack_from('<I', data, 0x3C)[0]; optional = pe + 24
    data.extend(bytes(2 * SECTION_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Actual-position report and successful-send observer')
    for extra, name, size, rva, raw, flags in (
        (0, b'.posc\0\0\0', len(code), CODE_RVA, CODE_RAW, 0x60000020),
        (40, b'.posd\0\0\0', PRIVATE_SIZE, STATE_RVA, STATE_RAW, 0xC0000040)):
        patch(SECTION_HEADER+extra, bytes(40), _header(name,size,rva,raw,flags), 'Position section')
    patch(pe+6, struct.pack('<H',11), struct.pack('<H',13), 'Register position sections')
    for offset, increment in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value=struct.unpack_from('<I',data,optional+offset)[0]
        patch(optional+offset,struct.pack('<I',value),struct.pack('<I',value+increment),'Map position sections')
    for site,old,label in SITES:
        patch(site-IMAGE_BASE,old,shop._call(site,labels[label]),'Position '+label)
    verify_position_patch(data)
    return dict(code_bytes=len(code),code_va=hex(CODE_VA),state_va=hex(STATE_VA))


def verify_position_patch(data):
    if len(data) != STATE_RAW+SECTION_SIZE: raise ValueError('Position image length mismatch')
    code,labels=position_code()
    if data[CODE_RAW:CODE_RAW+len(code)] != code or data[CODE_RAW+len(code):] != bytes(len(data)-CODE_RAW-len(code)):
        raise ValueError('Position code, padding or state mismatch')
    original=bytearray(data[:CODE_RAW])
    pe=struct.unpack_from('<I',original,0x3C)[0];optional=pe+24
    if struct.unpack_from('<H',original,pe+6)[0] != 13: raise ValueError('Position section count mismatch')
    for extra,name,size,rva,raw,flags in (
        (0,b'.posc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020),
        (40,b'.posd\0\0\0',PRIVATE_SIZE,STATE_RVA,STATE_RAW,0xC0000040)):
        offset=SECTION_HEADER+extra
        if original[offset:offset+40] != _header(name,size,rva,raw,flags): raise ValueError('Position section mismatch')
        original[offset:offset+40]=bytes(40)
    struct.pack_into('<H',original,pe+6,11)
    for offset,decrement in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value=struct.unpack_from('<I',original,optional+offset)[0]
        struct.pack_into('<I',original,optional+offset,value-decrement)
    for site,old,label in SITES:
        offset=site-IMAGE_BASE
        if original[offset:offset+len(old)] != shop._call(site,labels[label]): raise ValueError('Position site mismatch')
        original[offset:offset+len(old)]=old
    base.verify_potion_patch(original)
    if hashlib.sha256(original).hexdigest() != base.POTION_SHA256: raise ValueError('Position base fingerprint mismatch')
