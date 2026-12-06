"""Run original x86 serializers in isolated Unicorn memory; no GUI or OS access.

Version: 1.2.0. The process cannot issue native Windows calls. Only the audited serializer and
small CArchive helpers execute; all imports and unmapped accesses fail closed.
"""
from pathlib import Path
import hashlib
import json
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from _legacy_support import install
install()
sys.path.insert(0, str(ROOT / 'tools/pydeps'))
import pefile
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

OBJ = 0x1000000
ARC = 0x1100000
BUF = 0x1200000
STACK = 0x2000000
STOP = 0x3000000


class NativeCodec:
    def __init__(self):
        exe = ROOT / 'inspection/extracted/Program_Executable_Files/Main.exe'
        data = exe.read_bytes()
        if hashlib.sha256(data).hexdigest() != 'ec18c52895e2726bd4619ed3ced517f9d8813d6615d6007fe2b51100902c3f6a':
            raise ValueError('Original Main.exe does not match the audited build')
        pe = pefile.PE(data=data)
        self.uc = Uc(UC_ARCH_X86, UC_MODE_32)
        image = pe.get_memory_mapped_image()
        self.uc.mem_map(0x400000, (len(image) + 0xFFF) & ~0xFFF)
        self.uc.mem_write(0x400000, image)
        for addr, size in [(0,0x1000),(OBJ,0x10000),(ARC,0x10000),(BUF,0x100000),(STACK,0x100000),(STOP,0x1000)]:
            self.uc.mem_map(addr, size)
        self.uc.mem_map(0x1300000,0x100000)
        self.uc.mem_map(0x1400000,0x100000)
        self.heap = 0x1400000
        self.uc.mem_write(0x1300000,(ROOT/'inspection/items.bin').read_bytes())
        self.put(0x58cd48,0x1300000)
        self.strings = {}
        self.reading = False
        self.trace = []
        self.last_field = None
        self.uc.hook_add(UC_HOOK_CODE, self.code)
        self.uc.hook_add(UC_HOOK_MEM_READ, self.read_hook, begin=OBJ, end=OBJ+0x4A20)
        self.uc.hook_add(UC_HOOK_MEM_WRITE, self.write_hook, begin=BUF, end=BUF+0xFFFFF)

    def get(self, addr):
        return struct.unpack('<I', self.uc.mem_read(addr,4))[0]

    def put(self, addr, value, size=4):
        self.uc.mem_write(addr, (value & ((1 << (8*size))-1)).to_bytes(size,'little'))

    def ret(self, cleanup, value=0):
        sp = self.uc.reg_read(UC_X86_REG_ESP)
        self.uc.reg_write(UC_X86_REG_EAX, value)
        self.uc.reg_write(UC_X86_REG_ESP, sp + 4 + cleanup)
        self.uc.reg_write(UC_X86_REG_EIP, self.get(sp))

    def code(self, uc, addr, size, unused):
        if addr == 0x4ECE6A:  # C++ operator new; isolated bump allocator.
            sp = uc.reg_read(UC_X86_REG_ESP)
            count = self.get(sp+4)
            allocation = self.heap
            self.heap += (count+15) & ~15
            if self.heap > 0x1500000:
                raise ValueError('Fixture heap exhausted')
            uc.mem_write(allocation,bytes(count))
            self.ret(0,allocation)
        elif addr == 0x4D79B8:  # rand used for initial item colour, overwritten by wire.
            self.ret(0,0)
        elif addr == 0x4ECE93:  # delete; fixture heap resets between cases.
            self.ret(0)
        elif self.reading and addr == 0x4F4FFE:
            from arcane.arcane_protocol import ArchiveReader
            sp = uc.reg_read(UC_X86_REG_ESP)
            archive, field = self.get(sp+4), self.get(sp+8)
            pos = self.get(archive+0x24)
            reader = ArchiveReader(bytes(uc.mem_read(pos,self.get(archive+0x28)-pos)))
            self.strings[field-OBJ] = reader.cstring().decode('cp949')
            self.put(field,OBJ+0x600c)  # Empty CStringData for skipped UI registration.
            self.put(archive+0x24,pos+reader.position)
            self.ret(8,archive)
        elif self.reading and addr in {0x468A90,0x483950,0x483320,0x47C590,0x4ED652,0x4ED129}:
            # Visual/name normalization and derived state; none consume archive.
            self.ret(0)
        elif self.reading and addr == 0x46D440:
            self.ret(24)
        elif self.reading and addr == 0x4754B0:
            self.ret(4)
        elif addr == 0x4F4F2E:
            sp = uc.reg_read(UC_X86_REG_ESP)
            archive, field = self.get(sp+4), self.get(sp+8)
            offset = field - OBJ
            raw = self.strings.get(offset, '').encode('cp949')
            if len(raw) >= 255:
                raise ValueError('Native fixture strings must be short')
            pos = self.get(archive+0x24)
            self.trace.append({'wire':pos-BUF, 'field':hex(offset), 'type':'cstring', 'size':len(raw)+1})
            uc.mem_write(pos, bytes([len(raw)])+raw)
            self.put(archive+0x24,pos+len(raw)+1)
            self.ret(8,archive)
        elif addr == 0x481970:  # Final object recomputation; consumes no archive data.
            self.ret(0)
        elif addr == 0x4F5428:
            sp = uc.reg_read(UC_X86_REG_ESP)
            source, count = self.get(sp+4), self.get(sp+8)
            archive = uc.reg_read(UC_X86_REG_ECX)
            pos = self.get(archive+0x24)
            uc.mem_write(pos,bytes(uc.mem_read(source,count)))
            self.put(archive+0x24,pos+count)
            self.ret(8)
        elif addr in (0x4F54B8,0x4F5534):
            raise ValueError('Serializer exceeded archive buffer')
        elif getattr(self, 'extra_code_range', None) is not None and \
                self.extra_code_range[0] <= addr < self.extra_code_range[1]:
            return
        elif addr < 0x400000 or addr >= 0x50E000:
            raise ValueError(f'Unexpected code execution at {addr:#x}')

    def read_hook(self, uc, access, addr, size, value, unused):
        self.last_field = (addr-OBJ,size)

    def write_hook(self, uc, access, addr, size, value, unused):
        self.trace.append({'wire':addr-BUF, 'field':hex(self.last_field[0]) if self.last_field else None,
                           'size':size, 'value':value, 'pc':hex(uc.reg_read(UC_X86_REG_EIP))})

    def player(self, values=None, strings=None, mode=3, address=0x472710):
        self.reading = False
        self.heap = 0x1400000
        self.uc.mem_write(OBJ, bytes(0x10000))
        self.uc.mem_write(ARC, bytes(0x100))
        self.put(OBJ+0x3D0D,1,1)
        self.put(OBJ+0x49D0,OBJ+0x5000)
        self.put(OBJ+0x5000,0x510268)
        for offset, value in (values or {}).items():
            if isinstance(value,tuple):
                value,size=value
            else:
                size=4
            self.put(OBJ+offset,value,size)
        self.strings = strings or {}
        self.trace=[]
        self.last_field=None
        self.put(0x583008,mode)
        self.put(ARC+0x24,BUF)
        self.put(ARC+0x28,BUF+0x100000)
        sp = STACK+0xF0000
        self.put(sp,STOP)
        self.put(sp+4,ARC)
        self.uc.reg_write(UC_X86_REG_ESP,sp)
        self.uc.reg_write(UC_X86_REG_ECX,OBJ)
        self.uc.emu_start(address,STOP,count=200000)
        if self.uc.reg_read(UC_X86_REG_EIP) != STOP:
            raise ValueError('Serializer instruction limit')
        return bytes(self.uc.mem_read(BUF,self.get(ARC+0x24)-BUF))

    def read_player(self, data, mode=3):
        """Validate original reader consumption, with rendering side effects stubbed."""
        self.player({0x3d0d:(0,1)})
        self.put(0x583008,mode)
        self.uc.mem_write(OBJ,bytes(0x10000))
        self.put(OBJ+0x49d0,OBJ+0x5000)
        self.put(OBJ+0x5000,0x510268)
        self.uc.mem_write(BUF,data)
        self.put(ARC+0x14,1)
        self.put(ARC+0x24,BUF)
        self.put(ARC+0x28,BUF+len(data))
        # Only numeric resource fields are used. Never follow captured pointers.
        self.uc.mem_write(ARC+0x1000,(ROOT/'inspection/stats.bin').read_bytes())
        self.put(0x58cd50,ARC+0x1000)
        self.put(0x58d55c,300)
        self.uc.mem_write(BUF+0x10000,(ROOT/'inspection/creatures.bin').read_bytes())
        self.put(0x58cd4c,BUF+0x10000)
        sp=STACK+0xf0000
        self.put(sp,STOP); self.put(sp+4,ARC)
        self.uc.reg_write(UC_X86_REG_ESP,sp)
        self.uc.reg_write(UC_X86_REG_ECX,OBJ)
        self.strings={}; self.reading=True
        self.uc.emu_start(0x472710,STOP,count=200000)
        if self.uc.reg_read(UC_X86_REG_EIP)!=STOP or self.get(ARC+0x24)!=BUF+len(data):
            raise ValueError('Reader did not consume exactly one player')
        return bytes(self.uc.mem_read(OBJ,0x4a20)),dict(self.strings)

    def read_packet(self, data, address):
        """Run an audited packet reader after the dispatcher consumed its opcode."""
        self.heap=0x1400000
        self.uc.mem_write(OBJ,bytes(0x10000))
        self.uc.mem_write(ARC,bytes(0x100))
        self.uc.mem_write(BUF,data)
        self.put(ARC+0x14,1)
        self.put(ARC+0x24,BUF+4)
        self.put(ARC+0x28,BUF+len(data))
        sp=STACK+0xf0000
        self.put(sp,STOP); self.put(sp+4,ARC)
        self.uc.reg_write(UC_X86_REG_ESP,sp)
        self.uc.reg_write(UC_X86_REG_ECX,OBJ)
        self.strings={}; self.reading=True
        self.uc.emu_start(address,STOP,count=200000)
        if self.uc.reg_read(UC_X86_REG_EIP)!=STOP or self.get(ARC+0x24)!=BUF+len(data):
            raise ValueError('Reader did not consume exactly one packet')
        return bytes(self.uc.mem_read(OBJ,0x100)),dict(self.strings)

    def call(self, address, this=OBJ, args=(), *, instruction_limit=200000):
        """Call an audited original helper against the current isolated fixture."""
        if not isinstance(instruction_limit, int) or not 1 <= instruction_limit <= 2000000:
            raise ValueError('Native helper budget outside fixture bound')
        sp=STACK+0xf0000
        self.put(sp,STOP)
        for i,value in enumerate(args): self.put(sp+4+i*4,value)
        self.uc.reg_write(UC_X86_REG_ESP,sp)
        self.uc.reg_write(UC_X86_REG_ECX,this)
        self.uc.emu_start(address,STOP,count=instruction_limit)
        if self.uc.reg_read(UC_X86_REG_EIP)!=STOP:
            raise ValueError('Native helper instruction limit')
        return self.uc.reg_read(UC_X86_REG_EAX)


if __name__ == '__main__':
    codec=NativeCodec()
    data=codec.player(strings={0x98:'Arcane',0x9c:'local'})
    (ROOT/'inspection/player-fixture.bin').write_bytes(data)
    (ROOT/'inspection/player-wire-trace.json').write_text(json.dumps(codec.trace,indent=2),encoding='utf-8')
    print('native serialized player bytes:',len(data))
    print(json.dumps(codec.trace,indent=2))
