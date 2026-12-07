"""Version 1.0.0: guarded SHOP v5 equipment sale over exact modern runtime.

Keeps original DoSell, bag selection, capped price renderer and item writer.
No game process, installation or save is opened by this module.
"""
import hashlib
import struct

from arcane import client_vitals_patch as base, client_loot_shop_patch as loot
from arcane import client_sell_patch as sell, client_shop_patch as buy
from arcane.client_arrival_patch import IMAGE_BASE, X86

CODE_RVA = base.STATE_RVA + base.SECTION_SIZE
CODE_RAW = base.STATE_RAW + base.SECTION_SIZE
CODE_VA = IMAGE_BASE + CODE_RVA
CODE_SIZE = 0x2000
CORE_OFFSET = 0x400
SECTION_HEADER = base.SECTION_HEADER + 80
EQUIPMENT_SALE_SHA256 = 'c605adbe89a65f8fa35afa37aeec5ca68d39ec9a46ae0b2e8a7223d7fe9ff48f'


def equipment_sale_code():
    core, labels = sell.sell_code(base=CODE_VA+CORE_OFFSET, loot=True, equipment=True)
    old = loot.loot_code(regional=True)[1]
    a = X86(CODE_VA)
    a.label('receive')
    a.emit('81 f9'); a.word(0x504f4853); a.branch('0f 85', base.vitals_code()[1]['receive'])
    a.emit('9c 60 89 d3 29 c3 83 fb 02'); a.branch('0f 82', 'legacy_receive')
    a.emit('66 83 38 05'); a.branch('0f 84', 'equipment_receive')
    # A live v5 quote cannot be rearmed/closed by another sale protocol. Old
    # session/owner/epoch records retain the legacy ignore semantics.
    a.emit('66 83 38 02'); a.branch('0f 84', 'legacy_sale')
    a.emit('66 83 38 04'); a.branch('0f 85', 'legacy_receive')
    a.label('legacy_sale')
    sell._p(a, '83 3d', sell.LOOT_MODE); a.emit('05'); a.branch('0f 85', 'legacy_receive')
    buy._state(a, '8b 1d', buy.PHASE); a.emit('83 eb 0a 83 fb 04'); a.branch('0f 87', 'legacy_receive')
    a.emit('89 d3 29 c3 83 fb 30'); a.branch('0f 85', labels['fault_record'])
    a.emit('8b 58 04'); buy._state(a, '3b 1d', buy.SESSION); a.branch('0f 85', 'legacy_receive')
    a.emit('8b 58 08'); buy._state(a, '3b 1d', buy.OWNER_ID); a.branch('0f 85', 'legacy_receive')
    a.emit('8b 58 18'); buy._state(a, '3b 1d', buy.HIGH_EPOCH); a.branch('0f 83', labels['fault_record'])
    a.label('legacy_receive'); a.emit('61 9d'); a.branch('e9', base.vitals_code()[1]['receive'])
    a.label('equipment_receive'); a.emit('61 9d'); a.branch('e9', labels['receive'])
    a.label('do_sell')
    a.emit('9c 60 8b 44 24 28 85 c0'); a.branch('0f 84', 'legacy_open')
    a.emit('66 83 78 20 73'); a.branch('0f 84', 'equipment_open')
    a.label('legacy_open'); a.emit('61 9d'); a.branch('e9', old['do_sell'])
    a.label('equipment_open'); a.emit('61 9d'); a.branch('e9', labels['do_sell'])
    for name in ('confirm', 'sender', 'close_ui'):
        a.label(name); a.emit('9c')
        sell._p(a, '83 3d', sell.LOOT_MODE); a.emit('05')
        a.branch('0f 85', name+'_legacy'); a.emit('9d'); a.branch('e9', labels[name])
        a.label(name+'_legacy'); a.emit('9d'); a.branch('e9', old[name])
    wrapper = a.finish()
    if len(wrapper) > CORE_OFFSET:
        raise ValueError('Equipment sale wrapper overflow')
    return wrapper + bytes(CORE_OFFSET-len(wrapper)) + core, a.labels


def sites():
    old = loot.loot_code(regional=True)[1]
    return [(0x4360a0, buy._jump(0x4360a0, base.vitals_code()[1]['receive'], 6), 'receive')] + [
        (site, loot.replacement(site, old, name), name)
        for site, _, name in loot.sites() if name in ('do_sell', 'confirm', 'sender', 'close_ui')]


def header(code):
    return sell._section(b'.eqsc\0\0\0', len(code), CODE_RVA, CODE_RAW, CODE_SIZE, 0x60000020)


def apply_equipment_sale_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != base.VITALS_SHA256:
        raise ValueError('Equipment sale requires exact modern runtime')
    base.verify_vitals_patch(data)
    code, labels = equipment_sale_code()
    if len(code) > CODE_SIZE:
        raise ValueError('Equipment sale code overflow')
    pe = struct.unpack_from('<I', data, 0x3c)[0]; optional = pe+24
    data.extend(bytes(CODE_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Equipment sale core')
    patch(SECTION_HEADER, bytes(40), header(code), 'Equipment sale section')
    # The former last data section reserves four pages. Once a new section
    # follows it, Windows requires its virtual extent to cover those pages.
    patch(base.SECTION_HEADER+48, struct.pack('<I', base.PRIVATE_SIZE),
          struct.pack('<I', base.SECTION_SIZE), 'Preserve contiguous virtual layout')
    patch(pe+6, struct.pack('<H', 20), struct.pack('<H', 21), 'Register equipment sale section')
    for offset in (4, 56):
        value = struct.unpack_from('<I', data, optional+offset)[0]
        patch(optional+offset, struct.pack('<I', value), struct.pack('<I', value+CODE_SIZE), 'Map equipment sale section')
    for site, old, name in sites():
        patch(site-IMAGE_BASE, old, loot.replacement(site, labels, name), 'Equipment sale '+name)
    verify_equipment_sale_patch(data)
    return dict(code_bytes=len(code), version=5, definitions=len(sell.EQUIPMENT_DEFINITIONS))


def verify_equipment_sale_patch(data):
    if len(data) != CODE_RAW+CODE_SIZE:
        raise ValueError('Equipment sale image length mismatch')
    code, labels = equipment_sale_code()
    if data[CODE_RAW:CODE_RAW+len(code)] != code or any(data[CODE_RAW+len(code):]):
        raise ValueError('Equipment sale code or padding mismatch')
    original = bytearray(data[:CODE_RAW])
    pe = struct.unpack_from('<I', original, 0x3c)[0]; optional = pe+24
    if original[SECTION_HEADER:SECTION_HEADER+40] != header(code):
        raise ValueError('Equipment sale section mismatch')
    original[SECTION_HEADER:SECTION_HEADER+40] = bytes(40)
    if struct.unpack_from('<I', original, base.SECTION_HEADER+48)[0] != base.SECTION_SIZE:
        raise ValueError('Equipment sale preceding section extent mismatch')
    struct.pack_into('<I', original, base.SECTION_HEADER+48, base.PRIVATE_SIZE)
    if struct.unpack_from('<H', original, pe+6)[0] != 21:
        raise ValueError('Equipment sale section count mismatch')
    struct.pack_into('<H', original, pe+6, 20)
    for offset in (4, 56):
        value = struct.unpack_from('<I', original, optional+offset)[0]
        struct.pack_into('<I', original, optional+offset, value-CODE_SIZE)
    for site, old, name in sites():
        at = site-IMAGE_BASE
        if original[at:at+len(old)] != loot.replacement(site, labels, name):
            raise ValueError('Equipment sale hook mismatch')
        original[at:at+len(old)] = old
    base.verify_vitals_patch(original)
    if hashlib.sha256(original).hexdigest() != base.VITALS_SHA256:
        raise ValueError('Equipment sale base fingerprint mismatch')
