"""One-off isolated native shop selection / event46 refresh probe.

Run from repository root: python inspection/shop-protocol-research/shop_refresh_probe.py
Never starts Main.exe, the game GUI, or a real save database.
"""

import struct
import sys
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
    writer = NativeCodec()
    values = {8: OWNER, 0x380: 0x513AE0}
    if product_id is not None:
        values.update({
            0x0C: product_id,
            0x108: (definition_id, 2),
            0xB4: (quantity, 2),
            0x15C: (color, 1),
            0x384: OBJ + 0x7000,
            0x388: 42,
            0x38C: 42,
        })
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


def corpse_fixture():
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
    c.put(NPC + 0x20, 205, 2)
    c.put(NPC + 0x45A0, 205, 2)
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
    wire = stock_wire(STOCK_ID, 135, 1, color=0)
    NativeInventoryTests().dispatch(c, c.get(OBJ + 0x48), [
        event(OWNER, 0x46, wire[1:])])
    item = c.get(BAG)
    assert item and c.get(item + 0x48) == STOCK_ID
    assert c.get(item + 0x98) == NPC + 0x4048
    return c, ui, player_bag, item, potion


def case_corpse_transfer(destination=0, slot=0):
    c, ui, player_bag, item, potion = corpse_fixture()
    player = c.get(OBJ + 0x48)
    c.call(0x449940, 0x58CC88, [item, 0])
    pickup = c.outbound[-1]
    assert pickup == struct.pack('<IBIIIII', 0x23E, 0, STOCK_ID,
                                STOCK_ID, 135, 0, OWNER), pickup.hex()
    NativeInventoryTests().dispatch(c, player, [event(player, 0x20,
        struct.pack('<IIIII', STOCK_ID, STOCK_ID, 135, 1, OWNER))])
    assert c.get(ui + 0x12E8) == item
    # Cancel a held corpse item before rebuilding its stock, as production does.
    NativeInventoryTests().dispatch(c, player, [
        event(player, 0x39, struct.pack('<II', STOCK_ID, 1)),
        event(player, 0x20, struct.pack('<IIIII', UNASSIGNED_ID,
                                       UNASSIGNED_ID, 135, 1, OWNER))])
    assert tuple(c.get(ui + o) for o in (0x12E8,0x12F0,0x1800)) == (0,0,0)
    assert c.get(BAG) == item and c.get(item + 0x98) == NPC + 0x4048
    assert c.uc.mem_read(item + 0x46, 1)[0] & 4 == 0
    wire = stock_wire(STOCK_ID, 135, 1, color=0)
    NativeInventoryTests().dispatch(c, player, [event(OWNER, 0x46, wire[1:])])
    item = c.get(BAG)
    assert item and c.get(item + 0x48) == STOCK_ID
    c.call(0x449940, 0x58CC88, [item, 0])
    assert c.outbound[-1] == pickup
    NativeInventoryTests().dispatch(c, player, [event(player, 0x20,
        struct.pack('<IIIII', STOCK_ID, STOCK_ID, 135, 1, OWNER))])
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


if __name__ == "__main__":
    case_same_id()
    case_changed_id()
    case_close_does_not_cancel_cursor()
    case_close_event20_then_refresh()
    case_gold_inventory_sum()
    case_add_gold_request()
    case_corpse_transfer()
    case_corpse_transfer(2,20)
