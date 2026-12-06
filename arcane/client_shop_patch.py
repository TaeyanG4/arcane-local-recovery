"""Version 1.2.0: accept the native undyed palette for dual-potion stock.

SHOP is a local server/runtime extension.  The original price renderer,
global SumGold, stock reader and other inventory paths remain native.
"""
import hashlib
import struct

from arcane.client_arrival_patch import ARRIVAL_SHA256, IMAGE_BASE, X86

CODE_RVA=0x1A6000
STATE_RVA=0x1A7000
CODE_VA=IMAGE_BASE+CODE_RVA
STATE_VA=IMAGE_BASE+STATE_RVA
CODE_RAW=0x16B000
STATE_RAW=0x16C000
SECTION_SIZE=0x1000
SECTION_HEADER=0x290+80
SHOP_SHA256='cdf25994d475f68b8c347d2865c13c038dadf64597fd31754b7c774377012b0c'

SESSION=0
SOCKET=4
OWNER_PTR=8
OWNER_ID=12
FIELD=16
VALID=20
SEEN=24
REV_LO=28
REV_HI=32
GOLD=36
HIGH_EPOCH=40
PHASE=44       # 0 idle, 1 pending DoBuy, 2 issued, 3 sent
QUOTE_EPOCH=48
NPC=52
STOCK=56
MAXIMUM=60
PENDING_NPC=64
# Added only by the separately fingerprinted SHOP v3 extension. The v1 image
# and its generated code stay byte-identical when dual=False.
DUAL_MODE=68
MAGIC_STOCK=72
MAGIC_MAXIMUM=76

SITES=(
    (0x433CA3,bytes.fromhex('8b400689410c'),'bind'),
    (0x4360A0,bytes.fromhex('0f8757060000'),'receive'),
    (0x41908F,bytes.fromhex('e8ecf30000'),'do_buy'),
    (0x42C92C,bytes.fromhex('e86fd10100'),'confirm'),
    (0x42FF06,bytes.fromhex('e855c80400'),'hud_a'),
    (0x430059,bytes.fromhex('e802c70400'),'hud_b'),
)


def _state(a,opcode,offset):
    a.emit(opcode);a.word(STATE_VA+offset)


def _abs(a,opcode,address):
    a.emit(opcode);a.word(address)


def _set(a,offset,value):
    _state(a,'c7 05',offset);a.word(value)


def _cmp(a,offset,value):
    _state(a,'83 3d',offset);a.emit(f'{value:02x}')


def _field_u31(a,offset,reject):
    a.emit('8b 46');a.emit(f'{offset:02x}')
    a.emit('85 c0');a.branch('0f 84',reject)
    a.emit('3d ff ff ff 7f');a.branch('0f 83',reject)


def shop_code(*, base=CODE_VA, dual=False):
    a=X86(base)
    # Preserve the original %D load/store and its incoming register/flag ABI.
    a.label('bind')
    a.emit('9c 60 8b 5e 04 85 db');a.branch('0f 84','bind_fault')
    a.emit('8b 50 06 85 d2');a.branch('0f 84','bind_fault')
    a.emit('8b 4b 0c')
    _state(a,'3b 1d',SOCKET);a.branch('0f 85','bind_reset')
    a.emit('85 c9');a.branch('0f 84','bind_reset')
    a.emit('39 d1');a.branch('0f 84','bind_done')
    _abs(a,'a1',0x58CCC0)
    a.emit('85 c0');a.branch('0f 85','bind_fault')
    a.label('bind_reset')
    a.emit('bf');a.word(STATE_VA)
    a.emit('b9 11 00 00 00 31 c0 f3 ab')  # clear 17 private dwords
    _state(a,'89 1d',SOCKET);_state(a,'89 15',SESSION)
    a.branch('e9','bind_done')
    a.label('bind_fault')
    _set(a,SESSION,0);_set(a,VALID,0);_set(a,PHASE,0)
    a.emit('89 d9 85 c9');a.branch('0f 84','bind_done')
    a.branch('e8',0x4358F0)  # original CAsyncSocket::Close, on this transport
    a.label('bind_done')
    a.emit('61 9d 8b 40 06 89 41 0c')
    a.branch('e9',0x433CA9)

    # For non-SHOP packets, redo the original CMP so the original JA/JE
    # receive switch sees exactly its own flags.
    a.label('receive')
    a.emit('81 f9');a.word(0x504F4853)
    a.branch('0f 84','record')
    a.emit('81 f9 07 12 00 00')
    a.branch('0f 87',0x4366FD)
    a.branch('e9',0x4360A6)
    a.label('record')
    a.emit('9c 60 89 c6 29 c2 83 fa '+('3c' if dual else '30'))
    a.branch('0f 85','fault')
    a.emit('8d 76 fc')  # esi = start of the 52-byte record
    a.emit('66 83 7e 04 '+('03' if dual else '01'));a.branch('0f 85','fault')
    _state(a,'a1',SESSION)
    a.emit('85 c0');a.branch('0f 84','fault')
    a.emit('39 46 08');a.branch('0f 85','foreign')
    _abs(a,'8b 1d',0x58CCC0)
    a.emit('85 db');a.branch('0f 84','foreign')
    a.emit('8b 46 0c 85 c0');a.branch('0f 84','fault')
    a.emit('3d ff ff ff 7f');a.branch('0f 83','fault')
    a.emit('39 43 48');a.branch('0f 85','foreign')
    _abs(a,'39 05',0x533510);a.branch('0f 85','foreign')
    _abs(a,'8b 3d',0x58CCE4)
    a.emit('85 ff');a.branch('0f 84','foreign')
    _state(a,'a1',OWNER_ID)
    a.emit('85 c0');a.branch('0f 84','record_owner_ok')
    a.emit('39 46 0c');a.branch('0f 85','foreign')
    a.label('record_owner_ok')
    a.emit('f7 46 14 00 00 00 80');a.branch('0f 85','fault')
    a.emit('f7 46 18 00 00 00 80');a.branch('0f 85','fault')
    _cmp(a,SEEN,0);a.branch('0f 84','record_schema')
    a.emit('8b 46 14');_state(a,'3b 05',REV_HI)
    a.branch('0f 82','foreign');a.branch('0f 87','record_schema')
    a.emit('8b 46 10');_state(a,'3b 05',REV_LO)
    a.branch('0f 82','foreign');a.branch('0f 87','record_schema')
    a.emit('8b 46 18');_state(a,'3b 05',GOLD)
    a.branch('0f 85','fault')
    a.label('record_schema')
    a.emit('80 7e 06 01');a.branch('0f 84','snapshot')
    a.emit('80 7e 06 02');a.branch('0f 84','close')
    a.branch('e9','fault')

    a.label('snapshot')
    a.emit('80 7e 07 00');a.branch('0f 84','wallet')
    a.emit('80 7e 07 01');a.branch('0f 85','fault')
    for off in (28,32,36):_field_u31(a,off,'fault')
    if dual:
        _field_u31(a,52,'fault')
        a.emit('8b 46 34 3b 46 24');a.branch('0f 84','fault')
        a.emit('83 7e 38 23');a.branch('0f 85','fault')
        a.emit('83 7e 3c 05');a.branch('0f 87','fault')
    a.emit('83 7e 28 02');a.branch('0f 85','fault')
    a.emit('83 7e 2c 19');a.branch('0f 85','fault')
    a.emit('8b 46 30 85 c0')
    if not dual:a.branch('0f 84','fault')
    a.emit('83 f8 05');a.branch('0f 87','fault')
    if dual:
        a.emit('0b 46 3c');a.branch('0f 84','fault')
    a.emit('8b 46 1c');_state(a,'3b 05',HIGH_EPOCH)
    a.branch('0f 82','foreign');a.branch('0f 84','quote_same')
    _cmp(a,PHASE,1);a.branch('0f 85','fault')
    a.emit('8b 46 20');_state(a,'3b 05',PENDING_NPC)
    a.branch('0f 85','fault')
    a.branch('e8','common')
    a.emit('8b 46 1c');_state(a,'a3',HIGH_EPOCH);_state(a,'a3',QUOTE_EPOCH)
    a.emit('8b 46 20');_state(a,'a3',NPC)
    a.emit('8b 46 24');_state(a,'a3',STOCK)
    a.emit('8b 46 30');_state(a,'a3',MAXIMUM)
    if dual:
        a.emit('8b 46 34');_state(a,'a3',MAGIC_STOCK)
        a.emit('8b 46 3c');_state(a,'a3',MAGIC_MAXIMUM)
    _set(a,PHASE,2)
    a.branch('e9','finish')
    a.label('quote_same')
    _cmp(a,PHASE,2);a.branch('0f 82','foreign')
    _cmp(a,PHASE,3);a.branch('0f 87','fault')
    if dual:
        _cmp(a,DUAL_MODE,3);a.branch('0f 85','fault')
        for rec,off in ((52,MAGIC_STOCK),(60,MAGIC_MAXIMUM)):
            a.emit('8b 46');a.emit(f'{rec:02x}')
            _state(a,'3b 05',off);a.branch('0f 85','fault')
    for rec,off in ((28,QUOTE_EPOCH),(32,NPC),(36,STOCK),(48,MAXIMUM),
                    (16,REV_LO),(20,REV_HI)):
        a.emit('8b 46');a.emit(f'{rec:02x}')
        _state(a,'3b 05',off);a.branch('0f 85','fault')
    a.branch('e9','finish')  # duplicate cannot reset SENT to ISSUED

    a.label('wallet')
    if dual:a.branch('e9','fault')  # wallet-only updates keep the v1 format
    for off in (28,32,36,40,44,48):
        a.emit('83 7e');a.emit(f'{off:02x} 00')
        a.branch('0f 85','fault')
    _cmp(a,PHASE,2);a.branch('0f 83','fault')
    a.branch('e8','common')
    a.branch('e9','finish')

    a.label('close')
    a.emit('80 7e 07 00');a.branch('0f 85','fault')
    for off in (28,32,36):_field_u31(a,off,'fault')
    if dual:
        _field_u31(a,52,'fault')
        a.emit('8b 46 34 3b 46 24');a.branch('0f 84','fault')
        for off in (56,60):
            a.emit(f'83 7e {off:02x} 00');a.branch('0f 85','fault')
    a.emit('83 7e 28 02');a.branch('0f 85','fault')
    a.emit('83 7e 2c 00');a.branch('0f 85','fault')
    a.emit('83 7e 30 00');a.branch('0f 85','fault')
    a.emit('8b 46 1c');_state(a,'3b 05',HIGH_EPOCH)
    a.branch('0f 82','foreign');a.branch('0f 87','close_future')
    _cmp(a,PHASE,2);a.branch('0f 82','foreign')
    _cmp(a,PHASE,3);a.branch('0f 87','fault')
    if dual:
        _cmp(a,DUAL_MODE,3);a.branch('0f 85','fault')
        a.emit('8b 46 34');_state(a,'3b 05',MAGIC_STOCK);a.branch('0f 85','fault')
    for rec,off in ((28,QUOTE_EPOCH),(32,NPC),(36,STOCK)):
        a.emit('8b 46');a.emit(f'{rec:02x}')
        _state(a,'3b 05',off);a.branch('0f 85','fault')
    a.branch('e8','common')
    _set(a,PHASE,0)
    a.branch('e8','close_ui')
    a.branch('e9','finish')
    a.label('close_future')
    _cmp(a,PHASE,2);a.branch('0f 83','fault')
    a.branch('e8','common')
    a.emit('8b 46 1c');_state(a,'a3',HIGH_EPOCH)
    _cmp(a,PHASE,1);a.branch('0f 85','finish')
    a.emit('8b 46 20');_state(a,'3b 05',PENDING_NPC)
    a.branch('0f 85','finish')
    _set(a,PHASE,0)
    a.branch('e8','close_ui')
    a.branch('e9','finish')
    a.label('close_ui')
    _abs(a,'8b 0d',0x58CC84)
    a.emit('85 c9');a.branch('0f 84','close_ui_done')
    a.emit('8b 81 e4 12 00 00 85 c0')
    a.branch('0f 84','close_ui_done')
    a.emit('8b 56 20 39 50 48')
    a.branch('0f 85','close_ui_done')
    a.branch('e8',0x428610)
    a.label('close_ui_done')
    a.emit('c3')
    a.label('foreign')
    a.branch('e9','finish')
    a.label('fault')
    _set(a,VALID,0);_set(a,PHASE,0);_set(a,SESSION,0)
    _state(a,'8b 0d',SOCKET)
    a.emit('85 c9');a.branch('0f 84','finish')
    a.branch('e8',0x4358F0)  # fail the physical connection after malformed SHOP
    a.label('finish')
    a.emit('61 9d 89 54 24 60')  # consume this whole 52-byte record
    a.branch('e9',0x436E7D)

    # Validate the actual local actor, field and ID on every UI boundary.
    # Losing the view never erases revision or epoch highwater.
    a.label('live')
    _cmp(a,VALID,1);a.branch('0f 85','live_bad')
    _cmp(a,SESSION,0);a.branch('0f 84','live_bad')
    _abs(a,'a1',0x58CCC0)
    a.emit('85 c0');a.branch('0f 84','live_bad')
    _state(a,'3b 05',OWNER_PTR);a.branch('0f 85','live_bad')
    a.emit('8b 50 48');_state(a,'3b 15',OWNER_ID)
    a.branch('0f 85','live_bad')
    _abs(a,'3b 15',0x533510);a.branch('0f 85','live_bad')
    _abs(a,'8b 15',0x58CCE4)
    a.emit('85 d2');a.branch('0f 84','live_bad')
    _state(a,'3b 15',FIELD);a.branch('0f 85','live_bad')
    a.emit('b8 01 00 00 00 c3')
    a.label('live_bad')
    _set(a,VALID,0);_set(a,PHASE,0)
    a.emit('31 c0 c3')

    a.label('do_buy')
    a.emit('9c 60');a.branch('e8','live')
    a.emit('85 c0');a.branch('0f 84','do_buy_reject')
    _cmp(a,PHASE,0);a.branch('0f 85','do_buy_reject')
    a.emit('8b 5c 24 28 85 db');a.branch('0f 84','do_buy_reject')
    a.emit('8b 43 48 85 c0');a.branch('0f 84','do_buy_reject')
    a.emit('3d ff ff ff 7f');a.branch('0f 83','do_buy_reject')
    _state(a,'a3',PENDING_NPC)
    _set(a,PHASE,1)
    a.emit('61 9d');a.branch('e9',0x428480)
    a.label('do_buy_reject')
    a.emit('61 9d c2 04 00')

    a.label('confirm')
    a.emit('9c 60');a.branch('e8','live')
    a.emit('85 c0');a.branch('0f 84','confirm_reject')
    _cmp(a,PHASE,2);a.branch('0f 85','confirm_reject')
    a.emit('8b 5c 24 28 85 db');a.branch('0f 84','confirm_reject')
    a.emit('8b 7c 24 34 85 ff');a.branch('0f 84','confirm_reject')
    if dual:
        _cmp(a,DUAL_MODE,3);a.branch('0f 85','confirm_reject')
        a.emit('81 7c 24 2c bf 00 00 00');a.branch('0f 84','confirm_health')
        a.emit('81 7c 24 2c c1 00 00 00');a.branch('0f 85','confirm_reject')
        a.emit('66 81 7b 22 c1 00');a.branch('0f 85','confirm_reject')
        a.emit('8b 44 24 30 85 c0');a.branch('0f 84','confirm_reject')
        _state(a,'3b 05',MAGIC_MAXIMUM);a.branch('0f 87','confirm_reject')
        a.emit('8b 53 48');_state(a,'3b 15',MAGIC_STOCK);a.branch('0f 85','confirm_reject')
        a.emit('bd 23 00 00 00 be 04 00 00 00')  # EBP price, ESI slot-byte offset
        a.branch('e9','confirm_selected')
        a.label('confirm_health')
    else:
        a.emit('81 7c 24 2c bf 00 00 00');a.branch('0f 85','confirm_reject')
    a.emit('8b 44 24 30 85 c0');a.branch('0f 84','confirm_reject')
    _state(a,'3b 05',MAXIMUM);a.branch('0f 87','confirm_reject')
    a.emit('66 81 7b 22 bf 00');a.branch('0f 85','confirm_reject')
    if dual:
        a.emit('8b 53 48');_state(a,'3b 15',STOCK);a.branch('0f 85','confirm_reject')
        a.emit('bd 19 00 00 00 31 f6')
        a.label('confirm_selected')
    a.emit('66 3b 83 9c 00 00 00');a.branch('0f 87','confirm_reject')
    a.emit('80 bb 9e 00 00 00 00')
    if dual:
        a.branch('0f 84','confirm_palette_ok')
        a.emit('80 bb 9e 00 00 00 ff');a.branch('0f 85','confirm_reject')
        a.label('confirm_palette_ok')
    else:
        a.branch('0f 85','confirm_reject')
    if not dual:
        a.emit('8b 43 48');_state(a,'3b 05',STOCK)
        a.branch('0f 85','confirm_reject')
    a.emit('8b 47 48');_state(a,'3b 05',NPC)
    a.branch('0f 85','confirm_reject')
    a.emit('8b 97 c8 40 00 00 85 d2');a.branch('0f 84','confirm_reject')
    a.emit('39 1c 32' if dual else '39 1a');a.branch('0f 85','confirm_reject')
    a.emit('8d 97 48 40 00 00 39 93 98 00 00 00')
    a.branch('0f 85','confirm_reject')
    _abs(a,'8b 15',0x58CC84)
    a.emit('85 d2');a.branch('0f 84','confirm_reject')
    a.emit('39 ba e4 12 00 00');a.branch('0f 85','confirm_reject')
    # Original price renderer 42fe07 adds a surcharge only for value 5.
    # Real Kelly has value 3 after native initialization; it still displays
    # the fixed local price. Keep surcharge merchants conservatively blocked.
    a.emit('83 bf 4c 45 00 00 05');a.branch('0f 84','confirm_reject')
    a.emit('83 bb d0 00 00 00 00');a.branch('0f 85','confirm_reject')
    _state(a,'8b 15',OWNER_PTR)
    # 0x4c6 is an effect ID, not an offset into the actor. Match the
    # original price renderer's active-effect lookup (42fe43..42fe55).
    a.emit('8b 8a d0 49 00 00 85 c9');a.branch('0f 84','confirm_reject')
    a.emit('68 c6 04 00 00');a.branch('e8',0x47CD20)
    a.emit('85 c0');a.branch('0f 85','confirm_reject')
    a.emit('8b 44 24 30 '+('0f af c5' if dual else '6b c0 19'))
    _state(a,'39 05',GOLD);a.branch('0f 82','confirm_reject')
    _set(a,PHASE,3)  # no second sender, including on a send failure
    a.emit('61 9d');a.branch('e9',0x449AA0)
    a.label('confirm_reject')
    a.emit('61 9d c2 10 00')

    for name in ('hud_a','hud_b'):
        a.label(name)
        a.emit('9c 60');a.branch('e8','live')
        a.emit('85 c0');a.branch('0f 84',name+'_original')
        _state(a,'a1',GOLD)
        a.emit('89 44 24 1c 61 9d c2 04 00')
        a.label(name+'_original')
        a.emit('61 9d');a.branch('e9',0x47C760)

    a.label('common')
    if dual:_set(a,DUAL_MODE,3)
    _set(a,SEEN,1);_set(a,VALID,1)
    _state(a,'89 1d',OWNER_PTR);_state(a,'89 3d',FIELD)
    a.emit('8b 46 0c');_state(a,'a3',OWNER_ID)
    a.emit('8b 46 10');_state(a,'a3',REV_LO)
    a.emit('8b 46 14');_state(a,'a3',REV_HI)
    a.emit('8b 46 18');_state(a,'a3',GOLD)
    a.emit('c3')
    return a.finish(),a.labels


def _section(name,size,rva,raw,flags):
    return struct.pack('<8sIIIIIIHHI',name,size,rva,SECTION_SIZE,raw,
                       0,0,0,0,flags)


def _jump(site,destination,length):
    return b'\xe9'+struct.pack('<i',destination-(site+5))+bytes(length-5)


def _call(site,destination):
    return b'\xe8'+struct.pack('<i',destination-(site+5))


def apply_shop_patch(data,patch):
    if hashlib.sha256(data).hexdigest()!=ARRIVAL_SHA256:
        raise ValueError('Shop patch requires exact accepted Batch10 runtime')
    code,labels=shop_code()
    if not 0<len(code)<=SECTION_SIZE:
        raise ValueError(f'SHOP code overflow: {len(code)} bytes')
    pe=struct.unpack_from('<I',data,0x3c)[0]
    optional=pe+24
    if (len(data)!=CODE_RAW or struct.unpack_from('<H',data,pe+6)[0]!=6 or
            struct.unpack_from('<I',data,optional+56)[0]!=CODE_RVA):
        raise ValueError('unexpected pre-SHOP PE layout')
    for site,old,_ in SITES:
        if data[site-IMAGE_BASE:site-IMAGE_BASE+len(old)]!=old:
            raise ValueError(f'SHOP callsite mismatch at {site:#x}')
    data.extend(bytes(2*SECTION_SIZE))
    patch(CODE_RAW,bytes(len(code)),code,'Local SHOP receive/cache and guarded native calls')
    patch(SECTION_HEADER,bytes(40),
          _section(b'.shpc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020),
          'Add SHOP RX section')
    patch(SECTION_HEADER+40,bytes(40),
          _section(b'.shpd\0\0\0',PENDING_NPC+4,STATE_RVA,STATE_RAW,0xC0000040),
          'Add SHOP private RW section')
    patch(pe+6,struct.pack('<H',6),struct.pack('<H',8),'Register two SHOP sections')
    for off in (4,8):
        old=struct.unpack_from('<I',data,optional+off)[0]
        patch(optional+off,struct.pack('<I',old),struct.pack('<I',old+SECTION_SIZE),
              'Account for SHOP section')
    patch(optional+56,struct.pack('<I',CODE_RVA),
          struct.pack('<I',STATE_RVA+SECTION_SIZE),'Map SHOP sections')
    for site,old,name in SITES:
        new=(_jump(site,labels[name],len(old)) if len(old)==6 else
             _call(site,labels[name]))
        patch(site-IMAGE_BASE,old,new,f'Guard SHOP {name} boundary')
    verify_shop_patch(data)
    return {'code_bytes':len(code),'code_va':hex(CODE_VA),'state_va':hex(STATE_VA)}


def verify_shop_patch(data,require_fingerprint=False):
    code,labels=shop_code()
    pe=struct.unpack_from('<I',data,0x3c)[0]
    optional=pe+24
    if (len(data)!=STATE_RAW+SECTION_SIZE or
            struct.unpack_from('<H',data,pe+6)[0]!=8 or
            struct.unpack_from('<I',data,optional+56)[0]!=STATE_RVA+SECTION_SIZE or
            data[SECTION_HEADER:SECTION_HEADER+40]!=
                _section(b'.shpc\0\0\0',len(code),CODE_RVA,CODE_RAW,0x60000020) or
            data[SECTION_HEADER+40:SECTION_HEADER+80]!=
                _section(b'.shpd\0\0\0',PENDING_NPC+4,STATE_RVA,STATE_RAW,0xC0000040) or
            data[CODE_RAW:CODE_RAW+len(code)]!=code or
            data[CODE_RAW+len(code):STATE_RAW]!=bytes(SECTION_SIZE-len(code)) or
            data[STATE_RAW:]!=bytes(SECTION_SIZE)):
        raise ValueError('SHOP PE sections or private state mismatch')
    for site,old,name in SITES:
        expected=(_jump(site,labels[name],len(old)) if len(old)==6 else
                  _call(site,labels[name]))
        if data[site-IMAGE_BASE:site-IMAGE_BASE+len(old)]!=expected:
            raise ValueError(f'SHOP wrapper mismatch at {site:#x}')
    if require_fingerprint and hashlib.sha256(data).hexdigest()!=SHOP_SHA256:
        raise ValueError('SHOP runtime fingerprint mismatch')


def verify_shop_off(data):
    if hashlib.sha256(data).hexdigest()!=ARRIVAL_SHA256:
        raise ValueError('SHOP OFF requires the accepted Batch10 runtime')
