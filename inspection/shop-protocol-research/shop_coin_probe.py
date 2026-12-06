"""One-off isolated original-code shop sender and coin codec probe.

Run from repository root: python inspection/shop-protocol-research/shop_coin_probe.py
Never starts Main.exe, the game GUI, or a real save database.
"""

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from native_codec import NativeCodec, OBJ, ARC, BUF, STACK
from shop_refresh_probe import prepare, apply_stock, stock_wire, STOCK_ID, NPC, EVENT
from test_native_inventory import NativeInventoryTests
from test_native_protocol import NativeProtocolTests
from character_store import NPC_CONFIG
from local_world import LocalWorld
from resource_catalog import read_archive, tokenize
from world_protocol import UNASSIGNED_ID, event, serialize_player
from world_protocol import live_item_add
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import (UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EIP,
                               UC_X86_REG_ESI, UC_X86_REG_ESP)


def sender_boundary(c,allow_stack_send=False):
    """Use original request constructors/writers, replacing only MFC I/O and transport."""
    state = {"archive": None, "sent": [], "visits": []}

    def visit(uc, pc, size, unused):
        state["visits"].append(hex(pc))
    for address in (0x449AA0, 0x449B39, 0x4540F0, 0x454150,
                    0x4703E0, 0x47C760,
                    0x449BE0, 0x449C71, 0x4545C0, 0x454620):
        c.uc.hook_add(UC_HOOK_CODE, visit, begin=address, end=address)

    def hook(address, cleanup, result=0):
        def run(uc, pc, size, unused):
            c.ret(cleanup, result)
        c.uc.hook_add(UC_HOOK_CODE, run, begin=address, end=address)

    def archive(uc, pc, size, unused):
        target = uc.reg_read(UC_X86_REG_ECX)
        state["archive"] = target
        c.put(target + 0x14, 0)
        c.put(target + 0x24, BUF)
        c.put(target + 0x28, BUF + 0x100000)
        c.ret(16, target)

    def length(uc, pc, size, unused):
        pointer = state["archive"]
        assert pointer
        c.ret(0, c.get(pointer + 0x24) - BUF)

    def send(uc, pc, size, unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        source, count, flag = (c.get(sp + offset) for offset in (4, 8, 12))
        assert (source == BUF or allow_stack_send and STACK<=source<STACK+0x100000-count) and flag == 1
        state["sent"].append(bytes(uc.mem_read(source, count)))
        c.ret(12, 1)

    for address, cleanup, result in (
        (0x4F5F59, 4, 0), (0x4F530B, 0, 0),
        (0x4F5FF3, 0, 0), (0x4F5283, 0, 0),
        (0x4D84B4, 0, 0), (0x454140, 0, 0), (0x454610, 0, 0),
    ):
        hook(address, cleanup, result)
    c.uc.hook_add(UC_HOOK_CODE, archive, begin=0x4F51A7, end=0x4F51A7)
    c.uc.hook_add(UC_HOOK_CODE, length, begin=0x4EDB98, end=0x4EDB98)
    hook(0x4F5FE1, 0, BUF)
    state['transport_hook']=c.uc.hook_add(UC_HOOK_CODE, send, begin=0x432900, end=0x432900)
    return state


def case_buy_zero_gold():
    c, ui, bag, potion, _ = prepare(capture_buy_request=False)
    boundary = sender_boundary(c)
    sent = boundary["sent"]
    stock = apply_stock(c, stock_wire(STOCK_ID), EVENT)
    assert c.get(stock + 0x34) == 0
    assert c.call(0x47C760, OBJ, [0]) == 0
    boundary["visits"].clear()
    c.put(ui + 0x1128, 3)
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    print("buy-visits:", boundary["visits"])
    assert len(sent) == 1
    assert sent[0] == struct.pack("<IB6I", 0x221, 0, STOCK_ID, 0, 191, 3,
                                  c.get(NPC + 0x48), 2)
    assert "0x4703e0" not in boundary["visits"]
    assert "0x47c760" not in boundary["visits"]
    assert c.call(0x47C760, OBJ, [0]) == 0
    assert int.from_bytes(c.uc.mem_read(stock + 0x9C, 2), "little") == 5
    print("buy-zero-gold:", len(sent[0]), sent[0].hex(" "))
    first = sent[0]
    decoded, _ = NativeCodec().read_packet(first, 0x454150)
    assert struct.unpack_from("<6I", decoded, 8) == (
        STOCK_ID, 0, 191, 3, c.get(NPC + 0x48), 2)
    sent.clear()
    c.put(ui + 0x1128, 0)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert sent == []
    c.put(ui + 0x1128, 6)  # Synthetic prepared state, above the offer's count 5.
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert len(sent) == 1 and struct.unpack_from("<I", sent[0], 17)[0] == 6
    sent.clear()
    c.put(ui + 0x1128, 3)
    c.put(stock + 0x34, 1)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert sent == []
    print("buy-guards:", "zero quantity blocked; prepared 6 > stock 5 sent;",
          "item+34 nonzero blocked")
    return first


def case_sell():
    c, ui, bag, potion, _ = prepare(capture_buy_request=False)
    boundary = sender_boundary(c)
    sent = boundary["sent"]
    c.put(ui + 0x12E4, NPC)
    c.put(ui + 0x112C, 41)
    c.put(ui + 0x1128, 1)
    assert c.get(bag + 41 * 4) == potion
    assert c.get(potion + 0x48) == 100_000_000
    c.call(0x42D400, ui, [0, 0, 0, 0x384])
    assert len(sent) == 1
    assert sent[0] == struct.pack("<IB5I", 0x222, 0, c.get(potion + 0x48),
                                  0, 191, 1, c.get(NPC + 0x48))
    assert boundary["visits"] == ["0x449be0", "0x449c71", "0x4545c0", "0x454620"]
    print("sell:", len(sent[0]), sent[0].hex(" "))
    first = sent[0]
    decoded, _ = NativeCodec().read_packet(first, 0x454620)
    assert struct.unpack_from("<5I", decoded, 8) == (
        c.get(potion + 0x48), 0, 191, 1, c.get(NPC + 0x48))
    sent.clear()
    c.put(ui + 0x1128, 0)
    c.call(0x42D400, ui, [0, 0, 0, 0x384])
    assert sent == []
    c.put(ui + 0x1128, 1)
    c.put(potion + 0x46, c.uc.mem_read(potion + 0x46, 1)[0] | 4, 1)
    c.call(0x42D400, ui, [0, 0, 0, 0x384])
    assert sent == []
    c.put(potion + 0x46, c.uc.mem_read(potion + 0x46, 1)[0] & ~4, 1)
    c.put(ui + 0x1128, 2)  # Synthetic prepared state, above owned count 1.
    c.call(0x42D400, ui, [0, 0, 0, 0x384])
    assert len(sent) == 1 and struct.unpack_from("<I", sent[0], 17)[0] == 2
    sent.clear()
    c.put(ui + 0x1128, 1)
    c.put(potion + 0x34, 1)
    c.call(0x42D400, ui, [0, 0, 0, 0x384])
    assert sent == []
    print("sell-guards:", "zero quantity and held blocked;",
          "prepared 2 > owned 1 sent; item+34 nonzero blocked")
    return first


def case_coin_full_codec():
    NativeProtocolTests.setUpClass()
    source = NativeProtocolTests().character()
    source["items"] = [
        dict(wire_id=80_000_001, definition_id=5, quantity=9999,
             container=0, slot=0, color=0),
        dict(wire_id=80_000_002, definition_id=597, quantity=5,
             container=2, slot=0, color=0),
    ]
    wire = NativeProtocolTests().native_character(source)
    c = NativeCodec()
    c.read_player(wire)
    bag, quick = c.get(OBJ + 0x40C8), c.get(OBJ + 0x4298)
    gold, bullion = c.get(bag), c.get(quick)
    assert c.get(gold + 0x48) == 80_000_001
    assert c.get(bullion + 0x48) == 80_000_002
    assert [int.from_bytes(c.uc.mem_read(item + 0x9C, 2), "little")
            for item in (gold, bullion)] == [9999, 5]
    assert c.call(0x47C760, OBJ, [0]) == 59_999
    extra = OBJ + 0x9200
    extra_array = OBJ + 0x9300
    c.uc.mem_write(extra, bytes(c.uc.mem_read(gold, 0xE8)))
    c.put(extra + 0x48, 80_000_003)
    c.put(extra + 0x9C, 7, 2)
    c.put(OBJ + 0x4380, extra_array)
    c.put(OBJ + 0x4384, 1)
    c.put(extra_array, extra)
    assert c.call(0x47C760, OBJ, [0]) == 59_999
    assert c.call(0x47C760, OBJ, [1]) == 60_006
    c.put(bullion + 0x46, c.uc.mem_read(bullion + 0x46, 1)[0] | 4, 1)
    assert c.call(0x47C760, OBJ, [0]) == 9999
    c.put(bullion + 0x46, c.uc.mem_read(bullion + 0x46, 1)[0] & ~4, 1)
    rows = tokenize(read_archive((ROOT / "runtime/Arcane.res").read_bytes())
                    ["property.inc"]["raw"])
    max_stack = {tokens[0]["value"]: int(tokens[3]["value"])
                 for tokens in rows if tokens and tokens[0]["value"] in
                 ("II_GOLD", "II_GEM_GOLD_BULLION")}
    assert max_stack == {"II_GOLD": 9999, "II_GEM_GOLD_BULLION": 5}
    print("full-coin-codec:", len(wire), "bag gold", hex(gold), "9999",
          "quick bullion", hex(bullion), "5", "sum", 59_999,
          "extra arg0/arg1", "59999/60006", "max stacks", max_stack)


def coin_event(player, definition, wire_id, quantity):
    wire = NativeCodec().player({8: UNASSIGNED_ID, 12: wire_id,
                                 16: definition, 20: quantity,
                                 24: player, 28: 0}, address=0x454370)
    assert wire == bytes([0x21]) + struct.pack("<6I", UNASSIGNED_ID,
                       wire_id, definition, quantity, player, 0)
    return event(player, 0x21, wire[1:])


def hud_gold(c, ui):
    """Execute the original render slice through SumGold and both number calls."""
    shown = []

    def capture(uc, address, size, unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        shown.append((c.get(sp + 8), c.get(sp + 16)))
        c.ret(20)

    handle = c.uc.hook_add(UC_HOOK_CODE, capture,
                           begin=0x42A110, end=0x42A110)
    c.put(0x58CCC0, OBJ)
    c.uc.reg_write(UC_X86_REG_ESP, 0x20EFFF0)
    c.uc.reg_write(UC_X86_REG_ESI, ui)
    c.uc.reg_write(UC_X86_REG_EBX, 0)
    c.uc.emu_start(0x42FEFE, 0x42FF3A, count=100000)
    assert c.uc.reg_read(UC_X86_REG_EIP) == 0x42FF3A
    c.uc.hook_del(handle)
    assert len(shown) == 2 and shown[0][1] == shown[1][1]
    return shown


def render_numbers(c, ui, start, end):
    """Run a bounded render slice; capture original number/text draw arguments."""
    shown = []

    def capture(uc, address, size, unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        shown.append((hex(address), c.get(sp + 8), c.get(sp + 12),
                      c.get(sp + 16), c.get(sp + 20)))
        c.ret(20)

    handles = [c.uc.hook_add(UC_HOOK_CODE, capture, begin=address, end=address)
               for address in (0x42A110, 0x42A190)]
    c.put(0x58CCC0, OBJ)
    c.uc.reg_write(UC_X86_REG_ESP, 0x20EFFF0)
    c.uc.reg_write(UC_X86_REG_ESI, ui)
    c.uc.reg_write(UC_X86_REG_EBX, 0)
    c.uc.emu_start(start, end, count=100000)
    assert c.uc.reg_read(UC_X86_REG_EIP) == end
    for handle in handles:
        c.uc.hook_del(handle)
    return shown


def case_buy_render():
    c, ui, _, _, _ = prepare()
    stock = apply_stock(c, stock_wire(STOCK_ID), EVENT)
    assert c.get(NPC + 0x454C) == 0
    assert c.get(stock + 0xD0) == 0
    assert c.call(0x47CD20, c.get(OBJ + 0x49D0), [0x4C6]) == 0
    assert c.call(0x4703E0, stock) == 250
    prop = c.call(0x46A9D0, stock)
    assert c.get(prop + 4) == 191 and c.get(prop + 0xBC) == 250
    c.put(ui + 0x112C, 0)
    c.put(ui + 0x1130, STOCK_ID)
    for quantity in range(1, 6):
        c.put(ui + 0x1128, quantity)
        shown = render_numbers(c, ui, 0x42FDD4, 0x42FF3A)
        price = [row[3] for row in shown if row[0] == "0x42a110"
                 and row[1] in (0x104, 0x103)]
        gold = [row[3] for row in shown if row[0] == "0x42a110"
                and row[1] in (0x147, 0x146)]
        assert price == [25 * quantity, 25 * quantity], (quantity, shown)
        assert gold == [0, 0], (quantity, shown)
        print("buy-render:", "raw_unit", 250, "quantity", quantity,
              "display_total", price[0], "gold", gold[0], "draws", shown)


def case_sell_food_render():
    tests = NativeInventoryTests()
    c, ui, _, _, _ = prepare()
    player = c.get(OBJ + 0x48)
    food = dict(wire_id=100_000_100, definition_id=135, quantity=1,
                container=0, slot=1, color=0)
    tests.dispatch(c, player, [live_item_add(player, food)])
    bag = c.get(OBJ + 0x40C8)
    item = c.get(bag + 4)
    assert c.get(item + 0x48) == food["wire_id"]
    assert c.get(item + 0xD0) == 0
    assert c.call(0x47CD20, c.get(OBJ + 0x49D0), [0x4C6]) == 0
    assert c.call(0x4703E0, item) == 220
    prop = c.call(0x46A9D0, item)
    assert c.get(prop + 4) == 135 and c.get(prop + 0xBC) == 220
    c.put(ui + 0x119C, ui + 0x3200)
    c.put(ui + 0x3200, 1)
    c.put(ui + 0x112C, 1)
    c.put(ui + 0x1128, 1)
    shown = render_numbers(c, ui, 0x42FF3A, 0x43008D)
    sale = [row[3] for row in shown if row[0] == "0x42a110"
            and row[1] in (0x109, 0x108)]
    gold = [row[3] for row in shown if row[0] == "0x42a110"
            and row[1] in (0x13D, 0x13C)]
    assert sale == [8, 8] and gold == [0, 0], shown
    print("sell-food-render:", "raw_unit", 220, "quantity", 1,
          "display_total", sale[0], "local_server_unit", 110,
          "gold", gold[0], "draws", shown)


def case_sell_potion_render():
    c, ui, bag, potion, _ = prepare()
    assert c.get(bag + 41 * 4) == potion
    assert c.call(0x4703E0, potion) == 250
    c.put(ui + 0x119C, ui + 0x3200)
    c.put(ui + 0x3200, 1)
    c.put(ui + 0x112C, 41)
    c.put(ui + 0x1128, 1)
    shown = render_numbers(c, ui, 0x42FF3A, 0x43008D)
    sale = [row[3] for row in shown if row[0] == "0x42a110"
            and row[1] in (0x109, 0x108)]
    assert sale == [10, 10], shown
    print("sell-potion-render:", "raw_unit", 250, "quantity", 1,
          "display_total", sale[0], "local_server_unit", 125)


def case_local_npc_price_context():
    """Compare local production NPC full bodies with the price branch input."""
    for key, field, definition, x, y, z, name in NPC_CONFIG:
        npc = LocalWorld.npc_snapshot(dict(npc_key=key, map=field,
            definition_id=definition, x=x, y=y, z=z, display_name=name,
            wire_id=100_000_500))
        decoded, _ = NativeCodec().read_player(serialize_player(npc))
        assert decoded[0x3D0D] == 1
        assert struct.unpack_from("<I", decoded, 0x454C)[0] == 0
        print("local-full-npc-price-context:", key,
              "creature", definition, "npc+454c", 0)


def case_hud_scalar_call_boundary():
    """Probe argument forwarding with a synthetic return at the original call."""
    c, ui, _, _, _ = prepare()
    total = [0]

    def synthetic_scalar(uc, address, size, unused):
        c.ret(4, total[0])

    c.uc.hook_add(UC_HOOK_CODE, synthetic_scalar,
                  begin=0x47C760, end=0x47C760)
    values = (0, 249, 250, 1250, 3_150_000, 2_147_483_647)
    for value in values:
        total[0] = value
        shown = hud_gold(c, ui)
        assert [amount for _, amount in shown] == [value, value], (value, shown)
        assert c.call(0x4DBB6B, args=(value, BUF, 10)) == BUF
        digits = bytes(c.uc.mem_read(BUF, 32)).split(bytes([0]))[0]
        assert digits == str(value).encode("ascii"), (value, digits)
    print("hud-scalar-call-boundary:", values,
          "passed unchanged to two number calls; native base10 conversion exact; GDI not executed")


def case_coin_live_events():
    tests = NativeInventoryTests()
    c, player, ui, potion, map_item, potion_id, bag, quick = tests.fixture(0, 41)
    for address in (0x468F70, 0x468AD0):
        c.uc.hook_add(UC_HOOK_CODE, lambda *unused: c.ret(0),
                      begin=address, end=address)
    gold_id, bullion_id = 80_000_101, 80_000_102
    assert c.call(0x47C760, OBJ, [0]) == 0
    assert [amount for _, amount in hud_gold(c, ui)] == [0, 0]
    tests.dispatch(c, player, [coin_event(player, 5, gold_id, 3),
                               coin_event(player, 597, bullion_id, 2)])
    gold, bullion = c.get(bag + 4), c.get(bag + 8)
    assert c.get(bag) == map_item and c.get(bag + 41 * 4) == potion
    assert [c.get(item + 0x48) for item in (gold, bullion)] == [gold_id, bullion_id]
    assert c.call(0x47C760, OBJ, [0]) == 20_003
    assert [amount for _, amount in hud_gold(c, ui)] == [20_003, 20_003]
    print("event21 gold+bullion:", "sum", 20_003, "hud", 20_003)
    c.put(bullion + 0x46, c.uc.mem_read(bullion + 0x46, 1)[0] | 4, 1)
    assert c.call(0x47C760, OBJ, [0]) == 3
    assert [amount for _, amount in hud_gold(c, ui)] == [3, 3]
    c.put(bullion + 0x46, c.uc.mem_read(bullion + 0x46, 1)[0] & ~4, 1)
    tests.dispatch(c, player, [event(player, 0x39, struct.pack("<II", gold_id, 7))])
    assert c.call(0x47C760, OBJ, [0]) == 20_007
    assert [amount for _, amount in hud_gold(c, ui)] == [20_007, 20_007]
    tests.dispatch(c, player, [event(player, 0x22, struct.pack("<I", bullion_id))])
    assert c.get(bag + 8) == 0
    assert c.get(bag) == map_item and c.get(bag + 41 * 4) == potion
    assert c.call(0x47C760, OBJ, [0]) == 7
    assert [amount for _, amount in hud_gold(c, ui)] == [7, 7]
    print("held/39/22:", "held", 3, "count7", 20_007,
          "remove bullion", 7, "hud", 7)


def case_coin_live_quantity_truncation():
    tests = NativeInventoryTests()
    c, player, ui, potion, map_item, potion_id, bag, quick = tests.fixture(0, 41)
    for address in (0x468F70, 0x468AD0):
        c.uc.hook_add(UC_HOOK_CODE, lambda *unused: c.ret(0),
                      begin=address, end=address)
    wire_id = 80_000_103
    tests.dispatch(c, player, [coin_event(player, 5, wire_id, 0x10001)])
    item = c.get(bag + 4)
    assert item and int.from_bytes(c.uc.mem_read(item + 0x9C, 2), "little") == 1
    assert c.call(0x47C760, OBJ, [0]) == 1
    tests.dispatch(c, player, [event(player, 0x39,
                                     struct.pack("<II", wire_id, 0x10002))])
    assert int.from_bytes(c.uc.mem_read(item + 0x9C, 2), "little") == 2
    assert c.call(0x47C760, OBJ, [0]) == 2
    print("coin-live-quantity-truncation:", "wire 65537/65538",
          "native WORD 1/2")


if __name__ == "__main__":
    case_buy_zero_gold()
    case_sell()
    case_coin_full_codec()
    case_coin_live_events()
    case_coin_live_quantity_truncation()
    case_buy_render()
    case_sell_food_render()
    case_sell_potion_render()
    case_local_npc_price_context()
    case_hud_scalar_call_boundary()
