"""Version 1.9.0: validate merchants by actor definition, preserving palette checks.

This builder never launches the game. Verification reconstructs the exact Kelly
base so unrelated executable modifications cannot pass the gate.
"""
import hashlib
import struct

import arcane.client_shop_patch as buy
from arcane.client_arrival_patch import IMAGE_BASE,X86

CODE_RVA=0x1A8000
CODE_VA=IMAGE_BASE+CODE_RVA
CODE_RAW=0x16D000
CODE_SIZE=0x2000
STATE_RVA=CODE_RVA+CODE_SIZE
STATE_VA=IMAGE_BASE+STATE_RVA
STATE_RAW=CODE_RAW+CODE_SIZE
STATE_SIZE=0x1000
SECTION_HEADER=buy.SECTION_HEADER+80
SCOPE=0
EPOCH=4
ITEM=8
NPC=12
OWNER=16
OWNER_ID=20
FIELD=24
SOCKET=28
SESSION=32
CONSUMED=36
CLOSE_SEEN=40
PRIVATE_BYTES=44
LOOT_MODE=44
LOOT_DEFINITION=48
PENDING,ISSUED,SENT,CLOSING,ABORTED=10,11,12,13,14

BASE_LABELS=buy.shop_code()[1]
SITES=(
    (0x433CA3,buy._jump(0x433CA3,BASE_LABELS['bind'],6),'bind'),
    (0x4360A0,buy._jump(0x4360A0,BASE_LABELS['receive'],6),'receive'),
    (0x4190C1,bytes.fromhex('e89af50000'),'do_sell'),
    (0x42D560,bytes.fromhex('e87bc60100'),'confirm'),
    (0x449CB1,bytes.fromhex('e84a8cfeff'),'sender'),
    (0x4287F0,bytes.fromhex('53568bf157'),'close_ui'),
    (0x42D400,bytes.fromhex('8b44241053'),'select'),
    (0x449940,bytes.fromhex('64a100000000'),'pickup'),
)
CALL_SITES={0x4190C1,0x42D560,0x449CB1}


def _p(a,opcode,offset):
    a.emit(opcode);a.word(STATE_VA+offset)


def _pset(a,offset,value):
    _p(a,'c7 05',offset);a.word(value)


def _bcmp(a,offset,value):buy._cmp(a,offset,value)
def _bset(a,offset,value):buy._set(a,offset,value)
def _b(a,opcode,offset):buy._state(a,opcode,offset)
def _abs(a,opcode,address):buy._abs(a,opcode,address)


# D132: definitions whose original unenchanted sale price and bag writer were
# exercised. Starter clothing, shield rewards and ammunition are excluded.
EQUIPMENT_DEFINITIONS = tuple(range(10, 35)) + tuple(range(40, 53)) + tuple(range(53, 62)) + tuple(range(81, 104))
EQUIPMENT_DEFINITIONS = tuple(d for d in EQUIPMENT_DEFINITIONS if d not in (35, 50, 62))


def sell_code(*,base=CODE_VA,loot=False,regional=False,equipment=False,frontier=False,infected=False,casters=False):
    if casters and not infected:
        raise ValueError('Caster sale requires infected loot')
    if infected and not frontier:
        raise ValueError('Infected sale requires frontier loot')
    if frontier and (not loot or not regional or equipment):
        raise ValueError('Frontier sale requires the regional loot core')
    if equipment and (not loot or regional):
        raise ValueError('Equipment sale requires its own guarded loot core')
    sale_version = '05' if equipment else '04' if loot else '02'
    sale_mode = 5 if equipment else 4

    if regional and not loot:
        raise ValueError('Regional sale requires the guarded loot core')
    # The optional core lives in a new section and shares guarded sale state.
    a=X86(base)
    a.label('bind')
    a.emit('9c 60 8b 50 06');_b(a,'3b 15',buy.SESSION);a.branch('0f 85','reset_private')
    a.emit('8b 5e 04');_b(a,'3b 1d',buy.SOCKET);a.branch('0f 84','bound')
    a.label('reset_private')
    a.emit('bf');a.word(STATE_VA);a.emit('b9');a.word(PRIVATE_BYTES//4)
    a.emit('31 c0 f3 ab')
    a.label('bound');a.emit('61 9d');a.branch('e9',BASE_LABELS['bind'])

    a.label('receive')
    a.emit('81 f9');a.word(0x504F4853);a.branch('0f 85',BASE_LABELS['receive'])
    # EAX points just after magic here. Bounds are checked before version read.
    a.emit('9c 60 89 c6 29 c2 83 fa 30');a.branch('0f 85','fault_record')
    a.emit('8d 76 fc 66 83 7e 04 01');a.branch('0f 84','legacy_record')
    a.emit('66 83 7e 04');a.emit(sale_version);a.branch('0f 85','fault_record')
    _b(a,'a1',buy.SESSION);a.emit('85 c0');a.branch('0f 84','fault_record')
    a.emit('39 46 08');a.branch('0f 85','finish')
    _abs(a,'8b 1d',0x58CCC0);a.emit('85 db');a.branch('0f 84','finish')
    buy._field_u31(a,12,'fault_record')
    a.emit('39 43 48');a.branch('0f 85','finish')
    _abs(a,'39 05',0x533510);a.branch('0f 85','finish')
    _abs(a,'8b 3d',0x58CCE4);a.emit('85 ff');a.branch('0f 84','finish')
    _b(a,'a1',buy.OWNER_ID);a.emit('85 c0');a.branch('0f 84','owner_ok')
    a.emit('39 46 0c');a.branch('0f 85','finish')
    a.label('owner_ok')
    if loot:
        _p(a,'83 3d',LOOT_MODE);a.emit(f'{sale_mode:02x}');a.branch('0f 85','finish')
    for offset in (20,24):
        a.emit('f7 46');a.emit(f'{offset:02x} 00 00 00 80');a.branch('0f 85','fault_record')
    _bcmp(a,buy.SEEN,0);a.branch('0f 84','schema')
    a.emit('8b 46 14');_b(a,'3b 05',buy.REV_HI)
    a.branch('0f 82','finish');a.branch('0f 87','schema')
    a.emit('8b 46 10');_b(a,'3b 05',buy.REV_LO)
    a.branch('0f 82','finish');a.branch('0f 87','schema')
    a.emit('8b 46 18');_b(a,'3b 05',buy.GOLD);a.branch('0f 85','fault_record')
    a.label('schema')
    a.emit('8b 46 1c 85 c0');a.branch('0f 84','fault_record')
    a.emit('3d ff ff ff 7f');a.branch('0f 87','fault_record')
    buy._field_u31(a,32,'fault_record')
    a.emit('83 7e 24 00');a.branch('0f 85','fault_record')
    a.emit('83 7e 28');a.emit(sale_version);a.branch('0f 85','fault_record')
    a.emit('80 7e 06 01');a.branch('0f 84','open_record')
    a.emit('80 7e 07 02');a.branch('0f 85','fault_record')
    for offset in (44,48):
        a.emit('83 7e');a.emit(f'{offset:02x} 00');a.branch('0f 85','fault_record')
    a.emit('80 7e 06 02');a.branch('0f 84','close_record')
    a.emit('80 7e 06 03');a.branch('0f 84','closed_record')
    a.branch('e9','fault_record')

    a.label('open_record')
    for code in ('80 7e 07 03','83 7e 2c 00' if loot else '83 7e 2c 08','83 7e 30 01'):
        a.emit(code);a.branch('0f 85','fault_record')
    a.emit('8b 46 1c');_b(a,'3b 05',buy.HIGH_EPOCH)
    a.branch('0f 82','finish');a.branch('0f 84','same_open')
    _bcmp(a,buy.PHASE,PENDING);a.branch('0f 84','open_pending')
    _bcmp(a,buy.PHASE,ABORTED);a.branch('0f 85','fault_record')
    a.label('open_pending')
    a.emit('8b 46 20');_b(a,'3b 05',buy.PENDING_NPC);a.branch('0f 85','fault_record')
    a.branch('e8','publish_record')
    _bcmp(a,buy.PHASE,ABORTED);a.branch('0f 84','abort_open')
    _bset(a,buy.PHASE,ISSUED);a.branch('e9','finish')
    a.label('abort_open')
    _bset(a,buy.PHASE,CLOSING);a.branch('e8','cancel');a.branch('e9','finish')
    a.label('same_open')
    _bcmp(a,buy.PHASE,ISSUED);a.branch('0f 84','same_open_check')
    _bcmp(a,buy.PHASE,SENT);a.branch('0f 85','finish')
    a.label('same_open_check')
    for rec,offset in ((28,buy.QUOTE_EPOCH),(32,buy.NPC),(16,buy.REV_LO),(20,buy.REV_HI)):
        a.emit('8b 46');a.emit(f'{rec:02x}');_b(a,'3b 05',offset);a.branch('0f 85','fault_record')
    a.branch('e9','finish')

    a.label('close_record')
    a.emit('8b 46 1c');_b(a,'3b 05',buy.HIGH_EPOCH)
    a.branch('0f 82','finish');a.branch('0f 87','future_close')
    _bcmp(a,buy.PHASE,ISSUED);a.branch('0f 84','matching_close')
    _bcmp(a,buy.PHASE,SENT);a.branch('0f 84','matching_close')
    # A local cancel is already CLOSING but still needs authoritative CLOSE.
    _bcmp(a,buy.PHASE,CLOSING);a.branch('0f 85','finish')
    a.emit('8b 46 1c');_p(a,'3b 05',CLOSE_SEEN);a.branch('0f 84','finish')
    a.label('matching_close')
    a.emit('8b 46 20');_b(a,'3b 05',buy.NPC);a.branch('0f 85','fault_record')
    a.branch('e9','close_accept')
    a.label('future_close')
    _bcmp(a,buy.PHASE,0);a.branch('0f 84','close_accept')
    _bcmp(a,buy.PHASE,PENDING);a.branch('0f 84','future_close_pending')
    _bcmp(a,buy.PHASE,ABORTED);a.branch('0f 85','fault_record')
    a.label('future_close_pending')
    a.emit('8b 46 20');_b(a,'3b 05',buy.PENDING_NPC);a.branch('0f 85','fault_record')
    a.label('close_accept')
    a.emit('8b 46 1c');_p(a,'a3',CLOSE_SEEN)
    a.branch('e8','publish_record');_bset(a,buy.PHASE,CLOSING)
    _abs(a,'8b 0d',0x58CC84);a.emit('85 c9');a.branch('0f 84','finish')
    a.emit('8b 81 e4 12 00 00 85 c0');a.branch('0f 84','finish')
    a.emit('8b 56 20 39 50 48');a.branch('0f 85','finish')
    a.branch('e8',0x4287F0);a.branch('e9','finish')
    a.label('closed_record')
    a.emit('8b 46 1c');_b(a,'3b 05',buy.HIGH_EPOCH);a.branch('0f 85','finish')
    _bcmp(a,buy.PHASE,CLOSING);a.branch('0f 85','finish')
    a.emit('8b 46 1c');_p(a,'3b 05',CLOSE_SEEN);a.branch('0f 85','finish')
    a.emit('8b 46 20');_b(a,'3b 05',buy.NPC);a.branch('0f 85','fault_record')
    a.branch('e8',BASE_LABELS['common']);_bset(a,buy.PHASE,0)
    a.branch('e9','finish')
    a.label('publish_record')
    a.branch('e8',BASE_LABELS['common'])
    for rec,offset in ((28,buy.HIGH_EPOCH),(28,buy.QUOTE_EPOCH),(32,buy.NPC),(36,buy.STOCK),(48,buy.MAXIMUM)):
        a.emit('8b 46');a.emit(f'{rec:02x}');_b(a,'a3',offset)
    a.emit('c3')
    a.label('legacy_record');a.emit('61 9d');a.branch('e9',BASE_LABELS['receive'])
    a.label('fault_record');a.branch('e8','fail')
    a.label('finish');a.branch('e9',BASE_LABELS['finish'])

    a.label('do_sell')
    a.emit('9c 60');a.branch('e8',BASE_LABELS['live'])
    a.emit('85 c0');a.branch('0f 84','open_reject')
    _bcmp(a,buy.PHASE,0);a.branch('0f 85','open_reject')
    # Original4190a0 pushes mode0 before its no-argument target resolver,
    # then NPC. 428660 consumes BOTH arguments (ret8), not just NPC.
    a.emit('83 7c 24 2c 00');a.branch('0f 85','open_reject')
    a.emit('8b 5c 24 28 85 db');a.branch('0f 84','open_reject')
    # CCreature+20 is its definition; +22 is animation/motion. CItem uses +22.
    a.emit('66 83 7b 20');a.emit('73' if equipment else '3d' if loot else '47');a.branch('0f 85','open_reject')
    a.emit('8b 43 48 85 c0');a.branch('0f 84','open_reject')
    a.emit('3d ff ff ff 7f');a.branch('0f 83','open_reject')
    if loot:
        _pset(a,LOOT_MODE,sale_mode);_pset(a,LOOT_DEFINITION,0)
    _b(a,'a3',buy.PENDING_NPC);_bset(a,buy.PHASE,PENDING)
    a.emit('61 9d');a.branch('e9',0x428660)
    a.label('open_reject');a.emit('61 9d c2 08 00')

    a.label('select')
    a.emit('9c 60');a.branch('e8',BASE_LABELS['live'])
    a.emit('85 c0');a.branch('0f 84','select_reject')
    _bcmp(a,buy.PHASE,ISSUED);a.branch('0f 85','select_reject')
    a.emit('61 9d 8b 44 24 10 53');a.branch('e9',0x42D405)
    a.label('select_reject');a.emit('61 9d 31 c0 c2 10 00')

    a.label('confirm')
    a.emit('9c 60');a.branch('e8',BASE_LABELS['live'])
    a.emit('85 c0');a.branch('0f 84','confirm_reject')
    _bcmp(a,buy.PHASE,ISSUED);a.branch('0f 85','confirm_reject')
    _p(a,'a1',SCOPE);a.emit('85 c0');a.branch('0f 84','scope_available')
    a.emit('8d 54 24 24 39 c2');a.branch('0f 82','confirm_reject')
    a.label('scope_available')
    a.emit('81 7c 24 24 65 d5 42 00');a.branch('0f 85','confirm_reject')
    a.emit('81 7c 24 18 88 cc 58 00');a.branch('0f 85','confirm_reject') # saved ECX
    a.emit('8b 5c 24 28 85 db');a.branch('0f 84','confirm_reject')
    a.emit('8b 7c 24 34 85 ff');a.branch('0f 84','confirm_reject')
    if loot:
        if equipment:
            a.emit('8b 44 24 2c')
            for definition in EQUIPMENT_DEFINITIONS:
                a.emit('3d');a.word(definition);a.branch('0f 84','loot_definition')
            a.branch('e9','confirm_reject')
        else:
            a.emit('8b 44 24 2c 3d ef 07 00 00');a.branch('0f 84','loot_definition')
            if regional:
                a.emit('3d f1 07 00 00');a.branch('0f 84','loot_definition')
            if frontier:
                for definition in ((2035,2061,2030,2037,2059) if casters else (2035,2061,2030,2037) if infected else (2035,2061)):
                    a.emit('3d');a.word(definition);a.branch('0f 84','loot_definition')
            a.emit('3d 06 08 00 00');a.branch('0f 85','confirm_reject')
        a.label('loot_definition')
        a.emit('0f b7 53 22 39 c2');a.branch('0f 85','confirm_reject')
        _p(a,'a3',LOOT_DEFINITION)
    for code in (('83 7c 24 30 01',) if loot else
                 ('81 7c 24 2c 87 00 00 00','83 7c 24 30 01','66 81 7b 22 87 00'))+(
                 '66 83 bb 9c 00 00 00 01',
                 '83 7b 34 00','83 bb d0 00 00 00 00'):
        a.emit(code);a.branch('0f 85','confirm_reject')
    # Original full-player reader leaves undyeable items at palette ff;
    # older live updates used 00. Both denote the unchanged item. Dye values
    # 01..fe still fail, independently of ownership/quantity/quote checks.
    if not equipment:
        a.emit('80 bb 9e 00 00 00 00');a.branch('0f 84','palette_ok')
    a.emit('80 bb 9e 00 00 00 ff');a.branch('0f 85','confirm_reject')
    a.label('palette_ok')
    a.emit('f6 43 46 04');a.branch('0f 85','confirm_reject')
    a.emit('8b 47 48');_b(a,'3b 05',buy.NPC);a.branch('0f 85','confirm_reject')
    _abs(a,'8b 15',0x58CC84);a.emit('85 d2');a.branch('0f 84','confirm_reject')
    a.emit('39 ba e4 12 00 00');a.branch('0f 85','confirm_reject')
    a.emit('83 ba 48 18 00 00 00');a.branch('0f 85','confirm_reject')
    a.emit('83 ba 28 11 00 00 01');a.branch('0f 85','confirm_reject')
    a.emit('8b 82 9c 11 00 00 85 c0');a.branch('0f 84','confirm_reject')
    a.emit('83 38 01');a.branch('0f 85','confirm_reject')
    a.emit('8b ba 2c 11 00 00 83 ff 2a');a.branch('0f 83','confirm_reject')
    _b(a,'a1',buy.OWNER_PTR)
    a.emit('8d 90 48 40 00 00 39 93 98 00 00 00');a.branch('0f 85','confirm_reject')
    a.emit('8b 80 c8 40 00 00 85 c0');a.branch('0f 84','confirm_reject')
    a.emit('39 1c b8');a.branch('0f 85','confirm_reject')
    a.emit('ff 73 48 b9 28 cd 58 00');a.branch('e8',0x4CCA00)
    a.emit('39 d8');a.branch('0f 85','confirm_reject')
    a.emit('8d 44 24 24');_p(a,'a3',SCOPE)
    a.emit('8b 43 48');_p(a,'a3',ITEM)
    for source,destination in ((buy.QUOTE_EPOCH,EPOCH),(buy.NPC,NPC),(buy.OWNER_PTR,OWNER),
            (buy.OWNER_ID,OWNER_ID),(buy.FIELD,FIELD),(buy.SOCKET,SOCKET),(buy.SESSION,SESSION)):
        _b(a,'a1',source);_p(a,'a3',destination)
    _pset(a,CONSUMED,0);_bset(a,buy.PHASE,SENT)
    a.emit('c7 44 24 24');a.address('confirm_return')
    a.emit('61 9d');a.branch('e9',0x449BE0)
    a.label('confirm_reject');a.emit('61 9d c2 10 00')
    a.label('confirm_return')
    a.emit('9c 60 8d 44 24 24');_p(a,'8b 15',SCOPE)
    a.emit('83 c2 14 39 d0');a.branch('0f 85','return_fault')
    _pset(a,SCOPE,0);a.emit('61 9d');a.branch('e9',0x42D565)
    a.label('return_fault');a.branch('e8','fail');a.emit('61 9d');a.branch('e9',0x42D565)

    a.label('sender')
    a.emit('9c 60');a.branch('e8',BASE_LABELS['live'])
    a.emit('85 c0');a.branch('0f 84','send_reject')
    _bcmp(a,buy.PHASE,SENT);a.branch('0f 85','send_reject')
    _p(a,'a1',SCOPE);a.emit('85 c0');a.branch('0f 84','send_reject')
    a.emit('8d 94 24 d4 00 00 00 39 d0');a.branch('0f 85','send_reject') # +36+176
    a.emit('81 38');a.address('confirm_return');a.branch('0f 85','send_reject')
    _p(a,'83 3d',CONSUMED);a.emit('00');a.branch('0f 85','send_reject')
    for source,destination in ((buy.QUOTE_EPOCH,EPOCH),(buy.NPC,NPC),(buy.OWNER_PTR,OWNER),
            (buy.OWNER_ID,OWNER_ID),(buy.FIELD,FIELD),(buy.SOCKET,SOCKET),(buy.SESSION,SESSION)):
        _b(a,'a1',source);_p(a,'3b 05',destination);a.branch('0f 85','send_reject')
    a.emit('81 7c 24 18 88 cc 58 00');a.branch('0f 85','send_reject')
    a.emit('83 7c 24 2c 19');a.branch('0f 85','send_reject')
    a.emit('83 7c 24 30 01');a.branch('0f 85','send_reject')
    a.emit('8b 5c 24 28 85 db');a.branch('0f 84','send_reject')
    for code in ('81 3b 22 02 00 00','80 7b 04 00','83 7b 09 00')+(
                 () if loot else ('81 7b 0d 87 00 00 00',))+('83 7b 11 01',):
        a.emit(code);a.branch('0f 85','send_reject')
    if loot:
        a.emit('8b 43 0d');_p(a,'3b 05',LOOT_DEFINITION);a.branch('0f 85','send_reject')
    a.emit('8b 43 05');_p(a,'3b 05',ITEM);a.branch('0f 85','send_reject')
    a.emit('8b 43 15');_p(a,'3b 05',NPC);a.branch('0f 85','send_reject')
    a.emit('c6 43 04 01');_p(a,'a1',EPOCH);a.emit('89 43 09')
    _pset(a,CONSUMED,1)
    a.emit('61 9d ff 74 24 0c ff 74 24 0c ff 74 24 0c')
    a.branch('e8',0x432900);a.emit('85 c0');a.branch('0f 85','send_return')
    a.emit('9c 60');a.branch('e8','fail');a.emit('61 9d')
    a.label('send_return');a.emit('c2 0c 00')
    a.label('send_reject');a.emit('61 9d 31 c0 c2 0c 00')

    a.label('close_ui')
    a.emit('9c 60');_abs(a,'3b 0d',0x58CC84);a.branch('0f 85','close_original')
    a.branch('e8',BASE_LABELS['live']);a.emit('85 c0');a.branch('0f 84','close_original')
    _bcmp(a,buy.PHASE,PENDING);a.branch('0f 84','close_pending')
    _bcmp(a,buy.PHASE,ISSUED);a.branch('0f 85','close_original')
    _bset(a,buy.PHASE,CLOSING);a.branch('e8','cancel');a.branch('e9','close_original')
    a.label('close_pending');_bset(a,buy.PHASE,ABORTED)
    a.label('close_original');a.emit('61 9d 53 56 8b f1 57');a.branch('e9',0x4287F5)

    a.label('cancel')
    a.emit('60 83 ec 1c c7 04 24 22 02 00 00 c6 44 24 04 02')
    for offset in (5,13,17):a.emit(f'c7 44 24 {offset:02x} 00 00 00 00')
    _b(a,'a1',buy.QUOTE_EPOCH);a.emit('89 44 24 09')
    _b(a,'a1',buy.NPC);a.emit('89 44 24 15 89 e0 6a 01 6a 19 50 b9 88 cc 58 00')
    a.branch('e8',0x432900);a.emit('85 c0');a.branch('0f 85','cancel_done')
    a.branch('e8','fail')
    a.label('cancel_done');a.emit('83 c4 1c 61 c3')

    a.label('pickup')
    a.emit('9c 60');_bcmp(a,buy.PHASE,PENDING);a.branch('0f 82','pickup_original')
    _bcmp(a,buy.PHASE,ABORTED);a.branch('0f 87','pickup_original')
    a.emit('61 9d 31 c0 c2 08 00')
    a.label('pickup_original');a.emit('61 9d 64 a1 00 00 00 00');a.branch('e9',0x449946)

    a.label('fail')
    if loot:
        _pset(a,LOOT_MODE,0);_pset(a,LOOT_DEFINITION,0)
    _pset(a,SCOPE,0);_bset(a,buy.VALID,0);_bset(a,buy.PHASE,0);_bset(a,buy.SESSION,0)
    _b(a,'8b 0d',buy.SOCKET);a.emit('85 c9');a.branch('0f 84','fail_done')
    a.branch('e8',0x4358F0)
    a.label('fail_done');a.emit('c3')
    return a.finish(),a.labels


def _section(name,size,rva,raw,raw_size,flags):
    return struct.pack('<8sIIIIIIHHI',name,size,rva,raw_size,raw,0,0,0,0,flags)


def apply_sell_patch(data,patch):
    if hashlib.sha256(data).hexdigest()!=buy.SHOP_SHA256:
        raise ValueError('Sale patch requires exact accepted v19 Kelly runtime')
    code,labels=sell_code()
    if not 0<len(code)<=CODE_SIZE:raise ValueError('Sale code overflow')
    pe=struct.unpack_from('<I',data,0x3c)[0];optional=pe+24
    if len(data)!=CODE_RAW:raise ValueError('unexpected pre-sale length')
    data.extend(bytes(CODE_SIZE+STATE_SIZE))
    patch(CODE_RAW,bytes(len(code)),code,'Local sale v2 bridge')
    # Reserve both virtual pages, including zero padding. Using len(code) here
    # left a virtual-page gap before .seld that the Windows image loader rejects
    # with ERROR_BAD_EXE_FORMAT (193), despite pefile/Unicorn accepting it.
    for off,header in ((0,_section(b'.selc\0\0\0',CODE_SIZE,CODE_RVA,CODE_RAW,CODE_SIZE,0x60000020)),
                       (40,_section(b'.seld\0\0\0',PRIVATE_BYTES,STATE_RVA,STATE_RAW,STATE_SIZE,0xC0000040))):
        patch(SECTION_HEADER+off,bytes(40),header,'Sale section')
    patch(pe+6,struct.pack('<H',8),struct.pack('<H',10),'Register sale sections')
    for off,increment in ((4,CODE_SIZE),(8,STATE_SIZE),(56,CODE_SIZE+STATE_SIZE)):
        old=struct.unpack_from('<I',data,optional+off)[0]
        patch(optional+off,struct.pack('<I',old),struct.pack('<I',old+increment),'Map sale sections')
    for site,old,label in SITES:
        new=buy._call(site,labels[label]) if site in CALL_SITES else buy._jump(site,labels[label],len(old))
        patch(site-IMAGE_BASE,old,new,'Guard sale '+label)
    verify_sell_patch(data)
    return dict(code_bytes=len(code),code_va=hex(CODE_VA),state_va=hex(STATE_VA))


def verify_sell_patch(data):
    """Validate own bytes then reconstruct and verify the exact Kelly base."""
    code,labels=sell_code()
    if len(data)!=STATE_RAW+STATE_SIZE:raise ValueError('sale runtime length mismatch')
    base=bytearray(data[:CODE_RAW]);pe=struct.unpack_from('<I',base,0x3c)[0];optional=pe+24
    if (data[CODE_RAW:CODE_RAW+len(code)]!=code or
            data[CODE_RAW+len(code):]!=bytes(len(data)-CODE_RAW-len(code))):
        raise ValueError('sale code or private state mismatch')
    expected=(_section(b'.selc\0\0\0',CODE_SIZE,CODE_RVA,CODE_RAW,CODE_SIZE,0x60000020)+
              _section(b'.seld\0\0\0',PRIVATE_BYTES,STATE_RVA,STATE_RAW,STATE_SIZE,0xC0000040))
    if base[SECTION_HEADER:SECTION_HEADER+80]!=expected:raise ValueError('sale PE headers mismatch')
    base[SECTION_HEADER:SECTION_HEADER+80]=bytes(80)
    if struct.unpack_from('<H',base,pe+6)[0]!=10:raise ValueError('sale PE count mismatch')
    struct.pack_into('<H',base,pe+6,8)
    for off,increment in ((4,CODE_SIZE),(8,STATE_SIZE),(56,CODE_SIZE+STATE_SIZE)):
        value=struct.unpack_from('<I',base,optional+off)[0]
        struct.pack_into('<I',base,optional+off,value-increment)
    for site,old,label in SITES:
        offset=site-IMAGE_BASE
        expected=buy._call(site,labels[label]) if site in CALL_SITES else buy._jump(site,labels[label],len(old))
        if base[offset:offset+len(old)]!=expected:raise ValueError(f'sale guard mismatch: {label}')
        base[offset:offset+len(old)]=old
    buy.verify_shop_patch(base,require_fingerprint=True)
