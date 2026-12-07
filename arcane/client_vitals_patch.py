"""Version 1.6.0: vitals, input/map overlay, archery and partial-stack origin.

VIT1 replaces a bounded, connection/field-bound table. It changes neither
current HP nor original creature stats, damage, equipment, saves or player caps.
"""
import hashlib
import struct

from arcane import client_loot_shop_patch as base, client_shop_patch as shop
from arcane import client_sell_patch as section
from arcane.client_arrival_patch import IMAGE_BASE, X86
from arcane.client_inventory_patch import emit_pickup_context, PICKUP_SITE, PICKUP_ORIGINAL
from arcane import client_menu_press_patch as menu_press
from arcane import client_trade_close_patch as trade_close
from arcane import client_map_overlay as map_overlay
from arcane import client_arrow_patch as arrows

CODE_RVA = base.CODE_RVA + base.CODE_SIZE
CODE_RAW = base.CODE_RAW + base.CODE_SIZE
SECTION_SIZE = 0x4000
STATE_RVA, STATE_RAW = CODE_RVA + SECTION_SIZE, CODE_RAW + SECTION_SIZE
CODE_VA, STATE_VA = IMAGE_BASE + CODE_RVA, IMAGE_BASE + STATE_RVA
SECTION_HEADER = base.SECTION_HEADER + 40
SOCKET, SESSION, OWNER, FIELD, HIGH, COUNT = range(0, 24, 4)
ROWS, CAPACITY, ROW_SIZE = 24, 64, 8
MENU_STATE = ROWS + CAPACITY * ROW_SIZE
ARCHERY_STATE = MENU_STATE + menu_press.STATE_SIZE
PRIVATE_SIZE = ARCHERY_STATE + arrows.PRIVATE_SIZE + 4
MAGIC = int.from_bytes(b'VIT1', 'little')
VITALS_SHA256 = '3a7ff117a65db77091bb0951d893a22a3a87e651fa6955c6268058b36bb12f64'
ORIGINAL_GETTER = bytes.fromhex('56 8b f1 83 c8 ff')


def absolute(a, opcode, address):
    a.emit(opcode); a.word(address)


def state(a, opcode, offset):
    absolute(a, opcode, STATE_VA + offset)


def vitals_code():
    a = X86(CODE_VA)
    a.label('receive')
    a.emit('81 f9'); a.word(MAGIC)
    a.branch('0f 85', 'archery_receive')
    a.emit('9c 60 89 c6 29 c2 83 fa 14'); a.branch('0f 82', 'fault')
    a.emit('66 83 3e 01'); a.branch('0f 85', 'fault')
    a.emit('66 83 7e 02 00'); a.branch('0f 85', 'fault')
    a.emit('8b 46 10 83 f8 40'); a.branch('0f 87', 'fault')
    a.emit('8d 04 c5 14 00 00 00 39 d0'); a.branch('0f 85', 'fault')
    a.branch('e8', 'live'); a.emit('85 c0'); a.branch('0f 84', 'finish')
    for offset, at in ((SESSION, 4), (OWNER, 8)):
        state(a, 'a1', offset); a.emit(f'3b 46 {at:02x}')
        a.branch('0f 85', 'finish')
    a.emit('8b 46 0c 85 c0'); a.branch('0f 84', 'fault')
    state(a, '3b 05', HIGH); a.branch('0f 86', 'finish')
    # Validate the whole snapshot before replacing any live row.
    a.emit('8b 4e 10 8d 7e 14 85 c9'); a.branch('0f 84', 'commit')
    a.label('validate')
    a.emit('8b 07 48 3d fe ff ff 7f'); a.branch('0f 83', 'fault')
    a.emit('40'); state(a, '3b 05', OWNER); a.branch('0f 84', 'fault')
    a.emit('0f b7 47 04 48 3d ff 7f 00 00'); a.branch('0f 83', 'fault')
    a.emit('66 83 7f 06 00'); a.branch('0f 84', 'fault')
    a.emit('8d 5e 14')
    a.label('duplicate')
    a.emit('39 fb'); a.branch('0f 84', 'next')
    a.emit('8b 03 3b 07'); a.branch('0f 84', 'fault')
    a.emit('83 c3 08'); a.branch('e9', 'duplicate')
    a.label('next')
    a.emit('83 c7 08 49'); a.branch('0f 85', 'validate')
    a.label('commit')
    a.emit('8b 46 0c'); state(a, 'a3', HIGH)
    a.emit('8b 4e 10'); state(a, '89 0d', COUNT)
    a.emit('d1 e1 83 c6 14 bf'); a.word(STATE_VA + ROWS)
    a.emit('fc f3 a5'); a.branch('e9', 'finish')
    a.label('fault')
    a.branch('e8', 'reset')
    absolute(a, '8b 0d', 0x58CC8C); a.emit('85 c9'); a.branch('0f 84', 'finish')
    a.branch('e8', 0x4358F0)
    a.label('finish')
    a.emit('61 9d 89 54 24 60'); a.branch('e9', 0x436E7D)

    a.label('maximum')
    a.emit('9c 60 8b f1 80 be 0d 3d 00 00 01')
    a.branch('0f 85', 'original')
    a.emit('66 83 7e 66 ff'); a.branch('0f 84', 'original')
    a.branch('e8', 'live'); a.emit('85 c0'); a.branch('0f 84', 'original')
    state(a, '8b 0d', COUNT); a.emit('85 c9'); a.branch('0f 84', 'original')
    a.emit('bf'); a.word(STATE_VA + ROWS)
    a.emit('8b 5e 48')
    a.label('find')
    a.emit('39 1f'); a.branch('0f 85', 'find_next')
    a.emit('0f b7 46 20 66 3b 47 06'); a.branch('0f 85', 'original')
    a.emit('0f b7 47 04 89 44 24 1c 61 9d c3')
    a.label('find_next')
    a.emit('83 c7 08 49'); a.branch('0f 85', 'find')
    a.label('original')
    a.emit('61 9d'); a.data.extend(ORIGINAL_GETTER)
    a.branch('e9', 0x4829D6)

    a.label('reset')
    a.emit('51 57 31 c0 bf'); a.word(STATE_VA)
    a.emit('b9'); a.word(PRIVATE_SIZE // 4)
    a.emit('fc f3 ab 5f 59 c3')
    a.label('live')
    absolute(a, '83 3d', 0x58CCA8); a.emit('01'); a.branch('0f 85', 'no_live')
    absolute(a, '8b 3d', 0x58CCC0); a.emit('85 ff'); a.branch('0f 84', 'no_live')
    absolute(a, 'a1', 0x533510); a.emit('48 3d fe ff ff 7f'); a.branch('0f 83', 'no_live')
    a.emit('40 39 47 48'); a.branch('0f 85', 'no_live')
    absolute(a, '8b 15', 0x58CCE4); a.emit('85 d2'); a.branch('0f 84', 'no_live')
    a.emit('39 57 34'); a.branch('0f 85', 'no_live')
    for address in (0x58CC8C, 0x58CC94):
        absolute(a, '83 3d', address); a.emit('00'); a.branch('0f 84', 'no_live')
    for offset, address in ((SOCKET, 0x58CC8C), (SESSION, 0x58CC94), (OWNER, 0x533510), (FIELD, 0x58CCE4)):
        absolute(a, 'a1', address); state(a, '39 05', offset); a.branch('0f 85', 'new_live')
    a.branch('e9', 'live_done')
    a.label('new_live'); a.branch('e8', 'reset')
    for offset, address in ((SOCKET, 0x58CC8C), (SESSION, 0x58CC94), (OWNER, 0x533510), (FIELD, 0x58CCE4)):
        absolute(a, 'a1', address); state(a, 'a3', offset)
    a.label('live_done'); a.emit('b8 01 00 00 00 c3')
    a.label('no_live'); a.branch('e8', 'reset'); a.emit('31 c0 c3')
    emit_pickup_context(a)
    menu_press.emit_menu_press(a, STATE_VA + MENU_STATE)
    trade_close.emit_trade_close(a)
    map_overlay.emit_map_overlay(a)
    code,labels=arrows.arrow_code(archery=True,code_va=CODE_VA+len(a.data),
        state_va=STATE_VA+ARCHERY_STATE,
        receive_fallback=base.loot_code(regional=True)[1]['receive'])
    a.data.extend(code)
    for label in ('receive','capture','destroy'):
        a.labels['archery_'+label]=labels[label]
    return a.finish(), a.labels


def sites():
    return [(0x4360A0, base.replacement(0x4360A0, base.loot_code(regional=True)[1], 'receive'), 'receive'),
            (0x4829D0, ORIGINAL_GETTER, 'maximum'),
            (PICKUP_SITE, PICKUP_ORIGINAL, 'pickup_context'),
            (trade_close.SITE, trade_close.ORIGINAL, 'trade_close')] + menu_press.sites() + map_overlay.sites() + [
        (site,shop._call(site,arrows.arrow_code()[1][label]) if label=='destroy'
         else shop._jump(site,arrows.arrow_code()[1][label],len(old)), 'archery_'+label)
        for site,old,label in arrows.sites() if label in ('capture','destroy')]


def replacement(site,labels,label,size):
    return shop._call(site,labels[label]) if label=='archery_destroy' else shop._jump(site,labels[label],size)


def sections(code):
    return [(0, b'.vitc\0\0\0', len(code), CODE_RVA, CODE_RAW, 0x60000020),
            (40, b'.vitd\0\0\0', PRIVATE_SIZE, STATE_RVA, STATE_RAW, 0xC0000040)]


def apply_vitals_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != base.REGIONAL_SHA256:
        raise ValueError('Vitals requires exact regional image')
    base.verify_loot_shop_patch(data, regional=True)
    code, labels = vitals_code()
    if len(code) > SECTION_SIZE:
        raise ValueError('Vitals code overflow')
    pe = struct.unpack_from('<I', data, 0x3c)[0]; optional = pe + 24
    data.extend(bytes(2 * SECTION_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Creature maximum HP display')
    for offset, name, size, rva, raw, flags in sections(code):
        patch(SECTION_HEADER+offset, bytes(40), section._section(name, size, rva, raw, SECTION_SIZE, flags), 'Vitals section')
    patch(pe+6, struct.pack('<H', 18), struct.pack('<H', 20), 'Register vitals sections')
    for offset, increment in ((4, SECTION_SIZE), (8, SECTION_SIZE), (56, 2*SECTION_SIZE)):
        old = struct.unpack_from('<I', data, optional+offset)[0]
        patch(optional+offset, struct.pack('<I', old), struct.pack('<I', old+increment), 'Map vitals sections')
    for site, old, label in sites():
        patch(site-IMAGE_BASE, old, replacement(site,labels,label,len(old)), 'Vitals '+label)
    verify_vitals_patch(data)
    return dict(code_bytes=len(code), capacity=CAPACITY, state_va=hex(STATE_VA))


def verify_vitals_patch(data):
    if len(data) != STATE_RAW + SECTION_SIZE:
        raise ValueError('Vitals image length mismatch')
    code, labels = vitals_code()
    if data[CODE_RAW:CODE_RAW+len(code)] != code or any(data[CODE_RAW+len(code):]):
        raise ValueError('Vitals code/padding/state mismatch')
    original = bytearray(data[:CODE_RAW])
    pe = struct.unpack_from('<I', original, 0x3c)[0]; optional = pe + 24
    if struct.unpack_from('<H', original, pe+6)[0] != 20:
        raise ValueError('Vitals section count mismatch')
    for offset, name, size, rva, raw, flags in sections(code):
        at = SECTION_HEADER + offset
        if original[at:at+40] != section._section(name, size, rva, raw, SECTION_SIZE, flags):
            raise ValueError('Vitals section mismatch')
        original[at:at+40] = bytes(40)
    struct.pack_into('<H', original, pe+6, 18)
    for offset, decrement in ((4, SECTION_SIZE), (8, SECTION_SIZE), (56, 2*SECTION_SIZE)):
        value = struct.unpack_from('<I', original, optional+offset)[0]
        struct.pack_into('<I', original, optional+offset, value-decrement)
    for site, old, label in sites():
        at = site - IMAGE_BASE
        if original[at:at+len(old)] != replacement(site,labels,label,len(old)):
            raise ValueError('Vitals hook mismatch')
        original[at:at+len(old)] = old
    base.verify_loot_shop_patch(original, regional=True)
    if hashlib.sha256(original).hexdigest() != base.REGIONAL_SHA256:
        raise ValueError('Vitals base fingerprint mismatch')
