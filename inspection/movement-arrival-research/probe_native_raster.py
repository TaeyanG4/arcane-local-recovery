"""Bounded, read-only K07 raster construction in preserved x86 code.

No game process, window, saves, or host graphics are touched. Only the RECT
translation import is implemented; terrain tests execute in original code.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/field-research")]

from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import NativeCodec, STACK, STOP
from probe_entry_candidates import TileMetadata, read_tiles


class RasterProbe:
    def __init__(self, codec=None, *, instruction_budget=20_000_000, seconds=30):
        if not 1 <= instruction_budget <= 500_000_000 or not 0 < seconds <= 600:
            raise ValueError('invalid native raster probe budget')
        self.c = codec if codec is not None else NativeCodec()
        self.c.uc.mem_map(0x1600000, 0x400000)
        self.c.uc.mem_map(0x1a00000, 0x400000)
        self.c.uc.mem_map(0x2300000, 0x400000)
        self.c.uc.mem_map(0x2700000, 0x400000)
        self.raster = 0x1601000
        self.tile_array = 0x1a00000
        self.tile_object = 0x1a30000
        self.records = 0x1a40000
        self.first = 0x2300000
        self.second = 0x2700000
        self.instructions = 0
        self.instruction_budget = instruction_budget
        self.deadline = time.monotonic() + seconds
        self.c.uc.hook_add(UC_HOOK_CODE, self.count)

        def offset_rect(uc, _pc, _size, _unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            rect, dx, dy = (self.c.get(sp + k) for k in (4, 8, 12))
            for k, delta in ((0, dx), (4, dy), (8, dx), (12, dy)):
                self.c.put(rect + k, self.c.get(rect + k) + delta)
            self.c.ret(12, 1)

        self.c.put(0x50e640, 0x50d600)
        self.c.uc.hook_add(UC_HOOK_CODE, offset_rect, begin=0x50d600, end=0x50d600)

    def count(self, uc, pc, _size, _unused):
        self.instructions += 1
        if self.instructions > self.instruction_budget or time.monotonic() > self.deadline:
            raise RuntimeError(f"probe budget at {pc:#x}: {self.instructions} instructions")

    def call(self, pc, this, args):
        sp = STACK + 0xf0000
        self.c.put(sp, STOP)
        for index, arg in enumerate(args):
            self.c.put(sp + 4 + index * 4, arg)
        self.c.uc.reg_write(UC_X86_REG_ESP, sp)
        self.c.uc.reg_write(UC_X86_REG_ECX, this)
        self.c.uc.emu_start(pc, STOP, timeout=max(1, int((self.deadline - time.monotonic()) * 1_000_000)),
                            count=max(1, self.instruction_budget - self.instructions))
        if self.c.uc.reg_read(UC_X86_REG_EIP) != STOP:
            raise RuntimeError(f"native call stopped at {self.c.uc.reg_read(UC_X86_REG_EIP):#x}")
        return self.c.uc.reg_read(UC_X86_REG_EAX) & 0xff

    def prepare(self, map_id='K07'):
        c = self.c
        tiles = read_tiles(map_id)
        metadata = TileMetadata()
        unique = sorted(set(tiles))
        for index, tile in enumerate(unique):
            record = self.records + index * 16
            # The original loader forces IDs 0 and 1 to block.
            c.put(record, metadata.get(tile) | (1 if tile in (0, 1) else 0))
            c.put(self.records + 0x40000 + tile * 4, record)
        c.put(0x58d808, self.records + 0x40000)
        c.uc.mem_write(self.tile_array, bytes().join(t.to_bytes(2, "little") for t in tiles))
        c.put(self.tile_object + 4, self.tile_array)
        for offset, value in {
            0x00: 0, 0x04: 0, 0x08: 8160, 0x0c: 8160,
            0x10: 8160, 0x14: 8160, 0x18: 1020, 0x1c: 1020,
            0x20: self.first, 0x24: self.second,
            0x28: 8, 0x2c: 8, 0x30: 0, 0x34: 0,
        }.items():
            c.put(self.raster + offset, value)
        self.call(0x45a580, self.raster, (self.tile_object, 32, 32))
        return tiles, metadata, len(unique)

    def rectangle(self, x, y, half=8):
        # 0x45cb90 accepts a by-value RECT, z, ignored arg, and mask.
        return self.call(0x45a050, self.raster,
                         (x - half, y - half, x + half, y + half, 0, 0x0f))


def main():
    probe = RasterProbe()
    tiles, metadata, unique = probe.prepare()
    candidates = [(4208, 3696), (4216, 3696), (4224, 3696),
                  (4232, 3696), (4240, 3696), (4272, 3696), (4304, 3696)]
    points = []
    for x, y in candidates:
        tile = tiles[(y // 32) * 255 + x // 32]
        points.append({"x": x, "y": y, "tile": tile,
                       "tile_blocked": metadata.blocked(tile),
                       "raster_cell": probe.c.uc.mem_read(probe.first + (y // 8) * 1020 + x // 8, 1)[0],
                       "native_rect_blocked": probe.rectangle(x, y)})
    corridor = []
    for step in range(9):
        x, y = 4208 + 8 * step, 3696 + 8 * step
        corridor.append({"x": x, "y": y, "half_extent": 16,
                         "native_rect_blocked": probe.rectangle(x, y, 16)})
    result = {"map": "K07", "unique_tiles": unique,
              "instructions": probe.instructions, "points": points,
              "diagonal_corridor": corridor}
    Path(__file__).with_name("native-raster-result.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
