"""Exact-byte native dialog receive guard for the isolated Arcane runtime.

Two original dispatcher calls are wrapped in verified .text padding. The
second wrapper owns rejected CItem script bodies and frees them exactly once.
The original archived executable is read as input and never written here.
"""
import hashlib
import struct

from arcane.client_input_patch import CODE_OFFSET as INPUT_OFFSET, input_code

IMAGE_BASE=0x400000
OPEN_VA=0x50dc00
BODY_VA=0x50dd00
OPEN_OFFSET=OPEN_VA-IMAGE_BASE
BODY_OFFSET=BODY_VA-IMAGE_BASE
V7_SHA256='fd70ea51c1793e2a000fd8af31dfb03247a8a12cb824c272c1ab6e8bb71c7a1a'
GUARDED_SHA256='57572e537f168c68b8af5da1323f9494f84ddf7aa2602fbcb1ddd17b5f9fd791'


class X86:
    def __init__(self,base):
        self.base=base
        self.data=bytearray()
        self.labels={}
        self.fixups=[]

    def emit(self,hexbytes):
        self.data.extend(bytes.fromhex(hexbytes))

    def label(self,name):
        self.labels[name]=self.base+len(self.data)

    def branch(self,opcode,target):
        self.emit(opcode)
        self.fixups.append((len(self.data),target))
        self.data.extend(bytes(4))

    def finish(self):
        for offset,target in self.fixups:
            destination=self.labels[target] if isinstance(target,str) else target
            struct.pack_into('<i',self.data,offset,destination-(self.base+offset+4))
        return bytes(self.data)


def open_guard_code():
    a=X86(OPEN_VA)
    a.emit('51 a1 c0 cc 58 00 85 c0');a.branch('0f 84','reject')
    a.emit('83 b8 a8 3f 00 00 00');a.branch('0f 85','reject')
    a.emit('8b 54 24 0c 8b 52 48 39 90 b0 3c 00 00');a.branch('0f 85','reject')
    a.emit('b9 38 31 58 00');a.branch('e8',0x48ac70)
    a.emit('59');a.branch('e9',0x448aa0)
    a.label('reject');a.emit('59 c2 08 00')
    return a.finish()


def body_guard_code():
    a=X86(BODY_VA)
    a.emit('53 56 57 51 8b 74 24 14 8b 7c 24 18 8b 1d c0 cc 58 00 85 db')
    a.branch('0f 84','reject')
    a.emit('85 ff');a.branch('0f 84','reject')
    a.emit('83 bb a8 3f 00 00 01');a.branch('0f 85','reject')
    a.emit('8b 47 48 39 83 b0 3c 00 00');a.branch('0f 85','reject')
    a.emit('8d 8f 7c 3f 00 00 ff 76 08');a.branch('e8',0x413080)
    a.emit('85 c0');a.branch('0f 84','reject')
    a.emit('83 78 04 00');a.branch('0f 85','reject')
    a.emit('59 5f 5e 5b');a.branch('e9',0x448b80)
    a.label('reject');a.emit('8b 46 0c 85 c0');a.branch('0f 84','done')
    a.emit('50');a.branch('e8',0x4ece93)
    a.emit('83 c4 04 c7 46 0c 00 00 00 00')
    a.label('done');a.emit('59 5f 5e 5b c2 08 00')
    return a.finish()


def _section(data):
    pe_offset=struct.unpack_from('<I',data,0x3c)[0]
    optional_size=struct.unpack_from('<H',data,pe_offset+20)[0]
    header=pe_offset+24+optional_size
    if (data[header:header+8]!=b'.text\0\0\0' or
            struct.unpack_from('<III',data,header+12)!=(0x1000,0x10d000,0x1000)):
        # Tuple is VirtualAddress, SizeOfRawData, PointerToRawData.
        raise ValueError('Unexpected executable .text section layout')
    return header


def _call(site,destination):
    return b'\xe8'+struct.pack('<i',destination-(IMAGE_BASE+site+5))


def apply_dialog_patch(data,patch):
    """Apply only after the v7 input bridge, through the audited patch callback."""
    opening= open_guard_code()
    body=body_guard_code()
    if len(opening)!=66 or len(body)!=137:
        raise ValueError('Native dialog guard layout changed')
    input_end=INPUT_OFFSET+len(input_code()[0])
    if input_end>OPEN_OFFSET or OPEN_OFFSET+len(opening)>BODY_OFFSET or BODY_OFFSET+len(body)>0x10e000:
        raise ValueError('Native dialog guard overlaps executable code')
    header=_section(data)
    old_virtual=INPUT_OFFSET+len(input_code()[0])-0x1000
    new_virtual=BODY_OFFSET+len(body)-0x1000
    patch(OPEN_OFFSET,bytes(len(opening)),opening,'Guard original dialog table open and sweep old rows')
    patch(BODY_OFFSET,bytes(len(body)),body,'Guard script body target/key and release rejected ownership')
    patch(header+8,struct.pack('<I',old_virtual),struct.pack('<I',new_virtual),
          'Include native dialog receive guards in executable .text')
    patch(0x37737,bytes.fromhex('e864130100'),_call(0x37737,OPEN_VA),
          'Guard original event 2a table open')
    patch(0x37781,bytes.fromhex('85f67410'),b'\x90'*4,
          'Route null target body to rejecting owner cleanup')
    patch(0x37790,bytes.fromhex('e8eb130100'),_call(0x37790,BODY_VA),
          'Guard original event 2b body execution')


def verify_dialog_patch(data,require_fingerprint=False):
    opening=open_guard_code();body=body_guard_code()
    header=_section(data)
    expected=((OPEN_OFFSET,opening),(BODY_OFFSET,body),
              (header+8,struct.pack('<I',BODY_OFFSET+len(body)-0x1000)),
              (0x37737,_call(0x37737,OPEN_VA)),
              (0x37781,b'\x90'*4),
              (0x37790,_call(0x37790,BODY_VA)))
    for offset,value in expected:
        if data[offset:offset+len(value)]!=value:
            raise ValueError(f'Native dialog guard mismatch at {offset:#x}')
    if require_fingerprint and hashlib.sha256(data).hexdigest()!=GUARDED_SHA256:
        raise ValueError('Native dialog runtime fingerprint mismatch')


def verify_native_off(data):
    if hashlib.sha256(data).hexdigest()!=V7_SHA256:
        raise ValueError('Native OFF requires the audited v7 runtime')
