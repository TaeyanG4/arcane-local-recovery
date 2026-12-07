"""Original hit/death handlers with real sprite timing metadata, no game UI.

Version 0.15.0. Reuses the class-6 factory and archive fixture. Sprite pixels,
sound output and damage-text rendering are isolated; animation selection,
frame/timing writes, action queues, health and registry remain original x86.
"""
import hashlib
import argparse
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

CREATURE_SYMBOLS={171:'CI_DEMON',176:'CI_NECROMANCER',193:'CI_BEHOLDER',150:'CI_LIZARDMAN',153:'CI_ORC_SWD',196:'CI_GOBLIN',167:'CI_ZOMBIE',169:'CI_SLIME',161:'CI_SKELETON_SWD',162:'CI_SKELETON_ARC',181:'CI_ACHERON',
                  201:'CI_SNAKE',205:'CI_FOWL',209:'CI_RAT',220:'CI_MALE',221:'CI_FEMALE'}
PROBE_CREATURES=(150,153,161,162,167,169,171,176,181,193,196,201,205,209)


class CombatCodec(SkillCodec):
    def __init__(self):
        self.damage_text=[]
        self.sounds=[]
        self.motion_calls=[]
        self.sprite_records=[]
        self.sfx_loaded=False
        self.real_creature_refresh=set()
        super().__init__()
        self.uc.mem_map(0x1500000,0x100000)
        self.put(0x58D61C,0x1500000)
        self.put(0x58D620,256)
        for iat,stub in ((0x50E644,0x50DF40),(0x50E640,0x50DF50),
                         (0x50E63C,0x50DF60)):
            self.put(iat,stub)

    def code(self,uc,addr,size,unused):
        sp=uc.reg_read(UC_X86_REG_ESP)
        if (addr==0x468f70 and int.from_bytes(uc.mem_read(
                uc.reg_read(UC_X86_REG_ECX)+0x20,2),'little') in self.real_creature_refresh):
            return # Opt-in original frame/geometry selection for corpse replay.
        elif (self.sfx_loaded and addr in (0x468f70,0x468a90) and
                bytes(uc.mem_read(uc.reg_read(UC_X86_REG_ECX)+0x20,2))==b'\x03\0'):
            return # Original SFX frame refresh/property initialization.
        elif addr==0x50DF40: # USER32 CopyRect.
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

    def load_sfx(self, selections):
        """Original property rows; '=' is -1 per native430840.

        Field order is original4c7310; untouched fields get native4c46a0
        construction. These are fixture tables, not server gameplay rules.
        """
        rows=tokenize(read_archive(SOURCE.read_bytes())['property.inc']['raw'])
        table=self.allocate(200*0x68)
        self.put(0x58cd44,table)
        for i in range(200):self.put(table+i*0x68,-1)
        self.sfx_property_records=[]
        for section,symbol,name in selections:
            row=next(row for row in rows if row and row[0]['value']==symbol)
            assert len(row)==21 and row[1]['kind']=='string'
            assert all(t['kind']=='string' and t['value']=='' for t in row[16:])
            prop=table+section*0x68
            self.call(0x4c46a0,prop)
            self.put(prop,3);self.put(prop+4,section)
            offsets=(0x44,0x54,0x28,0x30,0x2c,0x38,0x40,0x3c,
                     0x50,0x48,0x4c,0x58,0x5c,0x60)
            for offset,token in zip(offsets,row[2:16]):
                value=-1 if token['value']=='=' else int(token['value'])
                self.put(prop+offset,value)
            for offset in (0x1c,0x20,0x24):self.put(prop+offset,-1)
            self.sfx_property_records.append({'section':section,'row':[t['value'] for t in row],
                                             'hex':bytes(self.uc.mem_read(prop,0x68)).hex()})
            self.load_sprite(3,section,'sfx_'+name+'.spr')
        self.sfx_loaded=True

    def load_fireball_sfx(self):
        self.load_sfx(((44,'SI_FIREBALL','fireball'),
            (45,'SI_FIREBALL_SUB','fireballSub'),(37,'SI_EXPLOSION3','explosion3')))

    def load_sounds(self,creature):
        # Captured property-table pointers belong to the old process. Rebase
        # only the four CString values, using exact preserved resource text.
        symbol=CREATURE_SYMBOLS[creature]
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

    def load_creature_sprites(self,creature,sections=None):
        archive=read_archive(SOURCE.read_bytes())
        definitions={row[1]['value']:int(row[2]['value']) for row in
            tokenize(archive['definearcane.h']['raw']) if len(row)==3 and
            row[0]['value']=='#define' and row[2]['value'].isdecimal()}
        symbol=CREATURE_SYMBOLS[creature]
        rows=tokenize(archive['sprite.inc']['raw'])
        start=next(i for i,row in enumerate(rows) if len(row)==3 and
                   row[1]['value']==symbol and row[2]['value']=='OT_MOVER')
        prefix=rows[start][0]['value']
        assert rows[start+1][0]['value']=='{'
        for row in rows[start+2:]:
            if not row:continue
            if row[0]['value']=='}':break
            assert len(row)==3 and row[2]['value']=='0'
            section=definitions[row[1]['value']]
            if sections is not None and section not in sections:continue
            self.load_sprite(creature,section,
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
        event_frames=[]
        for index in range(count):
            at=self.get(offsets+4*index)+1
            frame=self.allocate(0x60)
            self.call(0x485670,frame)
            # Same preserved-frame geometry layout as probe_native_path.py.
            self.uc.mem_write(frame+0x14,raw[at+16:at+32])
            name_len=raw[at+35]
            assert name_len<255 and at+69+name_len<=len(raw)
            # Native485f70 reader486304..48634e reads word30 with44bc20,
            # then bytes32..38 with44c1c0. Byte33 triggers attack/spell events
            # in484570; omitting it preserves animation but loses the launch.
            metadata=raw[at+60+name_len:at+69+name_len]
            self.uc.mem_write(frame+0x30,metadata)
            # Execute the native scalar readers on the first frame and each
            # event frame to check this fixture's on-disk offset mapping.
            if index==0 or metadata[3]:
                saved_cursor=self.get(ARC+0x24)
                start=BUF+0x80000+at+60+name_len
                self.put(ARC+0x24,start)
                self.uc.mem_write(frame+0x30,b'\0'*9)
                self.call(0x44bc20,ARC,[frame+0x30])
                for field_offset in range(0x32,0x39):
                    self.call(0x44c1c0,ARC,[frame+field_offset])
                assert bytes(self.uc.mem_read(frame+0x30,9))==metadata
                assert self.get(ARC+0x24)==start+9
                self.put(ARC+0x24,saved_cursor)
            if metadata[3]:event_frames.append(index)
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
                                       directions=directions,section=section,
                                       event_frames=event_frames,
                                       sha256=hashlib.sha256(raw).hexdigest()))
        return ctrl


def prepared(creature=205):
    c=CombatCodec()
    player=NativeProtocolTests().character()
    player['z']=0
    owner=c.construct();c.read_into(serialize_player(player));c.local_owner(player['object_id'])
    c.put(OBJ+0x8000+4*creature,c.get(OBJ+0x8000+4*220))
    animal=dict(player,npc=True,creature=creature,object_id=50000001,
                name={205:'Fowl',209:'Rat'}.get(creature,CREATURE_SYMBOLS[creature]),
                hp=33,x=player['x']+64)
    target=c.construct();c.read_into(serialize_player(animal))
    c.load_sounds(creature)
    c.call(0x4C2B00,0x58DD1C,[target])
    c.actor=owner
    c.put(target+0xA4,0,1)
    c.load_creature_sprites(creature)
    # The archive fixture skips visual weapon-style refresh while reading.
    # Run it now with real item properties: skeleton sword/Acheron use style1,
    # skeleton bow uses style5. Forcing style0 selects nonexistent sprites.
    c.reading=False
    c.call(0x4754b0,target,[0])
    style=int.from_bytes(c.uc.mem_read(target+0x3d06,2),'little')
    c.call(0x475150,target,[30+style,0,0])
    return c,player,animal,owner,target


def hit_wire(target,attacker,prior_hp,damage,react=1):
    return event(target['object_id'],0x0B,struct.pack('<I5HBHB',attacker,
        target['x'],target['y'],target['z'],prior_hp,damage,0,0,react))


def death_wire(target,killer):
    return event(target['object_id'],0x0C,struct.pack('<3HIB',target['x'],
        target['y'],target['z'],killer,0))


def probe(creature=205):
    c,player,animal,owner,target=prepared(creature)
    style=int.from_bytes(c.uc.mem_read(target+0x3d06,2),'little')
    c.dispatch(player['object_id'],[hit_wire(animal,player['object_id'],33,7)])
    hp=struct.unpack('<H',c.uc.mem_read(target+0x66,2))[0]
    section=struct.unpack('<H',c.uc.mem_read(target+0x22,2))[0]
    assert hp==26 and section==150+style,(hp,section,style)
    assert c.damage_text and c.sounds
    c.dispatch(player['object_id'],[death_wire(animal,player['object_id'])])
    assert c.uc.mem_read(target+0x66,2)==b'\0\0'
    assert c.uc.mem_read(target+0x22,2)==struct.pack('<H',170+style)
    assert c.call(0x4CCA00,0x58CD28,[animal['object_id']])==target
    c.reading=False
    for _ in range(48):c.call(0x484B00,target,[0])
    assert c.uc.mem_read(target+0x22,2)==struct.pack('<H',170+style)
    assert c.call(0x4CCA00,0x58CD28,[animal['object_id']])==target
    return dict(creature=creature,weapon=int.from_bytes(c.uc.mem_read(target+0x3d04,2),'little'),
                style=style,hp_after_hit=hp,hit_section=section,death_section=170+style,
                registered_corpse=True,damage_text=c.damage_text,sounds=c.sounds,
                motion_calls=c.motion_calls,sprites=c.sprite_records)


def probe_corpse_frames(creature=205):
    """Compare original terminal death against full-archive frame0 replay.

    No server fix is assumed: variant frames are serialized by the original
    writer and read by the original reader, with original asset refresh enabled.
    Geometry/selected sprite frame are checked; pixels are not rendered here.
    """
    c,player,animal,owner,target=prepared(creature)
    c.real_creature_refresh.add(creature)
    c.call(0x468f70,target)

    def state(actor):
        ctrl=c.get(actor+0x2c);frame=c.get(actor+0x28)
        return dict(hp=int.from_bytes(c.uc.mem_read(actor+0x66,2),'little'),
            motion=int.from_bytes(c.uc.mem_read(actor+0x22,2),'little'),
            index=c.uc.mem_read(actor+0x24,1)[0],
            direction=c.uc.mem_read(actor+0x65,1)[0],
            speed=c.uc.mem_read(actor+0x6a,1)[0],
            frame_pointer=frame,controller=ctrl,
            geometry=list(struct.unpack('<4i',c.uc.mem_read(frame+0x14,16))) if frame else None)

    before=state(target)
    c.dispatch(player['object_id'],[death_wire(animal,player['object_id'])])
    c.reading=False
    sequence=[state(target)]
    for tick in range(128):
        c.call(0x484b00,target,[0])
        current=state(target)
        if current!=sequence[-1]:sequence.append(current)
    terminal=state(target)
    assert terminal['hp']==0 and terminal['frame_pointer']
    for _ in range(32):c.call(0x484b00,target,[0])
    assert state(target)==terminal,'death animation has not settled'
    ctrl=terminal['controller'];directions=c.uc.mem_read(ctrl+0x45,1)[0]
    table=c.get(ctrl+0x58)
    blocks=[list(c.uc.mem_read(table+4*i,4)) for i in range(directions)]
    variants=[]
    for n,index in enumerate(dict.fromkeys((0,terminal['index']))):
        c.put(target+0x24,index,1);c.put(target+0x6a,0,1)
        c.put(target+0x48,60_000_001+n)
        c.actor=target;wire=c.write_actor()
        actor=c.construct();c.read_into(wire);c.reading=False
        # Field insertion is isolated by the shared reader fixture. Execute
        # its display-refresh boundary explicitly after archive consumption.
        c.call(0x468f70,actor)
        loaded=state(actor)
        for _ in range(128):c.call(0x484b00,actor,[0])
        later=state(actor)
        variants.append(dict(sent_frame=index,loaded=loaded,after_updates=later,
            wire_sha256=hashlib.sha256(wire).hexdigest()))
        assert loaded['frame_pointer'] and loaded['controller']==ctrl
        assert later==loaded,'reloaded corpse changed after updates'
        assert (loaded['frame_pointer']==terminal['frame_pointer']) == (index==terminal['index'])
    return dict(creature=creature,before=before,death_sequence=sequence,
        terminal=terminal,direction_blocks=blocks,reloads=variants,
        sprites=[row for row in c.sprite_records if row['section']==terminal['motion']])


def probe_attack(creature=205):
    c,player,animal,owner,target=prepared(creature)
    style=int.from_bytes(c.uc.mem_read(target+0x3d06,2),'little')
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
    assert [row[1] for row in c.motion_calls]==[30+style,130+style,70+style],c.motion_calls
    attack_frames={row[2] for row in frames if row[0]==130+style}
    assert len(attack_frames)>=5 and frames[-1][0]==70+style
    assert c.outbound==[],c.outbound
    assert c.get(target+0x3CA8)==0
    assert len(c.sounds)==1 and c.sounds[0][0].endswith('Atk.wav')
    return dict(creature=creature,style=style,frames=frames,motions=c.motion_calls,sounds=c.sounds)


def probe_arrow(distance=288, change='none'):
    """Skeleton bow attack and server-supplied native SFO_ARROW, isolated.

    Distance and server response timing are synthetic. No original damage,
    aggression range, dungeon placement or wall-clock speed is inferred.
    """
    sys.path.insert(0,str(ROOT/'inspection/first-attack-research'))
    from probe_fireball import response_probe
    c,player,animal,owner,archer=prepared(162)
    animal=dict(animal,x=player['x']+distance)
    c.put(archer+4,animal['x'])
    prepare_movement_field(c,animal,owner,archer)
    c.capture_transport()
    writer=NativeProtocolTests();writer.codec=NativeCodec()
    action=writer.native_action(1,args=[(5,player['object_id'])])
    result=dict(creature=162,distance=distance,change=change,attack_frames=[],
                source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest())
    pulse=[];clock={'tick':-1}
    from unicorn import UC_HOOK_CODE
    c.uc.hook_add(UC_HOOK_CODE,lambda *_:pulse.append(clock['tick']),
                 begin=0x47a1c0,end=0x47a1c0)
    try:
        c.dispatch(player['object_id'],[event(animal['object_id'],0x14,
            struct.pack('<2H',animal['x'],animal['y'])+action[8:])])
        result['sounds_after_dispatch']=len(c.sounds)
        c.reading=False
        for tick in range(48):
            clock['tick']=tick
            c.call(0x484b00,archer,[0])
            result['attack_frames'].append(dict(tick=tick,
                motion=list(c.uc.mem_read(archer+0x22,4))))
            if c.sounds and 'attack_sound_tick' not in result:
                result['attack_sound_tick']=tick
        result['attack_event_ticks']=pulse
        result['response_timing']='Synthetic response after 48 actor updates; not original server launch timing'
        assert c.sounds and c.sounds[0][0].endswith('Atk.wav')
        assert int.from_bytes(c.uc.mem_read(archer+0x22,2),'little')==75
        response_probe(c,animal,player['object_id'],player['x'],owner,result,72,change,
            effect=1,ability=28,sfx=((5,'SI_ARROW','arrow'),),
            expected_vtable=0x5104d8,batch_owner=player['object_id'])
        assert not c.outbound
        result['source_hp']=int.from_bytes(c.uc.mem_read(archer+0x66,2),'little')
        result['target_hp']=int.from_bytes(c.uc.mem_read(owner+0x66,2),'little')
        assert result['source_hp']==33
        assert result['target_hp']==(0 if change=='dead' else 60)
    except Exception as error:
        result.update(error=repr(error),recent=list(c.recent))
    result.update(sounds=c.sounds,sprites=c.sprite_records,outbound=[p.hex() for p in c.outbound])
    return result


def probe_spell(creature=193,distance=288,change="none"):
    """Original default-attack animation plus separately server-supplied spell.
    Response timing is synthetic; no original damage/AI cadence is inferred.
    """
    sys.path.insert(0,str(ROOT/"inspection/first-attack-research"))
    from probe_fireball import response_probe
    c,player,animal,owner,caster=prepared(creature)
    animal=dict(animal,x=player["x"]+distance)
    c.put(caster+4,animal["x"])
    prepare_movement_field(c,animal,owner,caster)
    c.capture_transport()
    ability,effect,sfx={193:(1052,93,((78,"SI_ELECTRONIC_BOLT","electronic_bolt"),)),
        176:(1249,95,((82,"SI_THUNDERBOLT","thunderbolt"),))}[creature]
    result=dict(creature=creature,ability=ability,effect=effect,distance=distance,change=change,
        source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest())
    try:
        writer=NativeProtocolTests();writer.codec=NativeCodec()
        action=writer.native_action(1,args=[(5,player["object_id"])])
        c.dispatch(player["object_id"],[event(animal["object_id"],0x14,
            struct.pack("<2H",animal["x"],animal["y"])+action[8:])])
        c.reading=False;result["attack_frames"]=[]
        for tick in range(48):
            c.call(0x484b00,caster,[0])
            result["attack_frames"].append(dict(tick=tick,motion=list(c.uc.mem_read(caster+0x22,4))))
        result["response_timing"]="Synthetic response after 48 native actor updates; original server timing unknown"
        response_probe(c,animal,player["object_id"],player["x"],owner,result,96,change,
            effect=effect,ability=ability,sfx=sfx,expected_vtable=None,
            expected_origin="unspecified",batch_owner=player["object_id"])
        assert not c.outbound,c.outbound
        result["source_hp"]=int.from_bytes(c.uc.mem_read(caster+0x66,2),"little")
        result["target_hp"]=int.from_bytes(c.uc.mem_read(owner+0x66,2),"little")
        assert result["source_hp"]==33
        assert result["target_hp"]==(0 if change=="dead" else 60)
    except Exception as error:
        result.update(error=repr(error),recent=list(c.recent))
    result.update(sounds=c.sounds,sprites=c.sprite_records,outbound=[p.hex() for p in c.outbound])
    return result


def prepare_movement_field(c,animal,owner,target):
    """Original K07 raster plus field arrays needed by movement/hit events."""
    sys.path.insert(0,str(ROOT/'inspection/movement-arrival-research'))
    from probe_native_raster import RasterProbe
    raster=RasterProbe(c);raster.prepare()
    field=raster.raster-0x26c
    c.put(field+0x198,8160);c.put(field+0x19c,8160);c.put(field+0x1a8,64)
    # The hit handler can register a visual effect in the field.
    # Supply the original CPtrArray layout, as in the Fireball fixture.
    c.put(field+0x200,0x1b10000);c.put(field+0x204,7);c.put(field+0x208,7)
    node=OBJ+0x9400
    c.put(OBJ+0x8000+3*4,node);c.put(node+4,node+0x10)
    c.put(node+0x10,node+0x20);c.put(node+0x28,3)
    occupancy=0x1b00000;c.put(field+0x368,occupancy)
    c.put(owner+0x34,field);c.put(target+0x34,field);c.put(0x58cce4,field)
    c.put(occupancy+((animal['y']>>7)*64+(animal['x']>>7))*4,target)
    return raster


def probe_movement(creature=205,scenario='normal',terrain=False):
    """Remote event14 and real animal sprites; no server AI is inferred."""
    c,player,animal,owner,target=prepared(creature)
    writer=NativeProtocolTests();writer.codec=NativeCodec()
    result=dict(creature=creature,scenario=scenario,terrain=terrain,frames=[],events=[],
                source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest())
    def snapshot(tick):
        return dict(tick=tick,position=list(struct.unpack('<3i',c.uc.mem_read(target+4,12))),
                    section=int.from_bytes(c.uc.mem_read(target+0x22,2),'little'),
                    frame=c.uc.mem_read(target+0x24,1)[0],
                    queued=c.get(target+0x3ca0),current=c.get(target+0x3ca8),
                    path_count=c.get(target+0x3e7c),path_index=c.get(target+0x3e80),
                    hp=int.from_bytes(c.uc.mem_read(target+0x66,2),'little'))
    def move(path,kind=9):
        now=snapshot(-1)['position']
        request=writer.native_action(kind,path)
        wire=struct.pack('<HH',*now[:2])+request[8:]
        result['events'].append(dict(start=now,path=path,wire=wire.hex()))
        c.dispatch(player['object_id'],[event(animal['object_id'],0x14,wire)])
        c.reading=False
    c.capture_transport()
    try:
        if terrain:
            raster=prepare_movement_field(c,animal,owner,target)
            result['rectangles']=[dict(x=x,y=animal['y'],blocked=raster.rectangle(x,animal['y'],16))
                                  for x in range(animal['x'],animal['x']+65,8)]
            if scenario=='collision':
                # A synthetic solid strip in the real native raster, not a
                # claimed wall in K07. Original actor collision code must run.
                x=animal['x']+32
                for y in range(animal['y']-64,animal['y']+65,8):
                    for layer in (raster.first,raster.second):
                        c.uc.mem_write(layer+(y//8)*1020+x//8,b'\x07')
                result['injected_wall_x']=x
                result['injected_wall_blocked']=raster.rectangle(x,animal['y'],16)
                assert result['injected_wall_blocked']
        move([(animal['x']+64,animal['y'])])
        for tick in range(80):
            if tick==5 and scenario=='reroute':
                move([(animal['x'],animal['y']+64)])
            elif tick==5 and scenario=='stop':
                move([])
            elif tick==5 and scenario=='stop-point':
                move([tuple(snapshot(tick)['position'][:2])])
            elif tick==5 and scenario=='stop-clear-point':
                move([])
                move([tuple(snapshot(tick)['position'][:2])])
            elif tick==5 and scenario=='stop-action0':
                move([],kind=0)
            elif tick==5 and scenario in ('stop-position','stop-snapshot'):
                if scenario=='stop-snapshot':move([])
                now=snapshot(tick)['position']
                c.dispatch(player['object_id'],[event(animal['object_id'],7,struct.pack('<3HB',*now,0))])
                c.reading=False
            elif tick==5 and scenario in ('hit','death'):
                now=snapshot(tick)['position']
                subject=dict(animal,x=now[0],y=now[1],z=now[2])
                packet=hit_wire(subject,player['object_id'],33,7) if scenario=='hit' else death_wire(subject,player['object_id'])
                c.dispatch(player['object_id'],[packet]);c.reading=False
            c.call(0x484B00,target,[0])
            result['frames'].append(snapshot(tick))
        assert not c.outbound,c.outbound
        result.update(motions=c.motion_calls,sounds=c.sounds,sprites=c.sprite_records,
                      outbound=[p.hex() for p in c.outbound])
    except Exception as error:
        result.update(error=repr(error),recent=list(c.recent),state=snapshot(-1))
    return result



def probe_contract(creature):
    result=dict(creature=creature)
    try:
        result["hit_death"]=probe(creature)
        result["attack"]=probe_attack(creature)
        result["corpse"]=probe_corpse_frames(creature)
        result["movement"]=[probe_movement(creature,scenario,True) for scenario in ("normal","stop-position","death")]
        if any("error" in r for r in result["movement"]):result["error"]="movement failure"
    except Exception as error:result["error"]=repr(error)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--contract',action='store_true')
    parser.add_argument('--movement',action='store_true')
    parser.add_argument('--corpse-frames',action='store_true')
    parser.add_argument('--arrow',action='store_true')
    parser.add_argument('--spell',action='store_true')
    parser.add_argument('--spell-matrix',action='store_true')
    parser.add_argument('--arrow-distance',type=int,choices=(32,64,128,288,512),default=288)
    parser.add_argument('--arrow-change',choices=('none','removed','dead','other-field','move-side','walk-away','run-away'),default='none')
    parser.add_argument('--creature',type=int,choices=PROBE_CREATURES,
                        help='select one creature; default combat/matrix keeps both animals')
    parser.add_argument('--scenario',choices=('normal','reroute','stop','stop-point','stop-clear-point','stop-action0','stop-position','stop-snapshot','hit','death','collision'),default='normal')
    parser.add_argument('--terrain',action='store_true')
    parser.add_argument('--matrix',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.output and args.output.exists():raise SystemExit('refusing to replace existing evidence')
    if args.scenario=='collision' and not args.terrain:raise SystemExit('collision requires terrain')
    creatures=(args.creature,) if args.creature is not None else (205,209)
    if args.arrow and (args.movement or args.matrix or args.creature not in (None,162)):
        raise SystemExit('arrow probe selects skeleton162 and excludes movement/matrix')
    if args.spell_matrix:
        if args.creature != 193 or args.spell or args.arrow or args.contract or args.movement or args.matrix or args.corpse_frames:raise SystemExit('spell matrix requires beholder193 only')
        result=dict(cases=[probe_spell(193,d,c) for d,c in [(32,'none'),(64,'none'),(128,'none'),(512,'none'),(288,'removed'),(288,'dead'),(288,'other-field'),(288,'move-side'),(288,'walk-away')]])
        if any('error' in x for x in result['cases']):result['error']='spell case failure'
    elif args.spell:
        if args.creature not in (176,193) or args.arrow or args.contract or args.movement or args.matrix or args.corpse_frames:
            raise SystemExit('spell requires caster176 or193 only')
        result=probe_spell(args.creature,args.arrow_distance,args.arrow_change)
    elif args.contract:
        if args.creature is None or args.arrow or args.movement or args.matrix or args.corpse_frames:raise SystemExit('contract requires one species only')
        result=probe_contract(args.creature)
    elif args.corpse_frames:
        if args.arrow or args.movement or args.matrix:
            raise SystemExit('corpse frame probe excludes other modes')
        result=dict(corpses=[probe_corpse_frames(kind) for kind in
                            ((args.creature,) if args.creature is not None else PROBE_CREATURES)])
    elif args.arrow:
        result=probe_arrow(args.arrow_distance,args.arrow_change)
    elif args.matrix:
        result=dict(movement=[probe_movement(kind,scenario,args.terrain) for kind in creatures
            for scenario in ('normal','reroute','stop','stop-point','stop-clear-point','stop-action0','stop-position','stop-snapshot','hit','death')+ (('collision',) if args.terrain else ())])
    else:
        result=probe_movement(args.creature if args.creature is not None else 205,
            args.scenario,args.terrain) if args.movement else dict(
            hit_death=[probe(kind) for kind in creatures],
            attack=[probe_attack(kind) for kind in creatures])
    raw=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
    if args.output:args.output.write_text(raw,encoding='utf-8')
    else:print(raw,end='')
    raise SystemExit(int('error' in result or any('error' in r for r in result.get('movement',[]))))
