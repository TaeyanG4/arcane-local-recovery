"""Version 1.6.0: route SHOP v4 by native actor definition, not motion.

The original bag selection, price renderer and sale writer remain native.
This candidate adds a guarded James sale for one bone or Acheron trophy.
It never launches the client or installs itself.
"""
import hashlib
import struct

from arcane import client_arrow_patch as arrow, client_sell_patch as sell
from arcane import client_shop_patch as buy
from arcane import client_potion_patch as potion
from arcane.client_arrival_patch import IMAGE_BASE, X86

CODE_RVA=arrow.STATE_RVA+arrow.SECTION_SIZE
CODE_RAW=arrow.STATE_RAW+arrow.SECTION_SIZE
CODE_VA=IMAGE_BASE+CODE_RVA
CODE_SIZE=0x2000
CORE_OFFSET=0x400
SECTION_HEADER=arrow.SECTION_HEADER+80
PRIVATE_SIZE=sell.LOOT_DEFINITION+4
LOOT_SHA256='124f981b3c29650c33c26fceba328f2bc526563c53ccbd3acef32f8777fdb003'
REGIONAL_SHA256='3526c9ecf48010b21c3138942f229ba5794fd83ca6b71a63c5b1908b3c2664ed'
OLD=sell.sell_code()[1]
ARROW=arrow.arrow_code()[1]
POTION=potion.potion_code()[1]


def loot_code(*,regional=False,frontier=False,infected=False,casters=False):
    core,labels=sell.sell_code(base=CODE_VA+CORE_OFFSET,loot=True,regional=regional,frontier=frontier,infected=infected,casters=casters)
    a=X86(CODE_VA)
    a.label('bind')
    a.emit('9c 60 8b 50 06');buy._state(a,'3b 15',buy.SESSION);a.branch('0f 85','bind_reset')
    a.emit('8b 5e 04');buy._state(a,'3b 1d',buy.SOCKET);a.branch('0f 84','bind_done')
    a.label('bind_reset');sell._pset(a,sell.LOOT_MODE,0);sell._pset(a,sell.LOOT_DEFINITION,0)
    a.label('bind_done');a.emit('61 9d');a.branch('e9',POTION['bind'])
    a.label('receive')
    a.emit('81 f9');a.word(0x504f4853);a.branch('0f 85',ARROW['receive'])
    # A SHOP v4 has exactly the existing 52-byte sale record shape.
    a.emit('9c 60 89 d3 29 c3 83 fb 02');a.branch('0f 82','legacy_receive')
    a.emit('66 83 38 04');a.branch('0f 84','loot_receive')
    # Reject a current v2 close/re-arm while a v4 quote is live. Foreign or
    # older records retain their existing session/epoch ignore behavior.
    a.emit('66 83 38 02');a.branch('0f 85','legacy_receive')
    sell._p(a,'83 3d',sell.LOOT_MODE);a.emit('04');a.branch('0f 85','legacy_receive')
    buy._state(a,'8b 1d',buy.PHASE);a.emit('83 eb 0a 83 fb 04');a.branch('0f 87','legacy_receive')
    a.emit('89 d3 29 c3 83 fb 30');a.branch('0f 85',labels['fault_record'])
    a.emit('8b 58 04');buy._state(a,'3b 1d',buy.SESSION);a.branch('0f 85','legacy_receive')
    a.emit('8b 58 08');buy._state(a,'3b 1d',buy.OWNER_ID);a.branch('0f 85','legacy_receive')
    a.emit('8b 58 18');buy._state(a,'3b 1d',buy.HIGH_EPOCH);a.branch('0f 83',labels['fault_record'])
    a.label('legacy_receive');a.emit('61 9d');a.branch('e9',ARROW['receive'])
    a.label('loot_receive');a.emit('61 9d');a.branch('e9',labels['receive'])

    a.label('do_sell')
    a.emit('9c 60 8b 44 24 28 85 c0');a.branch('0f 84','legacy_open')
    a.emit('66 83 78 20 3d');a.branch('0f 84','loot_open')
    a.label('legacy_open')
    # A pending v4 must not be converted to legacy by an unsolicited opening.
    buy._cmp(a,buy.PHASE,0);a.branch('0f 85','legacy_open_keep')
    sell._pset(a,sell.LOOT_MODE,0);sell._pset(a,sell.LOOT_DEFINITION,0)
    a.label('legacy_open_keep');a.emit('61 9d');a.branch('e9',OLD['do_sell'])
    a.label('loot_open');a.emit('61 9d');a.branch('e9',labels['do_sell'])
    for name in ('confirm','sender','close_ui'):
        a.label(name);a.emit('9c')
        sell._p(a,'83 3d',sell.LOOT_MODE);a.emit('04')
        a.branch('0f 85',name+'_legacy');a.emit('9d');a.branch('e9',labels[name])
        a.label(name+'_legacy');a.emit('9d');a.branch('e9',OLD[name])
    wrapper=a.finish()
    if len(wrapper)>CORE_OFFSET:raise ValueError('Loot wrapper overflow')
    return wrapper+bytes(CORE_OFFSET-len(wrapper))+core,a.labels


def sites():
    return [(0x433ca3,buy._jump(0x433ca3,POTION['bind'],6),'bind'),
            (0x4360a0,buy._jump(0x4360a0,ARROW['receive'],6),'receive'),
            (0x4190c1,buy._call(0x4190c1,OLD['do_sell']),'do_sell'),
            (0x42d560,buy._call(0x42d560,OLD['confirm']),'confirm'),
            (0x449cb1,buy._call(0x449cb1,OLD['sender']),'sender'),
            (0x4287f0,buy._jump(0x4287f0,OLD['close_ui'],5),'close_ui')]


def header():
    return sell._section(b'.lotc\0\0\0',CODE_SIZE,CODE_RVA,CODE_RAW,CODE_SIZE,0x60000020)


def replacement(site,labels,name):
    return buy._jump(site,labels[name],6 if name in ('receive','bind') else 5) if name in ('receive','bind','close_ui') else buy._call(site,labels[name])


def apply_loot_shop_patch(data,patch,*,regional=False):
    if hashlib.sha256(data).hexdigest()!=arrow.ARROW_SHA256:
        raise ValueError('Loot sale requires exact arrow image')
    arrow.verify_arrow_patch(data)
    code,labels=loot_code(regional=regional)
    if len(code)>CODE_SIZE:raise ValueError('Loot code overflow')
    pe=struct.unpack_from('<I',data,0x3c)[0];optional=pe+24
    data.extend(bytes(CODE_SIZE))
    patch(CODE_RAW,bytes(len(code)),code,'Loot sale core')
    patch(SECTION_HEADER,bytes(40),header(),'Loot sale section')
    patch(sell.SECTION_HEADER+48,struct.pack('<I',sell.PRIVATE_BYTES),struct.pack('<I',PRIVATE_SIZE),'Loot sale state extent')
    patch(pe+6,struct.pack('<H',17),struct.pack('<H',18),'Register loot sale section')
    for offset in (4,56):
        value=struct.unpack_from('<I',data,optional+offset)[0]
        patch(optional+offset,struct.pack('<I',value),struct.pack('<I',value+CODE_SIZE),'Map loot sale section')
    for site,old,name in sites():patch(site-IMAGE_BASE,old,replacement(site,labels,name),'Loot '+name)
    verify_loot_shop_patch(data,regional=regional)
    return dict(code_bytes=len(code),code_va=hex(CODE_VA),state_va=hex(sell.STATE_VA))


def verify_loot_shop_patch(data,*,regional=False):
    if len(data)!=CODE_RAW+CODE_SIZE:raise ValueError('Loot image length mismatch')
    code,labels=loot_code(regional=regional)
    if data[CODE_RAW:CODE_RAW+len(code)]!=code or any(data[CODE_RAW+len(code):]):
        raise ValueError('Loot code or padding mismatch')
    base=bytearray(data[:CODE_RAW]);pe=struct.unpack_from('<I',base,0x3c)[0];optional=pe+24
    if base[SECTION_HEADER:SECTION_HEADER+40]!=header():raise ValueError('Loot section mismatch')
    base[SECTION_HEADER:SECTION_HEADER+40]=bytes(40)
    if struct.unpack_from('<I',base,sell.SECTION_HEADER+48)[0]!=PRIVATE_SIZE:raise ValueError('Loot state mismatch')
    struct.pack_into('<I',base,sell.SECTION_HEADER+48,sell.PRIVATE_BYTES)
    if struct.unpack_from('<H',base,pe+6)[0]!=18:raise ValueError('Loot section count mismatch')
    struct.pack_into('<H',base,pe+6,17)
    for offset in (4,56):
        value=struct.unpack_from('<I',base,optional+offset)[0]
        struct.pack_into('<I',base,optional+offset,value-CODE_SIZE)
    for site,old,name in sites():
        offset=site-IMAGE_BASE
        if base[offset:offset+len(old)]!=replacement(site,labels,name):raise ValueError('Loot site mismatch')
        base[offset:offset+len(old)]=old
    arrow.verify_arrow_patch(base)
    if hashlib.sha256(base).hexdigest()!=arrow.ARROW_SHA256:raise ValueError('Loot base fingerprint mismatch')
