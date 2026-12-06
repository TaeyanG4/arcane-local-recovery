"""Audited input bridge for the archived Arcane 1.10 executable.

cnc-ddraw scales messages to its main HWND, but not CFieldWnd's 800x416
child HWND. Make that child mouse-transparent via WS_DISABLED and route the
main window's already-normalized field clicks to the original MFC dispatcher.
All injected code lives in verified zero padding in the executable .text.
No live-process writes or OS interaction happen in this module.
"""
import struct

CODE_VA = 0x50D900
CODE_OFFSET = CODE_VA - 0x400000


class X86:
    def __init__(self):
        self.data=bytearray(); self.labels={}; self.fixups=[]

    def emit(self, code):
        self.data.extend(bytes.fromhex(code))

    def label(self, name):
        self.labels[name]=CODE_VA+len(self.data)

    def branch(self, opcode, target):
        self.emit(opcode)
        self.fixups.append((len(self.data),target))
        self.data.extend(bytes(4))

    def finish(self):
        for offset,target in self.fixups:
            dest=self.labels[target] if isinstance(target,str) else target
            struct.pack_into('<i',self.data,offset,dest-(CODE_VA+offset+4))
        return bytes(self.data),dict(self.labels)


def input_code():
    a=X86()
    # Replacement for CMainWnd's call to CWnd::WindowProc. Preserve thiscall
    # args/registers; tail-dispatch with the field object only for field clicks.
    a.label('dispatch')
    a.emit('56 57 8b f1 8b 3d c4 cc 58 00 85 ff')  # esi=main, edi=field
    a.branch('0f 84','main')
    a.emit('83 7f 1c 00')
    a.branch('0f 84','main')
    a.emit('8b 44 24 0c 3d 02 02 00 00')         # WM_LBUTTONUP
    a.branch('0f 85','right_up')
    a.emit('83 bf e0 00 00 00 00')
    a.branch('0f 85','field')                     # release outside field too
    a.label('right_up')
    a.emit('3d 05 02 00 00')                     # WM_RBUTTONUP
    a.branch('0f 85','message')
    a.emit('83 bf e4 00 00 00 00')
    a.branch('0f 85','field')
    a.label('message')
    a.emit('3d 01 02 00 00')
    a.branch('0f 84','bounds')
    a.emit('3d 02 02 00 00')
    a.branch('0f 84','bounds')
    a.emit('3d 04 02 00 00')
    a.branch('0f 84','bounds')
    a.emit('3d 05 02 00 00')
    a.branch('0f 85','main')
    a.label('bounds')
    a.emit('ff 77 1c ff 15 54 e5 50 00 85 c0')  # IsWindowVisible(field)
    a.branch('0f 84','main')
    a.emit('0f bf 44 24 14 3d 20 03 00 00')      # signed x; unsigned check rejects negative
    a.branch('0f 83','main')
    a.emit('0f bf 44 24 16 2b 86 bc 00 00 00 3d a0 01 00 00')
    a.branch('0f 83','main')                      # y - main.field_top in [0,416)
    a.label('field')
    a.emit('0f b7 54 24 14 0f bf 44 24 16 2b 86 bc 00 00 00')
    a.emit('c1 e0 10 0b c2 89 44 24 14 8b cf 5f 5e')
    a.branch('e9',0x4EFC37)                      # original MFC dispatch, field this
    a.label('main')
    a.emit('8b ce 5f 5e')
    a.branch('e9',0x4EFC37)

    # A field drag must retain capture on the scaled main HWND, never the
    # unscaled child. Preserve SetCapture's stdcall argument and return value.
    a.label('capture')
    a.emit('a1 d8 2c 58 00 89 44 24 04 ff 25 74 e5 50 00')

    # Before every field tick, reconcile both held buttons with physical input.
    # Right-button mode (field+e4) continuously retargets movement; a lost UP
    # used to leave it set forever. Do not cancel an ordinary click's path.
    a.label('tick')
    a.emit('56 8b f1 ff 15 44 e5 50 00 3b 05 d8 2c 58 00') # GetActiveWindow
    a.branch('0f 85','clear_both')
    a.emit('83 be e0 00 00 00 00')
    a.branch('0f 84','right_state')
    a.emit('6a 01 ff 15 20 e6 50 00 f6 c4 80')  # VK_LBUTTON high bit only
    a.branch('0f 85','right_state')
    a.emit('c7 86 e0 00 00 00 00 00 00 00')
    a.emit('ff 15 b8 e4 50 00 3b 05 d8 2c 58 00') # GetCapture, release ours only
    a.branch('0f 85','right_state')
    a.emit('ff 15 70 e5 50 00')
    a.label('right_state')
    a.emit('83 be e4 00 00 00 00')
    a.branch('0f 84','tick_done')
    a.emit('6a 02 ff 15 20 e6 50 00 f6 c4 80')
    a.branch('0f 85','tick_done')
    a.branch('e9','clear_right')
    a.label('clear_both')
    a.emit('c7 86 e0 00 00 00 00 00 00 00')
    a.emit('ff 15 b8 e4 50 00 3b 05 d8 2c 58 00')
    a.branch('0f 85','clear_right')
    a.emit('ff 15 70 e5 50 00')
    a.label('clear_right')
    a.emit('83 be e4 00 00 00 00')
    a.branch('0f 84','tick_done')
    a.emit('c7 86 e4 00 00 00 00 00 00 00 c7 46 3c 00 00 00 00')
    a.emit('c7 86 b4 00 00 00 00 00 00 00')
    a.label('tick_done')
    a.emit('8b ce 5e')
    a.branch('e9',0x4B78C0)
    return a.finish()


def verify_input_patch(data):
    """Reject a stale client before a launcher claiming the new build starts it."""
    code,labels=input_code()
    if data[CODE_OFFSET:CODE_OFFSET+len(code)] != code:
        raise ValueError('Client input update missing; run python tools/prepare_runtime.py')
    expected={0xc10ba:bytes.fromhex('6800000058'),0xc10cb:bytes.fromhex('6a00')}
    for offset,target in ((0xc16dd,'dispatch'),(0xbb9ae,'capture'),(0xbf892,'tick')):
        expected[offset]=b'\xe8'+struct.pack('<i',labels[target]-(0x400000+offset+5))
    for offset,value in expected.items():
        if data[offset:offset+len(value)] != value:
            raise ValueError(f'Client input update mismatch at {offset:#x}')


def apply_input_patch(data, patch):
    """Apply exact-byte-checked patches through the runtime builder callback."""
    code,labels=input_code()
    if CODE_OFFSET+len(code)>0x10E000:
        raise ValueError('Input bridge exceeds verified .text padding')
    patch(CODE_OFFSET,bytes(len(code)),code,'Route normalized main-window input to original field handlers; clear released held-button states')
    # Expand .text VirtualSize within existing raw bytes; size/layout unchanged.
    pe_offset=struct.unpack_from('<I',data,0x3c)[0]
    opt_size=struct.unpack_from('<H',data,pe_offset+20)[0]
    text_header=pe_offset+24+opt_size
    if data[text_header:text_header+8] != b'.text\0\0\0':
        raise ValueError('Unexpected executable section layout')
    virtual_size=CODE_OFFSET+len(code)-0x1000
    patch(text_header+8,struct.pack('<I',0x10C8A6),struct.pack('<I',virtual_size),'Include input bridge in executable .text virtual size')
    patch(0xc10ba,bytes.fromhex('6800000050'),bytes.fromhex('6800000058'),
          'WS_DISABLED on field child: physical clicks target the cnc-ddraw main window')
    # CreateField immediately called EnableWindow(TRUE), undoing WS_DISABLED
    # before the first click. Keep this child disabled after creation as well.
    patch(0xc10cb,bytes.fromhex('6a01'),bytes.fromhex('6a00'),
          'Preserve field mouse transparency in the post-create EnableWindow call')
    for offset,target,original in (
        (0xc16dd,'dispatch','e855e50200'),
        (0xbb9ae,'capture','ff1574e55000'),
        (0xbf892,'tick','e82980ffff'),
    ):
        old=bytes.fromhex(original)
        new=b'\xe8'+struct.pack('<i',labels[target]-(0x400000+offset+5))
        patch(offset,old,new+b'\x90'*(len(old)-len(new)),f'Call input compatibility {target} bridge')
