"""Read-only PE disassembly and address lookup for the archived Arcane client."""
from pathlib import Path
import argparse
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).parent / 'pydeps'))
import capstone
import pefile

parser = argparse.ArgumentParser()
parser.add_argument('mode', choices=['disasm', 'xref', 'strings', 'dwords'])
parser.add_argument('value')
parser.add_argument('end', nargs='?')
parser.add_argument('--file', default='inspection/extracted/Program_Executable_Files/Main.exe')
args = parser.parse_args()
data = Path(args.file).read_bytes()
pe = pefile.PE(data=data)
base = pe.OPTIONAL_HEADER.ImageBase
def offset(va):
    return pe.get_offset_from_rva(va - base)
def addr(off):
    return base + pe.get_rva_from_offset(off)
def describe(va):
    try:
        off = offset(va)
        raw = data[off:off+100].split(b'\0')[0]
        if len(raw) >= 3:
            s = raw.decode('cp949')
            if all(c.isprintable() for c in s):
                return repr(s)
    except (Exception,):
        pass
    return ''
if args.mode == 'disasm':
    start, end = int(args.value, 0), int(args.end, 0)
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
    md.detail = True
    imports = {i.address: (d.dll.decode() + '!' + (i.name.decode() if i.name else '#'+str(i.ordinal))) for d in pe.DIRECTORY_ENTRY_IMPORT for i in d.imports}
    for i in md.disasm(data[offset(start):offset(end)], start):
        notes=[]
        for op in i.operands:
            if op.type == capstone.x86.X86_OP_IMM:
                s=describe(op.imm)
                if s: notes.append(s)
            elif op.type == capstone.x86.X86_OP_MEM and op.mem.disp in imports:
                notes.append(imports[op.mem.disp])
        print(f'{i.address:08x} {i.bytes.hex():<20} {i.mnemonic:<8} {i.op_str}' + (' ; '+', '.join(notes) if notes else ''))
elif args.mode == 'xref':
    va=int(args.value,0)
    for m in re.finditer(re.escape(struct.pack('<I',va)),data):
        print(hex(addr(m.start())))
elif args.mode == 'dwords':
    for va in range(int(args.value,0),int(args.end,0),4):
        v=struct.unpack_from('<I',data,offset(va))[0]
        print(hex(va),hex(v),describe(v))
else:
    for m in re.finditer(rb'[\x20-\x7e]{4,}', data):
        s=m.group().decode('ascii')
        if re.search(args.value,s,re.I):
            print(hex(addr(m.start())),s)
