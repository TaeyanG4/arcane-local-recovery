"""Version 1.3.0: extend original wearables to twelve ordinary heavy armors."""
import argparse
import json
import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools/pydeps"))

from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import NativeCodec, OBJ, ARC, BUF
from test_client_identity import ClientIdentityTests
from test_native_protocol import NativeProtocolTests
from world_protocol import UNASSIGNED_ID, batch, event, map_item_id, serialize_player


class RecomputeCodec(NativeCodec):
    def __init__(self):
        self.recompute = False
        self.real_init = False
        self.recompute_calls = 0
        self.item_initializer_calls = 0
        self.item_definition_init_calls = 0
        self.defense_calls = 0
        self.call_edges = []
        self.skip_full_bag_notice = False
        self.recent = []
        super().__init__()

    def code(self, uc, addr, size, unused):
        self.recent = (self.recent + [hex(addr)])[-12:]
        if addr in (0x481970, 0x47fd90, 0x481c70, 0x42f9eb):
            self.call_edges.append({"callee": hex(addr),
                                    "return_to": hex(self.get(uc.reg_read(UC_X86_REG_ESP)))})
        if addr == 0x46d500:
            self.item_definition_init_calls += 1
        if addr == 0x481c70:
            self.defense_calls += 1
        if addr == 0x47b716 and self.skip_full_bag_notice:
            uc.reg_write(UC_X86_REG_EIP, 0x47b747)
            return
        if addr == 0x46d440 and self.real_init:
            if uc.reg_read(UC_X86_REG_ECX) != OBJ + 0x3e84:
                self.item_initializer_calls += 1
                return
        if addr == 0x481970 and self.recompute:
            self.recompute_calls += 1
            return
        try:
            super().code(uc, addr, size, unused)
        except Exception as exc:
            raise ValueError(f"{exc}; recent={self.recent}") from exc


def fixture(player_wire=None, item_container="equipment", item_slot=2,
            registry_capacity=16, strict_cancel=False):
    character = NativeProtocolTests().character()
    player = character["object_id"]
    oid = 2_000_000 + character["id"] * 32
    c = RecomputeCodec()
    c.real_init = True
    c.read_player(serialize_player(character) if player_wire is None else player_wire)
    ClientIdentityTests().registry_fixture(c)
    if not 16 <= registry_capacity <= 256:
        raise ValueError("registry fixture capacity outside reserved memory")
    # The default identity fixture has 16 free CMap entries. A full bag plus
    # equipment needs more, still within the reserved OBJ+0xb000..0xc000 area.
    for i in range(15, registry_capacity):
        c.put(OBJ+0xb000+i*16,
              OBJ+0xb000+(i+1)*16 if i+1<registry_capacity else 0)
    bag = c.get(OBJ + 0x40c8)
    quick = c.get(OBJ + 0x4298)
    eq = c.get(OBJ + 0x41b0)
    item = c.get((eq if item_container == "equipment" else bag) + item_slot * 4)
    world_map = c.get(bag)
    ui = OBJ + 0xc000
    for offset in (0x4048, 0x4130, 0x4218):
        c.put(OBJ + offset, 0x51010c)
        c.put(OBJ + offset + 0x98, OBJ)
    for array, count, owner_offset in ((bag, 42, 0x4048), (eq, 18, 0x4130), (quick, 21, 0x4218)):
        for i in range(count):
            address = c.get(array + i * 4)
            if address:
                c.put(address + 0x98, OBJ + owner_offset)
    c.put(OBJ + 0x34, OBJ + 0xd000)
    c.put(0x58cd28 + 0x8f0 + 0x18, OBJ + 0x8000)
    c.put(OBJ + 0x8014, OBJ + 0x8100)
    c.put(OBJ + 0x8104, OBJ + 0x8200)
    c.put(OBJ + 0x8200, OBJ + 0x8300)
    c.put(OBJ + 0x8308, 5)
    c.put(0x533510, player)
    c.put(0x58ccc0, OBJ)
    c.put(0x58cc84, ui)
    owned = [c.get(array + i * 4) for array, count in ((bag, 42), (eq, 18), (quick, 21))
             for i in range(count) if c.get(array + i * 4)]
    for address in [OBJ] + owned:
        c.call(0x4c2b00, 0x58dd1c, [address])
    for address, cleanup in ((0x460e00, 0), (0x429420, 0), (0x430df0, 8),
                             (0x4030c0, 4), (0x46f800, 0), (0x449fb0, 4),
                             (0x41a7f0, 0), (0x489e60, 8)):
        if strict_cancel and address==0x429420:
            continue
        c.uc.hook_add(UC_HOOK_CODE, lambda *args, n=cleanup: c.ret(n), begin=address, end=address)
    c.recompute = True
    return c, character, player, oid, item, world_map, ui, bag, quick, eq


def dispatch(c, player, events):
    wire = batch(player, events)[9:]
    c.uc.mem_write(BUF, wire)
    c.put(ARC + 0x14, 1)
    c.put(ARC + 0x24, BUF)
    c.put(ARC + 0x28, BUF + len(wire))
    c.call(0x437350, 0x58cc88, [ARC, 0x1203])
    assert c.get(ARC + 0x24) == BUF + len(wire)


def snapshot(c, oid, item, ui, bag, quick, eq):
    places = {"bag": [i for i in range(42) if c.get(bag + 4 * i) == item],
              "quick": [i for i in range(21) if c.get(quick + 4 * i) == item],
              "equipment": [i for i in range(18) if c.get(eq + 4 * i) == item]}
    return {"places": places, "owner": hex(c.get(item + 0x98)),
            "registry": hex(c.call(0x4cca00, 0x58cd28, [oid])),
            "id": c.get(item + 0x48),
            "definition": int.from_bytes(c.uc.mem_read(item + 0x22, 2), "little"),
            "quantity": int.from_bytes(c.uc.mem_read(item + 0x9c, 2), "little"),
            "color": c.uc.mem_read(item + 0x9e, 1)[0],
            "flag": c.uc.mem_read(item + 0x46, 1)[0],
            "cursors": [hex(c.get(ui + o)) for o in (0x12e8, 0x12f0, 0x1800)],
            "derived": {hex(o): c.get(OBJ + o) for o in (0x45f8, 0x45fc, 0x4600, 0x4604, 0x48d4, 0x48d8)}}


def native_player(c):
    c.reading = False
    c.put(0x583008, 3)
    c.put(ARC + 0x14, 0)
    c.put(ARC + 0x24, BUF)
    c.put(ARC + 0x28, BUF + 0x100000)
    c.call(0x472710, OBJ, [ARC])
    return bytes(c.uc.mem_read(BUF, c.get(ARC + 0x24) - BUF))


def pick(c, player, oid, item, definition=105):
    c.put(OBJ + 0xc000 + 0x1800, item)
    dispatch(c, player, [event(player, 0x20, struct.pack("<IIIII", oid, oid, definition, 1, player))])


def place(c, player, oid, destination, slot, source, operation=0):
    dispatch(c, player, [event(player, 0x0e, struct.pack("<IIBBBB", oid,
                                      UNASSIGNED_ID, operation, destination, slot, source))])


def edges():
    result = {}
    c, _, player, oid, item, _, ui, bag, quick, eq = fixture()
    pick(c, player, oid, item)
    dispatch(c, player, [event(player, 0x39, struct.pack("<II", oid, 1)),
                         event(player, 0x20, struct.pack("<IIIII", UNASSIGNED_ID,
                                     UNASSIGNED_ID, 105, 1, player))])
    result["cancel"] = snapshot(c, oid, item, ui, bag, quick, eq)

    c, _, player, oid, item, _, ui, bag, quick, eq = fixture()
    pick(c, player, oid, item)
    c.put(ui + 0x11a8, OBJ + 0xe000)
    c.put(OBJ + 0xe000, 1)
    for offset in (0x12f0, 0x1800):
        c.put(ui + offset, item)
    dispatch(c, player, [event(player, 0x39, struct.pack("<II", oid, 1)),
                         event(player, 0x20, struct.pack("<IIIII", UNASSIGNED_ID,
                                     UNASSIGNED_ID, 105, 1, player))])
    result["synthetic_dialog_cancel"] = snapshot(c, oid, item, ui, bag, quick, eq)

    c, _, player, oid, item, map_pointer, ui, bag, quick, eq = fixture()
    c.skip_full_bag_notice = True
    for slot in range(1, 42):
        c.put(bag + slot * 4, map_pointer)
    pick(c, player, oid, item)
    try:
        place(c, player, oid, 0, 0, 3)
        result["full_bag"] = snapshot(c, oid, item, ui, bag, quick, eq)
    except Exception as exc:
        result["full_bag"] = {"error": repr(exc),
                              "eip": hex(c.uc.reg_read(UC_X86_REG_EIP)),
                              "recent": c.recent,
                              "equipment_slot2": hex(c.get(eq + 8)),
                              "owner": hex(c.get(item + 0x98))}

    c, _, player, oid, item, _, ui, bag, quick, eq = fixture()
    pick(c, player, oid, item)
    place(c, player, oid, 0, 0, 3)
    pick(c, player, oid, item)
    place(c, player, oid, 1, 9, 1)
    result["wrong_clicked_slot"] = snapshot(c, oid, item, ui, bag, quick, eq)
    place(c, player, oid, 1, 2, 1)
    result["repeat_equip_event"] = snapshot(c, oid, item, ui, bag, quick, eq)

    c, _, player, oid, item, _, ui, bag, quick, eq = fixture()
    second = c.heap
    c.heap += 0x100
    c.uc.mem_write(second, bytes(c.uc.mem_read(item, 0xe8)))
    second_id = oid + 100
    c.put(second + 0x48, second_id)
    c.put(second + 0x98, OBJ + 0x4048)
    c.put(bag + 4, second)
    c.call(0x4c2b00, 0x58dd1c, [second])
    pick(c, player, second_id, second)
    place(c, player, second_id, 1, 2, 1)
    result["occupied_equipment"] = {
        "original": snapshot(c, oid, item, ui, bag, quick, eq),
        "incoming": snapshot(c, second_id, second, ui, bag, quick, eq)}
    return result


def effect_probe(bag105_wire, definition):
    oid = 2_000_224
    marker = struct.pack("<I", oid) + struct.pack("<H", 105)
    assert bag105_wire.count(marker) == 1
    body105 = NativeCodec().player({0x20: (5, 2), 0x22: (105, 2), 0x48: oid,
                                    0x9c: (1, 2), 0x9e: (5, 1)}, address=0x46da20)
    body_selected = NativeCodec().player({0x20: (5, 2), 0x22: (definition, 2), 0x48: oid,
                                          0x9c: (1, 2), 0x9e: (5, 1)}, address=0x46da20)
    assert len(body105) == 24
    offset = bag105_wire.index(marker)
    assert bag105_wire[offset:offset + len(body105)] == body105
    wire_selected = bag105_wire[:offset] + body_selected + bag105_wire[offset + len(body105):]
    c, _, player, oid, item, _, ui, bag, quick, eq = fixture(wire_selected, "bag", 1)
    assert int.from_bytes(c.uc.mem_read(item + 0x22, 2), "little") == definition
    result = {"definition": definition,
              "reader_init_count": c.item_definition_init_calls,
              "item_body_length": len(body_selected),
              "bag_wire_sha256": hashlib.sha256(wire_selected).hexdigest()}

    def wire_check(label):
        native = native_player(c)
        reread = RecomputeCodec()
        reread.real_init = True
        reread.read_player(native)
        repeated = native_player(reread)
        reread.recompute = True
        reread.reading = False
        reread.call(0x481970, OBJ)
        reloaded_aggregate = reread.call(0x481c70, OBJ)
        reloaded_derived = reread.get(OBJ + 0x48d8)
        (Path(__file__).parent / f"{label}-native-player.bin").write_bytes(native)
        c.reading = False
        return {"length": len(native), "sha256": hashlib.sha256(native).hexdigest(),
                "reader_consumed": True, "writer_after_reader_equal": repeated == native,
                "reloaded_aggregate": reloaded_aggregate,
                "reloaded_derived": reloaded_derived}

    def numbers():
        out = {"snapshot": snapshot(c, oid, item, ui, bag, quick, eq)}
        for addr in (0x481c70, 0x481cd0, 0x481d40):
            try:
                out[hex(addr)] = c.call(addr, OBJ)
            except Exception as exc:
                out[hex(addr)] = {"error": repr(exc), "recent": c.recent[-12:]}
                break
        try:
            out["0x482540_defense"] = c.call(0x482540, OBJ, [item, 0x33, 1])
            out["0x482540_defense_base"] = c.call(0x482540, OBJ, [item, 0x33, 0])
        except Exception as exc:
            out["0x482540_defense"] = {"error": repr(exc), "recent": c.recent[-12:]}
        return out

    c.call(0x481970, OBJ)
    result["requirements"] = {
        "definition_req_str": c.get(0x1300000 + definition * 336 + 0xc8),
        "definition_req_int": c.get(0x1300000 + definition * 336 + 0xc4),
        "definition_req_skill_index": c.get(0x1300000 + definition * 336 + 0x10c),
        "effective_req_str_x10": c.call(0x482540, OBJ, [item, 0x44, 0]),
        "strength_15": c.call(0x4831a0, OBJ),
        "eligible_strength_15": c.call(0x481680, OBJ, [item]),
    }
    c.put(OBJ + 0x45f8, 14)
    result["requirements"]["strength_14"] = c.call(0x4831a0, OBJ)
    result["requirements"]["eligible_strength_14"] = c.call(0x481680, OBJ, [item])
    c.put(OBJ + 0x45f8, 15)
    under, _, under_player, under_oid, under_item, _, under_ui, under_bag, under_quick, under_eq = fixture(
        wire_selected, "bag", 1)
    under.reading = False
    under.uc.mem_write(OBJ + 0x4524, struct.pack("<f", 14.0))
    under.call(0x481970, OBJ)
    result["requirements"]["forced_event_before"] = {
        "strength": under.call(0x4831a0, OBJ),
        "eligible": under.call(0x481680, OBJ, [under_item]),
    }
    pick(under, under_player, under_oid, under_item, definition)
    place(under, under_player, under_oid, 1, 17, 1)
    result["requirements"]["forced_event_after"] = {
        "strength": under.call(0x4831a0, OBJ),
        "eligible": under.call(0x481680, OBJ, [under_item]),
        "snapshot": snapshot(under, under_oid, under_item, under_ui, under_bag, under_quick, under_eq),
    }
    result["bag"] = numbers()
    result["bag_wire"] = wire_check(f"bag-{definition}")
    before = (c.recompute_calls, c.defense_calls)
    pick(c, player, oid, item, definition)
    result["equip_pick_caller_delta"] = {"recompute": c.recompute_calls - before[0],
                                         "defense_aggregate": c.defense_calls - before[1]}
    result["picked"] = numbers()
    definition_slot = c.get(0x1300000 + definition * 336 + 0x128)
    before = (c.recompute_calls, c.defense_calls)
    place(c, player, oid, 1, definition_slot, 1)
    result["equip_caller_delta"] = {"recompute": c.recompute_calls - before[0],
                                    "defense_aggregate": c.defense_calls - before[1]}
    result["equipped"] = numbers()
    result["equipped_wire"] = wire_check(f"equipped-{definition}")
    before = (c.recompute_calls, c.defense_calls)
    pick(c, player, oid, item, definition)
    result["unequip_pick_caller_delta"] = {"recompute": c.recompute_calls - before[0],
                                           "defense_aggregate": c.defense_calls - before[1]}
    result["unequip_picked"] = numbers()
    before = (c.recompute_calls, c.defense_calls)
    place(c, player, oid, 0, 0, 3)
    result["unequip_caller_delta"] = {"recompute": c.recompute_calls - before[0],
                                      "defense_aggregate": c.defense_calls - before[1]}
    result["unequipped"] = numbers()
    result["recompute_calls"] = c.recompute_calls
    result["call_edges"] = c.call_edges
    equipped_bytes = (Path(__file__).parent / f"equipped-{definition}-native-player.bin").read_bytes()

    cancelled, _, player, oid, item, _, ui, bag, quick, eq = fixture(
        equipped_bytes, "equipment", 17)
    cancelled.reading = False
    cancelled.call(0x481970, OBJ)
    pick(cancelled, player, oid, item, definition)
    dispatch(cancelled, player, [event(player, 0x39, struct.pack("<II", oid, 1)),
                               event(player, 0x20, struct.pack("<IIIII", UNASSIGNED_ID,
                                           UNASSIGNED_ID, definition, 1, player))])
    result["ordinary_cancel"] = {
        "snapshot": snapshot(cancelled, oid, item, ui, bag, quick, eq),
        "passive_defense_now": cancelled.call(0x481c70, OBJ),
    }

    restored, _, player, oid, item, _, ui, bag, quick, eq = fixture(
        equipped_bytes, "equipment", 17)
    restored.reading = False
    restored.call(0x481970, OBJ)
    pick(restored, player, oid, item, definition)
    place(restored, player, oid, 1, 17, 3)
    restored_snapshot = snapshot(restored, oid, item, ui, bag, quick, eq)
    restored_passive_defense = restored.call(0x481c70, OBJ)
    restored_bytes = native_player(restored)
    result["same_slot_restore"] = {
        "snapshot": restored_snapshot,
        "passive_defense_now": restored_passive_defense,
        "writer_equal_to_equipped": restored_bytes == equipped_bytes,
        "length": len(restored_bytes),
        "sha256": hashlib.sha256(restored_bytes).hexdigest(),
    }

    full, _, player, oid, item, map_item, ui, bag, quick, eq = fixture(
        equipped_bytes, "equipment", 17)
    full.reading = False
    full.skip_full_bag_notice = True
    full.call(0x481970, OBJ)
    for slot in range(1, 42):
        full.put(bag + slot * 4, map_item)
    pick(full, player, oid, item, definition)
    place(full, player, oid, 0, 0, 3)
    result["full_bag_after_failed_place"] = {
        "snapshot": snapshot(full, oid, item, ui, bag, quick, eq),
        "passive_defense_now": full.call(0x481c70, OBJ),
    }
    place(full, player, oid, 1, 17, 3)
    result["full_bag_after_same_slot_restore"] = {
        "snapshot": snapshot(full, oid, item, ui, bag, quick, eq),
        "passive_defense_now": full.call(0x481c70, OBJ),
    }
    return result


def main():
    c, character, player, oid, item, world_map, ui, bag, quick, eq = fixture()
    result = {"item_initializer_calls": c.item_initializer_calls,
              "item_definition_init_calls": c.item_definition_init_calls,
              "initial": snapshot(c, oid, item, ui, bag, quick, eq)}
    request_codec = NativeCodec()
    pick_values = {8: oid, 12: oid, 16: 105, 20: 1, 24: player}
    pick_request = request_codec.player(pick_values, address=0x453cf0)
    assert pick_request == struct.pack("<IBIIIII", 0x23e, 0, oid, oid, 105, 1, player)
    result["pick_request"] = pick_request.hex()
    bag105_wire = None
    for name, destination, slot, source in (("unequip", 0, 0, 3), ("equip", 1, 2, 1)):
        values = {8: oid, 12: UNASSIGNED_ID, 16: (0, 1), 17: (destination, 1),
                  18: (slot, 1), 19: (source, 1)}
        request = request_codec.player(values, address=0x453850)
        assert request == struct.pack("<IBIIBBBB", 0x232, 0, oid, UNASSIGNED_ID,
                                      0, destination, slot, source)
        result[name + "_request"] = request.hex()
        c.put(ui + 0x1800, item)
        dispatch(c, player, [event(player, 0x20, struct.pack("<IIIII", oid, oid, 105, 1, player))])
        result[name + "_pick"] = snapshot(c, oid, item, ui, bag, quick, eq)
        dispatch(c, player, [event(player, 0x0e, struct.pack("<IIBBBB", oid, UNASSIGNED_ID, 0, destination, slot, source))])
        result[name] = snapshot(c, oid, item, ui, bag, quick, eq)
        result[name + "_recompute_calls"] = c.recompute_calls
        try:
            wire = native_player(c)
            if name == "unequip":
                bag105_wire = wire
            (Path(__file__).parent / (name + "-native-player.bin")).write_bytes(wire)
            reread = RecomputeCodec()
            reread.read_player(wire)
            wire2 = native_player(reread)
            result[name + "_native_wire"] = {"length": len(wire),
                                            "sha256": hashlib.sha256(wire).hexdigest(),
                                            "reader_consumed": True,
                                            "writer_after_reader_equal": wire2 == wire,
                                            "roundtrip_first_difference": next((i for i,(a,b) in enumerate(zip(wire,wire2)) if a!=b), None)}
        except Exception as exc:
            result[name + "_native_writer_error"] = repr(exc)
        c.reading = True
    result["edges"] = edges()
    if bag105_wire is not None:
        result["effect_probe"] = effect_probe(bag105_wire, 113)
    (Path(__file__).parent / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


ARMOR_PROGRESSION = (82, 87, 88, 93, 94, 99, 100)
HEAVY_ARMOR = (83,84,85,89,90,91,95,96,97,101,102,103)


def wearable_probe(definition, sex, output):
    """Original starter clothing and three armor tiers, in fresh memory.

    Server-authoritative move events test representation, not legal placement.
    The separate original requirement call and resource slots provide that
    evidence. Rendering/UI refresh callbacks remain explicitly stubbed.
    """
    from resource_catalog import read_archive, tokenize, provenance
    data = (ROOT / "runtime/Arcane.res").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != "43a00de1d7f072c5df8fa28e4f0f2ebf7e021987bb4b0a94a0c7f94e987399a6":
        raise ValueError("unrecognized original resource")
    entries = read_archive(data)
    symbols = {r[1]['value']: r[2]['value'] for r in tokenize(entries['definearcane.h']['raw'])
               if len(r) == 3 and r[0]['value'] == '#define'}
    rows = [r for r in tokenize(entries['property.inc']['raw'])
            if len(r) == 79 and symbols.get(r[0]['value']) == str(definition)]
    if len(rows) != 1 or definition not in (81, 86, 92, 98, 105, 106, 108) + ARMOR_PROGRESSION + HEAVY_ARMOR:
        raise ValueError("unsupported wearable probe")
    row = rows[0]
    required = int(row[26]['value'])
    slot = int(symbols[row[50]['value']])
    exclusion = None if row[51]['value'] == '=' else int(symbols[row[51]['value']])
    if definition in ARMOR_PROGRESSION + HEAVY_ARMOR:
        expected_slot = {82:15, 87:4, 88:4, 93:3, 94:3, 99:8, 100:8,
            83:15,84:15,85:15,89:4,90:4,91:4,95:3,96:3,97:3,101:8,102:8,103:8}[definition]
        assert [row[i]['value'] for i in (43,44,47)] == ['=', '1', 'IK_ARMOR']
        assert slot == expected_slot and exclusion == (9 if slot == 3 else None)
    ch = NativeProtocolTests().character(sex=sex)
    ch['appearance'][0] = max(required, 15)
    c, _, player, _, _, _, ui, bag, quick, eq = fixture(serialize_player(ch))
    c.reading = False
    for address in (0x468f70, 0x468ad0):
        c.uc.hook_add(UC_HOOK_CODE, lambda *_: c.ret(0), begin=address, end=address)
    c.call(0x481970, OBJ)
    assert c.get(0x1300000 + definition * 336 + 0x128) == slot
    assert c.get(0x1300000 + definition * 336 + 0xc8) == required
    result = dict(version='1.3.0', definition=definition, sex=sex, name=row[1]['value'],
                  strength=required, slot=slot, excluded_slot=exclusion,
                  original_price=int(row[23]['value']),
                  provenance=provenance(sha, 'property.inc', entries['property.inc'], row),
                  states={}, requirements=[])
    starter = definition in (105, 106, 108)
    if starter:
        item = c.get(eq + slot * 4)
        oid = c.get(item + 0x48)
    else:
        oid = 2_000_300
        dispatch(c, player, [event(player, 0x21, struct.pack('<6I', UNASSIGNED_ID,
                                    oid, definition, 1, player, 5))])
        item = c.get(bag + 4)
    assert item and c.get(item + 0x48) == oid
    assert int.from_bytes(c.uc.mem_read(item + 0x22, 2), 'little') == definition
    for strength in (required - 1, required):
        c.put(OBJ + 0x45f8, strength)
        eligible = c.call(0x481680, OBJ, [item])
        result['requirements'].append(dict(strength=strength, eligible=eligible))
        assert bool(eligible) == (strength >= required), result['requirements']
    c.call(0x481970, OBJ)

    def capture(label, expected_container, expected_slot):
        state = snapshot(c, oid, item, ui, bag, quick, eq)
        assert state['places'][expected_container] == [expected_slot], state
        assert sum(len(v) for v in state['places'].values()) == 1
        wire = native_player(c)
        fresh = RecomputeCodec()
        fresh.real_init = True
        fresh.read_player(wire)
        assert native_player(fresh) == wire
        (output / f'{label}.bin').write_bytes(wire)
        state.update(length=len(wire), sha256=hashlib.sha256(wire).hexdigest(),
                     exact_full_roundtrip=True, defense=c.call(0x481c70, OBJ))
        result['states'][label] = state
        return wire

    if starter:
        initial = capture('initial', 'equipment', slot)
        pick(c, player, oid, item, definition)
        place(c, player, oid, 0, 0, 3)
        capture('bag', 'bag', 1)
    else:
        capture('bag', 'bag', 1)
        if exclusion is not None and c.get(eq + exclusion * 4):
            excluded = c.get(eq + exclusion * 4)
            excluded_id = c.get(excluded + 0x48)
            excluded_definition = int.from_bytes(c.uc.mem_read(excluded + 0x22, 2), 'little')
            pick(c, player, excluded_id, excluded, excluded_definition)
            place(c, player, excluded_id, 0, 0, 3)
            assert c.get(eq + exclusion * 4) == 0
    pick(c, player, oid, item, definition)
    place(c, player, oid, 1, slot, 1)
    equipped = capture('equipped', 'equipment', slot)
    if starter:
        assert equipped == initial
    pick(c, player, oid, item, definition)
    dispatch(c, player, [event(player, 0x39, struct.pack('<II', oid, 1)),
                        event(player, 0x20, struct.pack('<IIIII', UNASSIGNED_ID,
                              UNASSIGNED_ID, definition, 1, player)),
                        event(player, 0x0e, struct.pack('<IIBBBB', oid,
                              UNASSIGNED_ID, 0, 1, slot, 3))])
    assert capture('cancelled', 'equipment', slot) == equipped
    pick(c, player, oid, item, definition)
    place(c, player, oid, 0, 0, 3)
    capture('unequipped', 'bag', 1)
    result['native_item_body_hex'] = NativeCodec().player(
        {0x20: (5, 2), 0x22: (definition, 2), 0x48: oid,
         0x9c: (1, 2), 0x9e: (5, 1)}, address=0x46da20).hex()
    (output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wearables', action='store_true')
    parser.add_argument('--armor-progression', action='store_true')
    parser.add_argument('--heavy-armor', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.wearables or args.armor_progression or args.heavy_armor:
        if sum((args.wearables,args.armor_progression,args.heavy_armor)) != 1:
            parser.error('choose one wearable group')
        if args.output is None:
            parser.error('--wearables requires a new --output directory')
        args.output.mkdir(parents=True, exist_ok=False)
        results = []
        for sex in (0, 1):
            for definition in (HEAVY_ARMOR if args.heavy_armor else ARMOR_PROGRESSION if args.armor_progression else (105, 106, 108, 81, 86, 92, 98)):
                destination = args.output / f'{sex}-{definition}'
                destination.mkdir()
                result = wearable_probe(definition, sex, destination)
                results.append(result)
                print(f'PASS sex={sex} definition={definition} slot={result["slot"]}', flush=True)
        (args.output / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    else:
        if args.output is not None:
            parser.error('--output applies to --wearables only')
        main()
