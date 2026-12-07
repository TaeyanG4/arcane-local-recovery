"""Bounded original action-9 movement on the native K07 terrain raster.

Default runs a terrain-only actor fixture. --connected attempts original
outbound packet setup and fails closed at its first missing OS dependency.
No game process, window, save, or host network is used.
Version: 2.5.1 (selected original map and observed path-search footprint).
"""
import json
import hashlib
import struct
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/astra-first-skill")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import ARC, BUF, OBJ, NativeCodec
from probe_native_raster import RasterProbe
from probe_skill_integration import SkillCodec
from test_native_protocol import NativeProtocolTests
from world_protocol import serialize_player,event


def main():
    map_arg = next((arg for arg in sys.argv[1:] if arg.startswith('--map=')), None)
    map_id = map_arg.split('=', 1)[1] if map_arg else 'K07'
    if map_id not in ('K07', 'L12', 'OLD'):
        raise ValueError('unsupported original map fixture')
    output_arg = next((arg for arg in sys.argv[1:] if arg.startswith('--output=')), None)
    output_path = Path(output_arg.split('=', 1)[1]) if output_arg else None
    if output_path is not None and output_path.exists():
        raise ValueError('explicit output must be a new file')
    scenario_arg = next((arg for arg in sys.argv[1:] if arg.startswith("--scenario=")), None)
    scenario = scenario_arg.split("=", 1)[1] if scenario_arg else "normal"
    if scenario not in ("normal", "zero", "reroute", "cancel", "target-clear", "collision"):
        raise ValueError("unsupported trace scenario")
    trace_boundary = "--trace-boundary" in sys.argv
    enclosing = "--enclosing" in sys.argv
    if (scenario != "normal" or enclosing) and not trace_boundary:
        raise ValueError("scenario and enclosing runs require --trace-boundary to preserve baseline output")
    def coordinate_arg(name,default):
        arg=next((arg for arg in sys.argv[1:] if arg.startswith(name+'=')),None)
        values=tuple(map(int,arg.split('=',1)[1].split(','))) if arg else default
        if len(values)!=2 or any(not 0<=value<8160 for value in values):
            raise ValueError('start/goal must be two K07 coordinates')
        return values
    start_x,start_y=coordinate_arg('--start',(4208,3696))
    goal_x,goal_y=coordinate_arg('--goal',(start_x,start_y) if scenario=='zero' else (4272,3760))
    mobility_arg=next((a for a in sys.argv[1:] if a.startswith("--mobility=")),None)
    mobility=mobility_arg.split("=",1)[1] if mobility_arg else None
    if mobility not in (None,"none","trot","horse","both","remove"):raise ValueError("unsupported mobility fixture")
    connected_mode = "--connected" in sys.argv
    flag_arg = next((arg for arg in sys.argv[1:] if arg.startswith("--npc-flag=")), None)
    npc_flag = int(flag_arg.split("=", 1)[1]) if flag_arg else 1
    if npc_flag not in (0, 1):
        raise ValueError("NPC flag must be 0 or 1")
    idle_arg = next((arg for arg in sys.argv[1:] if arg.startswith("--idle-ticks=")), None)
    idle_ticks = int(idle_arg.split("=", 1)[1]) if idle_arg else 0
    if not 0 <= idle_ticks <= 128:
        raise ValueError("idle ticks must be 0..128")
    full_reader = "--full-reader" in sys.argv
    if full_reader and npc_flag != 0:
        raise ValueError("full reader case requires --npc-flag=0")
    probe = RasterProbe(SkillCodec() if full_reader else None)
    probe.prepare(map_id)
    c = probe.c
    static_proxy = '--static-proxy' in sys.argv
    proxy_rectangles = []
    proxy_window = None
    if static_proxy:
        # Conservative all-frame source geometry, not the full original field
        # loader. Original45a350 inserts each proxy as a ground mask4 blocker.
        # Portals remain triggers, never physical walls in this comparison.
        from contextlib import redirect_stdout
        from io import StringIO
        import build_entry_registry as builder
        _, proxy_rectangles = builder.navigation_geometry(
            map_id, builder.TileMetadata(), builder.SpriteFrames(builder.sprite_names()))
        with redirect_stdout(StringIO()):
            objects = builder.probe(map_id)
        portals = {tuple(row[5]['rectangle']) for row in objects
                   if row[3] == 'CEvnt' and row[5]['h']}
        proxy_rectangles = [rect for rect in proxy_rectangles if rect not in portals]
        # Bound this short-path experiment. All emitted waypoints and observed
        # positions are checked against the covered window in the result.
        proxy_window = [max(0,min(start_x,goal_x)-256),max(0,min(start_y,goal_y)-256),
                        min(8160,max(start_x,goal_x)+256),min(8160,max(start_y,goal_y)+256)]
        l,t,r,b = proxy_window
        proxy_rectangles = [rect for rect in proxy_rectangles
                            if rect[2]>l and rect[0]<r and rect[3]>t and rect[1]<b]
        for rect in proxy_rectangles:
            probe.call(0x45a350, probe.raster, (*rect, 0, 60, 4))
    if mobility is not None and not (full_reader and connected_mode and output_path):raise ValueError("mobility requires connected full reader and new output")
    full_wire = None
    if full_reader:
        actor = c.construct()
        appearance = [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7]
        character = dict(id=7, object_id=1000007, slot=0, name="Arrival",
                         map=map_id, x=start_x, y=start_y, z=0, battle_mode=0,
                         hp=60, appearance=appearance)
        full_wire = serialize_player(character)
        writer = NativeProtocolTests()
        writer.codec = NativeCodec()
        if writer.native_character(character) != full_wire:
            raise RuntimeError("local full-player wire differs from original writer")
        c.read_into(full_wire)
        if c.uc.mem_read(actor + 0x3d0d, 1) != b"\x00":
            raise RuntimeError("full reader did not create local player flag 0")
        c.reading = False
    else:
        actor = OBJ
    field = probe.raster - 0x26c
    # K07 is 255 x 255 tiles at 32 px. The field owns a separate bounds check
    # and 128 px actor index in addition to the 8 px collision raster.
    c.put(field + 0x198, 8160)
    c.put(field + 0x19c, 8160)
    c.put(field + 0x1a8, 64)
    occupancy = 0x1b00000
    c.put(field + 0x368, occupancy)
    c.put(occupancy + ((start_y >> 7) * 64 + (start_x >> 7)) * 4, actor)
    if not full_reader:
        # The older fixture constructed selected members but did not run the
        # class-6 factory/full player reader. Retain it as a comparison case.
        for member in (0x40c4, 0x41ac, 0x4294, 0x4300, 0x43e8):
            probe.call(0x46cbb0, actor + member, ())
        probe.call(0x4eb1a0, actor + 0x3cf0, ())
        for member in (0x98, 0x9c, 0x4014):
            c.put(actor + member, c.get(0x55c1bc))
        c.put(actor, 0x5101e0)  # CMover vtable installed at original 0x47128d.
    c.put(actor + 4, start_x)
    c.put(actor + 8, start_y)
    c.put(actor + 12, 0)
    c.put(actor + 0x34, field)
    sprite_file = ROOT / "runtime/sprite/amrAMale_stop.spr"
    sprite_bytes = sprite_file.read_bytes()
    assert struct.unpack_from("<I", sprite_bytes, 0x408)[0] == 8
    frame_at = struct.unpack_from("<I", sprite_bytes, 0x428)[0] + 1
    relative_rect = struct.unpack_from("<4i", sprite_bytes, frame_at + 16)
    name_length = sprite_bytes[frame_at + 35]
    assert name_length < 255
    height = struct.unpack_from("<H", sprite_bytes, frame_at + 60 + name_length)[0]
    flags = tuple(sprite_bytes[frame_at + 64 + name_length:frame_at + 66 + name_length])
    sprite = OBJ + 0xc000
    c.put(actor + 0x28, sprite)
    for index, side in enumerate(relative_rect):
        c.put(sprite + 0x14 + 4 * index, side)
        c.put(actor + 0x10 + 4 * index, side + (start_x if index % 2 == 0 else start_y))
    c.put(sprite + 0x30, height, 2)
    c.put(sprite + 0x34, flags[0], 1)
    c.put(sprite + 0x35, flags[1], 1)
    c.put(actor + 0x48, 1000007)
    c.put(actor + 0x20, 220, 2)
    c.put(actor + 0x45a0, 220, 2)
    c.put(actor + 0x66, 60, 2)
    if not full_reader:
        c.put(actor + 0x3d0d, npc_flag, 1)
    c.put(actor + 0x49a8, 0x7fffffff)
    c.put(0x58ccc0, actor)
    c.put(0x58cce4, field)
    c.put(0x58cca8, int(connected_mode))
    c.put(0x533510, 1000007)
    c.uc.mem_write(BUF + 0x10000, (ROOT / "inspection/creatures.bin").read_bytes())
    c.put(0x58cd4c, BUF + 0x10000)
    c.uc.mem_write(ARC + 0x1000, (ROOT / "inspection/stats.bin").read_bytes())
    c.put(0x58cd50, ARC + 0x1000)
    c.put(0x58d55c, 300)
    if not full_reader:
        c.put(actor + 0x49d0, OBJ + 0x5000)
        c.put(OBJ + 0x5000, 0x510268)
    # A single isolated thread has no critical-section contention. Keep the
    # original lock call sites; model only the Win32 enter/leave side effect.
    for iat, stub in ((0x50e34c, 0x50d610), (0x50e348, 0x50d620),
                      (0x50e354, 0x50d630)):
        c.put(iat, stub)
        c.uc.hook_add(UC_HOOK_CODE, lambda *_: c.ret(4), begin=stub, end=stub)
    # The original CRT static initializers construct four CStringData pools.
    # Running the same constructors supplies real allocation sizes/free lists.
    for pool, size in ((0x595750, 0x50), (0x595728, 0x90),
                       (0x595700, 0x110), (0x5956d8, 0x210)):
        probe.call(0x4d0953, pool, (size, 0x40))
    # The process CRT is not initialized in Unicorn. Model only malloc/free,
    # with real isolated memory, as native_codec already does for new/delete.
    def malloc(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        count = c.get(sp + 4)
        if c.heap + count > 0x1500000:
            raise RuntimeError("fixture heap exhausted")
        result = c.heap
        c.heap += (count + 15) & ~15
        c.uc.mem_write(result, bytes(count))
        c.ret(0, result)

    c.uc.hook_add(UC_HOOK_CODE, malloc, begin=0x4d864c, end=0x4d864c)
    c.uc.hook_add(UC_HOOK_CODE, lambda *_: c.ret(0), begin=0x4d84b4, end=0x4d84b4)
    c.uc.hook_add(UC_HOOK_CODE, malloc, begin=0x4de0ab, end=0x4de0ab)

    def inflate_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, dx, dy = (c.get(sp + k) for k in (4, 8, 12))
        for k, delta in ((0, -dx), (4, -dy), (8, dx), (12, dy)):
            c.put(rect + k, c.get(rect + k) + delta)
        c.ret(12, 1)

    def point_in_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, x, y = (c.get(sp + k) for k in (4, 8, 12))
        x = x if x < 0x80000000 else x - 0x100000000
        y = y if y < 0x80000000 else y - 0x100000000
        sides = [c.get(rect + k) for k in (0, 4, 8, 12)]
        sides = [v if v < 0x80000000 else v - 0x100000000 for v in sides]
        c.ret(12, int(sides[0] <= x < sides[2] and sides[1] <= y < sides[3]))

    def copy_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        destination, source = c.get(sp + 4), c.get(sp + 8)
        c.uc.mem_write(destination, bytes(uc.mem_read(source, 16)))
        c.ret(8, 1)

    for iat, stub, handler in ((0x50e608, 0x50d660, inflate_rect),
                               (0x50e63c, 0x50d670, point_in_rect),
                               (0x50e644, 0x50d6c0, copy_rect)):
        c.put(iat, stub)
        c.uc.hook_add(UC_HOOK_CODE, handler, begin=stub, end=stub)
    # CString assignment uses Win32 lstrlenA after the movement animation
    # changes. Preserve its byte-counting semantics in isolated memory.
    def lstrlen(uc, _pc, _size, _unused):
        source = c.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        length = 0
        if source:
            while length < 4096 and uc.mem_read(source + length, 1) != b"\x00":
                length += 1
            if length == 4096:
                raise RuntimeError("fixture lstrlenA limit")
        c.ret(4, length)

    c.put(0x50e28c, 0x50d680)
    c.uc.hook_add(UC_HOOK_CODE, lstrlen, begin=0x50d680, end=0x50d680)
    # CString reference counts use these Win32 atomic primitives. The
    # fixture is single-threaded, so a literal LONG update is equivalent.
    atomics = []
    def atomic(delta):
        def run(uc, _pc, _size, _unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            pointer = c.get(sp + 4)
            old = c.get(pointer)
            value = (old + delta) & 0xffffffff
            atomics.append({"delta": delta, "pointer": hex(pointer),
                            "old": old, "new": value, "return_pc": hex(c.get(sp))})
            c.put(pointer, value)
            c.ret(4, value)
        return run

    for iat, stub, delta in ((0x50e2f0, 0x50d690, 1),
                             (0x50e2ec, 0x50d6a0, -1)):
        c.put(iat, stub)
        c.uc.hook_add(UC_HOOK_CODE, atomic(delta), begin=stub, end=stub)
    outbound = []
    if connected_mode:
        # Reuse the audited in-memory archive/socket boundary from H-A-15.
        # Original action selection and 0x451a90 serialization still execute.
        archive_out = None
        def archive_constructor(uc, _pc, _size, _unused):
            nonlocal archive_out
            archive_out = uc.reg_read(UC_X86_REG_ECX)
            c.put(archive_out + 0x14, 0)
            c.put(archive_out + 0x24, BUF + 0x80000)
            c.put(archive_out + 0x28, BUF + 0x81000)
            c.ret(16, archive_out)

        def archive_length(*_args):
            c.ret(0, c.get(archive_out + 0x24) - (BUF + 0x80000))

        def socket_send(uc, _pc, _size, _unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            pointer, length, flag = (c.get(sp + offset) for offset in (4, 8, 12))
            if flag != 1 or not 0 <= length <= 4096:
                raise RuntimeError("unexpected isolated socket send")
            outbound.append(bytes(uc.mem_read(pointer, length)).hex())
            c.ret(12, 1)

        for address, handler in ((0x4f5f59, lambda *_: c.ret(4)),
                                 (0x4f51a7, archive_constructor),
                                 (0x4f530b, lambda *_: c.ret(0)),
                                 (0x4edb98, archive_length),
                                 (0x4f5fe1, lambda *_: c.ret(0, BUF + 0x80000)),
                                 (0x432900, socket_send),
                                 (0x4f5283, lambda *_: c.ret(0)),
                                 (0x4f5ff3, lambda *_: c.ret(0))):
            c.uc.hook_add(UC_HOOK_CODE, handler, begin=address, end=address)
    faults = []
    def invalid_memory(uc, access, address, size, value, _unused):
        faults.append({"access": access, "address": hex(address), "size": size,
                       "value": hex(value), "pc": hex(uc.reg_read(UC_X86_REG_EIP))})
        return False

    c.uc.hook_add(UC_HOOK_MEM_INVALID, invalid_memory)
    recent = deque(maxlen=24)
    reached = []
    string_trace = []
    branches = []
    completion_checks = []
    boundary_trace = []
    scenario_actions = []
    collision_injection = []
    path_search_calls = []
    current_tick = 0
    current_phase = "initial_command"

    def state_at(pc):
        sp = c.uc.reg_read(UC_X86_REG_ESP)
        row = {"tick": current_tick, "phase": current_phase, "pc": hex(pc),
               "esp": hex(sp), "eax": hex(c.uc.reg_read(UC_X86_REG_EAX)),
               "ecx": hex(c.uc.reg_read(UC_X86_REG_ECX)),
               "position": list(struct.unpack("<iii", c.uc.mem_read(actor + 4, 12))),
               "path_index": c.get(actor + 0x3e80),
               "path_count": c.get(actor + 0x3e7c),
               "queued_actions": c.get(actor + 0x3ca0),
               "movement_state": c.uc.mem_read(actor + 0xb4, 1)[0],
               "goal_state": list(struct.unpack("<iii", c.uc.mem_read(actor + 0xa8, 12))),
               "outbound_count": len(outbound)}
        if pc in (0x484b00, 0x4844c0, 0x47f5a0, 0x483f50,
                  0x484ae0, 0x47eae0, 0x447020, 0x432900):
            row["return_pc"] = hex(c.get(sp))
        return row

    def trace(uc, pc, _size, _unused):
        recent.append(hex(pc))
        if pc == 0x421890:
            sp = uc.reg_read(UC_X86_REG_ESP)
            path_search_calls.append(dict(
                tick=current_tick,
                goal=list(struct.unpack('<3i', uc.mem_read(sp+8, 12))),
                start=list(struct.unpack('<3i', uc.mem_read(sp+20, 12))),
                relative_rect=list(struct.unpack('<4i', uc.mem_read(sp+32, 16))),
                height=c.get(sp+56), budget=c.get(sp+64)))
        if scenario == "collision" and pc == 0x47eae0 and current_tick == 24 and not collision_injection:
            x, y, z = struct.unpack("<iii", c.uc.mem_read(actor + 4, 12))
            cell_index = (y // 8) * 1020 + (x // 8)
            cell = probe.second + cell_index
            before = c.uc.mem_read(cell, 1)[0]
            c.uc.mem_write(cell, b"\x07")
            collision_injection.append({"tick": current_tick, "position": [x, y, z],
                                        "raster_array": "second", "cell_index": cell_index,
                                        "before": before, "after": 7})
        if trace_boundary and pc in {
                0x484b00, 0x484b1c, 0x484b1f, 0x484b21, 0x484b26,
                0x484b4b, 0x484b68, 0x484b6d, 0x484b88,
                0x4844c0, 0x484557, 0x48455c, 0x47f5a0, 0x47f5ba,
                0x47f6e0, 0x47f6f0, 0x47f77f, 0x47f79d,
                0x483f50, 0x47f7a2, 0x47f7ae,
                0x484ae0, 0x484af1, 0x47eae0, 0x45cb50, 0x45a1d0, 0x47eb16,
                0x4211e0, 0x468bf0,
                0x47eba5, 0x47ebb6, 0x447020, 0x432900}:
            if len(boundary_trace) < 3000:
                boundary_trace.append(state_at(pc))
        if pc in (0x4ece9e, 0x4ed405, 0x4ed41b):
            sp = uc.reg_read(UC_X86_REG_ESP)
            ecx = uc.reg_read(UC_X86_REG_ECX)
            string_trace.append({"pc": hex(pc), "sp": hex(sp), "ecx": hex(ecx),
                                 "arg": hex(c.get(sp + 4)),
                                 "at_ecx": hex(c.get(ecx)),
                                 "static_empty": hex(c.get(0x55c1bc))})
        if pc in {0x47aaac, 0x47aab6, 0x47aafe,
                  0x47ab30, 0x47ebc0, 0x47eed7,
                  0x47ef86, 0x47f500, 0x47f5a0, 0x47eae0,
                  0x47f5c2, 0x47f636, 0x47eb16, 0x47ebb6,
                  0x47eba5, 0x47a3c0, 0x445930,
                  0x451a90, 0x447020, 0x44dc40}:
            reached.append(hex(pc))
        if pc == 0x47eb16:
            completion_checks.append({"position": list(struct.unpack(
                "<iii", c.uc.mem_read(actor + 4, 12))),
                "native_collision_result": uc.reg_read(UC_X86_REG_EAX) & 0xff})
        if pc in (0x47f6e0, 0x47f6f0, 0x47f77f, 0x47f7af,
                  0x47fc20, 0x47fce5, 0x47b020, 0x483f50,
                  0x468bf0, 0x47eae0, 0x447020):
            branches.append({"pc": hex(pc), "position": list(struct.unpack(
                "<iii", c.uc.mem_read(actor + 4, 12))),
                "path_index": c.get(actor + 0x3e80),
                "path_count": c.get(actor + 0x3e7c),
                "target_id": c.get(actor + 0x3cb0),
                "goal_state": list(struct.unpack("<iii", c.uc.mem_read(actor + 0xa8, 12))),
                "movement_state": c.uc.mem_read(actor + 0xb4, 1)[0]})

    c.uc.hook_add(UC_HOOK_CODE, trace)
    result = {"map": map_id, "path_search_calls": path_search_calls,
              "static_proxy": static_proxy, "proxy_rectangles": len(proxy_rectangles),
              "proxy_window": proxy_window,
              "start": [start_x, start_y, 0], "goal": [goal_x, goal_y, 0],
              "connected_mode": connected_mode,
              "actor_npc_flag": npc_flag,
              "full_reader": full_reader,
              "native_full_writer_parity": True if full_reader else None,
              "full_reader_wire_bytes": len(full_wire) if full_wire is not None else None,
              "full_reader_wire_sha256": hashlib.sha256(full_wire).hexdigest() if full_wire is not None else None,
              "sprite_source": "runtime/sprite/amrAMale_stop.spr",
              "sprite_frame_at": hex(frame_at), "relative_rect": relative_rect,
              "height": height, "flags": flags}
    result["mobility"]=mobility
    if mobility is not None:
        c.local_owner(1000007)
        selected=[] if mobility=="none" else [1021] if mobility=="trot" else [1273] if mobility=="horse" else [1021,1273]
        for ability in selected:c.dispatch(1000007,[event(1000007,0x1c,struct.pack("<II",ability,1000007))])
        c.reading=False
        result["native_speed_start"]=c.call(0x483400,actor)
    ticks = []
    arrival_tick = None
    arrival_state = None
    arrival_outbound_count = None
    idle_state_changes = []
    try:
        result["return"] = probe.call(0x47aa30, actor, (goal_x, goal_y, 0, 1))
        result["after_command"] = {
            "position": list(struct.unpack("<iii", c.uc.mem_read(actor + 4, 12))),
            "goal_state": list(struct.unpack("<iii", c.uc.mem_read(actor + 0xa8, 12))),
            "path_index": c.get(actor + 0x3e80),
            "path_count": c.get(actor + 0x3e7c),
            "waypoints": [list(struct.unpack("<iii", c.uc.mem_read(actor + 0x3d14 + 12*i, 12)))
                          for i in range(min(c.get(actor + 0x3e7c), 30))],
            "target_id": c.get(actor + 0x3cb0),
            "queued_actions": c.get(actor + 0x3ca0)}
        for tick in range(32 if scenario in ("cancel", "collision") else 512):
            current_tick = tick + 1
            if mobility=="remove" and current_tick==5:
                for ability in selected:c.dispatch(1000007,[event(1000007,0x1d,struct.pack("<II",ability,1000007))])
                c.reading=False
                result["native_speed_after_remove"]=c.call(0x483400,actor)
            if enclosing:
                current_phase = "enclosing_actor_update"
                probe.call(0x484b00, actor, (0,))
            else:
                current_phase = "action_update"
                probe.call(0x4844c0, actor, ())
                current_phase = "maintenance_update"
                probe.call(0x484ae0, actor, ())
            if scenario == "reroute" and current_tick == 12:
                current_phase = "retarget_command"
                before = state_at(0x47aa30)
                response = probe.call(0x47aa30, actor, (4264, 3696, 0, 1))
                scenario_actions.append({"kind": "retarget_action9", "tick": current_tick,
                                         "goal": [4264, 3696, 0], "return": response,
                                         "before": before, "after": state_at(0x47aa30)})
            elif scenario == "cancel" and current_tick == 12:
                current_phase = "native_stop_action"
                before = state_at(0x47b020)
                response = probe.call(0x47b020, actor, (0,))
                scenario_actions.append({"kind": "native_stop_action8", "tick": current_tick,
                                         "return": response, "before": before,
                                         "after": state_at(0x47b020)})
            elif scenario == "target-clear" and current_tick == 12:
                current_phase = "target_clear_only"
                before = state_at(0x47bc50)
                response = probe.call(0x47bc50, actor, ())
                scenario_actions.append({"kind": "native_target_clear_only", "tick": current_tick,
                                         "return": response, "before": before,
                                         "after": state_at(0x47bc50)})
            state = {"tick": tick + 1,
                     "position": list(struct.unpack("<iii", c.uc.mem_read(actor + 4, 12))),
                     "path_index": c.get(actor + 0x3e80),
                     "path_count": c.get(actor + 0x3e7c),
                     "queued_actions": c.get(actor + 0x3ca0),
                     "movement_state": c.uc.mem_read(actor + 0xb4, 1)[0]}
            if not ticks or any(state[k] != ticks[-1][k] for k in
                                ("position", "path_index", "path_count",
                                 "queued_actions", "movement_state")):
                ticks.append(state)
            if arrival_tick is None and state["path_index"] >= state["path_count"] and state["queued_actions"] == 0:
                arrival_tick = tick + 1
                arrival_state = state
                arrival_outbound_count = len(outbound)
            elif arrival_tick is not None and any(
                    state[k] != arrival_state[k] for k in
                    ("position", "path_index", "path_count", "queued_actions", "movement_state")):
                idle_state_changes.append(state)
            if arrival_tick is not None and tick + 1 >= arrival_tick + idle_ticks:
                break
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["halt_pc"] = hex(c.uc.reg_read(UC_X86_REG_EIP))
        result["stack"] = hex(c.uc.reg_read(UC_X86_REG_ESP))
        result["ecx"] = hex(c.uc.reg_read(UC_X86_REG_ECX))
        result["eax"] = hex(c.uc.reg_read(UC_X86_REG_EAX))
        result["ebx"] = hex(c.uc.reg_read(UC_X86_REG_EBX))
        result["actor_vtable"] = hex(c.get(actor))
        result["method_18"] = hex(c.get(c.get(actor) + 0x18))
    result["reached"] = reached
    if trace_boundary:
        result["trace_boundary"] = boundary_trace
        result["trace_scenario"] = scenario
        result["trace_enclosing"] = enclosing
        result["scenario_actions"] = scenario_actions
        result["collision_injection"] = collision_injection
    result["branches"] = branches
    result["completion_checks"] = completion_checks
    result["outbound_hex"] = outbound
    result["atomics"] = atomics
    result["faults"] = faults
    result["string_trace"] = string_trace
    result["tick_changes"] = ticks
    result["recent"] = list(recent)
    result["queued_actions"] = c.get(actor + 0x3ca0)
    result["path_points"] = c.get(actor + 0x3e7c)
    result["last_tick"] = tick + 1 if "tick" in locals() else 0
    result["arrival_tick"] = arrival_tick
    result["idle_ticks_requested"] = idle_ticks
    result["idle_ticks_observed"] = result["last_tick"] - arrival_tick if arrival_tick else 0
    result["idle_state_changes"] = idle_state_changes
    result["arrival_outbound_count"] = arrival_outbound_count
    result["outbound_after_arrival"] = outbound[arrival_outbound_count:] if arrival_outbound_count is not None else []
    result["final_position"] = list(struct.unpack("<iii", c.uc.mem_read(actor + 4, 12)))
    result["path_waypoints"] = [list(struct.unpack("<iii", c.uc.mem_read(actor + 0x3d14 + 12*i, 12)))
                                for i in range(min(c.get(actor + 0x3e7c), 30))]
    result["instructions"] = probe.instructions
    if proxy_window is not None:
        l,t,r,b = proxy_window
        points = result.get('after_command', {}).get('waypoints', []) + [
            row['position'] for row in ticks]
        result['proxy_window_contains_route'] = all(l+16<=p[0]<r-16 and t+16<=p[1]<b-16 for p in points)
    output_name = (f"native-path-trace-{scenario}{'-enclosing' if enclosing else '-split'}.json" if trace_boundary
                   else "native-path-local-full-reader-idle-result.json" if connected_mode and idle_ticks and full_reader
                   else "native-path-local-full-reader-result.json" if connected_mode and full_reader
                   else "native-path-local-player-idle-result.json" if connected_mode and idle_ticks and npc_flag == 0
                   else "native-path-local-player-result.json" if connected_mode and npc_flag == 0
                   else "native-path-connected-idle-result.json" if connected_mode and idle_ticks
                   else "native-path-connected-boundary.json" if connected_mode
                   else "native-path-result.json")
    (output_path if output_path is not None else Path(__file__).with_name(output_name)).write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
