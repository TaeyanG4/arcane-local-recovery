"""Original hit/death handlers with real sprite timing metadata, no game UI.

Version 0.2.0. Reuses the class-6 factory and archive fixture. Sprite pixels,
sound output and damage-text rendering are isolated; animation selection,
frame/timing writes, action queues, health and registry remain original x86.
"""
import json
import struct
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tools'),str(ROOT/'inspection/astra-first-skill')]
from native_codec import NativeCodec,OBJ,ARC,BUF
from resource_catalog import read_archive,tokenize,SOURCE
from probe_skill_integration import SkillCodec
from test_native_protocol import NativeProtocolTests
from world_protocol import serialize_player,event
from unicorn.x86_const import UC_X86_REG_ESP,UC_X86_REG_ECX


class CombatCodec(SkillCodec):
    def __init__(self):
        self.damage_text=[]
        self.sounds=[]
        self.motion_calls=[]
        self.sprite_records=[]
        super().__init__()
        self.uc.mem_map(0x1500000,0x100000)
        self.put(0x58D61C,0x1500000)
        self.put(0x58D620,256)
        for iat,stub in ((0x50E644,0x50DF40),(0x50E640,0x50DF50),
                         (0x50E63C,0x50DF60)):
            self.put(iat,stub)

    def code(self,uc,addr,size,unused):
        sp=uc.reg_read(UC_X86_REG_ESP)
        if addr==0x50DF40: # USER32 CopyRect.
            dest,source=self.get(sp+4),self.get(sp+8)
            uc.mem_write(dest,bytes(uc.mem_read(source,16)))
            self.ret(8,1)
        elif addr==0x50DF50: # USER32 OffsetRect, signed addition modulo32.
            rect,x,y=(self.get(sp+i) for i in (4,8,12))
            for i,delta in enumerate((x,y,x,y)):self.put(rect+4*i,self.get(rect+4*i)+delta)
            self.ret(12,1)
        elif addr==0x50DF60: # USER32 PtInRect; empty isolated field has no cells.
            rect,x,y=(self.get(sp+i) for i in (4,8,12))
            signed=lambda v:v if v<0x80000000 else v-0x100000000
            left,top,right,bottom=struct.unpack('<4i',uc.mem_read(rect,16))
            self.ret(12,int(left<=signed(x)<right and top<=signed(y)<bottom))
        elif addr==0x403360:
            name=self.get(sp+4)
            length=self.get(name-8)
            assert length<128
            self.sounds.append((bytes(uc.mem_read(name,length)).decode('cp949'),
                                *(self.get(sp+i) for i in (8,12,16))))
            self.ret(16)
        elif addr==0x42A330:
            self.damage_text.append(tuple(self.get(sp+4*i) for i in range(1,7)))
            self.ret(24)
        elif addr==0x47C590:
            return # Original equipped/inherent weapon lookup, also during dispatch.
        else:
            if addr==0x475150:
                self.motion_calls.append((uc.reg_read(UC_X86_REG_ECX),
                                          *(self.get(sp+i) for i in (4,8,12))))
            super().code(uc,addr,size,unused)

    def allocate(self,size):
        return self.call(0x4ECE6A,OBJ,[size])

    def load_sounds(self,creature):
        # Captured property-table pointers belong to the old process. Rebase
        # only the four CString values, using exact preserved resource text.
        symbol={205:'CI_FOWL',209:'CI_RAT'}[creature]
        rows=tokenize(read_archive(SOURCE.read_bytes())['property.inc']['raw'])
        row=next(row for row in rows if row and row[0]['value']==symbol)
        assert len(row)==65
        prop=self.call(0x4CCB00,0x58CD28,[creature])
        for offset,token in zip((0x0C,0x10,0x14,0x18),row[60:64]):
            assert token['kind']=='string'
            raw=token['value'].encode('cp949')
            block=self.allocate(12+len(raw)+1)
            self.uc.mem_write(block,struct.pack('<III',1,len(raw),len(raw))+raw+b'\0')
            self.put(prop+offset,block+12)

    def load_creature_sprites(self,creature):
        archive=read_archive(SOURCE.read_bytes())
        definitions={row[1]['value']:int(row[2]['value']) for row in
            tokenize(archive['definearcane.h']['raw']) if len(row)==3 and
            row[0]['value']=='#define' and row[2]['value'].isdecimal()}
        symbol={205:'CI_FOWL',209:'CI_RAT'}[creature]
        rows=tokenize(archive['sprite.inc']['raw'])
        start=next(i for i,row in enumerate(rows) if len(row)==3 and
                   row[1]['value']==symbol and row[2]['value']=='OT_MOVER')
        prefix=rows[start][0]['value']
        assert rows[start+1][0]['value']=='{'
        for row in rows[start+2:]:
            if not row:continue
            if row[0]['value']=='}':break
            assert len(row)==3 and row[2]['value']=='0'
            self.load_sprite(creature,definitions[row[1]['value']],
                             prefix+'_'+row[0]['value']+'.spr')

    def load_sprite(self,creature,section,name):
        raw=(ROOT/'runtime/sprite'/name).read_bytes()
        palette_count=struct.unpack_from('<I',raw)[0]
        header=4+palette_count*0x404
        assert 0<header<len(raw)-32
        ctrl=self.allocate(0x74)
        self.call(0x486530,ctrl,[8])
        self.put(ctrl+0x6C,1) # Native deferred-pixel loader branch.
        self.uc.mem_write(BUF+0x80000,raw)
        self.put(ARC+0x14,1)
        self.put(ARC+0x24,BUF+0x80000+header)
        self.put(ARC+0x28,BUF+0x80000+len(raw))
        self.reading=True
        self.call(0x486B90,ctrl,[ARC])
        count=self.get(ctrl+8)
        directions=self.uc.mem_read(ctrl+0x45,1)[0]
        assert self.get(ARC+0x24)==BUF+0x80000+header+6+directions*3+2+count*4
        offsets=self.get(ctrl+0x64)
        frames=self.get(ctrl+4)
        for index in range(count):
            at=self.get(offsets+4*index)+1
            frame=self.allocate(0x60)
            # Same preserved-frame geometry layout as probe_native_path.py.
            self.uc.mem_write(frame+0x14,raw[at+16:at+32])
            name_len=raw[at+35]
            assert name_len<255 and at+66+name_len<=len(raw)
            self.uc.mem_write(frame+0x30,raw[at+60+name_len:at+62+name_len])
            self.uc.mem_write(frame+0x34,raw[at+64+name_len:at+66+name_len])
            self.put(frames+4*index,frame)
        self.call(0x487D10,ctrl) # Original frame→direction table.
        self.put(ctrl+0x6C,0)
        row=self.get(0x1500000+4*creature)
        if not row:
            row=self.allocate(0x20)
            self.put(row+4,self.allocate(4*256));self.put(row+8,256)
            self.put(0x1500000+4*creature,row)
        self.put(self.get(row+4)+4*section,ctrl)
        self.reading=False
        self.sprite_records.append(dict(file=name,palettes=palette_count,frames=count,
                                       directions=directions,section=section))
        return ctrl


def prepared(creature=205):
    c=CombatCodec()
    player=NativeProtocolTests().character()
    player['z']=0
    owner=c.construct();c.read_into(serialize_player(player));c.local_owner(player['object_id'])
    c.put(OBJ+0x8000+4*creature,c.get(OBJ+0x8000+4*220))
    animal=dict(player,npc=True,creature=creature,object_id=50000001,
                name='Fowl' if creature==205 else 'Rat',hp=33,x=player['x']+64)
    target=c.construct();c.read_into(serialize_player(animal))
    c.load_sounds(creature)
    c.call(0x4C2B00,0x58DD1C,[target])
    c.actor=owner
    c.put(target+0x3D06,0,2)
    c.put(target+0xA4,0,1)
    c.load_creature_sprites(creature)
    c.call(0x475150,target,[30,0,0])
    return c,player,animal,owner,target


def hit_wire(target,attacker,prior_hp,damage,react=1):
    return event(target['object_id'],0x0B,struct.pack('<I5HBHB',attacker,
        target['x'],target['y'],target['z'],prior_hp,damage,0,0,react))


def death_wire(target,killer):
    return event(target['object_id'],0x0C,struct.pack('<3HIB',target['x'],
        target['y'],target['z'],killer,0))


def probe(creature=205):
    c,player,animal,owner,target=prepared(creature)
    c.dispatch(player['object_id'],[hit_wire(animal,player['object_id'],33,7)])
    hp=struct.unpack('<H',c.uc.mem_read(target+0x66,2))[0]
    section=struct.unpack('<H',c.uc.mem_read(target+0x22,2))[0]
    assert hp==26 and section==150,(hp,section)
    assert c.damage_text and c.sounds
    c.dispatch(player['object_id'],[death_wire(animal,player['object_id'])])
    assert c.uc.mem_read(target+0x66,2)==b'\0\0'
    assert c.uc.mem_read(target+0x22,2)==struct.pack('<H',170)
    assert c.call(0x4CCA00,0x58CD28,[animal['object_id']])==target
    c.reading=False
    for _ in range(48):c.call(0x484B00,target,[0])
    assert c.uc.mem_read(target+0x22,2)==struct.pack('<H',170)
    assert c.call(0x4CCA00,0x58CD28,[animal['object_id']])==target
    return dict(creature=creature,hp_after_hit=hp,hit_section=section,death_section=170,
                registered_corpse=True,damage_text=c.damage_text,sounds=c.sounds,
                motion_calls=c.motion_calls,sprites=c.sprite_records)


def probe_attack(creature=205):
    c,player,animal,owner,target=prepared(creature)
    writer=NativeProtocolTests();writer.codec=NativeCodec()
    request=writer.native_action(1,args=[(5,player['object_id'])])
    # Native action fixture uses a fixed start coordinate; remote actors must
    # carry their own current start, even when no approach path is necessary.
    wire=struct.pack('<HH',animal['x'],animal['y'])+request[8:]
    c.capture_transport()
    c.dispatch(player['object_id'],[event(animal['object_id'],0x14,wire)])
    c.reading=False
    frames=[]
    for tick in range(48):
        c.call(0x484B00,target,[0])
        frames.append(list(c.uc.mem_read(target+0x22,4)))
    assert [row[1] for row in c.motion_calls]==[30,130,70],c.motion_calls
    attack_frames={row[2] for row in frames if row[0]==130}
    assert len(attack_frames)>=5 and frames[-1][0]==70
    assert c.outbound==[],c.outbound
    assert c.get(target+0x3CA8)==0
    assert len(c.sounds)==1 and c.sounds[0][0].endswith('Atk.wav')
    return dict(creature=creature,frames=frames,motions=c.motion_calls,sounds=c.sounds)


if __name__=='__main__':
    print(json.dumps(dict(hit_death=[probe(205),probe(209)],
                         attack=[probe_attack(205),probe_attack(209)]),ensure_ascii=False,indent=2))
