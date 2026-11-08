"""H-A-15 isolated class-6 construction, effect attach and local-owner probe.

Runs the preserved x86 image only in Unicorn. No game GUI, network or save access.
Version 1.0.0; evidence, not a permanent production regression.
"""
import collections
import hashlib
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from native_codec import NativeCodec, OBJ, ARC, BUF
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP, UC_X86_REG_ECX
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

def prepared(character=None,wire=None):
    character=character or NativeProtocolTests().character()
    c=SkillCodec()
    c.construct()
    c.read_into(serialize_player(character) if wire is None else wire)
    c.local_owner(character["object_id"])
    c.call(0x43de40,0x58cc88,[c.actor])
    return c,character

def effect_event(identity,kind):
    return event(identity,kind,struct.pack("<II",ABILITY,identity))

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

def cat_growth_model(points):
    # Independent bounded model of 481581 + four stat setters + 480b80.
    # Only Soul14 coefficients are supported by this evidence script.
    STATS=[row["values"] for row in json.loads((ROOT/"arcane/data/knowledge-evidence.json").read_text(encoding="utf-8"))["experience_table"]]
    import bisect
    thresholds=[row[1] for row in STATS]
    points=list(points)
    levels=[bisect.bisect_right(thresholds,int(x))-1 for x in points]
    changes=[3] if sum(levels)>=350 else range(4)
    for index in changes:
        points[index]=min(thresholds[100],points[index]+[1,0,4,5][index])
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

def main():
    result={"version":"1.0.0",
            "population":population_probe(),"local_owner":local_owner_probe(),
            "maximum_mp":maximum_mp_probe(),"k_to_sender":k_probe(),
            "held_expiry":held_expiry_probe(),"growth":growth_probe(),
            "source_sha256":{path:hashlib.sha256((ROOT/path).read_bytes()).hexdigest() for path in (
                "inspection/extracted/Program_Executable_Files/Main.exe","inspection/items.bin",
                "inspection/stats.bin","inspection/creatures.bin","tools/native_codec.py",
                "tools/world_protocol.py","tools/test_native_protocol.py","tools/data/knowledge-evidence.json","runtime/Arcane.res")},
            "boundaries":["Original C++ bump allocator, CRT time/localtime, timeGetTime and bounded lstrlenA.",
                "Original numerical effect, stat recomputation, item initialization, registry and event handlers execute.",
                "NativeCodec CString archive storage, actor art and weapon-selection47c590 boundary remain; supported inventory contains no weapon. Original483320 sum and483950 reputation selector execute.",
                "468f70 art refresh and460e00 visual flush;4814e0..481581 level-up text/sound; four stat-growth UI suffixes only.",
                "K probe adds UI cooldown48d950/animation475150 and in-memory archive/socket boundaries.",
                "Factory, full reader and world attach are called in native order, not an entire event2 map dispatcher.",
                "No production DB/service/TCP implementation or GUI display acceptance is claimed."]}
    out=Path(__file__).with_name("integration-result.json")
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("PASS: construction/full/attach parity, local-owner effects/resources, 14 MP cases, online K sender, held expiry, base-progress growth/caps/roundtrip.")
    print(str(out))
    print("sha256",hashlib.sha256(out.read_bytes()).hexdigest())

if __name__=="__main__":
    main()
