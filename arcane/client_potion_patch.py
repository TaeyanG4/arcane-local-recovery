"""SHOP v3 dual-potion guard layered over the exact accepted v2 sale image.

The original stock UI, price renderer and 221 writer remain native. This adds
strict authorization for HP slot0 and MP slot1 without changing v1/v2 bytes.
"""
import hashlib
import struct

from arcane import client_shop_patch as buy, client_sell_patch as sell
from arcane.client_arrival_patch import IMAGE_BASE, X86

BASE_SHA256 = '7239012983d3ccf064ee25f381ea749cdaf456e71790d928395af3cf9d57e37e'
POTION_SHA256 = 'bdf18a1d6d3e435be12f0c23843a51f539c87ee78b474997cb316e680a810eab'
CODE_RVA = sell.STATE_RVA + sell.STATE_SIZE
CODE_VA = IMAGE_BASE + CODE_RVA
CODE_RAW = sell.STATE_RAW + sell.STATE_SIZE
CODE_SIZE = 0x1000
CORE_OFFSET = 0x200
SECTION_HEADER = sell.SECTION_HEADER + 80
PRIVATE_SIZE_OFFSET = buy.SECTION_HEADER + 40 + 8
PRIVATE_SIZE = buy.MAGIC_MAXIMUM + 4

BUY_LABELS = buy.shop_code()[1]
SELL_LABELS = sell.sell_code()[1]
SITES = (
    (0x433CA3, buy._jump(0x433CA3, SELL_LABELS['bind'], 6), 'bind'),
    (0x4360A0, buy._jump(0x4360A0, SELL_LABELS['receive'], 6), 'receive'),
    (0x41908F, buy._call(0x41908F, BUY_LABELS['do_buy']), 'do_buy'),
    (0x42C92C, buy._call(0x42C92C, BUY_LABELS['confirm']), 'confirm'),
)


def potion_code():
    core, labels = buy.shop_code(base=CODE_VA + CORE_OFFSET, dual=True)
    a = X86(CODE_VA)
    a.label('bind')
    a.emit('9c 60 8b 50 06'); buy._state(a, '3b 15', buy.SESSION)
    a.branch('0f 85', 'reset')
    a.emit('8b 5e 04'); buy._state(a, '3b 1d', buy.SOCKET)
    a.branch('0f 84', 'bound')
    a.label('reset')
    for offset in (buy.DUAL_MODE, buy.MAGIC_STOCK, buy.MAGIC_MAXIMUM):
        buy._set(a, offset, 0)
    a.label('bound')
    a.emit('61 9d'); a.branch('e9', SELL_LABELS['bind'])

    a.label('receive')
    a.emit('81 f9'); a.word(0x504F4853)
    a.branch('0f 85', SELL_LABELS['receive'])
    # EAX is just after magic. Bounds precede every version/epoch read.
    a.emit('9c 60 89 d3 29 c3 83 fb 02'); a.branch('0f 82', 'legacy')
    a.emit('66 83 38 03'); a.branch('0f 84', 'dual')
    # A current v3 quote cannot be closed/rewritten with a v1 record. Older
    # v1 epochs still pass through their original stale-record handling.
    a.emit('66 83 38 01'); a.branch('0f 85', 'legacy')
    a.emit('83 fb 30'); a.branch('0f 85', 'legacy')
    buy._cmp(a, buy.DUAL_MODE, 3); a.branch('0f 85', 'legacy')
    buy._cmp(a, buy.PHASE, 2); a.branch('0f 82', 'legacy')
    buy._cmp(a, buy.PHASE, 3); a.branch('0f 87', 'legacy')
    a.emit('8b 58 18'); buy._state(a, '3b 1d', buy.HIGH_EPOCH)
    a.branch('0f 83', 'dual')  # wrong v1 length faults in the v3 reader
    a.label('legacy')
    a.emit('61 9d'); a.branch('e9', SELL_LABELS['receive'])
    a.label('dual')
    a.emit('61 9d'); a.branch('e9', labels['receive'])

    a.label('do_buy')
    a.emit('9c 60')
    buy._cmp(a, buy.PHASE, 0); a.branch('0f 85', 'buy_original')
    for offset in (buy.DUAL_MODE, buy.MAGIC_STOCK, buy.MAGIC_MAXIMUM):
        buy._set(a, offset, 0)
    a.label('buy_original')
    a.emit('61 9d'); a.branch('e9', BUY_LABELS['do_buy'])

    a.label('confirm')
    a.emit('9c'); buy._cmp(a, buy.DUAL_MODE, 3)
    a.branch('0f 85', 'confirm_legacy')
    a.emit('9d'); a.branch('e9', labels['confirm'])
    a.label('confirm_legacy')
    a.emit('9d'); a.branch('e9', BUY_LABELS['confirm'])
    prefix = a.finish()
    if len(prefix) > CORE_OFFSET or CORE_OFFSET + len(core) > CODE_SIZE:
        raise ValueError('Dual-potion guard code overflow')
    return prefix + bytes(CORE_OFFSET - len(prefix)) + core, a.labels


def apply_potion_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != BASE_SHA256:
        raise ValueError('Dual-potion patch requires exact accepted v21 sale runtime')
    sell.verify_sell_patch(data)
    code, labels = potion_code()
    pe = struct.unpack_from('<I', data, 0x3c)[0]; optional = pe + 24
    data.extend(bytes(CODE_SIZE))
    patch(CODE_RAW, bytes(len(code)), code, 'Local dual-potion SHOP v3 guard')
    patch(SECTION_HEADER, bytes(40),
          buy._section(b'.potc\0\0\0', len(code), CODE_RVA, CODE_RAW, 0x60000020),
          'Add dual-potion RX section')
    patch(pe + 6, struct.pack('<H', 10), struct.pack('<H', 11), 'Register potion section')
    for offset in (4, 56):
        value = struct.unpack_from('<I', data, optional + offset)[0]
        patch(optional + offset, struct.pack('<I', value), struct.pack('<I', value + CODE_SIZE),
              'Map dual-potion section')
    patch(PRIVATE_SIZE_OFFSET, struct.pack('<I', buy.PENDING_NPC + 4),
          struct.pack('<I', PRIVATE_SIZE), 'Declare dual-potion quote fields in existing RW page')
    for site, old, label in SITES:
        replacement = buy._jump(site, labels[label], len(old)) if len(old) == 6 else buy._call(site, labels[label])
        patch(site - IMAGE_BASE, old, replacement, 'Guard dual-potion ' + label)
    verify_potion_patch(data)
    return dict(code_bytes=len(code), code_va=hex(CODE_VA), state_bytes=PRIVATE_SIZE)


def verify_potion_patch(data):
    code, labels = potion_code()
    if len(data) != CODE_RAW + CODE_SIZE:
        raise ValueError('dual-potion runtime length mismatch')
    if data[CODE_RAW:CODE_RAW + len(code)] != code or data[CODE_RAW + len(code):] != bytes(CODE_SIZE - len(code)):
        raise ValueError('dual-potion code or padding mismatch')
    base = bytearray(data[:CODE_RAW])
    pe = struct.unpack_from('<I', base, 0x3c)[0]; optional = pe + 24
    expected = buy._section(b'.potc\0\0\0', len(code), CODE_RVA, CODE_RAW, 0x60000020)
    if base[SECTION_HEADER:SECTION_HEADER + 40] != expected:
        raise ValueError('dual-potion section header mismatch')
    if struct.unpack_from('<H', base, pe + 6)[0] != 11:
        raise ValueError('dual-potion section count mismatch')
    if struct.unpack_from('<I', base, PRIVATE_SIZE_OFFSET)[0] != PRIVATE_SIZE:
        raise ValueError('dual-potion state declaration mismatch')
    base[SECTION_HEADER:SECTION_HEADER + 40] = bytes(40)
    struct.pack_into('<H', base, pe + 6, 10)
    struct.pack_into('<I', base, PRIVATE_SIZE_OFFSET, buy.PENDING_NPC + 4)
    for offset in (4, 56):
        value = struct.unpack_from('<I', base, optional + offset)[0]
        struct.pack_into('<I', base, optional + offset, value - CODE_SIZE)
    for site, old, label in SITES:
        offset = site - IMAGE_BASE
        expected = buy._jump(site, labels[label], len(old)) if len(old) == 6 else buy._call(site, labels[label])
        if base[offset:offset + len(old)] != expected:
            raise ValueError('dual-potion callsite mismatch: ' + label)
        base[offset:offset + len(old)] = old
    sell.verify_sell_patch(base)
    if hashlib.sha256(base).hexdigest() != BASE_SHA256:
        raise ValueError('dual-potion base fingerprint mismatch')
