"""One-off isolated native shop selection / event46 refresh probe.

Run from repository root: python inspection/shop-protocol-research/shop_refresh_probe.py
Never starts Main.exe, the game GUI, or a real save database.
"""

import struct
import sys
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from native_codec import NativeCodec, OBJ, ARC, BUF
from test_native_inventory import NativeInventoryTests
from world_protocol import UNASSIGNED_ID, event
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP


OWNER = 50_000_001
STOCK_ID = 70_000_001
OTHER_ID = 70_000_002
NPC = 0x1510000
BAG = 0x1518000
EVENT = 0x1501000


def stock_wire(product_id, definition_id=191, quantity=5, color=2):
    return stock_wire_rows([] if product_id is None else [(0, product_id, definition_id, quantity, color)])


def stock_wire_rows(rows):
    """Original 42-slot writer; row fields are (slot, id, definition, qty, color)."""
    assert len({row[0] for row in rows}) == len(rows)
    assert len({row[1] for row in rows}) == len(rows)
    writer = NativeCodec()
    values = {8: OWNER, 0x380: 0x513AE0}
    if rows:
        values.update({
            0x384: OBJ + 0x7000,
            0x388: 42,
            0x38C: 42,
        })
        for slot, product_id, definition_id, quantity, color in rows:
            assert 0 <= slot < 42
            values.update({0x0C + 4 * slot: product_id,
                           0x108 + 2 * slot: (definition_id, 2),
                           0xB4 + 2 * slot: (quantity, 2),
                           0x15C + slot: (color, 1)})
        for slot in range(42):
            values[0x7000 + 4 * slot] = writer.get(0x55C1BC)
    return writer.player(values, address=0x457B00)


def prepare(capture_buy_request=True):
    c, player, ui, potion, map_item, potion_id, player_bag, quick = (
        NativeInventoryTests().fixture(0, 41)
    )
    c.uc.mem_map(0x1500000, 0x20000)
    for offset, value in (
        (0, OBJ + 0x9000),
        (0x48, OWNER),
        (0x34, OBJ + 0xD000),
        (0x4048, 0x51010C),
        (0x40C4, 0x50E8C8),
        (0x40C8, BAG),
        (0x40CC, 42),
        (0x40E0, NPC),
    ):
        c.put(NPC + offset, value)
    c.call(0x4C2B00, 0x58DD1C, [NPC])
    for address in (0x468F70, 0x468AD0):
        c.uc.hook_add(UC_HOOK_CODE, lambda *unused: c.ret(0),
                      begin=address, end=address)

    def atomic(delta):
        def run(uc, address, size, unused):
            ptr = c.get(uc.reg_read(UC_X86_REG_ESP) + 4)
            value = (c.get(ptr) + delta) & 0xFFFFFFFF
            c.put(ptr, value)
            c.ret(4, value)
        return run

    def strlen(uc, address, size, unused):
        ptr = c.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        length = 0
        while ptr and length < 4096 and uc.mem_read(ptr + length, 1) != b"\0":
            length += 1
        c.ret(4, length)

    for iat, target, fn in (
        (0x50E2F0, 0x50DF00, atomic(1)),
        (0x50E2EC, 0x50DF10, atomic(-1)),
        (0x50E28C, 0x50DF20, strlen),
    ):
        c.put(iat, target)
        c.uc.hook_add(UC_HOOK_CODE, fn, begin=target, end=target)

    # NativeInventoryTests.fixture already isolates presentation at 0x4030c0.
    requests = []

    def capture_buy(uc, address, size, unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        requests.append(tuple(c.get(sp + 4 * i) for i in range(1, 5)))
        c.ret(16)

    if capture_buy_request:
        c.uc.hook_add(UC_HOOK_CODE, capture_buy,
                      begin=0x449AA0, end=0x449AA0)
    c.put(ui + 0x12E4, NPC)
    c.put(0x583D14, OBJ + 0xF000)
    return c, ui, player_bag, potion, requests


def apply_stock(c, wire, address):
    c.put(address + 0x380, 0x513AE0)
    c.uc.mem_write(BUF, wire)
    c.put(ARC + 0x14, 1)
    c.put(ARC + 0x24, BUF + 1)
    c.put(ARC + 0x28, BUF + len(wire))
    c.reading = True
    c.call(0x457B00, address, [ARC])
    assert c.get(ARC + 0x24) == BUF + len(wire)
    c.reading = False
    c.call(0x44B1F0, 0x58CC88, [address, 1])
    return c.get(BAG)


def confirm(c, ui):
    # Jump-table entry 0: event code 0x258 is the fourth argument.
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])


def update_selection(c, ui):
    # Out-of-range event code enters the handler's regular selection check.
    c.call(0x42C7C0, ui, [0, 0, 0, 0x999])


def case_same_id():
    c, ui, player_bag, potion, requests = prepare()
    wire = stock_wire(STOCK_ID)
    first = apply_stock(c, wire, EVENT)
    assert first and c.get(first + 0x48) == STOCK_ID
    c.put(ui + 0x1128, 3)
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    replacement = apply_stock(c, wire, EVENT + 0x2000)
    assert replacement and replacement != first
    reads = []
    c.uc.hook_add(UC_HOOK_MEM_READ,
                  lambda uc, access, address, size, value, data:
                  reads.append((address, uc.reg_read(UC_X86_REG_EIP))),
                  begin=first, end=first + 0xE7)
    confirm(c, ui)
    assert len(requests) == 1
    assert requests[0][0] == replacement
    assert requests[0][1] == 191
    assert requests[0][2] == 3 and requests[0][3] == NPC
    assert reads == []
    assert c.get(player_bag + 41 * 4) == potion
    print("same-id refresh:", hex(first), "->", hex(replacement),
          "buy source", hex(requests[0][0]), "old reads", len(reads))


def case_changed_id():
    c, ui, player_bag, potion, requests = prepare()
    first = apply_stock(c, stock_wire(STOCK_ID), EVENT)
    assert first
    c.put(ui + 0x1128, 3)
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    replacement = apply_stock(c, stock_wire(OTHER_ID), EVENT + 0x2000)
    assert replacement and replacement != first
    confirm(c, ui)
    assert requests == []
    assert c.get(ui + 0x1128) == 3
    assert c.get(ui + 0x1130) == STOCK_ID
    update_selection(c, ui)
    assert c.get(ui + 0x1130) == 0xFFFFFFFF
    assert c.get(ui + 0x1128) == 1
    assert c.get(player_bag + 41 * 4) == potion
    print("changed-id refresh:", hex(first), "->", hex(replacement),
          "buy requests", len(requests), "selection", hex(c.get(ui + 0x1130)))


def case_close_does_not_cancel_cursor():
    c, ui, player_bag, potion, requests = prepare()
    item = apply_stock(c, stock_wire(STOCK_ID), EVENT)
    c.put(ui + 0x118C, ui + 0x3000)
    c.put(ui + 0x11AC, ui + 0x3004)
    c.put(ui + 0x122C, ui + 0x3100)
    c.put(ui + 0x1128, 3)
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    # Adverse cursor state is synthetic; the shop selection above uses ID/index.
    for offset in (0x12E8, 0x12F0, 0x1800):
        c.put(ui + offset, item)
    c.call(0x428610, ui)
    assert c.get(ui + 0x3000) == 0
    assert (c.get(ui + 0x1128), c.get(ui + 0x112C), c.get(ui + 0x1130)) == (
        3, 0, STOCK_ID)
    assert tuple(c.get(ui + x) for x in (0x12E8, 0x12F0, 0x1800)) == (
        item, item, item)
    replacement = apply_stock(c, stock_wire(STOCK_ID), EVENT + 0x2000)
    assert replacement != item
    stale_reads = []
    c.uc.hook_add(UC_HOOK_MEM_READ,
                  lambda uc, access, address, size, value, data:
                  stale_reads.append((address, uc.reg_read(UC_X86_REG_EIP))),
                  begin=item, end=item + 0xE7)
    c.call(0x429F20, ui)
    assert any(address == item + 0x46 for address, pc in stale_reads)
    assert tuple(c.get(ui + x) for x in (0x12E8, 0x12F0, 0x1800)) == (
        0, 0, item)
    print("shop close/cursor cancel:", "selection retained",
          "stale reads", len(stale_reads),
          "cursor pointers after generic cancel", (0, 0, hex(item)))


def case_close_event20_then_refresh():
    """Check the real cancel event before stock replacement in synthetic cursor state."""
    c, ui, player_bag, potion, requests = prepare()
    item = apply_stock(c, stock_wire(STOCK_ID), EVENT)
    player = c.get(OBJ + 0x48)
    c.put(ui + 0x118C, ui + 0x3000)
    c.put(ui + 0x11AC, ui + 0x3004)
    c.put(ui + 0x122C, ui + 0x3100)
    c.put(ui + 0x11A8, ui + 0x3200)
    c.put(ui + 0x3200, 1)
    for offset in (0x12E8, 0x12F0, 0x1800):
        c.put(ui + offset, item)
    c.call(0x428610, ui)
    assert tuple(c.get(ui + x) for x in (0x12E8, 0x12F0, 0x1800)) == (
        item, item, item)
    cancel_visits = []
    c.uc.hook_add(UC_HOOK_CODE,
                  lambda uc, address, size, unused: cancel_visits.append(address),
                  begin=0x429420, end=0x429420)
    NativeInventoryTests().dispatch(c, player, [
        event(player, 0x20, struct.pack('<IIIII', UNASSIGNED_ID,
                                       UNASSIGNED_ID, 191, 1, player))
    ])
    assert cancel_visits == [0x429420], cancel_visits
    cursors = tuple(c.get(ui + x) for x in (0x12E8, 0x12F0, 0x1800))
    assert cursors == (0, 0, 0), cursors
    replacement = apply_stock(c, stock_wire(STOCK_ID), EVENT + 0x2000)
    assert replacement != item
    stale_reads = []
    c.uc.hook_add(UC_HOOK_MEM_READ,
                  lambda uc, access, address, size, value, data:
                  stale_reads.append((address, uc.reg_read(UC_X86_REG_EIP))),
                  begin=item, end=item + 0xE7)
    c.call(0x429F20, ui)
    assert stale_reads == [], stale_reads
    assert c.get(player_bag + 41 * 4) == potion
    print("shop close/event20/refresh:", hex(item), "->", hex(replacement),
          "event20 cancel", hex(cancel_visits[0]), "cursor pointers", cursors,
          "old reads after refresh", len(stale_reads))


def case_gold_inventory_sum():
    c, ui, bag, potion, requests = prepare()
    player = c.get(OBJ + 0x48)
    assert c.call(0x47C760, OBJ, [0]) == 0
    writer = NativeCodec()
    values = {8: player, 0x380: 0x513AE0,
              0x384: OBJ + 0x7000, 0x388: 42, 0x38C: 42}
    for slot, (wire_id, definition_id, quantity) in enumerate((
        (100_000_101, 5, 3), (100_000_102, 597, 2)
    )):
        values[0x0C + 4 * slot] = wire_id
        values[0x108 + 2 * slot] = (definition_id, 2)
        values[0xB4 + 2 * slot] = (quantity, 2)
    for slot in range(42):
        values[0x7000 + 4 * slot] = writer.get(0x55C1BC)
    wire = writer.player(values, address=0x457B00)
    c.put(EVENT + 0x380, 0x513AE0)
    c.uc.mem_write(BUF, wire)
    c.put(ARC + 0x14, 1)
    c.put(ARC + 0x24, BUF + 1)
    c.put(ARC + 0x28, BUF + len(wire))
    c.reading = True
    c.call(0x457B00, EVENT, [ARC])
    assert c.get(ARC + 0x24) == BUF + len(wire)
    c.reading = False
    c.call(0x44B1F0, 0x58CC88, [EVENT, 1])
    assert c.get(bag) and c.get(bag + 4)
    assert c.call(0x47C760, OBJ, [0]) == 20_003
    c.put(OBJ + 0x45A6, 999, 2)
    assert c.call(0x47C760, OBJ, [0]) == 20_003
    print("gold inventory sum:", 3, "+", 2, "* 10000 =", 20_003)


def case_add_gold_request():
    player_id = 100_000_000
    amount = 750
    writer = NativeCodec()
    wire = writer.player({8: player_id, 0x0C: amount, 0x10: 0},
                         address=0x4573A0)
    assert wire == struct.pack("<IBIII", 0x32B, 0, player_id, amount, 0)
    print("AddGoldNum writer:", wire.hex(" "))


def corpse_fixture(definition=135, creature=205):
    """Synthetic dead fowl container; original UI, wire and item handlers run.

    Creature movement/rendering is outside this container fixture's scope.
    The already audited shop fixture supplies native container owner links.
    """
    sys.path.insert(0, str(ROOT / 'inspection/astra-first-skill'))
    from probe_skill_integration import SkillCodec
    c, ui, player_bag, potion, requests = prepare(capture_buy_request=False)
    c.put(OBJ, 0x5101E0)
    c.put(NPC, 0x5101E0)
    c.put(NPC + 0x3D0D, 1, 1)
    c.put(NPC + 0x20, creature, 2)
    c.put(NPC + 0x45A0, creature, 2)
    c.put(NPC + 0x66, 0, 2)
    c.reading = False
    SkillCodec.capture_transport(c)
    # Actual independent panel state words; no OS window is created.
    for i, offset in enumerate((0x1184,0x1188,0x118C,0x1190,0x11A4,
                                0x11A8,0x11AC,0x11BC,0x11C4,0x11C8,0x11CC)):
        c.put(ui + offset, 0x150E000 + 4*i)
    # Panel position/layout only; owner selection and stock request run.
    c.uc.hook_add(UC_HOOK_CODE, lambda *a: c.ret(4),
                  begin=0x4280B0, end=0x4280B0)
    c.call(0x428F40, ui, [NPC, 1])
    assert c.get(c.get(ui + 0x11A4)) == 1
    assert c.get(ui + 0x12E4) == NPC
    assert c.outbound == [struct.pack('<II', 0x24B, 0x400000),
                          struct.pack('<II', 0x32C, OWNER)], c.outbound
    # Production food uses its unmodified palette (color 0).
    wire = stock_wire(STOCK_ID, definition, 1, color=0)
    NativeInventoryTests().dispatch(c, c.get(OBJ + 0x48), [
        event(OWNER, 0x46, wire[1:])])
    item = c.get(BAG)
    assert item and c.get(item + 0x48) == STOCK_ID
    assert c.get(item + 0x98) == NPC + 0x4048
    return c, ui, player_bag, item, potion


def case_corpse_transfer(destination=0, slot=0, definition=135, creature=205):
    c, ui, player_bag, item, potion = corpse_fixture(definition, creature)
    player = c.get(OBJ + 0x48)
    c.call(0x449940, 0x58CC88, [item, 0])
    pickup = c.outbound[-1]
    assert pickup == struct.pack('<IBIIIII', 0x23E, 0, STOCK_ID,
                                STOCK_ID, definition, 0, OWNER), pickup.hex()
    NativeInventoryTests().dispatch(c, player, [event(player, 0x20,
        struct.pack('<IIIII', STOCK_ID, STOCK_ID, definition, 1, OWNER))])
    assert c.get(ui + 0x12E8) == item
    # Cancel a held corpse item before rebuilding its stock, as production does.
    NativeInventoryTests().dispatch(c, player, [
        event(player, 0x39, struct.pack('<II', STOCK_ID, 1)),
        event(player, 0x20, struct.pack('<IIIII', UNASSIGNED_ID,
                                       UNASSIGNED_ID, definition, 1, OWNER))])
    assert tuple(c.get(ui + o) for o in (0x12E8,0x12F0,0x1800)) == (0,0,0)
    assert c.get(BAG) == item and c.get(item + 0x98) == NPC + 0x4048
    assert c.uc.mem_read(item + 0x46, 1)[0] & 4 == 0
    wire = stock_wire(STOCK_ID, definition, 1, color=0)
    NativeInventoryTests().dispatch(c, player, [event(OWNER, 0x46, wire[1:])])
    item = c.get(BAG)
    assert item and c.get(item + 0x48) == STOCK_ID
    c.call(0x449940, 0x58CC88, [item, 0])
    assert c.outbound[-1] == pickup
    NativeInventoryTests().dispatch(c, player, [event(player, 0x20,
        struct.pack('<IIIII', STOCK_ID, STOCK_ID, definition, 1, OWNER))])
    assert c.get(ui + 0x12E8) == item
    c.call(0x4497B0, 0x58CC88, [item, 0, 0, destination, slot])
    place = c.outbound[-1]
    assert place == struct.pack('<IBIIBBBB', 0x232, 0, STOCK_ID,
                                UNASSIGNED_ID, 0, destination, slot, 1), place.hex()
    NativeInventoryTests().dispatch(c, player, [event(player, 0x0E, place[5:])])
    array = player_bag if destination == 0 else c.get(OBJ + 0x4298)
    target_slot = 1 if destination == 0 else slot
    assert c.get(array + target_slot*4) == item
    assert c.get(BAG) == 0
    assert c.get(item + 0x98) == OBJ + (0x4048 if destination == 0 else 0x4218)
    assert c.call(0x4CCA00, 0x58CD28, [STOCK_ID]) == item
    assert tuple(c.get(ui + o) for o in (0x12E8,0x12F0,0x1800)) == (0,0,0)
    assert c.get(player_bag + 41*4) == potion
    print('corpse transfer:', destination, target_slot, pickup.hex(), place.hex())


def case_dual_stock():
    """Original multi-item stock, numeric prices and selected-item purchase.

    No patched guard or visual click is claimed here. Both slot orderings and
    an empty first slot keep native selection tied to the chosen item.
    """
    from shop_coin_probe import render_numbers, sender_boundary
    outcomes = []
    for rows in ([(0, STOCK_ID, 191, 2, 0), (1, OTHER_ID, 193, 5, 0)],
                 [(0, STOCK_ID, 193, 4, 0), (1, OTHER_ID, 191, 3, 0)],
                 [(1, OTHER_ID, 193, 5, 0)]):
        c, ui, bag, potion, _ = prepare(capture_buy_request=False)
        boundary = sender_boundary(c)
        wire = stock_wire_rows(rows)
        apply_stock(c, wire, EVENT)
        assert len(wire) == 763
        selected = []
        for slot, oid, definition, maximum, color in rows:
            item = c.get(BAG + 4 * slot)
            assert item and c.get(item + 0x48) == oid
            assert int.from_bytes(c.uc.mem_read(item + 0x22, 2), 'little') == definition
            assert int.from_bytes(c.uc.mem_read(item + 0x9c, 2), 'little') == maximum
            assert c.get(item + 0x98) == NPC + 0x4048
            c.put(ui + 0x112C, slot); c.put(ui + 0x1130, oid)
            c.put(ui + 0x1128, maximum)
            shown = render_numbers(c, ui, 0x42FDD4, 0x42FF3A)
            expected_price = {191: 25, 193: 35}[definition] * maximum
            prices = [row[3] for row in shown if row[0] == '0x42a110' and row[1] in (0x104, 0x103)]
            assert prices == [expected_price] * 2, shown
            confirm(c, ui)
            purchase = struct.pack('<IB6I', 0x221, 0, oid, 0, definition, maximum, OWNER, color)
            assert boundary['sent'][-1] == purchase
            selected.append(dict(slot=slot, definition=definition, total=expected_price, purchase=purchase.hex()))
        assert len(boundary['sent']) == len(rows)
        # A two-product replacement must cancel a held MP cursor before freeing
        # the stock, including when slot zero was empty.
        mp_slot = next(slot for slot, _, definition, _, _ in rows if definition == 193)
        held = c.get(BAG + 4 * mp_slot)
        for offset in (0x12E8, 0x12F0, 0x1800): c.put(ui + offset, held)
        player = c.get(OBJ + 0x48)
        NativeInventoryTests().dispatch(c, player, [event(player, 0x20,
            struct.pack('<IIIII', UNASSIGNED_ID, UNASSIGNED_ID, 193, 1, player))])
        assert tuple(c.get(ui + offset) for offset in (0x12E8, 0x12F0, 0x1800)) == (0, 0, 0)
        apply_stock(c, stock_wire(None), EVENT + 0x2000)
        assert all(c.get(BAG + slot * 4) == 0 for slot in (0, 1))
        assert c.get(bag + 41 * 4) == potion
        outcomes.append(dict(rows=rows, native_stock=wire.hex(), selected=selected, empty_after_cancel=True))
    return dict(cases=outcomes, boundaries='Injected row indexes; original stock writer/reader/dispatcher, numeric prices and confirm/send only. No GUI, visual click, audio, client guard or server purchase integration.')


def case_magic_potion():
    """193's changed semantics, using existing inventory/shop native fixtures.

    Selection indexes and item-use action arguments are injected: this is not
    a pixel-click or audio test. No production serializer/allowlist is changed.
    """
    from shop_coin_probe import render_numbers, sender_boundary, coin_event
    from test_native_protocol import NativeProtocolTests
    from world_protocol import mana, parse_action
    from test_client_shop_patch import ShopHarness, build_runtime
    from shop_protocol import control
    from resource_catalog import read_archive, SOURCE
    from world_protocol import map_item_id
    sys.path.insert(0, str(ROOT / 'inspection/astra-first-skill'))
    from probe_skill_integration import prepared
    import hashlib

    archive = SOURCE.read_bytes()
    entries = read_archive(archive)
    source = {}
    for name in ('definearcane.h', 'property.inc'):
        matches = [(i, line) for i, line in enumerate(
            entries[name]['raw'].decode('cp949').splitlines(), 1)
            if 'II_POT_LOWMAGICPOTION' in line]
        assert len(matches) == 1
        source[name] = dict(line=matches[0][0], text=matches[0][1])
    assert '193' in source['definearcane.h']['text']
    assert all(word in source['property.inc']['text'] for word in
               ('DST_CURRENT_MP', '56', '350', 'IK_POTION', 'WUI_NOW'))

    c, ui, bag, potion, _ = prepare(capture_buy_request=False)
    boundary = sender_boundary(c)
    stock = apply_stock(c, stock_wire(STOCK_ID, 193, 5, 0), EVENT)
    assert c.call(0x4703E0, stock) == 350
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    totals = []
    for quantity in range(1, 6):
        c.put(ui + 0x1128, quantity)
        shown = render_numbers(c, ui, 0x42FDD4, 0x42FF3A)
        prices = [row[3] for row in shown if row[0] == '0x42a110'
                  and row[1] in (0x104, 0x103)]
        assert prices == [35 * quantity] * 2, shown
        totals.append(prices[0])
    c.put(ui + 0x1128, 3)
    confirm(c, ui)
    purchase = struct.pack('<IB6I', 0x221, 0, STOCK_ID, 0, 193, 3,
                           c.get(NPC + 0x48), 0)
    assert boundary['sent'] == [purchase]
    decoded, _ = NativeCodec().read_packet(purchase, 0x454150)
    assert struct.unpack_from('<6I', decoded, 8) == (
        STOCK_ID, 0, 193, 3, c.get(NPC + 0x48), 0)
    assert c.get(bag + 41 * 4) == potion

    # The currently shipped local SHOP guard is deliberately HP-only. Prove
    # that sending new stock alone cannot enable purchase; do not weaken it.
    h = ShopHarness(build_runtime())
    h.wallet()
    h.open()
    h.feed(control(7, h.player, 1, 750, epoch=1,
                   npc=h.c.get(NPC + 0x48), stock=STOCK_ID, maximum=3))
    apply_stock(h.c, stock_wire(STOCK_ID, 193, 3, 0), EVENT)
    h.c.put(h.ui + 0x1128, 1)
    h.c.put(h.ui + 0x112C, 0)
    h.c.put(h.ui + 0x1130, STOCK_ID)
    before = len(h.requests)
    confirm(h.c, h.ui)
    assert len(h.requests) == before

    consumption = []
    for destination, slot in ((0, 1), (2, 20)):
        character = NativeProtocolTests().character()
        character['items'] = [
            dict(wire_id=map_item_id(character), definition_id=803, quantity=1,
                 container=0, slot=0, color=0),
            dict(wire_id=100_000_000, definition_id=191, quantity=1,
                 container=0, slot=41, color=0),
        ]
        c, character = prepared(character)
        actor = c.actor
        player = character['object_id']
        ui = OBJ + 0xc000
        # Event22 requires the owner's active-field token. This is the same
        # isolated field identity used by NativeInventoryTests, not a map loop.
        c.put(actor + 0x34, OBJ + 0xd000)
        c.put(0x58cce4, OBJ + 0xd000)
        bag = c.get(actor + 0x40c8)
        hp_potion = c.get(bag + 41 * 4)
        for address, cleanup in ((0x430df0, 8), (0x4030c0, 4), (0x46f800, 0),
                                 (0x449fb0, 4), (0x41a7f0, 0), (0x489e60, 8),
                                 (0x468ad0, 0)):
            c.uc.hook_add(UC_HOOK_CODE, lambda *args, n=cleanup: c.ret(n),
                          begin=address, end=address)
        oid = 100_000_193
        c.dispatch(player, [coin_event(player, 193, oid, 2)])
        item = c.get(bag + 4)
        assert item and c.get(item + 0x48) == oid
        assert int.from_bytes(c.uc.mem_read(item + 0x22, 2), 'little') == 193
        if destination == 2:
            c.dispatch(player, [
                event(player, 0x20, struct.pack('<IIIII', oid, oid, 193, 2, player)),
                event(player, 0x0e, struct.pack('<IIBBBB', oid, UNASSIGNED_ID, 0, 2, slot, 1)),
            ])
        array = bag if destination == 0 else c.get(actor + 0x4298)
        assert c.get(array + slot * 4) == item
        protocol = NativeProtocolTests()
        protocol.codec = NativeCodec()
        request = protocol.native_action(4, args=[(5, oid)])
        assert parse_action(request)['args'] == [(5, oid)]
        assert c.call(0x482a70, actor) == 51
        c.put(actor + 0x4500, 1)
        hp_before = int.from_bytes(c.uc.mem_read(actor + 0x66, 2), 'little')
        cancel = event(player, 0x20, struct.pack('<IIIII',
                       UNASSIGNED_ID, UNASSIGNED_ID, 193, 2, player))
        c.dispatch(player, [cancel,
            event(player, 0x39, struct.pack('<II', oid, 1)), mana(player, 35)])
        assert c.get(actor + 0x4500) == 35
        assert int.from_bytes(c.uc.mem_read(item + 0x9c, 2), 'little') == 1
        assert c.call(0x4CCA00, 0x58CD28, [oid]) == item
        for offset in (0x12E8, 0x12F0, 0x1800):
            c.put(ui + offset, item)
        c.dispatch(player, [cancel,
            event(player, 0x22, struct.pack('<I', oid)), mana(player, 40)])
        assert c.get(actor + 0x4500) == 40
        assert c.get(array + slot * 4) == 0, {
            'container': destination, 'slot_pointer': hex(c.get(array + slot * 4)),
            'item_owner': hex(c.get(item + 0x98)), 'item_field': hex(c.get(item + 0x34)),
            'item_removed': c.uc.mem_read(item + 0x30, 1)[0],
            'container_owner': hex(c.get(actor + (0x4048 if destination == 0 else 0x4218) + 0x98)),
        }
        assert c.call(0x4CCA00, 0x58CD28, [oid]) == 0
        assert tuple(c.get(ui + o) for o in (0x12E8, 0x12F0, 0x1800)) == (0, 0, 0)
        assert int.from_bytes(c.uc.mem_read(actor + 0x66, 2), 'little') == hp_before
        assert c.get(bag + 41 * 4) == hp_potion
        reads = []
        c.uc.hook_add(UC_HOOK_MEM_READ,
            lambda uc, access, address, size, value, data: reads.append(address),
            begin=item, end=item + 0xE7)
        c.call(0x429F20, ui)
        assert reads == []
        consumption.append(dict(container=destination, slot=slot,
                                request=request.hex(), remaining_mp=40,
                                stale_reads=len(reads), hp_preserved=True))
    return dict(source_sha256=hashlib.sha256(archive).hexdigest(), source=source,
                definition=193, raw_price=350, displayed_totals=totals,
                purchase=purchase.hex(), current_shop_guard_rejects=True,
                consumption=consumption,
                boundaries='Injected selection/action arguments and active-field identity token; real actor constructor/reader/recomputation/maxMP getter51 and MP clamp; numeric draw capture; no pixels, audio, GUI, actual saves or original server recovery arithmetic.')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--magic-potion', action='store_true')
    parser.add_argument('--dual-stock', action='store_true')
    parser.add_argument('--output', type=Path)
    options = parser.parse_args()
    if options.magic_potion or options.dual_stock:
        result = case_dual_stock() if options.dual_stock else case_magic_potion()
        text = json.dumps(result, ensure_ascii=False, indent=2)
        if options.output:
            options.output.write_text(text + '\n', encoding='utf-8')
        print(text)
    else:
        case_same_id()
        case_changed_id()
        case_close_does_not_cancel_cursor()
        case_close_event20_then_refresh()
        case_gold_inventory_sum()
        case_add_gold_request()
        case_corpse_transfer()
        case_corpse_transfer(2,20)
