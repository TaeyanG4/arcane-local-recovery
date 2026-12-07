"""Version 1.4.0: optional two-stage Ice Arrow identity over unchanged legacy code.

PFX2 binds a token to source/target and the original SFO_ARROW object. Native
flight and field-owned deletion remain intact; PFX1 fireballs keep their bridge.
"""
import hashlib
import struct

from arcane import client_projectile_patch as base, client_shop_patch as shop
from arcane.client_arrival_patch import IMAGE_BASE, X86

CODE_RVA=base.STATE_RVA+base.SECTION_SIZE
STATE_RVA=CODE_RVA+0x1000
CODE_RAW=base.STATE_RAW+base.SECTION_SIZE
STATE_RAW=CODE_RAW+0x1000
CODE_VA,STATE_VA=IMAGE_BASE+CODE_RVA,IMAGE_BASE+STATE_RVA
SECTION_HEADER=base.SECTION_HEADER+80
SECTION_SIZE=0x1000
SOCKET,SESSION,OWNER,FIELD,HIGH,PENDING,SOURCE,TARGET=range(0,32,4)
SLOTS,SLOT_COUNT,SLOT_SIZE=32,32,16
PRIVATE_SIZE=SLOTS+SLOT_COUNT*SLOT_SIZE
MAGIC=int.from_bytes(b'PFX2','little')
ARM,CANCEL,RETIRE=1,2,3
# Updated only from the deterministic image builder and native regression.
ARROW_SHA256='74116063455119f828b45fb10711e2349ecf63663666aaa89d32978000073db6'


def _abs(a,opcode,address):
    a.emit(opcode);a.word(address)


def _state(a,opcode,offset):
    _abs(a,opcode,STATE_VA+offset)


def _set(a,offset,value):
    _state(a,'c7 05',offset);a.word(value)


def arrow_code(*,archery=False,code_va=None,state_va=None,receive_fallback=None,caster=False,chain=None,pashat=False,ice=False):
    # Default output remains byte-identical to the accepted NPC PFX2 image.
    if caster and (archery or chain is None):raise ValueError('Caster bridge requires explicit existing hook chain')
    if pashat and (archery or caster or chain is None):raise ValueError('Pashat bridge requires explicit existing hook chain')
    if ice and not pashat:raise ValueError('Ice Arrow requires the extended Pashat bridge')
    old=dict(chain if chain is not None else arrow_code()[1] if archery else base.projectile_code()[1])
    if receive_fallback is not None:old['receive']=receive_fallback
    state_base=STATE_VA if state_va is None else state_va
    slots=SLOTS+4 if archery or ice else SLOTS
    stride=20 if ice else 16
    weapon=SLOTS
    private_size=slots+SLOT_COUNT*stride
    def _state(a,opcode,offset):_abs(a,opcode,state_base+offset)
    def _set(a,offset,value):_state(a,'c7 05',offset);a.word(value)
    a=X86(CODE_VA if code_va is None else code_va)
    a.label('receive')
    a.emit('81 f9');a.word(int.from_bytes(b'PFX5' if pashat else b'PFX4' if caster else b'PFX3','little') if pashat or caster or archery else MAGIC)
    a.branch('0f 85',old['receive'])
    a.emit('9c 60 89 c6 29 c2 83 fa 20');a.branch('0f 85','fault')
    a.emit('83 ee 04 66 83 7e 04 '+('05' if pashat else '04' if caster else '03' if archery else '02'));a.branch('0f 85','fault')
    a.emit('80 7e 07 00');a.branch('0f 85','fault')
    a.emit('83 7e 20 00');a.branch('0f 85','fault')
    if archery:
        a.emit('8b 46 1c 83 e8 1a 83 f8 08');a.branch('0f 87','fault')
    elif pashat:
        if ice:
            a.emit('8b 46 1c 2d d8 04 00 00 83 f8 01');a.branch('0f 87','fault')
        else:
            a.emit('81 7e 1c d8 04 00 00');a.branch('0f 85','fault')
    elif caster:
        a.emit('81 7e 1c 1c 04 00 00');a.branch('0f 85','fault')
    else:
        a.emit('83 7e 1c 1c');a.branch('0f 85','fault')  # weapon28
    a.emit('0f b6 46 06 48 83 f8 02');a.branch('0f 87','fault')
    for offset in (16,20,24):
        a.emit(f'8b 46 {offset:02x} 48 3d fe ff ff 7f');a.branch('0f 83','fault')
    a.branch('e8','live');a.emit('85 c0');a.branch('0f 84','finish')
    for offset,record in ((SESSION,8),(OWNER,12)):
        _state(a,'a1',offset);a.emit(f'3b 46 {record:02x}');a.branch('0f 85','finish')
    _state(a,'a1',OWNER)
    a.emit('3b 46 '+('14' if archery or pashat else '18'));a.branch('0f 85','finish')
    a.emit('3b 46 '+('18' if archery or pashat else '14'));a.branch('0f 84','fault')
    a.emit('80 7e 06 01');a.branch('0f 85','end')
    a.emit('8b 46 10');_state(a,'3b 05',HIGH);a.branch('0f 86','finish')
    _state(a,'83 3d',PENDING);a.emit('00');a.branch('0f 85','fault')
    _state(a,'a3',HIGH);_state(a,'a3',PENDING)
    a.emit('8b 46 14');_state(a,'a3',SOURCE)
    a.emit('8b 46 18');_state(a,'a3',TARGET)
    if archery or ice:
        a.emit('8b 46 1c');_state(a,'a3',weapon)
    a.branch('e9','finish')

    a.label('end')
    a.emit('8b 46 10');_state(a,'3b 05',PENDING);a.branch('0f 85','find_end')
    for record,offset in ((20,SOURCE),(24,TARGET)):
        a.emit(f'8b 46 {record:02x}');_state(a,'3b 05',offset);a.branch('0f 85','finish')
    if ice:
        a.emit('8b 46 1c');_state(a,'3b 05',weapon);a.branch('0f 85','finish')
    for offset in ((PENDING,SOURCE,TARGET,weapon) if archery or ice else (PENDING,SOURCE,TARGET)):_set(a,offset,0)
    a.branch('e9','finish')
    a.label('find_end')
    a.emit('bf');a.word(state_base+slots)
    a.emit('b9');a.word(SLOT_COUNT)
    a.label('end_loop')
    for record,offset in ((16,0),(20,4),(24,8)):
        a.emit(f'8b 46 {record:02x}')
        a.emit('39 07' if offset==0 else f'39 47 {offset:02x}')
        a.branch('0f 85','end_next' if offset==0 else 'finish')
    if ice:
        a.emit('8b 46 1c 39 47 10');a.branch('0f 85','finish')
    a.emit('80 7e 06 02');a.branch('0f 85','clear_slot')
    # Membership is checked before dereferencing the cached native pointer.
    a.emit('8b 5f 0c');_state(a,'8b 15',FIELD)
    a.emit('8b aa 18 02 00 00 85 ed');a.branch('0f 8e','clear_slot')
    a.emit('81 fd 00 00 01 00');a.branch('0f 87','clear_slot')
    a.emit('8b 92 14 02 00 00 85 d2');a.branch('0f 84','clear_slot')
    a.label('member_loop')
    a.emit('39 1a');a.branch('0f 84','member')
    a.emit('83 c2 04 4d');a.branch('0f 85','member_loop')
    a.branch('e9','clear_slot')
    a.label('member')
    if ice:
        a.emit('81 7f 10 d9 04 00 00');a.branch('0f 84','ice_member')
        a.emit('81 3b b8 06 51 00');a.branch('0f 85','clear_slot');a.branch('e9','member_type_ok')
        a.label('ice_member')
        a.emit('81 3b bc 0c 51 00');a.branch('0f 84','member_type_ok')
        a.emit('81 3b 5c 0c 51 00');a.branch('0f 85','clear_slot')
        a.label('member_type_ok')
    else:
        a.emit('81 3b b8 06 51 00' if pashat else '81 3b f8 08 51 00' if caster else '81 3b d8 04 51 00');a.branch('0f 85','clear_slot')
    _state(a,'a1',FIELD);a.emit('39 43 34');a.branch('0f 85','clear_slot')
    a.emit('8b 47 04 39 83 90 00 00 00');a.branch('0f 85','clear_slot')
    a.emit('8b 47 08 39 83 94 00 00 00');a.branch('0f 85','clear_slot')
    a.emit('c6 43 30 01')
    a.label('clear_slot')
    a.emit('31 c0 89 07 89 47 04 89 47 08 89 47 0c')
    if ice:a.emit('89 47 10')
    a.branch('e9','end_next' if ice else 'finish')
    a.label('end_next')
    a.emit(f'83 c7 {stride:02x} 49');a.branch('0f 85','end_loop')
    a.branch('e9','finish')
    a.label('fault')
    a.branch('e8','reset')
    _abs(a,'8b 0d',0x58CC8C);a.emit('85 c9');a.branch('0f 84','finish')
    a.branch('e8',0x4358F0)
    a.label('finish')
    a.emit('61 9d 89 54 24 60');a.branch('e9',0x436E7D)

    a.label('capture')
    # Chain into PFX1 with the original stack; it owns the cdecl cleanup.
    a.emit('9c 60');a.branch('e8','live')
    a.emit('85 c0');a.branch('0f 84','capture_done')
    _state(a,'8b 15',PENDING);a.emit('85 d2');a.branch('0f 84','capture_done')
    if archery:
        _state(a,'a1',weapon);a.emit('39 46 24');a.branch('0f 85','capture_done')
        a.emit('83 f8 1f b8 01 00 00 00');a.branch('0f 82','arrow_kind')
        a.emit('40');a.label('arrow_kind')
        a.emit('39 46 08');a.branch('0f 85','capture_done')
    elif pashat:
        if ice:
            _state(a,'a1',weapon);a.emit('39 46 24');a.branch('0f 85','capture_done')
            a.emit('3d d9 04 00 00');a.branch('0f 84','ice_capture')
            a.emit('83 7e 08 62');a.branch('0f 85','capture_done');a.branch('e9','capture_kind_ok')
            a.label('ice_capture');a.emit('83 7e 08 58');a.branch('0f 85','capture_done')
            a.label('capture_kind_ok')
        else:
            a.emit('83 7e 08 62');a.branch('0f 85','capture_done')
            a.emit('81 7e 24 d8 04 00 00');a.branch('0f 85','capture_done')
    elif caster:
        a.emit('83 7e 08 5d');a.branch('0f 85','capture_done')
        a.emit('81 7e 24 1c 04 00 00');a.branch('0f 85','capture_done')
    else:
        a.emit('83 7e 08 01');a.branch('0f 85','capture_done')
        a.emit('83 7e 24 1c');a.branch('0f 85','capture_done')
    for offset,record in ((SOURCE,16),(TARGET,12)):
        _state(a,'a1',offset);a.emit(f'39 46 {record:02x}');a.branch('0f 85','capture_done')
    # Save the matching IDs before clearing the single pending identity.
    _state(a,'8b 0d',SOURCE);_state(a,'a1',TARGET)
    for offset in ((PENDING,SOURCE,TARGET,weapon) if archery or ice else (PENDING,SOURCE,TARGET)):_set(a,offset,0)
    a.emit('8b 5c 24 1c 85 db');a.branch('0f 84','capture_done')
    if ice:
        a.emit('81 7e 24 d9 04 00 00');a.branch('0f 84','ice_capture_type')
        a.emit('81 3b b8 06 51 00');a.branch('0f 85','capture_done');a.branch('e9','capture_type_ok')
        a.label('ice_capture_type');a.emit('81 3b bc 0c 51 00');a.branch('0f 85','capture_done')
        a.label('capture_type_ok')
    else:
        a.emit('81 3b b8 06 51 00' if pashat else '81 3b f8 08 51 00' if caster else '81 3b d8 04 51 00');a.branch('0f 85','capture_done')
    a.emit('bf');a.word(state_base+slots)
    a.emit('bd');a.word(SLOT_COUNT)
    a.label('capture_loop')
    a.emit('83 3f 00');a.branch('0f 84','bind')
    a.emit(f'83 c7 {stride:02x} 4d');a.branch('0f 85','capture_loop')
    _abs(a,'8b 0d',0x58CC8C);a.branch('e8',0x4358F0)
    a.branch('e9','capture_done')
    a.label('bind')
    a.emit('89 17 89 4f 04 89 47 08 89 5f 0c')
    if ice:a.emit('8b 6e 24 89 6f 10')
    a.label('capture_done')
    a.emit('61 9d');a.branch('e9',old['capture'])

    a.label('destroy')
    a.emit('9c 60 8b 74 24 18 bf');a.word(state_base+slots)
    a.emit('b9');a.word(SLOT_COUNT)
    a.label('destroy_loop')
    a.emit('39 77 0c');a.branch('0f 85','destroy_next')
    a.emit('31 c0 89 07 89 47 04 89 47 08 89 47 0c')
    if ice:a.emit('89 47 10')
    a.label('destroy_next')
    a.emit(f'83 c7 {stride:02x} 49');a.branch('0f 85','destroy_loop')
    a.emit('61 9d');a.branch('e9',old['destroy'])

    a.label('reset')
    a.emit('51 57 31 c0 bf');a.word(state_base)
    a.emit('b9');a.word(private_size//4)
    a.emit('f3 ab 5f 59 c3')
    a.label('live')
    a.branch('e8',old['live']);a.emit('85 c0');a.branch('0f 84','no_live')
    for offset,address in ((SOCKET,0x58CC8C),(SESSION,0x58CC94),(OWNER,0x533510),(FIELD,0x58CCE4)):
        _abs(a,'a1',address);_state(a,'39 05',offset);a.branch('0f 85','new_live')
    a.branch('e9','live_done')
    a.label('new_live');a.branch('e8','reset')
    for offset,address in ((SOCKET,0x58CC8C),(SESSION,0x58CC94),(OWNER,0x533510),(FIELD,0x58CCE4)):
        _abs(a,'a1',address);_state(a,'a3',offset)
    a.label('live_done');a.emit('b8 01 00 00 00 c3')
    a.label('no_live');a.branch('e8','reset');a.emit('31 c0 c3')
    if ice:
        # Called at492b99 with original ESI=warmup, EAX=child and CField
        # arguments still on the stack. Preserve all registers and tail-call
        # the original insertion. Only an exact tracked parent can bind it.
        a.label('ice_child');a.emit('9c 60');a.branch('e8','live')
        a.emit('85 c0');a.branch('0f 84','child_done')
        a.emit('8b 5c 24 1c 8b 74 24 04 85 db');a.branch('0f 84','child_done')
        a.emit('81 3b 5c 0c 51 00');a.branch('0f 85','child_done')
        a.emit('81 3e bc 0c 51 00');a.branch('0f 85','child_done')
        _state(a,'a1',FIELD);a.emit('39 46 34');a.branch('0f 85','child_done')
        a.emit('bf');a.word(state_base+slots);a.emit('b9');a.word(SLOT_COUNT)
        a.label('child_parent_loop')
        a.emit('39 77 0c');a.branch('0f 84','child_parent_found')
        a.emit(f'83 c7 {stride:02x} 49');a.branch('0f 85','child_parent_loop');a.branch('e9','child_done')
        a.label('child_parent_found')
        a.emit('81 7f 10 d9 04 00 00');a.branch('0f 85','child_done')
        a.emit('8b 17 85 d2');a.branch('0f 84','child_done')
        a.emit('8b 4f 04 39 8b 90 00 00 00');a.branch('0f 85','child_done')
        a.emit('8b 47 08 39 83 94 00 00 00');a.branch('0f 85','child_done')
        a.emit('bf');a.word(state_base+slots);a.emit('bd');a.word(SLOT_COUNT)
        a.label('child_slot_loop')
        a.emit('39 5f 0c');a.branch('0f 84','child_done')
        a.emit('83 3f 00');a.branch('0f 84','child_bind')
        a.emit(f'83 c7 {stride:02x} 4d');a.branch('0f 85','child_slot_loop')
        _abs(a,'8b 0d',0x58CC8C);a.branch('e8',0x4358F0);a.branch('e9','child_done')
        a.label('child_bind');a.emit('89 17 89 4f 04 89 47 08 89 5f 0c c7 47 10 d9 04 00 00')
        a.label('child_done');a.emit('61 9d');a.branch('e9',0x45bd00)
    return a.finish(),a.labels


def sites():
    labels=base.projectile_code()[1]
    return [(site,shop._call(site,labels[label]) if label=='destroy' else shop._jump(site,labels[label],len(old)),label)
            for site,old,label in base.SITES]


def apply_arrow_patch(data,patch):
    if hashlib.sha256(data).hexdigest()!=base.PROJECTILE_SHA256:
        raise ValueError('Arrow control requires exact PFX1 image')
    base.verify_projectile_patch(data)
    code,labels=arrow_code()
    if len(code)>SECTION_SIZE:raise ValueError('Arrow code overflow')
    pe=struct.unpack_from('<I',data,0x3c)[0];optional=pe+24
    data.extend(bytes(2*SECTION_SIZE))
    patch(CODE_RAW,bytes(len(code)),code,'NPC arrow lifecycle bridge')
    for extra,name,size,rva,raw,flags in (
        (0,b'.arwc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020),
        (40,b'.arwd\0\0\0',PRIVATE_SIZE,STATE_RVA,STATE_RAW,0xC0000040)):
        patch(SECTION_HEADER+extra,bytes(40),base._header(name,size,rva,raw,flags),'Arrow section')
    patch(pe+6,struct.pack('<H',15),struct.pack('<H',17),'Register arrow sections')
    for offset,increment in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value=struct.unpack_from('<I',data,optional+offset)[0]
        patch(optional+offset,struct.pack('<I',value),struct.pack('<I',value+increment),'Map arrow sections')
    for site,old,label in sites():
        new=shop._call(site,labels[label]) if label=='destroy' else shop._jump(site,labels[label],len(old))
        patch(site-IMAGE_BASE,old,new,'Arrow '+label)
    verify_arrow_patch(data)
    return dict(code_bytes=len(code),code_va=hex(CODE_VA),state_va=hex(STATE_VA))


def verify_arrow_patch(data):
    if len(data)!=STATE_RAW+SECTION_SIZE:raise ValueError('Arrow image length mismatch')
    code,labels=arrow_code()
    if data[CODE_RAW:CODE_RAW+len(code)]!=code or data[CODE_RAW+len(code):]!=bytes(len(data)-CODE_RAW-len(code)):
        raise ValueError('Arrow code, padding or state mismatch')
    original=bytearray(data[:CODE_RAW])
    pe=struct.unpack_from('<I',original,0x3c)[0];optional=pe+24
    if struct.unpack_from('<H',original,pe+6)[0]!=17:raise ValueError('Arrow section count mismatch')
    for extra,name,size,rva,raw,flags in (
        (0,b'.arwc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020),
        (40,b'.arwd\0\0\0',PRIVATE_SIZE,STATE_RVA,STATE_RAW,0xC0000040)):
        offset=SECTION_HEADER+extra
        if original[offset:offset+40]!=base._header(name,size,rva,raw,flags):raise ValueError('Arrow section mismatch')
        original[offset:offset+40]=bytes(40)
    struct.pack_into('<H',original,pe+6,15)
    for offset,decrement in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value=struct.unpack_from('<I',original,optional+offset)[0]
        struct.pack_into('<I',original,optional+offset,value-decrement)
    for site,old,label in sites():
        new=shop._call(site,labels[label]) if label=='destroy' else shop._jump(site,labels[label],len(old))
        offset=site-IMAGE_BASE
        if original[offset:offset+len(old)]!=new:raise ValueError('Arrow site mismatch')
        original[offset:offset+len(old)]=old
    base.verify_projectile_patch(original)
    if hashlib.sha256(original).hexdigest()!=base.PROJECTILE_SHA256:raise ValueError('Arrow base fingerprint mismatch')
