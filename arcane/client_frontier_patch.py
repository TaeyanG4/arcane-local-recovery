"""Version 1.6.0: regional trophies and bounded two-stage Ice Arrow effects."""
import hashlib
from arcane import client_arrow_patch as arrows, client_vitals_patch as vitals, client_shop_patch as shop
from arcane import client_equipment_sale_patch as previous, client_loot_shop_patch as loot

FRONTIER_SHA256 = "f4a14dce20d8d5d0a685036753c6290b99a36e70e3ee5073419e93879a520ba8"


def section(frontier, infected=False, casters=False):
    code, labels = loot.loot_code(regional=True, frontier=frontier, infected=infected, casters=casters)
    if labels != loot.loot_code(regional=True)[1] or len(code) > loot.CODE_SIZE:
        raise ValueError("Frontier sale changed wrapper layout")
    return code + bytes(loot.CODE_SIZE-len(code))


def apply_frontier_patch(data, patch):
    if hashlib.sha256(data).hexdigest() != previous.EQUIPMENT_SALE_SHA256:
        raise ValueError("Frontier sale requires exact equipment sale image")
    previous.verify_equipment_sale_patch(data)
    patch(loot.CODE_RAW, section(False), section(True), "Frontier trophy sale")
    verify_frontier_patch(data)
    return dict(definitions=[2035, 2061], version=4)


def verify_frontier_patch(data):
    if hashlib.sha256(data).hexdigest() != FRONTIER_SHA256:
        raise ValueError("Frontier runtime fingerprint mismatch")
    if data[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] != section(True):
        raise ValueError("Frontier sale code mismatch")
    original = bytearray(data)
    original[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] = section(False)
    previous.verify_equipment_sale_patch(original)
    if hashlib.sha256(original).hexdigest() != previous.EQUIPMENT_SALE_SHA256:
        raise ValueError("Frontier base fingerprint mismatch")


INFECTED_SHA256 = "ba3690a4f8d445ce2d721488c2b00d6e9f3370141627620a5839dead379e9990"


def apply_infected_patch(data, patch):
    verify_frontier_patch(data)
    patch(loot.CODE_RAW, section(True), section(True, True), "Slime and Zombie trophy sale")
    verify_infected_patch(data)
    return dict(definitions=[2030, 2037], version=4)


def verify_infected_patch(data):
    if hashlib.sha256(data).hexdigest() != INFECTED_SHA256:
        raise ValueError("Infected runtime fingerprint mismatch")
    if data[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] != section(True, True):
        raise ValueError("Infected sale code mismatch")
    original = bytearray(data)
    original[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] = section(True)
    verify_frontier_patch(original)

CASTERS_SHA256 = "9f8699ce8b9ba236a5fdedb64003d1b20087c8e1b91748cfc6ad8e6a33467aef"
CASTER_CODE_RAW = previous.CODE_RAW+0x1800
CASTER_CODE_VA = previous.CODE_VA+0x1800
CASTER_STATE_VA = vitals.STATE_VA+0x800


def caster_code():
    if len(previous.equipment_sale_code()[0])>0x1800 or vitals.PRIVATE_SIZE>0x800:
        raise ValueError("Caster bridge overlaps existing code or state")
    old=vitals.vitals_code()[1]
    chain=dict(receive=previous.equipment_sale_code()[1]["receive"],
        capture=old["archery_capture"],destroy=old["archery_destroy"],
        live=arrows.arrow_code()[1]["live"])
    code,labels=arrows.arrow_code(caster=True,code_va=CASTER_CODE_VA,
        state_va=CASTER_STATE_VA,chain=chain)
    if len(code)>0x800 or 0x800+arrows.PRIVATE_SIZE>vitals.SECTION_SIZE:
        raise ValueError("Caster bridge section overflow")
    return code,labels


def caster_hooks():
    old=vitals.vitals_code()[1]
    return [(0x4360a0,shop._jump(0x4360a0,previous.equipment_sale_code()[1]["receive"],6),"receive"),
        (0x4488d4,shop._jump(0x4488d4,old["archery_capture"],5),"capture"),
        (0x4959e3,shop._call(0x4959e3,old["archery_destroy"]),"destroy")]


def caster_hook(site,labels,label,size):
    return shop._call(site,labels[label]) if label=="destroy" else shop._jump(site,labels[label],size)



def apply_casters_patch(data, patch):
    verify_infected_patch(data)
    patch(loot.CODE_RAW, section(True, True), section(True, True, True), "Beholder trophy sale")
    code,labels=caster_code()
    patch(CASTER_CODE_RAW,bytes(len(code)),code,"Bound Beholder projectile bridge")
    for site,old,label in caster_hooks():
        patch(site-0x400000,old,caster_hook(site,labels,label,len(old)),"Caster "+label)
    verify_casters_patch(data)
    return dict(definitions=[2059], version=4, projectile_version=4)


def verify_casters_patch(data):
    if hashlib.sha256(data).hexdigest() != CASTERS_SHA256:
        raise ValueError("Caster runtime fingerprint mismatch")
    if data[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] != section(True, True, True):
        raise ValueError("Caster sale code mismatch")
    code,labels=caster_code()
    if data[CASTER_CODE_RAW:CASTER_CODE_RAW+len(code)]!=code:
        raise ValueError("Caster projectile code mismatch")
    original = bytearray(data)
    original[CASTER_CODE_RAW:CASTER_CODE_RAW+len(code)]=bytes(len(code))
    for site,old,label in caster_hooks():
        at=site-0x400000
        if original[at:at+len(old)]!=caster_hook(site,labels,label,len(old)):
            raise ValueError("Caster projectile hook mismatch")
        original[at:at+len(old)]=old
    original[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE] = section(True, True)
    verify_infected_patch(original)


# Fits in the unused equipment code gap, with a separate state table.
PASHAT_SHA256 = "fead38db1abda5a90ccf1a36ec3a456dd06d794974391cade7f3a031a70b962c"
PASHAT_CODE_RAW = previous.CODE_RAW+0x1200
PASHAT_CODE_VA = previous.CODE_VA+0x1200
PASHAT_STATE_VA = vitals.STATE_VA+0x1000

def pashat_code():
    if len(previous.equipment_sale_code()[0])>0x1200:
        raise ValueError("Pashat bridge overlaps equipment code")
    code,labels=arrows.arrow_code(pashat=True,code_va=PASHAT_CODE_VA,
        state_va=PASHAT_STATE_VA,chain=caster_code()[1])
    if len(code)>0x600 or 0x1000+arrows.PRIVATE_SIZE>vitals.SECTION_SIZE:
        raise ValueError("Pashat bridge section overflow")
    return code,labels

def pashat_hooks():
    labels=caster_code()[1]
    return [(site,caster_hook(site,labels,label,len(old)),label)
        for site,old,label in caster_hooks()]

def apply_pashat_patch(data,patch):
    verify_casters_patch(data)
    code,labels=pashat_code()
    patch(PASHAT_CODE_RAW,bytes(len(code)),code,"Bound Pashat projectile bridge")
    for site,old,label in pashat_hooks():
        patch(site-0x400000,old,caster_hook(site,labels,label,len(old)),"Pashat "+label)
    verify_pashat_patch(data)
    return dict(ability=1240,projectile_version=5)

def verify_pashat_patch(data):
    if hashlib.sha256(data).hexdigest()!=PASHAT_SHA256:
        raise ValueError("Pashat runtime fingerprint mismatch")
    code,labels=pashat_code()
    if data[PASHAT_CODE_RAW:PASHAT_CODE_RAW+len(code)]!=code:
        raise ValueError("Pashat projectile code mismatch")
    original=bytearray(data)
    original[PASHAT_CODE_RAW:PASHAT_CODE_RAW+len(code)]=bytes(len(code))
    for site,old,label in pashat_hooks():
        at=site-0x400000
        if original[at:at+len(old)]!=caster_hook(site,labels,label,len(old)):
            raise ValueError("Pashat projectile hook mismatch")
        original[at:at+len(old)]=old
    verify_casters_patch(original)


ICE_SHA256="326f354596573c5e60a4d26ccfe43212e16737e9b66f6a17388e20dacbc160c6"
ICE_CODE_SIZE=0x600
ICE_CHILD_SITE=0x492b99
ICE_SLOTS=arrows.SLOTS+4
ICE_SLOT_SIZE=20
ICE_PRIVATE_SIZE=ICE_SLOTS+arrows.SLOT_COUNT*ICE_SLOT_SIZE

def ice_code():
    code,labels=arrows.arrow_code(pashat=True,ice=True,code_va=PASHAT_CODE_VA,
        state_va=PASHAT_STATE_VA,chain=caster_code()[1])
    if len(code)>ICE_CODE_SIZE or 0x1000+ICE_PRIVATE_SIZE>vitals.SECTION_SIZE:
        raise ValueError('Ice Arrow bridge overflows its reserved region')
    return code,labels

def ice_hooks():
    labels=pashat_code()[1]
    return [(site,caster_hook(site,labels,label,len(old)),label)
        for site,old,label in pashat_hooks()]+[(ICE_CHILD_SITE,shop._call(ICE_CHILD_SITE,0x45bd00),'ice_child')]

def ice_hook(site,labels,label,size):
    return shop._call(site,labels[label]) if label in ('destroy','ice_child') else shop._jump(site,labels[label],size)

def apply_ice_patch(data,patch):
    verify_pashat_patch(data)
    before=pashat_code()[0];code,labels=ice_code()
    patch(PASHAT_CODE_RAW,before+bytes(ICE_CODE_SIZE-len(before)),
        code+bytes(ICE_CODE_SIZE-len(code)),'Ice Arrow warmup and flight identities')
    for site,old,label in ice_hooks():
        patch(site-0x400000,old,ice_hook(site,labels,label,len(old)),'Ice Arrow '+label)
    verify_ice_patch(data)
    return dict(ability=1241,projectile_version=5,two_stage=True)

def verify_ice_patch(data):
    if hashlib.sha256(data).hexdigest()!=ICE_SHA256:raise ValueError("Ice Arrow runtime fingerprint mismatch")
    code,labels=ice_code()
    expected=code+bytes(ICE_CODE_SIZE-len(code))
    if data[PASHAT_CODE_RAW:PASHAT_CODE_RAW+ICE_CODE_SIZE]!=expected:
        raise ValueError('Ice Arrow code or padding mismatch')
    original=bytearray(data)
    before=pashat_code()[0]
    original[PASHAT_CODE_RAW:PASHAT_CODE_RAW+ICE_CODE_SIZE]=before+bytes(ICE_CODE_SIZE-len(before))
    for site,old,label in ice_hooks():
        at=site-0x400000
        if original[at:at+len(old)]!=ice_hook(site,labels,label,len(old)):
            raise ValueError('Ice Arrow hook mismatch')
        original[at:at+len(old)]=old
    # Full reverse verification binds every unmodified byte to the exact
    # accepted Pashat image, including all PE metadata and state padding.
    verify_pashat_patch(original)

# Bank close uses unused, verified executable padding after the caster bridge.
BANK_CODE_RAW=previous.CODE_RAW+0x1e00
BANK_CODE_VA=previous.CODE_VA+0x1e00
BANK_CODE_SIZE=0x200
BANK_CLOSE_SITE=0x429620
BANK_CLOSE_ORIGINAL=bytes.fromhex("56 8b f1 57 6a 1b")
BANK_OK_SITE=0x42e38a
BANK_SHA256="18209fb47e156c38551a0c91a307ea2c3e1baaa8d2bfa3959dfb3638f4b337eb"

def bank_code():
    if len(caster_code()[0])>0x600:raise ValueError("Bank overlaps caster bridge")
    a=previous.X86(BANK_CODE_VA)
    a.emit("9c 60 3b 0d 84 cc 58 00");a.branch("0f 85","done")
    a.emit("8b 81 c0 11 00 00 85 c0");a.branch("0f 84","done")
    a.emit("83 38 01");a.branch("0f 85","done")
    a.emit("83 3d a8 cc 58 00 00");a.branch("0f 84","done")
    a.emit("8b 1d c0 cc 58 00 85 db");a.branch("0f 84","done")
    a.emit("a1 10 35 53 00 39 43 48");a.branch("0f 85","done")
    a.emit("83 bb a8 3f 00 00 01");a.branch("0f 85","done")
    # Exact native Close226 packet. Exit clears3fa8 before closing panes,
    # so a server-directed Exit does not generate another close request.
    a.emit("83 ec 0c c7 04 24 26 02 00 00 c7 44 24 04 00 04 b4 dd")
    a.emit("66 c7 44 24 08 b1 e2 89 e0 6a 01 6a 0a 50 b9 88 cc 58 00")
    a.branch("e8",0x432900);a.emit("83 c4 0c")
    a.label("done");a.emit("61 9d");a.data.extend(BANK_CLOSE_ORIGINAL)
    a.branch("e9",BANK_CLOSE_SITE+len(BANK_CLOSE_ORIGINAL))
    code=a.finish()
    if len(code)>BANK_CODE_SIZE:raise ValueError("Bank bridge overflow")
    return code+bytes(BANK_CODE_SIZE-len(code))

def apply_bank_patch(data,patch):
    verify_ice_patch(data)
    patch(BANK_CODE_RAW,bytes(BANK_CODE_SIZE),bank_code(),"Bank authoritative close")
    patch(BANK_CLOSE_SITE-0x400000,BANK_CLOSE_ORIGINAL,
          shop._jump(BANK_CLOSE_SITE,BANK_CODE_VA,len(BANK_CLOSE_ORIGINAL)),"Bank X close")
    patch(BANK_OK_SITE-0x400000,shop._call(BANK_OK_SITE,0x4291c0),
          shop._call(BANK_OK_SITE,BANK_CLOSE_SITE),"Bank OK correct pane")
    verify_bank_patch(data)
    return dict(bank=True)

def verify_bank_patch(data):
    if hashlib.sha256(data).hexdigest()!=BANK_SHA256:raise ValueError("Bank runtime fingerprint mismatch")
    restored=bytearray(data)
    replacements=[
        (BANK_CODE_RAW,bank_code(),bytes(BANK_CODE_SIZE)),
        (BANK_CLOSE_SITE-0x400000,shop._jump(BANK_CLOSE_SITE,BANK_CODE_VA,len(BANK_CLOSE_ORIGINAL)),BANK_CLOSE_ORIGINAL),
        (BANK_OK_SITE-0x400000,shop._call(BANK_OK_SITE,BANK_CLOSE_SITE),shop._call(BANK_OK_SITE,0x4291c0))]
    for at,after,before in replacements:
        if restored[at:at+len(after)]!=after:raise ValueError("Bank code or hook mismatch")
        restored[at:at+len(after)]=before
    verify_ice_patch(restored)
