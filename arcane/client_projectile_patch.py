"""Version 1.0.0: bounded local projectile identities over the position image.

PFX1 is a restoration-only transport extension. Original effect creation,
animation and deletion remain native. CANCEL marks only a bound live fireball;
RETIRE forgets its identity without changing the normal hit animation.
"""
import hashlib
import struct

from arcane import client_position_patch as base, client_potion_patch as potion
from arcane import client_shop_patch as shop
from arcane.client_arrival_patch import IMAGE_BASE, X86

CODE_RVA = base.STATE_RVA + base.SECTION_SIZE
STATE_RVA = CODE_RVA + 0x1000
CODE_VA, STATE_VA = IMAGE_BASE + CODE_RVA, IMAGE_BASE + STATE_RVA
CODE_RAW = base.STATE_RAW + base.SECTION_SIZE
STATE_RAW = CODE_RAW + 0x1000
SECTION_HEADER = base.SECTION_HEADER + 80
SECTION_SIZE = 0x1000
SOCKET, SESSION, OWNER, FIELD, HIGH, PENDING, TARGET = range(0, 28, 4)
SLOTS = 32
SLOT_COUNT, SLOT_SIZE = 8, 12  # token, target ID, native pointer
PRIVATE_SIZE = SLOTS + SLOT_COUNT * SLOT_SIZE
PROJECTILE_SHA256 = 'b2435d1fa3753c60d5943176ef62627d843b2c1c654b768f502bf245b9b1600d'
MAGIC = int.from_bytes(b'PFX1', 'little')
ARM, CANCEL, RETIRE = 1, 2, 3
SITES = (
    (0x4360A0, shop._jump(0x4360A0, potion.potion_code()[1]['receive'], 6), 'receive'),
    (0x4488D4, bytes.fromhex('83c44085c0'), 'capture'),
    (0x4959E3, bytes.fromhex('e848bdffff'), 'destroy'),
)


def _abs(a, opcode, address):
    a.emit(opcode); a.word(address)


def _state(a, opcode, offset):
    _abs(a, opcode, STATE_VA + offset)


def _set(a, offset, value):
    _state(a, 'c7 05', offset); a.word(value)


def projectile_code():
    a = X86(CODE_VA)
    a.label('receive')
    a.emit('81 f9'); a.word(MAGIC)
    a.branch('0f 85', potion.potion_code()[1]['receive'])
    a.emit('9c 60 89 c6 29 c2 83 fa 1c')
    a.branch('0f 85', 'fault')
    a.emit('83 ee 04 66 83 7e 04 01'); a.branch('0f 85', 'fault')
    a.emit('80 7e 07 00'); a.branch('0f 85', 'fault')
    a.emit('83 7e 1c 00'); a.branch('0f 85', 'fault')
    a.emit('81 7e 18 10 04 00 00'); a.branch('0f 85', 'fault')
    a.emit('0f b6 46 06 48 83 f8 02'); a.branch('0f 87', 'fault')
    for offset in (16, 20):
        a.emit(f'8b 46 {offset:02x} 48 3d fe ff ff 7f')
        a.branch('0f 83', 'fault')
    a.branch('e8', 'live')
    a.emit('85 c0'); a.branch('0f 84', 'finish')
    for offset, record in ((SESSION, 8), (OWNER, 12)):
        _state(a, 'a1', offset)
        a.emit(f'3b 46 {record:02x}'); a.branch('0f 85', 'finish')
    a.emit('3b 46 14'); a.branch('0f 84', 'fault')  # target != owner
    a.emit('80 7e 06 01'); a.branch('0f 85', 'end')
    a.emit('8b 46 10'); _state(a, '3b 05', HIGH)
    a.branch('0f 86', 'finish')  # Duplicate/old launch never binds a new object.
    _state(a, '83 3d', PENDING); a.emit('00'); a.branch('0f 85', 'fault')
    _state(a, 'a3', HIGH); _state(a, 'a3', PENDING)
    a.emit('8b 46 14'); _state(a, 'a3', TARGET)
    a.branch('e9', 'finish')

    a.label('end')
    a.emit('8b 46 10'); _state(a, '3b 05', PENDING)
    a.branch('0f 85', 'find_end')
    a.emit('8b 46 14'); _state(a, '3b 05', TARGET)
    a.branch('0f 85', 'finish')
    _set(a, PENDING, 0); _set(a, TARGET, 0)
    a.branch('e9', 'finish')
    a.label('find_end')
    a.emit('bf'); a.word(STATE_VA + SLOTS)
    a.emit('b9'); a.word(SLOT_COUNT)
    a.label('end_loop')
    a.emit('8b 46 10 39 07'); a.branch('0f 85', 'end_next')
    a.emit('8b 46 14 39 47 04'); a.branch('0f 85', 'finish')
    a.emit('80 7e 06 02'); a.branch('0f 85', 'clear_slot')
    # No dereference of a saved effect pointer until it is found in the
    # current native field list. Destruction also clears the binding.
    a.emit('8b 5f 08'); _state(a, '8b 15', FIELD)
    a.emit('8b aa 18 02 00 00 85 ed'); a.branch('0f 8e', 'clear_slot')
    a.emit('81 fd 00 00 01 00'); a.branch('0f 87', 'clear_slot')
    a.emit('8b 92 14 02 00 00 85 d2'); a.branch('0f 84', 'clear_slot')
    a.label('member_loop')
    a.emit('39 1a'); a.branch('0f 84', 'member')
    a.emit('83 c2 04 4d'); a.branch('0f 85', 'member_loop')
    a.branch('e9', 'clear_slot')
    a.label('member')
    a.emit('81 3b 58 06 51 00'); a.branch('0f 85', 'clear_slot')
    _state(a, 'a1', FIELD)
    a.emit('39 43 34'); a.branch('0f 85', 'clear_slot')
    _state(a, 'a1', OWNER)
    a.emit('39 83 90 00 00 00'); a.branch('0f 85', 'clear_slot')
    a.emit('8b 47 04 39 83 94 00 00 00'); a.branch('0f 85', 'clear_slot')
    a.emit('c6 43 30 01')  # Native removed flag; field owns deletion.
    a.label('clear_slot')
    a.emit('31 c0 89 07 89 47 04 89 47 08'); a.branch('e9', 'finish')
    a.label('end_next')
    a.emit('83 c7 0c 49'); a.branch('0f 85', 'end_loop')
    a.branch('e9', 'finish')
    a.label('fault')
    a.branch('e8', 'reset')
    _abs(a, '8b 0d', 0x58CC8C)
    a.emit('85 c9'); a.branch('0f 84', 'finish')
    a.branch('e8', 0x4358F0)
    a.label('finish')
    a.emit('61 9d 89 54 24 60'); a.branch('e9', 0x436E7D)

    a.label('capture')
    a.emit('83 c4 40 9c 60')  # Original cdecl argument cleanup first.
    a.branch('e8', 'live')
    a.emit('85 c0'); a.branch('0f 84', 'capture_done')
    _state(a, '8b 15', PENDING)
    a.emit('85 d2'); a.branch('0f 84', 'capture_done')
    a.emit('81 7e 08 94 00 00 00'); a.branch('0f 85', 'capture_done')
    _state(a, 'a1', OWNER)
    a.emit('39 46 10'); a.branch('0f 85', 'capture_done')
    _state(a, 'a1', TARGET)
    a.emit('39 46 0c'); a.branch('0f 85', 'capture_done')
    _set(a, PENDING, 0); _set(a, TARGET, 0)
    a.emit('8b 5c 24 1c 85 db'); a.branch('0f 84', 'capture_done')
    a.emit('81 3b 58 06 51 00'); a.branch('0f 85', 'capture_done')
    a.emit('bf'); a.word(STATE_VA + SLOTS)
    a.emit('b9'); a.word(SLOT_COUNT)
    a.label('capture_loop')
    a.emit('83 3f 00'); a.branch('0f 84', 'bind')
    a.emit('83 c7 0c 49'); a.branch('0f 85', 'capture_loop')
    # Bounded cache exhaustion fails closed; never evict a live identity.
    _abs(a, '8b 0d', 0x58CC8C); a.branch('e8', 0x4358F0)
    a.branch('e9', 'capture_done')
    a.label('bind')
    a.emit('89 17 89 47 04 89 5f 08')
    a.label('capture_done')
    a.emit('61 9d 85 c0'); a.branch('e9', 0x4488D9)

    a.label('destroy')
    a.emit('9c 60 8b 74 24 18 bf'); a.word(STATE_VA + SLOTS)
    a.emit('b9'); a.word(SLOT_COUNT)
    a.label('destroy_loop')
    a.emit('39 77 08'); a.branch('0f 85', 'destroy_next')
    a.emit('31 c0 89 07 89 47 04 89 47 08')
    a.label('destroy_next')
    a.emit('83 c7 0c 49'); a.branch('0f 85', 'destroy_loop')
    a.emit('61 9d'); a.branch('e9', 0x491730)

    a.label('reset')
    a.emit('51 57 31 c0 bf'); a.word(STATE_VA)
    a.emit('b9'); a.word(PRIVATE_SIZE // 4)
    a.emit('f3 ab 5f 59 c3')
    a.label('live')
    _abs(a, '83 3d', 0x58CCA8); a.emit('01'); a.branch('0f 85', 'no_live')
    _abs(a, '8b 3d', 0x58CCC0)
    a.emit('85 ff'); a.branch('0f 84', 'no_live')
    _abs(a, 'a1', 0x533510)
    a.emit('85 c0'); a.branch('0f 84', 'no_live')
    a.emit('3d ff ff ff 7f'); a.branch('0f 83', 'no_live')
    a.emit('39 47 48'); a.branch('0f 85', 'no_live')
    _abs(a, '8b 15', 0x58CCE4)
    a.emit('85 d2'); a.branch('0f 84', 'no_live')
    a.emit('39 57 34'); a.branch('0f 85', 'no_live')
    for address in (0x58CC8C, 0x58CC94):
        _abs(a, '83 3d', address); a.emit('00'); a.branch('0f 84', 'no_live')
    for offset, address in ((SOCKET, 0x58CC8C), (SESSION, 0x58CC94),
                            (OWNER, 0x533510), (FIELD, 0x58CCE4)):
        _abs(a, 'a1', address); _state(a, '39 05', offset)
        a.branch('0f 85', 'new_live')
    a.branch('e9', 'live_done')
    a.label('new_live')
    a.branch('e8', 'reset')
    for offset, address in ((SOCKET, 0x58CC8C), (SESSION, 0x58CC94),
                            (OWNER, 0x533510), (FIELD, 0x58CCE4)):
        _abs(a, 'a1', address); _state(a, 'a3', offset)
    a.label('live_done'); a.emit('b8 01 00 00 00 c3')
    a.label('no_live'); a.branch('e8', 'reset'); a.emit('31 c0 c3')
    return a.finish(), a.labels


def _header(name, size, rva, raw, flags):
    return struct.pack('<8sIIIIIIHHI', name, size, rva, SECTION_SIZE, raw, 0, 0, 0, 0, flags)


def apply_projectile_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != base.POSITION_SHA256:
        raise ValueError('Projectile control requires exact position image')
    base.verify_position_patch(data)
    code, labels = projectile_code()
    if len(code) > SECTION_SIZE: raise ValueError('Projectile code overflow')
    pe = struct.unpack_from('<I', data, 0x3c)[0]; optional = pe + 24
    data.extend(bytes(2 * SECTION_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Projectile lifecycle bridge')
    for extra, name, size, rva, raw, flags in (
        (0, b'.pfxc\0\0\0', len(code), CODE_RVA, CODE_RAW, 0x60000020),
        (40, b'.pfxd\0\0\0', PRIVATE_SIZE, STATE_RVA, STATE_RAW, 0xC0000040)):
        patch(SECTION_HEADER+extra, bytes(40), _header(name,size,rva,raw,flags), 'Projectile section')
    patch(pe+6, struct.pack('<H',13), struct.pack('<H',15), 'Register projectile sections')
    for offset, increment in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value = struct.unpack_from('<I',data,optional+offset)[0]
        patch(optional+offset,struct.pack('<I',value),struct.pack('<I',value+increment),'Map projectile sections')
    for site, old, label in SITES:
        new = shop._call(site,labels[label]) if label=='destroy' else shop._jump(site,labels[label],len(old))
        patch(site-IMAGE_BASE,old,new,'Projectile '+label)
    verify_projectile_patch(data)
    return dict(code_bytes=len(code),code_va=hex(CODE_VA),state_va=hex(STATE_VA))


def verify_projectile_patch(data):
    if len(data)!=STATE_RAW+SECTION_SIZE: raise ValueError('Projectile image length mismatch')
    code, labels = projectile_code()
    if data[CODE_RAW:CODE_RAW+len(code)]!=code or data[CODE_RAW+len(code):]!=bytes(len(data)-CODE_RAW-len(code)):
        raise ValueError('Projectile code, padding or state mismatch')
    original = bytearray(data[:CODE_RAW])
    pe=struct.unpack_from('<I',original,0x3c)[0]; optional=pe+24
    if struct.unpack_from('<H',original,pe+6)[0]!=15: raise ValueError('Projectile section count mismatch')
    for extra,name,size,rva,raw,flags in (
        (0,b'.pfxc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020),
        (40,b'.pfxd\0\0\0',PRIVATE_SIZE,STATE_RVA,STATE_RAW,0xC0000040)):
        offset=SECTION_HEADER+extra
        if original[offset:offset+40]!=_header(name,size,rva,raw,flags): raise ValueError('Projectile section mismatch')
        original[offset:offset+40]=bytes(40)
    struct.pack_into('<H',original,pe+6,13)
    for offset,decrement in ((4,SECTION_SIZE),(8,SECTION_SIZE),(56,2*SECTION_SIZE)):
        value=struct.unpack_from('<I',original,optional+offset)[0]
        struct.pack_into('<I',original,optional+offset,value-decrement)
    for site,old,label in SITES:
        new=shop._call(site,labels[label]) if label=='destroy' else shop._jump(site,labels[label],len(old))
        offset=site-IMAGE_BASE
        if original[offset:offset+len(old)]!=new: raise ValueError('Projectile site mismatch')
        original[offset:offset+len(old)]=old
    base.verify_position_patch(original)
    if hashlib.sha256(original).hexdigest()!=base.POSITION_SHA256: raise ValueError('Projectile base fingerprint mismatch')
