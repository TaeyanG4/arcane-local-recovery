"""H-A-15 isolated class-6 construction, effect attach and local-owner probe.

Runs the preserved x86 image only in Unicorn. No game GUI, network or save access.
Version 1.17.0; evidence, not a permanent production regression.
"""
import collections
import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from native_codec import NativeCodec, OBJ, ARC, BUF
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP, UC_X86_REG_ECX, UC_X86_REG_EAX
from test_native_protocol import NativeProtocolTests
from world_protocol import serialize_player, batch, event, parse_action, UNASSIGNED_ID, map_item_id

ABILITY = 1270

class SkillCodec(NativeCodec):
    def __init__(self):
        self.recent = collections.deque(maxlen=35)
        self.edges = collections.Counter()
        self.actor = 0
        super().__init__()
        self.put(0x50e68c, 0x4d79b8)
        self.put(0x50e28c, 0x50df20)
        self.uc.mem_write(OBJ+0xe000, struct.pack("<9i",0,0,0,1,0,100,6,0,0))
        self.uc.mem_write(ARC+0x1000, (ROOT/"inspection/stats.bin").read_bytes())
        self.put(0x58cd50, ARC+0x1000)
        self.uc.mem_write(BUF+0x10000, (ROOT/"inspection/creatures.bin").read_bytes())
        self.put(0x58cd4c, BUF+0x10000)
        self.put(0x58d55c,300)
        evidence=json.loads((ROOT/'arcane/data/knowledge-evidence.json').read_text(encoding='utf-8'))
        self.uc.mem_write(0x58d8a0,struct.pack('<84b',*(v for row in evidence['ability_table_rows'] for v in row['values'])))
        # Exact property.inc:217..273 lists, mapped through defineknowledge.h.
        race_knowledge={0:[],1:[7,0,5],2:[9,20,6],3:[12,18,11],4:[16,13,10],
                        5:[2,3,1],6:[8,14,4],7:[17,19,15],8:[],9:[],10:[]}
        self.put(0x58d6c4,BUF+0x40000)
        for race,ids in race_knowledge.items():
            node=BUF+0x41000+race*0x40
            self.put(BUF+0x40000+race*4,node)
            self.put(node+4,node+0x10);self.put(node+8,len(ids))
            if ids:self.uc.mem_write(node+0x10,bytes(ids))
        self.put(0x58cd28+0x8f0+0x18,OBJ+0x8000)
        for cls,kind,node in [(0,0,OBJ+0x9000),(220,6,OBJ+0x9100),(5,5,OBJ+0x9200)]:
            self.put(OBJ+0x8000+4*cls,node)
            self.put(node+4,node+0x10)
            self.put(node+0x10,node+0x20)
            self.put(node+0x28,kind)

    def code(self,uc,addr,size,unused):
        self.recent.append(hex(addr))
        if addr in (0x4710a0,0x471d70,0x47cae0,0x4757e0,0x472710,
                    0x43de40,0x47d720,0x481970,0x481e10,0x482110,0x480a70,
                    0x4a1760,0x47da30,0x47b1d0,0x445930,0x451a90,0x47e290,0x47e770,0x429420):
            self.edges[hex(addr)]+=1
        if addr == 0x50df20:
            p=self.get(uc.reg_read(UC_X86_REG_ESP)+4)
            n=0
            while uc.mem_read(p+n,1) != bytes(1):
                n+=1
                if n>4096: raise ValueError("lstrlenA bound")
            self.ret(4,n)
        elif addr == 0x4d79da: # CRT time: deterministic OS clock boundary.
            self.ret(0,946684800)
        elif addr == 0x4d9f0c: # CRT localtime: deterministic OS clock boundary.
            self.ret(0,OBJ+0xe000)
        elif addr == 0x468f70: # CAnim display-asset refresh, no archive/numeric fields.
            self.ret(0)
        elif addr in (0x481970,0x483320,0x483950): # Execute actual recomputation and base-stat sum.
            return
        elif addr in (0x480dc5,0x480f45,0x4810d2,0x481245):
            # Stat-level change text only; numeric float/level and 350-sum handling ran.
            self.edges['stat_growth_ui_boundary']+=1
            uc.reg_write(UC_X86_REG_EIP,{0x480dc5:0x480e31,0x480f45:0x480fac,
                                        0x4810d2:0x481139,0x481245:0x4812ac}[addr])
        elif addr == 0x46d440 and self.reading and uc.reg_read(UC_X86_REG_ECX)!=self.actor+0x3e84:
            return # Execute original item initialization, keep actor art isolated.
        elif addr == 0x4814e0: # Local-owner level-up name/notice/sound only, after XP/level writes.
            self.edges['local_levelup_ui_boundary']+=1
            uc.reg_write(UC_X86_REG_EIP,0x481581)
        elif addr == 0x460e00: # Dispatcher visual dirty-object flush.
            self.ret(0)
        else:
            super().code(uc,addr,size,unused)

    def construct(self):
        self.actor=self.call(0x4b6f90,OBJ,[6,0])
        assert self.get(self.actor)==0x5101e0
        return self.actor

    def allocate(self,size):
        # Use NativeCodec's same bounded, isolated operator-new replacement.
        return self.call(0x4ece6a,OBJ,[size])

    def read_into(self,wire):
        self.reading=True
        self.put(0x583008,3)
        self.uc.mem_write(BUF,wire)
        self.put(ARC+0x14,1);self.put(ARC+0x24,BUF);self.put(ARC+0x28,BUF+len(wire))
        self.call(0x472710,self.actor,[ARC])
        assert self.get(ARC+0x24)==BUF+len(wire)

    def write_actor(self):
        self.reading=False
        self.put(0x583008,3)
        self.put(ARC+0x14,0);self.put(ARC+0x24,BUF);self.put(ARC+0x28,BUF+0x100000)
        self.call(0x472710,self.actor,[ARC])
        return bytes(self.uc.mem_read(BUF,self.get(ARC+0x24)-BUF))

    def local_owner(self,identity):
        self.put(0x58cca8,1)
        self.put(0x58dd20,OBJ+0xa000);self.put(0x58dd24,17)
        self.put(0x58dd28,0);self.put(0x58dd2c,OBJ+0xb000)
        for i in range(64):
            self.put(OBJ+0xb000+i*16,OBJ+0xb010+i*16 if i<63 else 0)
        self.call(0x4c2b00,0x58dd1c,[self.actor])
        assert self.call(0x4cca00,0x58cd28,[identity])==self.actor
        self.put(0x533510,identity);self.put(0x58ccc0,self.actor)
        self.put(0x58cc84,OBJ+0xc000)

    def dispatch(self,identity,events):
        self.reading=True
        wire=batch(identity,events)[9:]
        self.uc.mem_write(BUF,wire)
        self.put(ARC+0x14,1);self.put(ARC+0x24,BUF);self.put(ARC+0x28,BUF+len(wire))
        self.call(0x437350,0x58cc88,[ARC,0x1203])
        assert self.get(ARC+0x24)==BUF+len(wire)
        return wire.hex()


    def capture_transport(self):
        self.outbound=[]
        self.archive_out=None
        def mem_ctor(*a):self.ret(4)
        def arc_ctor(u,a,s,d):
            archive=u.reg_read(UC_X86_REG_ECX);self.archive_out=archive
            self.put(archive+0x14,0);self.put(archive+0x24,BUF+0x80000);self.put(archive+0x28,BUF+0x81000)
            self.ret(16,archive)
        def length(*a):self.ret(0,self.get(self.archive_out+0x24)-(BUF+0x80000))
        def send(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP)
            p,n,flag=(self.get(sp+i) for i in (4,8,12))
            assert flag==1 and n<=4096
            self.outbound.append(bytes(u.mem_read(p,n)))
            self.ret(12,1)
        for addr,fn in ((0x4f5f59,mem_ctor),(0x4f51a7,arc_ctor),
                        (0x4f530b,lambda *a:self.ret(0)),(0x4edb98,length),
                        (0x4f5fe1,lambda *a:self.ret(0,BUF+0x80000)),(0x432900,send)):
            self.uc.hook_add(UC_HOOK_CODE,fn,begin=addr,end=addr)
        for addr in (0x4d84b4,0x4f5283,0x4f5ff3):
            self.uc.hook_add(UC_HOOK_CODE,lambda *a:self.ret(0),begin=addr,end=addr)

    def state(self):
        p=self.actor
        effects=self.get(p+0x49d0)
        mod=self.get(p+0x44d8)
        return {"pointer":hex(p),"effect_pointer":hex(effects),
                "effect_count":self.get(effects+0x18) if effects else None,
                "modifier_pointer":hex(mod),"modifier_count":self.get(p+0x44dc),
                "dex_modifier":struct.unpack("<h",self.uc.mem_read(mod+4,2))[0] if mod else None,
                "mp":self.get(p+0x4500),"soul_xp":self.get(p+0x4674+14*4),
                "soul_level":self.get(p+0x4620+14*4),
                "base_float_bits":[self.get(p+o) for o in (0x4524,0x4528,0x452c,0x4530)],
                "derived":{hex(o):self.get(p+o) for o in (0x45f8,0x45fc,0x4600,0x4604,0x48d4,0x48d8)}}

    def numeric_state(self):
        return dict(self.state(),dex=self.call(0x483210,self.actor),
                    intelligence=self.call(0x483280,self.actor),
                    maximum_mp=self.call(0x482a70,self.actor))

def prepared(character=None,wire=None,*,recovery_notice=False):
    character=character or NativeProtocolTests().character()
    c=SkillCodec()
    c.construct()
    c.read_into(serialize_player(character) if wire is None else wire)
    c.local_owner(character["object_id"])
    if recovery_notice:
        # Numeric recovery modifiers finish before the local-only text block.
        for address in (0x47d06b,0x47d1f6):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.uc.reg_write(UC_X86_REG_EIP,0x47d4af),
                begin=address,end=address)
    c.call(0x43de40,0x58cc88,[c.actor])
    return c,character

def effect_event(identity,kind,ability=ABILITY):
    return event(identity,kind,struct.pack("<II",ability,identity))


def selection_fixture(ch,ability,*,recovery_notice=False):
    codec,ch=prepared(ch,recovery_notice=recovery_notice)
    codec.put(OBJ+0xc000+0x1190,OBJ+0xd800);codec.put(OBJ+0xd800,0)
    codec.put(0x1300000+ability*336+12,OBJ+0xef0c)
    codec.capture_transport()
    for address,cleanup,value in ((0x48d950,0,1),(0x475150,12,0)):
        codec.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup,v=value:codec.ret(n,v),begin=address,end=address)
    codec.uc.hook_add(UC_HOOK_CODE,lambda *args:codec.uc.reg_write(UC_X86_REG_EIP,0x4a188e),
                     begin=0x4a1853,end=0x4a1853)
    return codec,ch



def medicine_probe(result, *, cures=False):
    """Original Medicine selection, targeted wire, effect and growth boundaries.

    Disinfection executes the native inventory dispatcher and coordinate-to-slot
    handler. First aid uses injected self hover and a synthetic empty raster.
    Neither path claims physical mouse picking or actual GUI rendering.
    """
    sys.path[:0] = [str(ROOT/'inspection/first-attack-research'),
                   str(ROOT/'inspection/movement-arrival-research'),
                   str(ROOT/'inspection/dagger-sword-research')]
    from probe_native_raster import RasterProbe
    from probe_dagger_attack import install_path_imports
    from probe_fireball import install_click_fixture
    def target_field(codec,ch):
        raster=RasterProbe(codec);raster.prepare();install_path_imports(codec)
        field=raster.raster-0x26c
        for off,value in ((0x198,8160),(0x19c,8160),(0x1a8,64),
                          (0x368,0x1b00000),(0x200,0x1b10000),(0x204,7),(0x208,7)):
            codec.put(field+off,value)
        codec.put(codec.actor+0x34,field);codec.put(0x58cce4,field)
        codec.put(0x1b00000+((ch['y']>>7)*64+(ch['x']>>7))*4,codec.actor)
        return field
    evidence=json.loads((ROOT/'arcane/data/knowledge-evidence.json').read_text(encoding='utf-8'))
    table=[row['values'] for row in evidence['experience_table']]
    result['knowledge_id']=11
    result['growth_coefficients']=evidence['ability_table_rows'][11]['values']
    from resource_catalog import read_archive,tokenize
    rows={r[0]['value']:r for r in tokenize(read_archive((ROOT/'runtime/Arcane.res').read_bytes())['property.inc']['raw']) if r}
    result['property_rows']=[]
    for symbol in (('II_MEDICINE_CURE_DISEASE','II_MEDICINE_CURE_POISON') if cures else ('II_MEDICINE_FIND_INFECTEDITEM','II_MEDICINE_DISINFECTION','II_MEDICINE_FIRSTAID')):
        r=rows[symbol]
        result['property_rows'].append(dict(symbol=symbol,line=r[0]['line'],
            **{name:r[i]['value'] for name,i in (
                ('knowledge',43),('required_level',44),('use_mode',53),
                ('required_mp',41),('spell_time_raw',40),('time_raw',31),
                ('item_experience_raw',59),('dest_param',32),('adjustment_raw',34),
                ('use_effect_raw',57))},sound_fields=[t['value'] for t in r[74:78]]))
        assert r[57]['value']=='0' and all(t['value']=='' for t in r[74:78])
    result['input_cases']=[]
    for ability,required in (((1203,31),(1204,41)) if cures else ((1200,1),(1201,11),(1202,21))):
        for level in (required-1,required):
            ch=NativeProtocolTests().character()
            ch['knowledge_xp']=[table[1][0]]*21
            ch['knowledge_xp'][11]=table[max(1,level)][0]
            ch['hp']=32
            ch['mp']=51
            food_id=2000777
            ch['items']=[dict(definition_id=135,color=0,quantity=1,
                              wire_id=food_id,slot=0,container=0)]
            c,ch=selection_fixture(ch,ability);p=c.actor
            row={'ability':ability,'level':level,'required':required}
            if cures and level>=required:
                affliction=493 if ability==1203 else 509
                c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,affliction)])
                row['affliction']=affliction
            result['input_cases'].append(row)
            if level==0:
                # Native full entry promotes level0 to1; this is a synthetic
                # requirement-rejection boundary, never a saved character.
                c.put(p+0x4620+11*4,0)
                row['synthetic_level0']=True
            before={'hp':int.from_bytes(c.uc.mem_read(p+0x66,2),'little'),
                    'mp':c.get(p+0x4500),'xp':c.get(p+0x4674+11*4)}
            row['before']=before
            c.call(0x4a1760,p,[ability])
            row['after_k_selected']=c.get(0x5562c4)
            row['after_k_packets']=[w.hex() for w in c.outbound]
            if level>=required and ability!=1200:
                assert c.get(0x5562c4)==ability
                field=target_field(c,ch)
                target=food_id if ability==1201 else ch['object_id']
                if ability==1201:
                    item=c.get(c.get(p+0x40c8))
                    assert c.get(item+0x48)==food_id
                    c.call(0x4c2b00,0x58dd1c,[item])
                typed,coord=OBJ+0xe100,OBJ+0xe200
                c.call(0x4b4180,typed);c.call(0x4b44b0,typed,[target])
                c.call(0x4b4180,coord)
                c.call(0x4b44c0,coord,[ch['x'],ch['y'],ch['z']])
                row['target']=target
                if ability!=1201:
                    handler,cursor=install_click_fixture(c,ch,p,field,ch['x'],row)
                    row['click_down_return']=c.call(0x4bb590,handler,[0,*cursor])
                    row['click_up_return']=c.call(0x4bcd30,handler,[0,*cursor])
                    row['input_path']='native mouse-message handlers with injected self hover'
                else:
                    ui=OBJ+0xc000
                    bag=c.get(p+0x40c8)
                    before_item=bytes(c.uc.mem_read(item,0xa4))
                    before_bag=bytes(c.uc.mem_read(bag,42*4))
                    before_cursors=[c.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]
                    assert before_cursors==[0,0,0]
                    # Inventory category12 dispatches to42be70; event194 maps
                    # coordinates to7-column,33px bag cells at(311,462).
                    # Execute the native slot lookup and1201 switch branch;
                    # do not inject typed target arguments into47e040.
                    row['bag_callback_return']=c.call(0x42e5b0,ui,[312,463,0,0x194,12])
                    assert bytes(c.uc.mem_read(bag,42*4))==before_bag
                    assert bytes(c.uc.mem_read(item,0xa4))==before_item
                    assert [c.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]==before_cursors
                    row['input_path']='native inventory dispatcher42e5b0 and bag coordinate handler42be70'
                    row['bag_item_and_cursors_unchanged']=True
                    row['bag_boundaries']=[]
                    for slot,scroll,germ in ((6,0,-1),(7,0,492),(13,1,-1),(41,3,492)):
                        # Each case has a fresh actor: an unanswered original
                        # action queue is not a fresh target selection.
                        other=json.loads(json.dumps(ch));other['items'][0]['slot']=slot
                        b,other=selection_fixture(other,ability);target_field(b,other)
                        bb=b.get(b.actor+0x40c8);bi=b.get(bb+slot*4)
                        b.call(0x4c2b00,0x58dd1c,[bi])
                        b.put(bi+0xa0,germ,2);b.put(ui+0x12c0,scroll)
                        b.call(0x4a1760,b.actor,[ability])
                        start=len(b.outbound)
                        b.call(0x42e5b0,ui,[312,463,0,0x194,12])
                        assert len(b.outbound)==start, 'empty bag cell sent a request'
                        assert b.get(b.actor+0x3cac)!=0, 'empty cell cancelled target selection'
                        x=312+(slot%7)*33;y=463+(slot//7-scroll)*33
                        before_item=bytes(b.uc.mem_read(bi,0xa4))
                        before_bag=bytes(b.uc.mem_read(bb,42*4))
                        selected=[]
                        def lookup(uc,*args):
                            selected.append(b.get(uc.reg_read(UC_X86_REG_ESP)+4))
                        b.uc.hook_add(UC_HOOK_CODE,lookup,begin=0x46d6c0,end=0x46d6c0)
                        b.call(0x42e5b0,ui,[x,y,0,0x194,12])
                        wires=[wire for wire in b.outbound[start:] if wire[:4]==struct.pack('<I',0x231)]
                        assert len(wires)==1, (slot,selected,[w.hex() for w in b.outbound[start:]])
                        request=parse_action(wires[0])
                        assert request['args']==[(7,1201),(5,food_id)]
                        assert bytes(b.uc.mem_read(bb,42*4))==before_bag
                        assert bytes(b.uc.mem_read(bi,0xa4))==before_item
                        assert [b.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]==[0,0,0]
                        row['bag_boundaries'].append(dict(slot=slot,scroll=scroll,germ=germ,
                            cursor=[x,y],empty_cell_no_request=True,item_unchanged=True,
                            native_slots=selected,packet=wires[0].hex(),
                            packets=[w.hex() for w in b.outbound[start:]]))
            actions=[parse_action(w) for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
            row['actions']=[{k:a[k] for k in ('kind','args','path')} for a in actions]
            row['packets']=[w.hex() for w in c.outbound]
            row['after']={'hp':int.from_bytes(c.uc.mem_read(p+0x66,2),'little'),
                          'mp':c.get(p+0x4500),'xp':c.get(p+0x4674+11*4)}
            assert row['after']==before
            assert len(actions)==int(level>=required)
            if actions:
                assert actions[0]['kind']==4 and actions[0]['args'][0]==(7,ability)
    if cures:
        return
    c,ch=prepared();identity=ch['object_id']
    c.dispatch(identity,[effect_event(identity,0x1c,1200)])
    active=c.write_actor()
    assert c.call(0x47cd20,c.get(c.actor+0x49d0),[1200])!=0
    fresh,_=prepared(ch,active)
    assert fresh.write_actor()==active
    c.dispatch(identity,[effect_event(identity,0x1d,1200)])
    assert c.call(0x47cd20,c.get(c.actor+0x49d0),[1200])==0
    result['detection_effect']={'fresh_reload_equal':True,'active_wire':active.hex(),
                                'remove_verified':True}
    # The original item draw chooses palette18 only when the player's1200
    # effect is present AND item+a0 names an IK_GERM definition. Stop at the
    # palette lookup: executing this branch is not a rendered-pixel check.
    ch=NativeProtocolTests().character()
    ch['items']=[dict(definition_id=135,color=0,quantity=1,
                      wire_id=2000777,slot=0,container=0)]
    c,ch=prepared(ch);identity=ch['object_id'];p=c.actor
    install_path_imports(c)
    item=c.get(c.get(p+0x40c8))
    c.call(0x4c2b00,0x58dd1c,[item])
    palette=[]
    def before_draw(uc,*args):
        palette.append(uc.reg_read(UC_X86_REG_EAX))
        # The prologue saved ESI; use the native epilogue rather than treating
        # this interior instruction as a function entry with a return address.
        uc.reg_write(UC_X86_REG_EIP,0x46f74a)
    c.uc.hook_add(UC_HOOK_CODE,before_draw,begin=0x46f70b,end=0x46f70b)
    def highlight():
        palette.clear();c.call(0x46f640,item,[0,0,0,0])
        return list(palette)
    assert highlight()==[]
    def infection_update(value):
        body=struct.pack('<IHi',2000777,3,value)+b'\0'
        writer=NativeCodec()
        raw=writer.player({8:2000777,12:(3,2),16:value},strings={20:''},address=0x44d500)
        assert raw==b'\x28'+body
        try:
            c.dispatch(identity,[event(identity,0x28,body)])
        except Exception:
            result['item_update_fault']={'pc':hex(c.uc.reg_read(UC_X86_REG_EIP)),
                'recent':list(c.recent),'wire':body.hex()}
            raise
        assert int.from_bytes(c.uc.mem_read(item+0xa0,2),'little',signed=True)==value
        assert c.get(c.get(p+0x40c8))==item
        return raw.hex()
    infected_update=infection_update(492)
    assert highlight()==[]
    c.dispatch(identity,[effect_event(identity,0x1c,1200)])
    assert highlight()==[18]
    infected=c.write_actor();fresh,_=prepared(ch,infected)
    assert fresh.write_actor()==infected
    restored_item=fresh.get(fresh.get(fresh.actor+0x40c8))
    assert fresh.uc.mem_read(restored_item+0xa0,2)==struct.pack('<H',492)
    cleaned_update=infection_update(-1)
    assert highlight()==[]
    result['infection_display']={'item_definition':135,'infection_definition':492,
        'item_field':'0xa0 signed WORD','palette_index':18,
        'clean_hidden':True,'without_detection_hidden':True,'after_clean_hidden':True,
        'infected_reload_equal':True,'infected_wire':infected.hex(),
        'infection_event':infected_update,'disinfection_event':cleaned_update,
        'in_place_update_preserves_item_pointer':True,
        'render_boundary':'0x46f70b before palette lookup/pixel draw; no GUI'}
    result['growth_cases']=[]
    for race in (0,3):
        for stats in ([15,16,17,18],[1,2,3,4],[90,90,90,80],[99,99,99,52]):
            ch=NativeProtocolTests().character();ch['appearance'][:4]=stats
            ch['appearance'][10]=race
            c,ch=prepared(ch);identity=ch['object_id'];points=base_points(c)
            expected,levels=cat_growth_model(points,coefficients=[2,4,3,1],dominant=1)
            c.dispatch(identity,[event(identity,0x59,struct.pack('<BI',11,table[2][0]))])
            after=base_points(c)
            assert after==expected
            assert [c.get(c.actor+o) for o in (0x45f8,0x45fc,0x4600,0x4604)]==levels
            c.dispatch(identity,[event(identity,0x59,struct.pack('<BI',11,table[2][0]))])
            assert base_points(c)==after
            result['growth_cases'].append({'race':race,'initial_stats':stats,
                'before_points':points,'after_points':after,'after_levels':levels,
                'duplicate_xp_no_growth':True})
        cap=100 if race==3 else 50
        ch=NativeProtocolTests().character();ch['appearance'][10]=race
        ch['knowledge_xp']=[table[1][0]]*21;ch['knowledge_xp'][11]=table[cap][0]
        c,ch=prepared(ch);identity=ch['object_id']
        assert c.get(c.actor+0x4620+11*4)==cap
        before=base_points(c)
        c.dispatch(identity,[event(identity,0x59,struct.pack('<BI',11,table[cap][0]))])
        assert base_points(c)==before
        result['growth_cases'].append({'race':race,'cap':cap,'cap_experience':table[cap][0],
                                      'duplicate_cap_no_growth':True})
    c,ch=prepared();identity=ch['object_id']
    c.dispatch(identity,[event(identity,0x19,struct.pack('<Bh',35,42))])
    assert int.from_bytes(c.uc.mem_read(c.actor+0x66,2),'little')==42
    result['health_response']={'event':25,'parameter':35,'absolute_hp':42}


def nutrition_probe(result):
    """Original food input, PP arithmetic and disease representation boundaries."""
    from resource_catalog import read_archive, tokenize
    archive=read_archive((ROOT/'runtime/Arcane.res').read_bytes())
    rows={r[0]['value']:r for r in tokenize(archive['property.inc']['raw']) if r}
    symbols=('II_FOOD_CHICKENMEAT','II_GERM_FOODPOISONGERM',
             'II_MEDI_FOODPOISONMEDICINE','II_MEDICINE_CURE_DISEASE',
             'II_MEDICINE_CURE_POISON')
    result['properties']={symbol:dict(line=rows[symbol][0]['line'],
        fields={str(i):t['value'] for i,t in enumerate(rows[symbol])}) for symbol in symbols}
    result['food_inputs']=[]
    sys.path[:0]=[str(ROOT/'inspection/movement-arrival-research'),
                 str(ROOT/'inspection/dagger-sword-research')]
    from probe_native_raster import RasterProbe
    from probe_dagger_attack import install_path_imports
    for slot,scroll,germ in ((0,0,-1),(6,0,492),(13,1,-1),(41,3,492)):
        ch=NativeProtocolTests().character();oid=2000777
        ch['items']=[dict(wire_id=oid,definition_id=135,quantity=1,container=0,slot=slot)]
        c,ch=prepared(ch);p=c.actor;ui=OBJ+0xc000
        raster=RasterProbe(c);raster.prepare();install_path_imports(c)
        field=raster.raster-0x26c
        for off,value in ((0x198,8160),(0x19c,8160),(0x1a8,64),
                          (0x368,0x1b00000),(0x200,0x1b10000),(0x204,7),(0x208,7)):
            c.put(field+off,value)
        c.put(p+0x34,field);c.put(0x58cce4,field)
        c.put(0x1b00000+((ch['y']>>7)*64+(ch['x']>>7))*4,p)
        c.put(0x583d14,OBJ+0xe800);c.put(OBJ+0xe818,1)
        c.put(ui+0x12c0,scroll)
        c.put(0x1300000+135*336+12,OBJ+0xef0c)
        bag=c.get(p+0x40c8);item=c.get(bag+4*slot)
        c.call(0x4c2b00,0x58dd1c,[item]);c.put(item+0xa0,germ,2)
        c.capture_transport()
        before=bytes(c.uc.mem_read(item,0xa4));pp=c.get(p+0x44fc)
        c.call(0x42e5b0,ui,[312+(slot%7)*33,463+(slot//7-scroll)*33,0,0x195,12])
        actions=[parse_action(w) for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
        for action in actions:
            action.pop('body',None)
        row=dict(slot=slot,scroll=scroll,germ=germ,actions=actions,
                 packets=[w.hex() for w in c.outbound],pp_before=pp,pp_after=c.get(p+0x44fc),
                 item_unchanged=before==bytes(c.uc.mem_read(item,0xa4)))
        result['food_inputs'].append(row)
        assert len(actions)==1 and actions[0]['kind']==4 and actions[0]['args']==[(5,oid)],row
        assert row['item_unchanged'] and row['pp_before']==row['pp_after']
        # Consume only after a server response; clear synthetic held references
        # before original deletion, retaining real registry/container handlers.
        c.put(ui+0x11a8,OBJ+0xe000);c.put(OBJ+0xe000,1)
        for off in (0x12e8,0x12f0,0x1800):c.put(ui+off,item)
        c.put(item+0x46,c.uc.mem_read(item+0x46,1)[0]|4,1)
        for addr,cleanup in ((0x430df0,8),(0x4030c0,4),(0x46f800,0),(0x449fb0,4)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=addr,end=addr)
        c.put(p+0x44fc,0);hp=bytes(c.uc.mem_read(p+0x66,2));mp=c.get(p+0x4500)
        identity=ch['object_id']
        c.dispatch(identity,[event(identity,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,135,1,identity)),
                             event(identity,0x22,struct.pack('<I',oid)),
                             event(identity,0x19,struct.pack('<Bh',37,28))])
        assert c.get(bag+4*slot)==0 and c.call(0x4cca00,0x58cd28,[oid])==0
        assert [c.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]==[0,0,0]
        assert c.get(p+0x44fc)==28 and bytes(c.uc.mem_read(p+0x66,2))==hp and c.get(p+0x4500)==mp
        row['consumed_response']={'pp':28,'hp_mp_unchanged':True,'item_removed':True,'cursors_cleared':True}
    c,ch=prepared();p=c.actor;identity=ch['object_id']
    result['pp']={'maximum':c.call(0x482b00,p),'strength':c.call(0x4831a0,p),
                  'dexterity':c.call(0x483210,p),'updates':[]}
    for value in (0,1,28,32767,-1):
        c.dispatch(identity,[event(identity,0x19,struct.pack('<Bh',37,value))])
        actual=c.get(p+0x44fc)
        result['pp']['updates'].append(dict(requested=value,actual=actual))
        assert actual==max(0,min(value,result['pp']['maximum']))
    c.dispatch(identity,[event(identity,0x19,struct.pack('<Bh',37,17))])
    d,_=prepared(ch,wire=c.write_actor())
    result['pp']['reloaded']=d.get(d.actor+0x44fc)
    assert result['pp']['reloaded']==17
    # Probe disease state through the original modifier, not BODY_POISONED.
    c,ch=prepared();p=c.actor;identity=ch['object_id']
    def disease_state(codec):
        actor=codec.actor
        return dict(infection_raw=codec.get(actor+0x4510),
                    body_raw=codec.get(actor+0x4504),
                    infection=codec.call(0x483140,actor),
                    poison=codec.call(0x483130,actor),
                    body=codec.call(0x483110,actor),
                    strength=codec.call(0x4831a0,actor),
                    hp=int.from_bytes(codec.uc.mem_read(actor+0x66,2),'little'))
    result['disease']={'before':disease_state(c)}
    c.dispatch(identity,[effect_event(identity,0x1c,492)])
    result['disease']['attached']=disease_state(c)
    assert result['disease']['attached']==dict(result['disease']['before'],infection=2,body=64,body_raw=64)
    d,_=prepared(ch,wire=c.write_actor())
    result['disease']['reloaded']=disease_state(d)
    assert result['disease']['reloaded']==result['disease']['attached']
    for ability in (1200,1270,1272):
        c.dispatch(identity,[effect_event(identity,0x1c,ability)])
    result['disease']['coexisting_effect_count']=c.get(c.get(p+0x49d0)+0x18)
    d,_=prepared(ch,wire=c.write_actor())
    assert c.call(0x483140,p)==d.call(0x483140,d.actor)==2
    assert c.get(c.get(p+0x49d0)+0x18)==d.get(d.get(d.actor+0x49d0)+0x18)==4
    for ability in (1200,1270,1272):
        c.dispatch(identity,[effect_event(identity,0x1d,ability)])
    c.dispatch(identity,[effect_event(identity,0x1d,492)])
    result['disease']['removed']=disease_state(c)
    assert result['disease']['removed']==result['disease']['before']


def food_cure_probe(result, definition=174, affliction=492):
    """Original medicine174 creation, bag use, full write and cure cleanup."""
    sys.path[:0]=[str(ROOT/'inspection/movement-arrival-research'),str(ROOT/'inspection/dagger-sword-research')]
    from probe_native_raster import RasterProbe
    from probe_dagger_attack import install_path_imports
    result['definition']=definition
    result['affliction']=affliction
    condition_reader=0x483130 if affliction>=509 else 0x483140
    condition_value=1 if affliction==509 else 3 if affliction==493 else 2
    result['cases']=[]
    for destination in (0,2):
        ch=NativeProtocolTests().character();ch['items']=[]
        c,ch=prepared(ch);p=c.actor;owner=ch['object_id'];ui=OBJ+0xc000;oid=100000000+definition
        raster=RasterProbe(c);raster.prepare();install_path_imports(c);field=raster.raster-0x26c
        for off,value in ((0x198,8160),(0x19c,8160),(0x1a8,64),(0x368,0x1b00000),(0x200,0x1b10000),(0x204,7),(0x208,7)):
            c.put(field+off,value)
        c.put(p+0x34,field);c.put(0x58cce4,field)
        c.put(0x1b00000+((ch['y']>>7)*64+(ch['x']>>7))*4,p)
        c.put(0x583d14,OBJ+0xe800);c.put(OBJ+0xe818,1)
        c.put(0x1300000+definition*336+12,OBJ+0xef0c)
        for addr,cleanup in ((0x430df0,8),(0x4030c0,4),(0x46f800,0),(0x449fb0,4),(0x41a7f0,0),(0x489e60,8),(0x468ad0,0)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=addr,end=addr)
        c.dispatch(owner,[event(owner,0x21,struct.pack('<6I',UNASSIGNED_ID,oid,definition,2,owner,0))])
        bag=c.get(p+0x40c8);item=c.get(bag)
        word=lambda address:int.from_bytes(c.uc.mem_read(address,2),'little')
        assert item and c.get(item+0x48)==oid and word(item+0x22)==definition
        c.dispatch(owner,[effect_event(owner,0x1c,affliction)])
        c.put(p+0x44fc,17)
        before=dict(pp=c.get(p+0x44fc),mp=c.get(p+0x4500),hp=word(p+0x66),quantity=word(item+0x9c),infection=c.call(condition_reader,p))
        assert before['infection']==condition_value
        c.capture_transport();c.call(0x42e5b0,ui,[312,463,0,0x195,12])
        actions=[parse_action(w) for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
        for a in actions:a.pop('body',None)
        assert len(actions)==1 and actions[0]['args']==[(5,oid)] and actions[0]['kind']==4
        assert word(item+0x9c)==2 and c.call(condition_reader,p)==condition_value
        if destination==2:
            c.dispatch(owner,[event(owner,0x20,struct.pack('<5I',oid,oid,definition,2,owner)),event(owner,0x0e,struct.pack('<IIBBBB',oid,UNASSIGNED_ID,0,2,20,1))])
        full=c.write_actor();d,_=prepared(ch,full)
        assert d.write_actor()==full and d.call(condition_reader,d.actor)==condition_value
        array=bag if destination==0 else c.get(p+0x4298);slot=0 if destination==0 else 20
        assert c.get(array+slot*4)==item
        cancel=event(owner,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,definition,2,owner))
        c.dispatch(owner,[cancel,event(owner,0x39,struct.pack('<II',oid,1)),effect_event(owner,0x1d,affliction)])
        assert word(item+0x9c)==1 and c.call(condition_reader,p)==0 and c.call(0x483110,p)==0
        c.dispatch(owner,[effect_event(owner,0x1c,affliction)])
        for off in (0x12e8,0x12f0,0x1800):c.put(ui+off,item)
        c.dispatch(owner,[cancel,event(owner,0x22,struct.pack('<I',oid)),effect_event(owner,0x1d,affliction)])
        assert c.get(array+slot*4)==0 and c.call(0x4cca00,0x58cd28,[oid])==0
        assert [c.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]==[0,0,0]
        after=dict(pp=c.get(p+0x44fc),mp=c.get(p+0x4500),hp=word(p+0x66),infection=c.call(condition_reader,p))
        assert after=={k:v for k,v in dict(before,infection=0).items() if k!='quantity'}
        result['cases'].append(dict(container=destination,slot=slot,actions=actions,before=before,after=after,full_hex=full.hex(),cursors_cleared=True))


def ailment_probe(result):
    """Original ailment modifiers, self-target cures and matching consumables."""
    result['cures']={}
    medicine_probe(result['cures'],cures=True)
    def state(c):
        p=c.actor
        return dict(infection=c.call(0x483140,p),poison=c.call(0x483130,p),
                    body=c.call(0x483110,p),body_raw=c.get(p+0x4504),
                    infection_raw=c.get(p+0x4510),poison_raw=c.get(p+0x450c),
                    hp=int.from_bytes(c.uc.mem_read(p+0x66,2),'little'),
                    strength=c.call(0x4831a0,p),dexterity=c.call(0x483210,p),
                    effect_count=c.get(c.get(p+0x49d0)+0x18))
    result['effects']=[]
    sequences=[(i,) for i in (*range(491,500),*range(509,514))]
    sequences += [(492,493),(509,493),(493,509),(509,510),(510,509),
                  (1200,1270,1272,492,493,509)]
    for sequence in sequences:
        c,ch=prepared();identity=ch['object_id']
        row=dict(sequence=sequence,before=state(c),attached=[],removed=[])
        result['effects'].append(row)
        for ability in sequence:
            c.dispatch(identity,[effect_event(identity,0x1c,ability)])
            row['attached'].append(state(c))
        wire=c.write_actor();fresh,_=prepared(ch,wire)
        row['reloaded']=state(fresh);row['full_hex']=wire.hex()
        assert fresh.write_actor()==wire and state(fresh)==state(c), row
        for ability in sequence:
            c.dispatch(identity,[effect_event(identity,0x1d,ability)])
            row['removed'].append(state(c))
        assert state(c)==row['before'],row
    result['typhoid_medicine']={}
    food_cure_probe(result['typhoid_medicine'],175,493)
    result['antidote']={}
    food_cure_probe(result['antidote'],192,509)


def wolf_probe():
    """Original Soul Wolf input, modifiers, coexistence and fresh actor reload."""
    wolf=1272
    c,ch=prepared(); identity=ch['object_id']; p=c.actor
    def snap(codec):
        return dict(codec.numeric_state(),strength=codec.call(0x4831a0,codec.actor))
    before=snap(c)
    c.dispatch(identity,[effect_event(identity,0x1c,wolf)])
    active=snap(c)
    assert active['strength']==before['strength']+10
    assert active['dex']==before['dex']
    wolf_wire=c.write_actor()
    assert wolf_wire[309:321]==struct.pack('<III',1,wolf,0)
    fresh,_=prepared(ch,wolf_wire)
    assert fresh.write_actor()==wolf_wire and snap(fresh)['strength']==active['strength']
    c.dispatch(identity,[effect_event(identity,0x1c)])
    both=snap(c)
    assert both['strength']==active['strength'] and both['dex']==before['dex']+5
    assert both['effect_count']==2
    both_wire=c.write_actor()
    restored,_=prepared(ch,both_wire)
    assert restored.write_actor()==both_wire
    assert (snap(restored)['strength'],snap(restored)['dex'])==(both['strength'],both['dex'])
    c.dispatch(identity,[effect_event(identity,0x1d,wolf)])
    cat=snap(c)
    assert cat['strength']==before['strength'] and cat['dex']==both['dex']
    c.dispatch(identity,[effect_event(identity,0x1d)])
    assert snap(c)['strength']==before['strength'] and snap(c)['dex']==before['dex']
    # Native K selection, action queue, requirement checks and online sender.
    c.put(OBJ+0xc000+0x1190,OBJ+0xd800);c.put(OBJ+0xd800,0)
    c.put(0x1300000+wolf*336+12,OBJ+0xef0c)
    c.capture_transport()
    for addr,cleanup,value in ((0x48d950,0,1),(0x475150,12,0)):
        c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup,v=value:c.ret(n,v),begin=addr,end=addr)
    c.put(p+0x4620+14*4,21)
    c.put(p+0x4500,51)
    c.call(0x4a1760,p,[wolf])
    actions=[w for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
    assert len(actions)==1
    parsed=parse_action(actions[0])
    assert (parsed['kind'],parsed['args'],parsed['path'])==(4,[(7,wolf)],[])
    assert c.get(p+0x4500)==51
    return {'ability':wolf,'before':before,'active':active,'coexistence':both,
            'cat_after_wolf_removal':cat,'fresh_reload_equal':True,
            'both_reload_equal':True,'wolf_wire':wolf_wire.hex(),
            'both_wire':both_wire.hex(),'request':actions[0].hex(),
            'request_args':parsed['args'],'mp_after_request':51,
            'scope':'Isolated original x86. UI cooldown/animation assets and socket capture are boundaries; no game GUI.'}

def population_probe():
    character=NativeProtocolTests().character()
    original=serialize_player(character)
    c=SkillCodec();c.construct()
    states={"constructed":c.state()}
    c.read_into(original);states["read"]=c.numeric_state()
    c.local_owner(character["object_id"])
    c.call(0x43de40,0x58cc88,[c.actor]);states["attached_empty"]=c.numeric_state()
    assert c.write_actor()==original
    c.dispatch(character["object_id"],[effect_event(character["object_id"],0x1c)])
    active=c.write_actor()
    assert len(original)==504 and len(active)==512
    assert active[309:321]==struct.pack("<III",1,ABILITY,0)
    fresh=SkillCodec();fresh.construct();fresh.read_into(active)
    states["fresh_active_before_attach"]=fresh.numeric_state()
    assert fresh.get(fresh.actor+0x44d8)==0
    fresh.local_owner(character["object_id"])
    fresh.call(0x43de40,0x58cc88,[fresh.actor])
    states["fresh_active_after_attach"]=fresh.numeric_state()
    assert states["fresh_active_after_attach"]["dex"]==21
    assert fresh.write_actor()==active
    # Separate unsafe reuse counterexample, never a legitimate re-entry recipe.
    fresh.read_into(active)
    states["same_actor_reread"]=fresh.numeric_state()
    assert states["same_actor_reread"]["effect_count"]==2
    return {"states":states,"empty_writer_equal":True,"active_writer_equal":True,
            "wire":{"empty_length":len(original),"active_length":len(active),
                    "empty_sha256":hashlib.sha256(original).hexdigest(),
                    "active_sha256":hashlib.sha256(active).hexdigest(),
                    "effect_offset":309,"effect_hex":active[309:321].hex()},
            "original_edges":dict(c.edges),"fresh_edges":dict(fresh.edges)}

def local_owner_probe():
    c,ch=prepared();identity=ch["object_id"]
    # Capture the inherited legacy full-entry MP100 -> maxMP51 discrepancy.
    c.dispatch(identity,[event(identity,0x19,struct.pack("<Bh",0x24,85))])
    clamp=c.numeric_state()
    assert clamp["mp"]==clamp["maximum_mp"]==51
    # A corrected first-entry MP51 has exact full-reader/writer parity.
    candidate=c.write_actor()
    fresh,_=prepared(ch,candidate)
    assert fresh.write_actor()==candidate and fresh.get(fresh.actor+0x4500)==51
    states={"initial":c.numeric_state()}
    c.dispatch(identity,[effect_event(identity,0x1c),
                         event(identity,0x19,struct.pack("<Bh",0x24,36)),
                         event(identity,0x59,struct.pack("<BI",14,110))])
    states["success_batch"]=c.numeric_state()
    assert (states["success_batch"]["dex"],states["success_batch"]["mp"],
            states["success_batch"]["soul_xp"],states["success_batch"]["soul_level"])==(21,36,110,1)
    c.dispatch(identity,[event(identity,0x59,struct.pack("<BI",14,170)),
                         event(identity,0x19,struct.pack("<Bh",0x24,36))])
    states["level_up"]=c.numeric_state()
    assert states["level_up"]["soul_level"]==2 and c.edges["local_levelup_ui_boundary"]==1
    c.dispatch(identity,[effect_event(identity,0x1d)])
    states["removed"]=c.numeric_state()
    assert (states["removed"]["effect_count"],states["removed"]["dex"])==(0,16)
    # Repeat absolute correction is safe: never replay effect add.
    c.dispatch(identity,[event(identity,0x19,struct.pack("<Bh",0x24,36))])
    assert c.get(c.actor+0x4500)==36
    c.dispatch(identity,[event(identity,0x19,struct.pack("<Bh",0x24,51))])
    assert c.get(c.actor+0x4500)==51
    return {"legacy_mp85_clamped":clamp,"corrected_entry_parity":True,
            "states":states,"edges":dict(c.edges)}

def base_points(codec):
    return list(struct.unpack("<4f",codec.uc.mem_read(codec.actor+0x4524,16)))

def cat_growth_model(points,coefficients=(1,0,4,5),dominant=3):
    # Independent bounded model of 481581 + four stat setters + 480b80.
    # Defaults retain Soul14; Medicine11 supplies its separately recovered row.
    STATS=[row["values"] for row in json.loads((ROOT/"arcane/data/knowledge-evidence.json").read_text(encoding="utf-8"))["experience_table"]]
    import bisect
    thresholds=[row[1] for row in STATS]
    points=list(points)
    levels=[bisect.bisect_right(thresholds,int(x))-1 for x in points]
    changes=[dominant] if sum(levels)>=350 else range(4)
    for index in changes:
        points[index]=min(thresholds[100],points[index]+coefficients[index])
        levels[index]=max(5,min(100,bisect.bisect_right(thresholds,int(points[index]))-1))
        if points[index]<thresholds[5]:points[index]=thresholds[5]
        reduced=set()
        while sum(levels)>350:
            other=max((i for i in range(4) if i!=index),key=lambda i:(levels[i],-i))
            levels[other]=max(0,min(100,levels[other]-1));reduced.add(other)
        for other in reduced:points[other]=thresholds[levels[other]]
    return points,levels

def mp_from_level(klass,intelligence):
    return 5 if klass==10 else intelligence*({4:4,5:5,8:1,9:1}.get(klass,3))

def growth_probe():
    STATS=[row["values"] for row in json.loads((ROOT/"arcane/data/knowledge-evidence.json").read_text(encoding="utf-8"))["experience_table"]]
    rows=[]
    for stats in ([15,16,17,18],[1,2,3,4],[99,99,99,99],[90,90,90,80],[99,99,99,52]):
        ch=NativeProtocolTests().character();ch["appearance"][:4]=stats
        c,ch=prepared(ch);before=c.numeric_state();points=base_points(c)
        initial_levels=list(stats)
        initial_points=[STATS[n][1] for n in stats]
        while sum(initial_levels)>350:
            index=max(range(4),key=lambda i:(initial_levels[i],-i))
            initial_levels[index]-=1
            initial_points[index]=STATS[initial_levels[index]][1]
        assert points==initial_points,(stats,points,initial_points)
        expected_points,expected_levels=cat_growth_model(points)
        c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,170))])
        after=c.numeric_state()
        assert base_points(c)==expected_points,(stats,base_points(c),expected_points)
        assert [c.get(c.actor+o) for o in (0x45f8,0x45fc,0x4600,0x4604)]==expected_levels
        wire=c.write_actor();fresh,_=prepared(ch,wire)
        assert fresh.write_actor()==wire and base_points(fresh)==base_points(c)
        before_duplicate=base_points(c)
        c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,170))])
        assert base_points(c)==before_duplicate
        rows.append({"starting_levels":stats,"before":before,"after":after,
                     "points_before":points,"points_after":base_points(c),
                     "model_equal":True,"initial_normalization_equal":True,"full_parity":True,"duplicate_no_growth":True})
    caps=[]
    for klass,cap in ((0,50),(6,100)):
        ch=NativeProtocolTests().character();ch["appearance"][10]=klass;c,ch=prepared(ch)
        c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,STATS[100][0]+1))])
        assert c.get(c.actor+0x4620+14*4)==cap
        assert c.get(c.actor+0x4674+14*4)==STATS[cap][0]
        caps.append({"class":klass,"cap":cap,"xp":STATS[cap][0]})
    jump,ch=prepared();sequential,_=prepared(ch)
    jump.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,STATS[5][0]))])
    for level in range(2,6):
        sequential.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,STATS[level][0]))])
    assert base_points(jump)!=base_points(sequential)
    return {"soul_growth_coefficients":[1,0,4,5],"rows":rows,"caps":caps,
            "absolute_jump_to5_points":base_points(jump),
            "sequential_2_to5_points":base_points(sequential),
            "growth_runs_once_per_level_increasing_event":True}

def super_start_probe(result):
    """Observe original active Finding and passive Speaking without adding ghosts."""
    from resource_catalog import read_archive,tokenize
    rows={r[0]['value']:r for r in tokenize(read_archive((ROOT/'runtime/Arcane.res').read_bytes())['property.inc']['raw']) if r}
    evidence=json.loads((ROOT/'arcane/data/knowledge-evidence.json').read_text(encoding='utf-8'))
    table=[row['values'] for row in evidence['experience_table']]
    result['property']=[]
    for symbol in ('II_SUPER_SOUL_FINDING','II_SUPER_SOUL_SPEAKING','II_ATSHU_SPELL_PERCEIVEGHOST'):
        r=rows[symbol]
        result['property'].append(dict(symbol=symbol,line=r[0]['line'],
            fields={str(i):r[i]['value'] for i in (31,32,34,40,41,43,44,53,57,59,75,78)}))
    result['selection']=[]
    for ability,level in ((1330,1),(1330,11),(1331,10),(1331,11),(1331,21)):
        ch=NativeProtocolTests().character()
        ch['knowledge_xp']=[table[1][0]]*21
        ch['knowledge_xp'][17]=table[level][0]
        ch['mp']=0
        c,ch=selection_fixture(ch,ability,recovery_notice=True);p=c.actor
        before=dict(mp=c.get(p+0x4500),xp=c.get(p+0x4674+17*4),
                    level=c.get(p+0x4620+17*4),selected=c.get(0x5562c4))
        c.call(0x4a1760,p,[ability])
        actions=[w for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
        row=dict(ability=ability,level=level,before=before,
            packets=[w.hex() for w in c.outbound],
            actions=[{k:v for k,v in parse_action(w).items() if k in ('kind','args','path','x','y','z')} for w in actions],
            after=dict(mp=c.get(p+0x4500),xp=c.get(p+0x4674+17*4),selected=c.get(0x5562c4)))
        result['selection'].append(row)
        assert row['after']['mp']==before['mp'] and row['after']['xp']==before['xp'],row
        assert len(actions)==int(ability==1330 and level>=1),row
    result['boundaries']=[
        'Finding requests active action; no original server source or visibility response is inferred.',
        'Speaking WUI_NONE is passive, not a separate target-selection spell.',
        'Current local restoration has no online player spirits or astral-projection lifecycle.',
        'No invented ghost spawn, dialogue or XP farm is called original restoration.']


def meditation_probe(result):
    """Original immediate K request and live/full recovery-effect behavior."""
    from resource_catalog import read_archive,tokenize
    rows={r[0]['value']:r for r in tokenize(read_archive((ROOT/'runtime/Arcane.res').read_bytes())['property.inc']['raw']) if r}
    r=rows['II_SUPER_MEDITATION']
    result['property']=dict(symbol=r[0]['value'],line=r[0]['line'],
        fields={str(i):r[i]['value'] for i in (31,32,34,40,41,43,44,53,57,59,75,78)})
    evidence=json.loads((ROOT/'arcane/data/knowledge-evidence.json').read_text(encoding='utf-8'))
    table=[row['values'] for row in evidence['experience_table']]
    result['input_cases']=[]
    for level,active in ((20,False),(21,False),(50,False),(21,True)):
        ch=NativeProtocolTests().character();ch['knowledge_xp']=[table[1][0]]*21
        ch['knowledge_xp'][17]=table[level][0];ch['mp']=0;ch['hp']=40
        c,ch=selection_fixture(ch,1332,recovery_notice=True);p=c.actor
        if active:c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,1332)])
        before=dict(mp=c.get(p+0x4500),xp=c.get(p+0x4674+17*4),level=c.get(p+0x4620+17*4))
        row=dict(level=level,already_active=active,before=before);result['input_cases'].append(row)
        c.call(0x4a1760,p,[1332])
        actions=[w for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
        row.update(packets=[w.hex() for w in c.outbound],
            actions=[{k:v for k,v in parse_action(w).items() if k in ('kind','args','path','x','y','z')} for w in actions],selected=c.get(0x5562c4),
            after=dict(mp=c.get(p+0x4500),xp=c.get(p+0x4674+17*4)))
        assert row['after']=={k:before[k] for k in ('mp','xp')}
        if not active:assert len(actions)==int(level>=21),row
    result['effects']=[]
    for race in range(11):
        for traits in ((0,0),(1,2),(8,1)):
            ch=NativeProtocolTests().character();ch['appearance'][10]=race
            ch['appearance'][8:10]=traits;ch['hp']=1;ch['mp']=0
            c,ch=prepared(ch,recovery_notice=True);p=c.actor
            def snap(codec):
                q=codec.actor
                return dict(hp=codec.call(0x482b30,q),mp=codec.call(0x482bd0,q),pp=codec.call(0x482ca0,q))
            before=snap(c);c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,1332)])
            effect=c.call(0x47cd20,c.get(p+0x49d0),[1332])
            row=dict(race=race,traits=traits,before=before,active=snap(c),
                record=bytes(c.uc.mem_read(effect,24)).hex())
            result['effects'].append(row)
            wire=c.write_actor();fresh,_=prepared(ch,wire,recovery_notice=True)
            row['reloaded']=snap(fresh);assert fresh.write_actor()==wire
            hp_bonus=5 if 1 in traits else 0
            mp_bonus=5 if 2 in traits or 8 in traits else 0
            expected=dict(hp=(12 if race==7 else 8)+hp_bonus,
                mp=(9 if race==7 else 4)+mp_bonus,pp=4)
            assert row['active']==expected
            assert row['reloaded']==dict(hp=8+hp_bonus,mp=4+mp_bonus,pp=4)
            fresh.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,1332)])
            row['duplicate_after_reload']=snap(fresh)
            assert row['duplicate_after_reload']==row['reloaded']
            fresh.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1d,1332),
                effect_event(ch['object_id'],0x1c,1332)])
            row['rebound']=snap(fresh);assert row['rebound']==row['active']
            c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1d,1332)])
            row['removed']=snap(c);assert row['removed']==before
    result['scope']='Original request/getter/serialization only; duration and action cancellation are not inferred.'

def recovery_probe(result):
    """Original recovery getters and traits; server tick interval stays unknown."""
    result["getter"]="0x482bd0"
    result["hp_getter"]="0x482b30"
    result["scope"]="Numeric getter only; no server recovery cadence or actual GUI"
    result["rows"]=[]
    for race in (0,2,4,5,8,9,10):
        for intelligence in (1,5,6,11,12,17,98,99):
            ch=NativeProtocolTests().character()
            ch["appearance"][10]=race;ch["appearance"][2]=intelligence;ch["mp"]=0
            c,ch=prepared(ch);p=c.actor
            maximum_hp=c.call(0x4829d0,p)
            actual_int=c.call(0x483280,p)
            assert actual_int==intelligence
            for first,second in ((0,0),(2,0),(0,2),(2,2),(8,0),(0,8),(8,2)):
                c.put(p+0x4548,first,1);c.put(p+0x4549,second,1)
                for hp in sorted({0,maximum_hp//5-1,maximum_hp//5,maximum_hp//4,maximum_hp}):
                    c.put(p+0x66,hp,2)
                    before=c.get(p+0x4500)
                    recovery=c.call(0x482bd0,p)
                    bonus=2 in (first,second) or (8 in (first,second) and maximum_hp//(hp+1)>4)
                    expected=intelligence//6+1+(5 if bonus else 0)
                    row=dict(race=race,intelligence=intelligence,traits=[first,second],
                        hp=hp,maximum_hp=maximum_hp,recovery=recovery,expected=expected)
                    result["rows"].append(row)
                    assert recovery==expected,row
                    assert c.get(p+0x4500)==before
            wire=c.write_actor();fresh,_=prepared(ch,wire,recovery_notice=True)
            assert fresh.write_actor()==wire
            assert fresh.call(0x482bd0,fresh.actor)==c.call(0x482bd0,p)
    result["effects"]=[]
    for abilities in ((1042,),(1332,),(1009,),(1332,1009)):
        c,ch=prepared(recovery_notice=True);p=c.actor
        c.put(p+0x4548,0,1);c.put(p+0x4549,0,1)
        def state():
            value=c.call(0x483280,p)
            return dict(intelligence=value if value<0x80000000 else value-0x100000000,
                hp_recovery=c.call(0x482b30,p),mp_recovery=c.call(0x482bd0,p),
                mp=c.get(p+0x4500),hp=int.from_bytes(c.uc.mem_read(p+0x66,2),"little"))
        row=dict(abilities=abilities,before=state(),attached=[],records=[])
        result["effects"].append(row)
        for ability in abilities:
            c.dispatch(ch["object_id"],[effect_event(ch["object_id"],0x1c,ability)])
            row["attached"].append(state())
            effect=c.call(0x47cd20,c.get(p+0x49d0),[ability])
            row["records"].append(dict(ability=ability,bytes=bytes(c.uc.mem_read(effect,24)).hex() if effect else None))
        wire=c.write_actor();fresh,_=prepared(ch,wire,recovery_notice=True)
        row["fresh_mp_recovery"]=fresh.call(0x482bd0,fresh.actor)
        assert row["fresh_mp_recovery"]==state()["mp_recovery"]
        for ability in abilities:c.dispatch(ch["object_id"],[effect_event(ch["object_id"],0x1d,ability)])
        row["removed"]=state();assert row["removed"]==row["before"],row
    result["thresholds_passed"]=len(result["rows"])


def resources_probe(result):
    """HP/PP getters, current-stat effects and food-state independence."""
    result.update(scope="Original getters only; server cadence and recovery eligibility unknown",
                  hp_getter="0x482b30",pp_getter="0x482ca0",hp=[],pp=[],effects=[])
    for race in (0,2,4,5,8,9,10):
        for stamina in (1,4,5,9,10,18,98,99):
            ch=NativeProtocolTests().character();ch["appearance"][10]=race
            ch["appearance"][3]=stamina;ch["mp"]=0
            c,ch=prepared(ch);p=c.actor;c.put(p+0x44fc,0)
            actual=c.call(0x4832f0,p);assert actual==stamina
            for traits in ((0,0),(1,0),(0,1),(1,1),(1,2),(2,1)):
                c.put(p+0x4548,traits[0],1);c.put(p+0x4549,traits[1],1)
                value=c.call(0x482b30,p);expected=stamina//5+1+(5 if 1 in traits else 0)
                row=dict(race=race,stamina=stamina,traits=traits,value=value,expected=expected)
                result["hp"].append(row);assert value==expected,row
            wire=c.write_actor();fresh,_=prepared(ch,wire)
            assert fresh.write_actor()==wire
            assert fresh.call(0x482b30,fresh.actor)==c.call(0x482b30,p)
    for first in (1,19,20,21,39,40,98,99):
        for second in (1,6,7,12,13,19,20,99):
            ch=NativeProtocolTests().character();ch["appearance"][:2]=[first,second]
            c,ch=prepared(ch);p=c.actor;c.put(p+0x44fc,0)
            strength=c.call(0x4831a0,p);dexterity=c.call(0x483210,p)
            maximum=c.call(0x482b00,p);value=c.call(0x482ca0,p)
            expected=(strength+3*dexterity)//20+1
            row=dict(appearance=[first,second],strength=strength,dexterity=dexterity,
                maximum=maximum,value=value,expected=expected)
            result["pp"].append(row);assert maximum==strength+3*dexterity
            assert value==expected,row;assert c.get(p+0x44fc)==0
            wire=c.write_actor();fresh,_=prepared(ch,wire)
            assert fresh.write_actor()==wire
            assert fresh.call(0x482ca0,fresh.actor)==value
    for abilities in ((1270,),(1272,),(1270,1272),(492,),(493,),(509,),
                      (492,1270,1272),(1041,),(1042,),(1043,),(1332,),(1009,),(1332,1009)):
        c,ch=prepared(recovery_notice=True);p=c.actor;c.put(p+0x44fc,0)
        def state():
            return dict(strength=c.call(0x4831a0,p),dexterity=c.call(0x483210,p),
                intelligence=c.call(0x483280,p),stamina=c.call(0x4832f0,p),
                hp_recovery=c.call(0x482b30,p),mp_recovery=c.call(0x482bd0,p),
                pp_recovery=c.call(0x482ca0,p),max_pp=c.call(0x482b00,p),
                hp=int.from_bytes(c.uc.mem_read(p+0x66,2),"little"),
                mp=c.get(p+0x4500),pp=c.get(p+0x44fc))
        row=dict(abilities=abilities,before=state(),attached=[])
        result["effects"].append(row)
        for ability in abilities:
            c.dispatch(ch["object_id"],[effect_event(ch["object_id"],0x1c,ability)])
            row["attached"].append(state())
        wire=c.write_actor();fresh,_=prepared(ch,wire,recovery_notice=True)
        row["fresh"]=[fresh.call(a,fresh.actor) for a in (0x482b30,0x482bd0,0x482ca0)]
        expected=row["attached"][-1]
        assert row["fresh"]==[expected[k] for k in ("hp_recovery","mp_recovery","pp_recovery")]
        for ability in reversed(abilities):
            c.dispatch(ch["object_id"],[effect_event(ch["object_id"],0x1d,ability)])
        row["removed"]=state();assert row["removed"]==row["before"],row
    result["counts"]=dict(hp=len(result["hp"]),pp=len(result["pp"]),effects=len(result["effects"]))

def maximum_mp_probe():
    rows=[]
    # All distinct switch outcomes, default boundaries and creation INT edges.
    cases=[(0,1),(0,4),(0,5),(0,17),(0,99),(4,17),(5,99),
           (6,17),(7,17),(8,17),(9,17),(10,99),(11,17),(255,17)]
    for klass,intelligence in cases:
        ch=NativeProtocolTests().character()
        ch["appearance"][10]=klass;ch["appearance"][2]=intelligence
        c,ch=prepared(ch)
        actual=c.numeric_state()
        expected=5 if klass==10 else intelligence*({4:4,5:5,8:1,9:1}.get(klass,3))
        assert actual["intelligence"]==intelligence and actual["maximum_mp"]==expected
        for requested in (0,max(0,expected-1),expected,expected+1):
            c.dispatch(ch["object_id"],[event(ch["object_id"],0x19,struct.pack("<Bh",0x24,requested))])
            assert c.get(c.actor+0x4500)==min(expected,requested)
        for xp in (100,169,170):
            c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",14,xp))])
            assert c.call(0x482a70,c.actor)==mp_from_level(klass,c.call(0x483280,c.actor))
        rows.append({"class":klass,"intelligence":intelligence,"maximum_mp":expected,
                     "xp_cases":[100,169,170],"absolute_mp_boundary_checks":4,"maximum_mp_after_level2":c.call(0x482a70,c.actor)})
    return rows

def k_probe():
    c,ch=prepared();p=c.actor;identity=ch["object_id"]
    c.put(p+0x4500,c.call(0x482a70,p))
    c.put(OBJ+0xc000+0x1190,OBJ+0xd800);c.put(OBJ+0xd800,0)
    # Replace one captured optional resource CString pointer with a valid empty string.
    c.put(0x1300000+ABILITY*336+12,OBJ+0xef0c)
    c.capture_transport()
    # UI timeout and animation asset selection are explicit boundaries. The action
    # queue, requirement, serializer and send path themselves run unchanged.
    for addr,cleanup,value in ((0x48d950,0,1),(0x475150,12,0)):
        c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup,v=value:c.ret(n,v),begin=addr,end=addr)
    before=c.get(p+0x4500)
    c.call(0x4a1760,p,[ABILITY])
    actions=[w for w in c.outbound if w[:4]==struct.pack("<I",0x231)]
    assert len(actions)==1
    expected=bytes.fromhex("310200007010700e0019044f010759f604190019")
    assert actions[0]==expected
    parsed=parse_action(actions[0])
    assert (parsed["kind"],parsed["args"],parsed["path"])==(4,[(7,ABILITY)],[])
    assert c.get(p+0x4500)==before and c.edges["0x47e770"]==0
    # In the online flag used by the real send branch, animation execution's
    # numeric candidate 47e290 returns before reaching the debit helper.
    c.call(0x47e290,p)
    assert c.get(p+0x4500)==before and c.edges["0x47e770"]==0
    c.dispatch(identity,[effect_event(identity,0x1c),
                         event(identity,0x19,struct.pack("<Bh",0x24,before-15)),
                         event(identity,0x59,struct.pack("<BI",14,110))])
    assert c.get(p+0x4500)==before-15
    return {"online_flag":c.get(0x58cca8),"outbound":[w.hex() for w in c.outbound],
            "parsed_action":{k:parsed[k] for k in ("kind","args","path")},"mp_before":before,"mp_after_request":before,
            "mp_after_server_success":c.get(p+0x4500),"edges":dict(c.edges),
            "limits":["No animation renderer or native key/mouse GUI is exercised.",
                      "47e770 conditional half-cost is a separate direct/offline branch, not an observed online optimistic debit."]}

def held_expiry_probe():
    ch=NativeProtocolTests().character();oid=2000255
    ch["items"]=[dict(definition_id=113,color=0,quantity=1,wire_id=oid,slot=17,container=1),
                 dict(definition_id=803,color=0,quantity=1,wire_id=map_item_id(ch),slot=0,container=0)]
    c,ch=prepared(ch);p=c.actor;identity=ch["object_id"]
    eq=c.get(p+0x41b0);item=c.get(eq+17*4);bag=c.get(p+0x40c8);ui=OBJ+0xc000
    for address in (item,c.get(bag)):
        c.call(0x4c2b00,0x58dd1c,[address])
    for address,cleanup in ((0x430df0,8),(0x4030c0,4),(0x46f800,0),
                            (0x449fb0,4),(0x41a7f0,0),(0x489e60,8)):
        c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=address,end=address)
    def snap():
        return {"dex":c.call(0x483210,p),"defense":c.call(0x481c70,p),
                "cached_defense":c.get(p+0x48d8),"effect_count":c.state()["effect_count"],
                "held":c.uc.mem_read(item+0x46,1)[0],"slot_pointer":hex(c.get(eq+17*4)),
                "cursors":[hex(c.get(ui+x)) for x in (0x12e8,0x12f0,0x1800)]}
    states={}
    c.dispatch(identity,[effect_event(identity,0x1c)]);states["active"]=snap()
    c.put(ui+0x1800,item)
    c.dispatch(identity,[event(identity,0x20,struct.pack("<IIIII",oid,oid,113,1,identity))])
    states["held"]=snap()
    c.dispatch(identity,[effect_event(identity,0x1d)]);states["expired_held"]=snap()
    c.dispatch(identity,[event(identity,0x39,struct.pack("<II",oid,1)),
                         event(identity,0x20,struct.pack("<IIIII",UNASSIGNED_ID,UNASSIGNED_ID,113,1,identity)),
                         event(identity,0x0e,struct.pack("<IIBBBB",oid,UNASSIGNED_ID,0,1,17,3))])
    states["cancelled"]=snap()
    assert [states[s]["dex"] for s in states]==[21,21,16,16]
    assert [states[s]["defense"] for s in states]==[9,0,0,9]
    assert [states[s]["held"] for s in states]==[0,4,4,0]
    assert states["cancelled"]["cursors"]==["0x0"]*3
    assert all(states[s]["slot_pointer"]==hex(item) for s in states)
    assert c.edges["0x429420"]>0
    return {"states":states,"edges":dict(c.edges),"cancel_429420_executed":True}


def return_orbs_probe(result, higher_potions=False):
    """Original return-item stock, bag input and inventory wire lifecycle."""
    sys.path[:0]=[str(ROOT/'inspection/movement-arrival-research'),
                 str(ROOT/'inspection/dagger-sword-research'),
                 str(ROOT/'inspection/shop-protocol-research')]
    from probe_native_raster import RasterProbe
    from probe_dagger_attack import install_path_imports
    from shop_refresh_probe import prepare, apply_stock, stock_wire, confirm, STOCK_ID, EVENT, NPC
    from shop_coin_probe import render_numbers, sender_boundary
    from resource_catalog import read_archive, tokenize
    archive=read_archive((ROOT/'runtime/Arcane.res').read_bytes())
    rows={r[0]['value']:r for r in tokenize(archive['property.inc']['raw']) if r}
    result['cases']=[]
    if higher_potions:
        import re
        header=archive['definearcane.h']['raw'].decode('cp949')
        symbols={int(value):symbol for symbol,value in re.findall(r'#define\s+(II_POT_\w+)\s+(\d+)',header)}
        specs=[(194,50),(196,60),(197,95),(199,110),(200,100),(202,130),(203,170),(205,180)]
        selected=[(definition,symbols[definition],price) for definition,price in specs]
    else:
        selected=[(473,'II_ORE_GLASSBEADS1',300),(482,'II_ORE_GLASSBEADS2',300),
                  (485,'II_ORE_GLASSBEADS5',300),(486,'II_ORE_GLASSBEADS6',300)]
    for definition,symbol,price in selected:
        row=dict(definition=definition,property=[t['value'] for t in rows[symbol]])
        c,ui,_,_,_=prepare(capture_buy_request=False)
        boundary=sender_boundary(c)
        stock=apply_stock(c,stock_wire(STOCK_ID,definition,5,0),EVENT)
        row['raw_price']=c.call(0x4703e0,stock)
        c.put(ui+0x112c,0);c.put(ui+0x1130,STOCK_ID)
        row['prices']=[]
        for quantity in (1,3,5):
            c.put(ui+0x1128,quantity)
            shown=render_numbers(c,ui,0x42fdd4,0x42ff3a)
            prices=[v[3] for v in shown if v[0]=='0x42a110' and v[1] in (0x104,0x103)]
            assert prices==[price*quantity]*2,shown
            row['prices'].append(prices[0])
        confirm(c,ui)
        assert boundary['sent']==[struct.pack('<IB6I',0x221,0,STOCK_ID,0,definition,5,c.get(NPC+0x48),0)]
        row['purchase']=boundary['sent'][0].hex()
        assert row['raw_price']==price*10
        if not higher_potions:
            terrain=RasterProbe();terrain.prepare(row['property'][75].upper())
            x,y=int(row['property'][5]),int(row['property'][6])
            row['arrival_terrain']={str(h):terrain.rectangle(x,y,h) for h in (8,16,32)}
            assert row['arrival_terrain']['8']==0,row['arrival_terrain']
        row['inventory']=[]
        for destination in (0,2):
            ch=NativeProtocolTests().character();ch['items']=[]
            c,ch=prepared(ch);p=c.actor;owner=ch['object_id'];ui=OBJ+0xc000;oid=100000000+definition
            raster=RasterProbe(c);raster.prepare();install_path_imports(c);field=raster.raster-0x26c
            for off,value in ((0x198,8160),(0x19c,8160),(0x1a8,64),(0x368,0x1b00000),
                              (0x200,0x1b10000),(0x204,7),(0x208,7)):
                c.put(field+off,value)
            c.put(p+0x34,field);c.put(0x58cce4,field)
            c.put(0x1b00000+((ch['y']>>7)*64+(ch['x']>>7))*4,p)
            c.put(0x583d14,OBJ+0xe800);c.put(OBJ+0xe818,1)
            c.put(0x1300000+definition*336+12,OBJ+0xef0c)
            for addr,cleanup in ((0x430df0,8),(0x4030c0,4),(0x46f800,0),(0x449fb0,4),
                                 (0x41a7f0,0),(0x489e60,8),(0x468ad0,0)):
                c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),begin=addr,end=addr)
            c.dispatch(owner,[event(owner,0x21,struct.pack('<6I',UNASSIGNED_ID,oid,definition,2,owner,0))])
            bag=c.get(p+0x40c8);item=c.get(bag);word=lambda a:int.from_bytes(c.uc.mem_read(a,2),'little')
            assert item and c.get(item+0x48)==oid and word(item+0x22)==definition
            before=bytes(c.uc.mem_read(item,0xa4));c.capture_transport()
            c.call(0x42e5b0,ui,[312,463,0,0x195,12])
            actions=[parse_action(w) for w in c.outbound if w[:4]==struct.pack('<I',0x231)]
            for a in actions:a.pop('body',None)
            assert len(actions)==1 and actions[0]['kind']==4 and actions[0]['args']==[(5,oid)],actions
            assert bytes(c.uc.mem_read(item,0xa4))==before
            if destination==2:
                c.dispatch(owner,[event(owner,0x20,struct.pack('<5I',oid,oid,definition,2,owner)),
                    event(owner,0x0e,struct.pack('<IIBBBB',oid,UNASSIGNED_ID,0,2,20,1))])
            c.trace.clear();full=c.write_actor();writer_trace=list(c.trace);d,_=prepared(ch,full)
            assert d.write_actor()==full
            array=bag if destination==0 else c.get(p+0x4298);slot=0 if destination==0 else 20
            assert c.get(array+slot*4)==item
            cancel=event(owner,0x20,struct.pack('<5I',UNASSIGNED_ID,UNASSIGNED_ID,definition,2,owner))
            c.dispatch(owner,[cancel,event(owner,0x39,struct.pack('<II',oid,1))])
            assert word(item+0x9c)==1
            for off in (0x12e8,0x12f0,0x1800):c.put(ui+off,item)
            c.dispatch(owner,[cancel,event(owner,0x22,struct.pack('<I',oid))])
            assert c.get(array+slot*4)==0 and c.call(0x4cca00,0x58cd28,[oid])==0
            assert [c.get(ui+off) for off in (0x12e8,0x12f0,0x1800)]==[0,0,0]
            row['inventory'].append(dict(container=destination,actions=actions,full_hex=full.hex(),
                                         roundtrip=True,count_then_remove=True,item_writer_trace=[t for t in writer_trace if 315<=t.get('wire',0)<=336]))
        result['cases'].append(row)
    result['boundaries']='Original stock price, purchase, bag right-click and move/count/remove/full reload; no real GUI, saves, or original server destination/consumption policy.'

def higher_potions_probe(result):
    return_orbs_probe(result, higher_potions=True)


def hotkeys_probe(result):
    """Original hover/key assignment and command dispatch; isolated config I/O."""
    from unicorn.x86_const import UC_X86_REG_EBX
    def fixture():
        c,ch=selection_fixture(NativeProtocolTests().character(),1270)
        c.put(0x1300000+1020*336+12,OBJ+0xef0c)
        handler=c.allocate(0x8000); manager=c.allocate(0x120)
        window=c.allocate(0x600); button=c.allocate(0x100)
        mouse=c.allocate(0x500); windows=c.allocate(4)
        ui=OBJ+0xc000
        for off in (0x1180,0x11a8,0x1190):c.put(ui+off,OBJ+0xd800)
        c.put(OBJ+0xd800,0);c.put(0x5834b4,0)
        c.put(0x58ccc4,handler);c.put(0x5847fc,manager);c.put(0x583d14,mouse)
        c.put(window+0x28,201);c.put(window+0x4a8,14)
        c.put(window+0x4ac,button);c.put(window+0x430,1270)
        c.put(windows,window);c.put(0x5833cc,windows);c.put(0x5833d0,1)
        c.put(button+0xb8,1)
        # Original defaults, restricted to hotkey directives: no account data.
        defaults=[]
        for line in (ROOT/"inspection/extracted/Program_Executable_Files/Arcane.cfg").read_text(encoding="cp949").splitlines():
            if line.strip().startswith("hotkey "):
                command,shift,ctrl,key=map(int,line.split()[1:])
                defaults.append([command,shift,ctrl,key])
                c.uc.mem_write(handler+0x120+16*command,struct.pack("<4I",0,shift,ctrl,key))
        rows=[];saves=[];modifiers=set()
        def boundary(uc,pc,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP)
            if pc==0x50d740:
                c.ret(4,0x8000 if c.get(sp+4) in modifiers else 0)
            elif pc==0x4c1ccb: # Registration complete; skip notice formatting/redraw.
                uc.reg_write(UC_X86_REG_EBX,1);uc.reg_write(UC_X86_REG_EIP,0x4c1dbd)
            elif pc==0x4c1d36: # Conflict result already decided; skip notice.
                uc.reg_write(UC_X86_REG_EIP,0x4c1d71)
            elif pc==0x4d7998: # fopen; no host filesystem access.
                rows.clear();c.ret(0,1)
            elif pc==0x4c0b34: # Skip other settings, retain exact native hotkey loop.
                uc.reg_write(UC_X86_REG_EIP,0x4c0c8a)
            elif pc==0x4d83eb: # fprintf; original format and all four native arguments.
                assert c.get(sp+8)==0x55b33c
                row=[c.get(sp+i) for i in (12,16,20,24)]
                rows.append(row);c.ret(0,len(("hotkey %d %d %d %d" % tuple(row)).encode()))
            elif pc==0x4c0cbc: # Skip account/name settings after the hotkey loop.
                uc.reg_write(UC_X86_REG_EIP,0x4c0dcc)
            elif pc==0x4d78ea:
                saves.append([r[:] for r in rows]);c.ret(0,0)
            elif pc in (0x4eed58,):c.ret(0)
            elif pc in (0x4030c0,0x430e60):c.ret(4)
        c.put(0x50e620,0x50d740)
        for pc in (0x50d740,0x4c1ccb,0x4c1d36,0x4d7998,0x4c0b34,
                   0x4d83eb,0x4c0cbc,0x4d78ea,0x4eed58,0x4030c0,0x430e60):
            c.uc.hook_add(UC_HOOK_CODE,boundary,begin=pc,end=pc)
        def press(key,hover=1270,shift=False,ctrl=False):
            modifiers.clear()
            if shift:modifiers.add(16)
            if ctrl:modifiers.add(17)
            c.put(button+0xb8,1 if hover is not None else 0)
            if hover is not None:c.put(window+0x430,hover)
            # WM_KEYUP clears edge latches; same state before each fresh press.
            for i in range(2000):c.put(handler+0x120+16*i,0)
            c.call(0x4c1990,handler,[key,1,0],instruction_limit=400000)
        def binding(ability):
            return list(struct.unpack("<4I",c.uc.mem_read(handler+0x120+ability*16,16)))
        return c,ch,handler,press,binding,saves,defaults
    c,ch,handler,press,binding,saves,defaults=fixture()
    result["defaults"]=defaults
    result["cases"]=[]
    def note(label):
        result["cases"].append(dict(label=label,soul=binding(1270),other=binding(1020),
            saved=[r[:] for r in saves[-1]] if saves else [],
            actions=[{k:parse_action(w)[k] for k in ("kind","args","path")} for w in c.outbound if w[:4]==struct.pack("<I",0x231)]))
    press(81);assert binding(1270)[1:]==[0,0,81];assert not c.outbound
    assert [1270,0,0,81] in saves[-1];note("hover-Q-registers-without-casting")
    press(81,hover=None)
    actions=[parse_action(w) for w in c.outbound if w[:4]==struct.pack("<I",0x231)]
    assert len(actions)==1 and actions[0]["args"]==[(7,1270)]
    note("Q-selects-original-online-soul-action")
    # Reserved item keys must retain their command rather than overwrite it.
    before=len(saves);press(49)
    assert binding(1270)[1:]==[0,0,81] and len(saves)==before
    assert binding(1)[1:]==[0,0,49];note("reserved-1-keeps-item-slot")
    # Another ability can take the custom key; old binding is removed.
    press(81,hover=1020)
    assert binding(1270)==[0,0,0,0] and binding(1020)[1:]==[0,0,81]
    note("custom-key-reassignment")
    press(87,hover=1020,shift=True,ctrl=True)
    assert binding(1020)[1:]==[1,1,87]
    assert [1020,1,1,87] in saves[-1];note("shift-ctrl-W-persisted")
    # Cold native codec reloads only saved hotkey directives. Numeric token
    # delivery is the parser boundary; the original four assignments execute.
    d,dh,dhandler,dpress,dbinding,dsaves,_=fixture()
    values=[]
    def reader_boundary(uc,pc,size,unused):
        if pc==0x430840:d.ret(0,values.pop(0))
        elif pc==0x4c0ac3:d.ret(0,1)
    for pc in (0x430840,0x4c0ac3):
        d.uc.hook_add(UC_HOOK_CODE,reader_boundary,begin=pc,end=pc)
    for row in saves[-1]:
        values[:]=row
        d.uc.reg_write(UC_X86_REG_EBX,dhandler)
        d.call(0x4c0a81,dhandler)
        assert not values
    assert dbinding(1020)[1:]==[1,1,87]
    # Reloaded ability has requirement1; native selection creates the same
    # targeted/non-targeted action contract as the existing K path.
    dpress(87,hover=None,shift=True,ctrl=True)
    reloaded=[parse_action(w) for w in d.outbound if w[:4]==struct.pack("<I",0x231)]
    assert len(reloaded)==1 and reloaded[0]["args"]==[(7,1020)]
    result["reloaded_action"]=[{k:a[k] for k in ("kind","args","path")} for a in reloaded]
    result["saved_lines"]=["hotkey %d %d %d %d" % tuple(row) for row in saves[-1]]
    result["boundaries"]=[
        "Native WM_KEYDOWN, hover-window lookup, conflict/reassignment, command and action serialization execute.",
        "Hover bit/window entries and GetAsyncKeyState are injected; no physical keyboard, mouse or GUI.",
        "Registration notices, redraw, generic MFC fallthrough and other config sections are skipped.",
        "Original hotkey writer loop emits into memory; numeric tokens feed the original config assignment block.",
        "No actual Arcane.cfg or character save is read or written; preserved original defaults only."]

def bank_fixture(definition):
    ch=NativeProtocolTests().character();owner=ch["object_id"];oid=100000100
    ch["items"]=[dict(wire_id=map_item_id(ch),definition_id=803,quantity=1,container=0,slot=0),
                 dict(wire_id=oid,definition_id=definition,quantity=1,container=0,slot=1,color=0)]
    c,ch=prepared(ch);p=c.actor;ui=OBJ+0xc000
    flags=c.allocate(0x100)
    for i,off in enumerate(range(0x1180,0x11d0,4)):c.put(ui+off,flags+4*i)
    bank=c.allocate(42*4)
    c.put(p+0x4380,bank);c.put(p+0x4384,42)
    # Six rows of seven match the original bank's three-row scroll limit.
    # Capacity/fees are still a local policy until server evidence exists.
    bag=c.get(p+0x40c8);item=c.get(bag+4)
    c.put(p+0x4398,p)
    for address in (c.get(bag),item):
        c.call(0x4c2b00,0x58dd1c,[address])
    c.put(0x5833d0,0);c.put(0x5833e0,0);c.put(ui+0x1800,0)
    for pc,cleanup in ((0x4030c0,4),(0x4280b0,4),(0x428060,4),
                       (0x4281c0,0),(0x430df0,8),(0x46f800,0),(0x449fb0,4)):
        c.uc.hook_add(UC_HOOK_CODE,lambda *a,n=cleanup:c.ret(n),begin=pc,end=pc)
    c.uc.hook_add(UC_HOOK_CODE,lambda *a:c.ret(0),begin=0x417070,end=0x417070)
    c.capture_transport()
    return c,ch,owner,oid,p,ui,bag,bank,item

def bank_probe(result):
    """Original bank pane, whole-item movement and full actor round trip."""
    result["cases"]=[]
    for definition in (135,191,50):
        c,ch,owner,oid,p,ui,bag,bank,item=bank_fixture(definition)
        row={"definition":definition};result["cases"].append(row)
        assert c.call(0x4190d0,0,[0])==1
        assert c.get(c.get(ui+0x11c0))==1
        row["open_requests"]=[w.hex() for w in c.outbound]
        assert c.outbound==[struct.pack("<II",0x24b,c.get(p+0x45e4))]
        assert c.get(p+0x45e4)&0x200000
        # Click bag1 in the original BANK menu callback, not the generic bag.
        c.call(0x42e5b0,ui,[343,463,0,1708,27])
        row["pickup"]=c.outbound[-1].hex()
        assert c.outbound[-1]==struct.pack("<IB5I",0x23e,0,oid,oid,definition,1,owner)
        c.dispatch(owner,[event(owner,0x20,struct.pack("<5I",oid,oid,definition,1,owner))])
        assert c.get(ui+0x12e8)==item
        c.call(0x42e5b0,ui,[18,463,0,1702,27])
        row["deposit"]=c.outbound[-1].hex()
        assert c.outbound[-1]==struct.pack("<IBIIBBBB",0x232,0,oid,UNASSIGNED_ID,0,3,0,1)
        c.dispatch(owner,[event(owner,0x0e,c.outbound[-1][5:])])
        assert c.get(bag+4)==0 and c.get(bank)==item
        assert c.get(item+0x98)==p+0x4300
        full=c.write_actor();d,_=prepared(ch,full)
        assert d.write_actor()==full
        bank2=d.get(d.actor+0x4380);stored=d.get(bank2)
        assert d.get(d.actor+0x4384)==42 and d.get(stored+0x48)==oid
        row["bank_reload"]=True
        # Read actor before continuing original UI; cold reload above is separate.
        c.reading=True
        c.call(0x42e5b0,ui,[18,463,0,1702,27])
        row["withdraw_pickup"]=c.outbound[-1].hex()
        assert c.outbound[-1]==struct.pack("<IB5I",0x23e,0,oid,oid,definition,1,owner)
        c.dispatch(owner,[event(owner,0x20,struct.pack("<5I",oid,oid,definition,1,owner))])
        c.call(0x42e5b0,ui,[343,463,0,1708,27])
        row["withdraw"]=c.outbound[-1].hex()
        assert c.outbound[-1]==struct.pack("<IBIIBBBB",0x232,0,oid,UNASSIGNED_ID,0,0,0,1)
        c.dispatch(owner,[event(owner,0x0e,c.outbound[-1][5:])])
        assert c.get(bank)==0 and c.get(bag+4)==item
        row["returned_to_bag"]=True
        # Observe the actual OK callback and X scrollbar routing separately.
        count=len(c.outbound)
        c.call(0x42e5b0,ui,[582,549,0,1700,27])
        row["ok_flag_after"]=c.get(c.get(ui+0x11c0))
        row["ok_requests"]=[w.hex() for w in c.outbound[count:]]
        c.call(0x42e880,ui,[27,2])
        row["x_flag_after"]=c.get(c.get(ui+0x11c0))
        row["full_hex"]=full.hex()
    result["boundaries"]=[
        "Native DoBank opens BANK27 and emits24b actor flag0x200000; menu script lifecycle is separate.",
        "Original pane callback/23e pickup/232 movement/0e receiver/full writer-reader execute.",
        "Capacity42 matches the native viewport/scroll bound; original server capacity/fees/permission policy not established.",
        "Flags and coordinates are fixture input; graphics/layout, parser argument evaluation and sound are boundaries.",
        "No GUI, host sockets, real character save or production installation."]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--wolf',action='store_true')
    modes.add_argument('--hotkeys',action='store_true')
    modes.add_argument('--bank',action='store_true')
    modes.add_argument('--medicine',action='store_true')
    modes.add_argument('--nutrition',action='store_true')
    modes.add_argument('--food-cure',action='store_true')
    modes.add_argument('--ailments',action='store_true')
    modes.add_argument('--recovery',action='store_true')
    modes.add_argument('--resources',action='store_true')
    modes.add_argument('--meditation',action='store_true')
    modes.add_argument('--super-start',action='store_true')
    modes.add_argument('--return-orbs',action='store_true')
    modes.add_argument('--higher-potions',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.output is not None and args.output.exists():
        parser.error('--output must be a new file')
    if args.bank or args.hotkeys or args.medicine or args.nutrition or args.food_cure or args.ailments or args.recovery or args.resources or args.meditation or args.super_start or args.return_orbs or args.higher_potions:
        mode='bank' if args.bank else 'hotkeys' if args.hotkeys else 'higher-potions' if args.higher_potions else 'return-orbs' if args.return_orbs else 'super-start' if args.super_start else 'meditation' if args.meditation else 'resources' if args.resources else 'recovery' if args.recovery else 'ailments' if args.ailments else 'food-cure' if args.food_cure else 'nutrition' if args.nutrition else 'medicine'
        if args.output is None:
            parser.error('--'+mode+' requires a new --output file')
        result={'version':'1.17.0','gui_started':False,mode:{},
                'source_sha256':{str(p):hashlib.sha256((ROOT/p).read_bytes()).hexdigest()
                    for p in ('runtime/Arcane.res','runtime/client/help.inc',
                              'inspection/items.bin','inspection/stats.bin','inspection/creatures.bin',
                              'inspection/extracted/Program_Executable_Files/Main.exe',
                              'inspection/astra-first-skill/probe_skill_integration.py',
                              'inspection/first-attack-research/probe_fireball.py',
                              'inspection/dagger-sword-research/probe_dagger_attack.py',
                              'inspection/movement-arrival-research/probe_native_raster.py',
                              'tools/native_codec.py','tools/resource_catalog.py',
                              'arcane/data/knowledge-evidence.json','arcane/world_protocol.py',
                              'tests/test_native_protocol.py')}}
        if args.hotkeys or args.recovery or args.resources:
            name='inspection/official-archive/faq-game-entries.json'
            result['source_sha256'][name]=hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
        if args.nutrition:
            for name in ('inspection/official-archive/guide_potions.asp.html.txt',
                         'inspection/official-archive/faq-category-1.html'):
                result['source_sha256'][name]=hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
        try:
            (bank_probe if args.bank else hotkeys_probe if args.hotkeys else higher_potions_probe if args.higher_potions else return_orbs_probe if args.return_orbs else super_start_probe if args.super_start else meditation_probe if args.meditation else resources_probe if args.resources else recovery_probe if args.recovery else ailment_probe if args.ailments else food_cure_probe if args.food_cure else nutrition_probe if args.nutrition else medicine_probe)(result[mode])
            result['passed']=True
        except Exception as exc:
            import traceback
            result['passed']=False
            result['error']=repr(exc)
            result['traceback']=traceback.format_exc()
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(args.output)
        if not result['passed']:
            print(result['traceback'])
            raise SystemExit(1)
        print('PASS: '+mode+' native input, numeric contracts and reload.')
        return
    if args.wolf:
        if args.output is None or args.output.exists():
            parser.error('--wolf requires a new --output file')
        result={'version':'1.17.0','wolf':wolf_probe(),'gui_started':False,
                'source_sha256':{str(p):hashlib.sha256((ROOT/p).read_bytes()).hexdigest()
                  for p in ('runtime/Arcane.res','inspection/items.bin',
                            'inspection/extracted/Program_Executable_Files/Main.exe',
                            'inspection/astra-first-skill/probe_skill_integration.py')}}
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print('PASS: Wolf input, STR+10, Cat coexistence/removal, and fresh actor serialization.')
        print(args.output)
        return
    result={"version":"1.17.0",
            "population":population_probe(),"local_owner":local_owner_probe(),
            "maximum_mp":maximum_mp_probe(),"k_to_sender":k_probe(),
            "held_expiry":held_expiry_probe(),"growth":growth_probe(),
            "source_sha256":{path:hashlib.sha256((ROOT/path).read_bytes()).hexdigest() for path in (
                "inspection/extracted/Program_Executable_Files/Main.exe","inspection/items.bin",
                "inspection/stats.bin","inspection/creatures.bin","tools/native_codec.py",
                "arcane/world_protocol.py","tests/test_native_protocol.py","arcane/data/knowledge-evidence.json","runtime/Arcane.res")},
            "boundaries":["Original C++ bump allocator, CRT time/localtime, timeGetTime and bounded lstrlenA.",
                "Original numerical effect, stat recomputation, item initialization, registry and event handlers execute.",
                "NativeCodec CString archive storage, actor art and weapon-selection47c590 boundary remain; supported inventory contains no weapon. Original483320 sum and483950 reputation selector execute.",
                "468f70 art refresh and460e00 visual flush;4814e0..481581 level-up text/sound; four stat-growth UI suffixes only.",
                "K probe adds UI cooldown48d950/animation475150 and in-memory archive/socket boundaries.",
                "Factory, full reader and world attach are called in native order, not an entire event2 map dispatcher.",
                "No production DB/service/TCP implementation or GUI display acceptance is claimed."]}
    out=args.output or Path(__file__).with_name("integration-result.json")
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("PASS: construction/full/attach parity, local-owner effects/resources, 14 MP cases, online K sender, held expiry, base-progress growth/caps/roundtrip.")
    print(str(out))
    print("sha256",hashlib.sha256(out.read_bytes()).hexdigest())

if __name__=="__main__":
    main()
