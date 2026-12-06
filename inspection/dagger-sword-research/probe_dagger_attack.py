"""Isolated original dagger-50 attack action and in-memory sender probe.

Version: 1.1.0. Accepts a checked original sword actor from the equipment probe.
No game GUI, real save, or host socket is used.
"""
import argparse
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/astra-first-skill"),
                str(ROOT / "inspection/movement-arrival-research")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import ARC, BUF, OBJ
from probe_native_raster import RasterProbe
from probe_skill_integration import SkillCodec
from test_native_protocol import NativeProtocolTests
from world_protocol import parse_action, serialize_player

OUT = Path(__file__).resolve().parent
TARGET = OBJ + 0x60000
EXE = ROOT / "inspection/extracted/Program_Executable_Files/Main.exe"


class Budget:
    def __init__(self, codec):
        self.codec = codec
        self.count = 0
        self.deadline = time.monotonic() + 30
        self.faults = []
        self.edges = []
        codec.uc.hook_add(UC_HOOK_CODE, self.tick)
        codec.uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)

    def tick(self, uc, pc, _size, _unused):
        self.count += 1
        if self.count > 2_000_000 or time.monotonic() > self.deadline:
            raise RuntimeError(f"attack budget at {pc:#x}")
        if pc in (0x47a3e0, 0x47a466, 0x47a565, 0x47a592, 0x47a707,
                  0x47a72e, 0x47a7a3, 0x47a7a7, 0x47b100, 0x47bc70,
                  0x47ae30, 0x47ebc0, 0x483f50, 0x484064, 0x464f80,
                  0x47c590, 0x46a9d0, 0x47bcf0, 0x47bee0,
                  0x47a3c0, 0x445930, 0x451a90, 0x432900):
            self.edges.append({"pc": hex(pc), "return_pc": hex(self.codec.get(
                uc.reg_read(UC_X86_REG_ESP)))})

    def invalid(self, uc, access, address, size, value, _unused):
        self.faults.append({"pc": hex(uc.reg_read(UC_X86_REG_EIP)),
                            "access": access, "address": hex(address), "size": size})
        return False


def read_into(codec, actor, wire):
    codec.reading = True
    codec.put(0x583008, 3)
    codec.uc.mem_write(BUF, wire)
    codec.put(ARC + 0x14, 1)
    codec.put(ARC + 0x24, BUF)
    codec.put(ARC + 0x28, BUF + len(wire))
    codec.call(0x472710, actor, [ARC])
    if codec.get(ARC + 0x24) != BUF + len(wire):
        raise RuntimeError("full reader did not consume actor")
    codec.reading = False


def install_path_imports(codec):
    """Single-threaded Win32/CRT import boundaries used by native K07 path."""
    def copy_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        destination, source = codec.get(sp + 4), codec.get(sp + 8)
        uc.mem_write(destination, bytes(uc.mem_read(source, 16)))
        codec.ret(8, 1)

    def inflate_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, dx, dy = (codec.get(sp + offset) for offset in (4, 8, 12))
        for offset, delta in ((0, -dx), (4, -dy), (8, dx), (12, dy)):
            codec.put(rect + offset, codec.get(rect + offset) + delta)
        codec.ret(12, 1)

    def point_in_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, x, y = (codec.get(sp + offset) for offset in (4, 8, 12))
        signed = lambda value: value if value < 0x80000000 else value - 0x100000000
        left, top, right, bottom = [signed(codec.get(rect + offset))
                                    for offset in (0, 4, 8, 12)]
        codec.ret(12, int(left <= signed(x) < right and top <= signed(y) < bottom))

    for iat, stub, handler in ((0x50e608, 0x50d660, inflate_rect),
                               (0x50e63c, 0x50d670, point_in_rect),
                               (0x50e644, 0x50d6c0, copy_rect)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, handler, begin=stub, end=stub)

    def lstrlen(uc, _pc, _size, _unused):
        source = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        length = 0
        if source:
            while length < 4096 and uc.mem_read(source + length, 1) != b"\x00":
                length += 1
            if length == 4096:
                raise RuntimeError("isolated lstrlen bound")
        codec.ret(4, length)

    codec.put(0x50e28c, 0x50d680)
    codec.uc.hook_add(UC_HOOK_CODE, lstrlen, begin=0x50d680, end=0x50d680)
    for iat, stub in ((0x50e34c, 0x50d610), (0x50e348, 0x50d620),
                      (0x50e354, 0x50d630)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, lambda *_: codec.ret(4), begin=stub, end=stub)

    def atomic(delta):
        def run(uc, _pc, _size, _unused):
            pointer = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
            codec.put(pointer, codec.get(pointer) + delta)
            codec.ret(4, codec.get(pointer))
        return run

    for iat, stub, delta in ((0x50e2f0, 0x50d690, 1),
                             (0x50e2ec, 0x50d6a0, -1)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, atomic(delta), begin=stub, end=stub)

    def malloc(uc, _pc, _size, _unused):
        count = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        result = codec.heap
        codec.heap += (count + 15) & ~15
        if codec.heap > 0x1500000:
            raise RuntimeError("isolated heap exhausted")
        uc.mem_write(result, bytes(count))
        codec.ret(0, result)

    for address in (0x4d864c, 0x4de0ab):
        codec.uc.hook_add(UC_HOOK_CODE, malloc, begin=address, end=address)


def main(mode=0, player_wire_path=None, output_dir=None, expected_definition=50):
    if mode not in (0, 1):
        raise ValueError("attack mode must be 0 or 1")
    result = {"version": "1.1.0", "attack_mode": mode,
              "animation_resource_lookup_stubbed": True,
              "source_exe_sha256": hashlib.sha256(
        EXE.read_bytes()).hexdigest()}
    codec = SkillCodec()
    raster = RasterProbe(codec)
    raster.prepare()
    install_path_imports(codec)
    budget = Budget(codec)
    try:
        actor = codec.construct()
        player_wire = (player_wire_path or OUT / "dagger-equipped-full.bin").read_bytes()
        read_into(codec, actor, player_wire)
        character = NativeProtocolTests().character()
        codec.local_owner(character["object_id"])
        codec.call(0x43de40, 0x58cc88, [actor])
        result["player_full_reader_writer_exact"] = codec.write_actor() == player_wire
        field = raster.raster - 0x26c
        codec.put(field + 0x198, 8160)
        codec.put(field + 0x19c, 8160)
        codec.put(field + 0x1a8, 64)
        occupancy = 0x1b00000
        codec.put(field + 0x368, occupancy)
        codec.put(occupancy + ((3696 >> 7) * 64 + (4208 >> 7)) * 4, actor)
        codec.put(actor + 0x34, field)
        codec.put(0x58cce4, field)
        equipment = codec.get(actor + 0x41b0)
        dagger = codec.get(equipment + 16 * 4)
        codec.call(0x4754b0, actor, [dagger])
        result["player"] = {"actor": hex(actor),
                            "battle_mode": codec.uc.mem_read(actor + 0x3fa0, 1)[0],
                            "dagger": hex(dagger), "dagger_definition": int.from_bytes(
                                codec.uc.mem_read(dagger + 0x22, 2), "little"),
                            "weapon_selector": hex(codec.call(0x47c590, actor)),
                            "animation_weapon_index": int.from_bytes(
                                codec.uc.mem_read(actor + 0x3d06, 2), "little"),
                            "resource_pp": codec.get(actor + 0x44fc),
                            "resource_mp": codec.get(actor + 0x4500)}
        codec.uc.mem_map(TARGET, 0x10000)
        npc = NativeProtocolTests().character()
        npc.update(object_id=50_000_001, npc=True, creature=205, name="닭",
                   x=4240, y=3696, z=8, hp=40, battle_mode=0,
                   appearance=[11, 14, 14, 12, 0, 9, 0, 4, 0, 0, 0, 0, 0])
        target = codec.call(0x4b6f90, TARGET, [6, 0])
        read_into(codec, target, serialize_player(npc))
        codec.put(target + 0x34, field)
        codec.put(occupancy + ((3696 >> 7) * 64 + (4240 >> 7)) * 4, target)
        codec.call(0x4c2b00, 0x58dd1c, [target])
        result["target_lookup"] = hex(codec.call(0x464f80, field, [npc["object_id"]]))
        result["raster_rect_blocked"] = {"player": raster.rectangle(4208, 3696),
                                         "target": raster.rectangle(4240, 3696)}
        result["target"] = {"actor": hex(target), "wire_id": codec.get(target + 0x48),
                            "creature": int.from_bytes(codec.uc.mem_read(target + 0x20, 2), "little"),
                            "npc_flag": codec.uc.mem_read(target + 0x3d0d, 1)[0],
                            "hp": int.from_bytes(codec.uc.mem_read(target + 0x66, 2), "little")}
        codec.capture_transport()
        # Original action queue, weapon selector and sender execute. The
        # resource-only animation lookup has no asset graph in this fixture.
        for address, cleanup, value in ((0x475150, 12, 0), (0x48d950, 0, 1)):
            codec.uc.hook_add(UC_HOOK_CODE,
                              lambda *args, n=cleanup, v=value: codec.ret(n, v),
                              begin=address, end=address)
        # 483f50 has already prepared path state when this UI CString branch
        # begins. Its captured resource pointer is not a valid host string.
        codec.uc.hook_add(UC_HOOK_CODE,
                          lambda uc, *_: uc.reg_write(UC_X86_REG_EIP, 0x484425),
                          begin=0x484064, end=0x484064)
        result["attack_return"] = codec.call(0x47a3e0, actor, [target, mode])
        result["outbound_after_attack"] = [wire.hex() for wire in codec.outbound]
        result["outbound"] = [wire.hex() for wire in codec.outbound]
        result["parsed_actions"] = [{key: parsed[key]
                                     for key in ("x", "y", "motion_mode", "kind", "args", "path")}
                                    for parsed in (parse_action(wire) for wire in codec.outbound
                                                   if wire[:4] == struct.pack("<I", 0x231))]
        result["after"] = {"resource_pp": codec.get(actor + 0x44fc),
                           "resource_mp": codec.get(actor + 0x4500),
                           "target_hp": int.from_bytes(codec.uc.mem_read(target + 0x66, 2), "little"),
                           "position": list(struct.unpack("<iii", codec.uc.mem_read(actor + 4, 12))),
                           "path_index": codec.get(actor + 0x3e80),
                           "path_count": codec.get(actor + 0x3e7c),
                           "queued_actions": codec.get(actor + 0x3ca0),
                           "target_id": codec.get(actor + 0x3cb0)}
        assert result['player_full_reader_writer_exact']
        assert result['player']['dagger_definition'] == expected_definition
        assert result['player']['weapon_selector'] == result['player']['dagger']
        assert result['after']['target_hp'] == 40
        assert result['after']['resource_pp'] == result['player']['resource_pp']
        assert result['after']['resource_mp'] == result['player']['resource_mp']
        if mode == 0:
            assert len(result['parsed_actions']) == 1
            action = result['parsed_actions'][0]
            assert action['kind'] == 1 and action['args'] == [(5, npc['object_id'])]
            assert action['path'] == []
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["halt_pc"] = hex(codec.uc.reg_read(UC_X86_REG_EIP))
        result["recent"] = list(codec.recent)
    result["instructions"] = budget.count
    result["faults"] = budget.faults
    result["edges"] = budget.edges
    ((output_dir or OUT) / f"dagger-attack-mode{mode}-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                     encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return not result.get('error') and not result['faults']


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', type=int, choices=(0, 1), default=0)
    parser.add_argument('--wire', type=Path)
    parser.add_argument('--definition', type=int, default=50)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
    raise SystemExit(0 if main(args.mode, args.wire, args.output, args.definition) else 1)
