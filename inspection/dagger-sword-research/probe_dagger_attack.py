"""Isolated original dagger-50 attack action and in-memory sender probe.

Version: 1.5.0. Original weapon inputs, bow ammunition and attack clock boundaries.
No game GUI, real save, or host socket is used.
"""
import argparse
import hashlib
import json
import struct
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/astra-first-skill"),
                str(ROOT / "inspection/movement-arrival-research")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import ARC, BUF, OBJ
from probe_native_raster import RasterProbe
from probe_skill_integration import SkillCodec
from test_native_protocol import NativeProtocolTests
from world_protocol import parse_action, serialize_player

OUT = Path(__file__).resolve().parent
TARGET = OBJ + 0x60000
EXE = ROOT / "inspection/extracted/Program_Executable_Files/Main.exe"


class Budget:
    def __init__(self, codec):
        self.codec = codec
        self.count = 0
        self.deadline = time.monotonic() + 30
        self.faults = []
        self.edges = []
        codec.uc.hook_add(UC_HOOK_CODE, self.tick)
        codec.uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)

    def tick(self, uc, pc, _size, _unused):
        self.count += 1
        if self.count > 2_000_000 or time.monotonic() > self.deadline:
            raise RuntimeError(f"attack budget at {pc:#x}")
        if pc in (0x47a3e0, 0x47a466, 0x47a565, 0x47a592, 0x47a707,
                  0x47a72e, 0x47a7a3, 0x47a7a7, 0x47b100, 0x47bc70,
                  0x47ae30, 0x47ebc0, 0x483f50, 0x484064, 0x464f80,
                  0x47c590, 0x46a9d0, 0x47bcf0, 0x47bee0,
                  0x47a3c0, 0x445930, 0x451a90, 0x432900):
            self.edges.append({"pc": hex(pc), "return_pc": hex(self.codec.get(
                uc.reg_read(UC_X86_REG_ESP)))})

    def invalid(self, uc, access, address, size, value, _unused):
        self.faults.append({"pc": hex(uc.reg_read(UC_X86_REG_EIP)),
                            "access": access, "address": hex(address), "size": size})
        return False


def read_into(codec, actor, wire):
    codec.reading = True
    codec.put(0x583008, 3)
    codec.uc.mem_write(BUF, wire)
    codec.put(ARC + 0x14, 1)
    codec.put(ARC + 0x24, BUF)
    codec.put(ARC + 0x28, BUF + len(wire))
    codec.call(0x472710, actor, [ARC])
    if codec.get(ARC + 0x24) != BUF + len(wire):
        raise RuntimeError("full reader did not consume actor")
    codec.reading = False


def install_path_imports(codec):
    """Single-threaded Win32/CRT import boundaries used by native K07 path."""
    def copy_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        destination, source = codec.get(sp + 4), codec.get(sp + 8)
        uc.mem_write(destination, bytes(uc.mem_read(source, 16)))
        codec.ret(8, 1)

    def inflate_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, dx, dy = (codec.get(sp + offset) for offset in (4, 8, 12))
        for offset, delta in ((0, -dx), (4, -dy), (8, dx), (12, dy)):
            codec.put(rect + offset, codec.get(rect + offset) + delta)
        codec.ret(12, 1)

    def point_in_rect(uc, _pc, _size, _unused):
        sp = uc.reg_read(UC_X86_REG_ESP)
        rect, x, y = (codec.get(sp + offset) for offset in (4, 8, 12))
        signed = lambda value: value if value < 0x80000000 else value - 0x100000000
        left, top, right, bottom = [signed(codec.get(rect + offset))
                                    for offset in (0, 4, 8, 12)]
        codec.ret(12, int(left <= signed(x) < right and top <= signed(y) < bottom))

    for iat, stub, handler in ((0x50e608, 0x50d660, inflate_rect),
                               (0x50e63c, 0x50d670, point_in_rect),
                               (0x50e644, 0x50d6c0, copy_rect)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, handler, begin=stub, end=stub)

    def lstrlen(uc, _pc, _size, _unused):
        source = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        length = 0
        if source:
            while length < 4096 and uc.mem_read(source + length, 1) != b"\x00":
                length += 1
            if length == 4096:
                raise RuntimeError("isolated lstrlen bound")
        codec.ret(4, length)

    codec.put(0x50e28c, 0x50d680)
    codec.uc.hook_add(UC_HOOK_CODE, lstrlen, begin=0x50d680, end=0x50d680)
    for iat, stub in ((0x50e34c, 0x50d610), (0x50e348, 0x50d620),
                      (0x50e354, 0x50d630)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, lambda *_: codec.ret(4), begin=stub, end=stub)

    def atomic(delta):
        def run(uc, _pc, _size, _unused):
            pointer = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
            codec.put(pointer, codec.get(pointer) + delta)
            codec.ret(4, codec.get(pointer))
        return run

    for iat, stub, delta in ((0x50e2f0, 0x50d690, 1),
                             (0x50e2ec, 0x50d6a0, -1)):
        codec.put(iat, stub)
        codec.uc.hook_add(UC_HOOK_CODE, atomic(delta), begin=stub, end=stub)

    def malloc(uc, _pc, _size, _unused):
        count = codec.get(uc.reg_read(UC_X86_REG_ESP) + 4)
        result = codec.heap
        codec.heap += (count + 15) & ~15
        if codec.heap > 0x1500000:
            raise RuntimeError("isolated heap exhausted")
        uc.mem_write(result, bytes(count))
        codec.ret(0, result)

    for address in (0x4d864c, 0x4de0ab):
        codec.uc.hook_add(UC_HOOK_CODE, malloc, begin=address, end=address)


def main(mode=0, player_wire_path=None, output_dir=None, expected_definition=50,
         ammo=0, ammo_definition=70, ammo_container='bag', distance=32, unarmed=False,
         speed_clock=False):
    if mode not in (0, 1):
        raise ValueError("attack mode must be 0 or 1")
    result = {"version": "1.5.0", "attack_mode": mode,
              "ammo": ammo, "ammo_definition": ammo_definition,
              "ammo_container": ammo_container, "distance": distance,
              "animation_resource_lookup_stubbed": True,
              "source_exe_sha256": hashlib.sha256(
        EXE.read_bytes()).hexdigest()}
    codec = SkillCodec()
    raster = RasterProbe(codec)
    raster.prepare()
    install_path_imports(codec)
    budget = Budget(codec)
    try:
        actor = codec.construct()
        if unarmed:
            character = NativeProtocolTests().character()
            character.update(items=[], battle_mode=1, x=4208, y=3696, z=8)
            if speed_clock: character['appearance'][1] = 11
            player_wire = serialize_player(character)
        else:
            player_wire = (player_wire_path or OUT / "dagger-equipped-full.bin").read_bytes()
        if ammo:
            sys.path.insert(0,str(ROOT/'inspection/equipment-research'))
            from probe_equipment import fixture,dispatch,native_player,pick,place
            from world_protocol import event,UNASSIGNED_ID
            c,ch,p,_,_,_,_,bag,_,_=fixture(player_wire)
            c.reading=False
            for address in (0x468f70,0x468ad0):
                c.uc.hook_add(UC_HOOK_CODE,lambda *_:c.ret(0),begin=address,end=address)
            oid=2000400
            dispatch(c,p,[event(p,0x21,struct.pack('<6I',UNASSIGNED_ID,oid,ammo_definition,ammo,p,0))])
            item=c.call(0x4cca00,0x58cd28,[oid])
            assert item and c.get(item+0x48)==oid
            if ammo_container=='quick':
                pick(c,p,oid,item,ammo_definition);place(c,p,oid,2,0,1)
            player_wire=native_player(c)
        if output_dir:
            (output_dir/'prepared-player.bin').write_bytes(player_wire)
        read_into(codec, actor, player_wire)
        character = NativeProtocolTests().character()
        codec.local_owner(character["object_id"])
        codec.call(0x43de40, 0x58cc88, [actor])
        result["player_full_reader_writer_exact"] = codec.write_actor() == player_wire
        field = raster.raster - 0x26c
        codec.put(field + 0x198, 8160)
        codec.put(field + 0x19c, 8160)
        codec.put(field + 0x1a8, 64)
        occupancy = 0x1b00000
        codec.put(field + 0x368, occupancy)
        codec.put(occupancy + ((3696 >> 7) * 64 + (4208 >> 7)) * 4, actor)
        codec.put(actor + 0x34, field)
        codec.put(0x58cce4, field)
        equipment = codec.get(actor + 0x41b0)
        dagger = codec.get(equipment + 16 * 4)
        if not unarmed:
            codec.call(0x4754b0, actor, [dagger])
        else:
            assert dagger == 0, "unarmed actor unexpectedly carries a weapon"
            dagger = codec.call(0x47c590, actor)
        result["player"] = {"actor": hex(actor),
                            "battle_mode": codec.uc.mem_read(actor + 0x3fa0, 1)[0],
                            "dagger": hex(dagger), "dagger_definition": int.from_bytes(
                                codec.uc.mem_read(dagger + 0x22, 2), "little"),
                            "weapon_selector": hex(codec.call(0x47c590, actor)),
                            "animation_weapon_index": int.from_bytes(
                                codec.uc.mem_read(actor + 0x3d06, 2), "little"),
                            "resource_pp": codec.get(actor + 0x44fc),
                            "resource_mp": codec.get(actor + 0x4500)}
        codec.uc.mem_map(TARGET, 0x10000)
        npc = NativeProtocolTests().character()
        npc.update(object_id=50_000_001, npc=True, creature=205, name="닭",
                   x=4208+distance, y=3696, z=8, hp=40, battle_mode=0,
                   appearance=[11, 14, 14, 12, 0, 9, 0, 4, 0, 0, 0, 0, 0])
        target = codec.call(0x4b6f90, TARGET, [6, 0])
        read_into(codec, target, serialize_player(npc))
        codec.put(target + 0x34, field)
        codec.put(occupancy + ((3696 >> 7) * 64 + (npc['x'] >> 7)) * 4, target)
        codec.call(0x4c2b00, 0x58dd1c, [target])
        result["target_lookup"] = hex(codec.call(0x464f80, field, [npc["object_id"]]))
        result["raster_rect_blocked"] = {"player": raster.rectangle(4208, 3696),
                                         "target": raster.rectangle(4240, 3696)}
        result["target"] = {"actor": hex(target), "wire_id": codec.get(target + 0x48),
                            "creature": int.from_bytes(codec.uc.mem_read(target + 0x20, 2), "little"),
                            "npc_flag": codec.uc.mem_read(target + 0x3d0d, 1)[0],
                            "hp": int.from_bytes(codec.uc.mem_read(target + 0x66, 2), "little")}
        codec.capture_transport()
        # Original action queue, weapon selector and sender execute. The
        # resource-only animation lookup has no asset graph in this fixture.
        for address, cleanup, value in ((0x475150, 12, 0), (0x48d950, 0, 1)):
            codec.uc.hook_add(UC_HOOK_CODE,
                              lambda *args, n=cleanup, v=value: codec.ret(n, v),
                              begin=address, end=address)
        # 483f50 has already prepared path state when this UI CString branch
        # begins. Its captured resource pointer is not a valid host string.
        codec.uc.hook_add(UC_HOOK_CODE,
                          lambda uc, *_: uc.reg_write(UC_X86_REG_EIP, 0x484425),
                          begin=0x484064, end=0x484064)
        # Missing-ammo text formatting only. Preserve original cancellation.
        codec.uc.hook_add(UC_HOOK_CODE,
                          lambda uc,*_: uc.reg_write(UC_X86_REG_EIP,0x47a670),
                          begin=0x47a606,end=0x47a606)
        if speed_clock:
            result['speed_clock'] = attack_clock(codec,actor,target,field)
        result["attack_return"] = codec.call(0x47a3e0, actor, [target, mode])
        result["outbound_after_attack"] = [wire.hex() for wire in codec.outbound]
        result["outbound"] = [wire.hex() for wire in codec.outbound]
        result["parsed_actions"] = [{key: parsed[key]
                                     for key in ("x", "y", "motion_mode", "kind", "args", "path")}
                                    for parsed in (parse_action(wire) for wire in codec.outbound
                                                   if wire[:4] == struct.pack("<I", 0x231))]
        result["after"] = {"resource_pp": codec.get(actor + 0x44fc),
                           "resource_mp": codec.get(actor + 0x4500),
                           "target_hp": int.from_bytes(codec.uc.mem_read(target + 0x66, 2), "little"),
                           "position": list(struct.unpack("<iii", codec.uc.mem_read(actor + 4, 12))),
                           "path_index": codec.get(actor + 0x3e80),
                           "path_count": codec.get(actor + 0x3e7c),
                           "queued_actions": codec.get(actor + 0x3ca0),
                           "target_id": codec.get(actor + 0x3cb0)}
        assert result['player_full_reader_writer_exact']
        assert result['player']['dagger_definition'] == expected_definition
        assert result['player']['weapon_selector'] == result['player']['dagger']
        assert result['after']['target_hp'] == 40
        assert result['after']['resource_pp'] == result['player']['resource_pp']
        assert result['after']['resource_mp'] == result['player']['resource_mp']
        if mode == 0 and expected_definition not in range(26,35):
            assert len(result['parsed_actions']) == 1
            action = result['parsed_actions'][0]
            assert action['kind'] == 1 and action['args'] == [(5, npc['object_id'])]
            assert action['path'] == []
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()
        result["halt_pc"] = hex(codec.uc.reg_read(UC_X86_REG_EIP))
        result["recent"] = list(codec.recent)
    result["instructions"] = budget.count
    result["faults"] = budget.faults
    result["edges"] = budget.edges
    ((output_dir or OUT) / f"dagger-attack-mode{mode}-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                     encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return not result.get('error') and not result['faults']


def bow_matrix(source,output):
    output.mkdir(parents=True,exist_ok=False)
    rows=[]
    for definition in range(26,35):
        wire=source/str(definition)/'dagger-equipped-full.bin'
        match=70 if definition<=30 else 71
        scenarios=[('matched',5,match,'bag',192)]
        if definition in (30,32):
            scenarios += [('empty',0,match,'bag',192),
                          ('wrong',5,141-match,'bag',192),
                          ('quick',5,match,'quick',192),
                          ('last',1,match,'bag',32),
                          ('far',5,match,'bag',512)]
        for label,quantity,ammo,container,distance in scenarios:
            dest=output/f'{definition}-{label}';dest.mkdir()
            passed=main(0,wire,dest,definition,quantity,ammo,container,distance)
            detail=json.loads((dest/'dagger-attack-mode0-result.json').read_text(encoding='utf-8'))
            actions=detail.get('parsed_actions',[])
            expected=label not in ('empty','wrong','quick')
            requests=[a for a in actions if a['kind']==1]
            passed=passed and len(requests)==int(expected)
            if requests:
                passed=passed and requests[0]['args']==[[5,50000001]] and requests[0]['path']==[]
            rows.append(dict(definition=definition,case=label,passed=passed,actions=actions))
    (output/'summary.json').write_text(json.dumps(rows,indent=2)+'\n',encoding='utf-8')
    return all(r['passed'] for r in rows)


def bow_visual(wire,definition,output,distance=192,change='none'):
    """Original owner->NPC effect dispatcher and fixed-aim updates, no GUI."""
    sys.path[:0]=[str(ROOT/'inspection/combat-research'),str(ROOT/'inspection/first-attack-research')]
    from probe_native_combat import CombatCodec,prepare_movement_field
    from probe_fireball import response_probe
    c=CombatCodec()
    player=NativeProtocolTests().character()
    owner=c.construct();c.read_into(wire.read_bytes());c.local_owner(player['object_id'])
    target=c.construct();victim=NativeProtocolTests().character()
    victim.update(npc=True,creature=205,object_id=50000001,name='Fowl',
                  x=player['x']+distance,y=player['y'],z=player['z'],hp=40)
    c.read_into(serialize_player(victim));c.call(0x4c2b00,0x58dd1c,[target]);c.actor=owner
    prepare_movement_field(c,victim,owner,target)
    budget=Budget(c)
    c.capture_transport()
    result=dict(version='1.4.0',definition=definition,distance=distance,change=change)
    try:
        bolt=definition>=31
        response_probe(c,player,victim['object_id'],victim['x'],target,result,72,change,
                       effect=2 if bolt else 1,ability=definition,
                       sfx=((6,'SI_BOLT','bolt'),) if bolt else ((5,'SI_ARROW','arrow'),),
                       expected_vtable=None)
        assert not c.outbound
        assert int.from_bytes(c.uc.mem_read(target+0x66,2),'little')==(0 if change=='dead' else 40)
    except Exception as e:
        result.update(error=repr(e),traceback=traceback.format_exc(),recent=list(c.recent))
    result.update(instructions=budget.count,faults=budget.faults)
    output.mkdir(parents=True,exist_ok=False)
    (output/'bow-visual.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(definition=definition,error=result.get('error'),faults=budget.faults)))
    return not result.get('error') and not budget.faults



def attack_clock(c,actor,target,field):
    """Execute original timer -> field -> CAIPlayer with explicit UI boundaries.

    Animation work is outside this experiment. Attack entry is captured during
    the clock experiment; the caller runs the real action sender afterwards.
    """
    # The small base fixture registers player220 but not the NPC's class6 row.
    definition=int.from_bytes(c.uc.mem_read(target+0x20,2),'little')
    node=OBJ+0x9300
    c.put(OBJ+0x8000+4*definition,node);c.put(node+4,node+0x10)
    c.put(node+0x10,node+0x20);c.put(node+0x28,6)
    assert c.call(0x4cc3f0,0x58cd28,[definition])==6
    ai=c.call(0x41f520,OBJ)
    c.put(actor+0x58,ai);c.put(ai+0x10,0)
    c.call(0x47bc70,actor,[target])
    c.put(field,0x50fe0c);c.put(field+0x3ec,1)
    groups,node,items=0x1608000,0x1608100,0x1608200
    c.uc.mem_write(groups,bytes(28));c.put(groups+24,node)
    c.put(node+4,items);c.put(node+8,1);c.put(items,actor)
    c.put(field+0x200,groups);c.put(field+0x204,7)
    c.put(field+0x218,0)
    c.put(0x58cce4,field);c.put(0x58ccc4,OBJ+0xc000)
    clock=dict(now=1000,field_ticks=0,attempts=[],guards={},
        selected=hex(c.call(0x47bcd0,actor)),hp=int.from_bytes(c.uc.mem_read(actor+0x66,2),'little'),
        battle=c.uc.mem_read(actor+0x3fa0,1)[0])
    hooks=[]
    def edge(uc,pc,_size,_unused):
        if pc in (0x41f620,0x41f647,0x41f673,0x41f69f,0x41f6c6,0x41f6db):
            key=hex(pc);clock['guards'][key]=clock['guards'].get(key,0)+1
        elif pc==0x50d750: c.ret(0,clock['now'])
        elif pc==0x4b78c0:
            # Keep the original 4b7999 -> 460df0 virtual field call.
            uc.reg_write(UC_X86_REG_EIP,0x4b7999)
        elif pc==0x4b79a3: c.ret(0)
        elif pc==0x4bf897: uc.reg_write(UC_X86_REG_EIP,0x4bf928)
        elif pc==0x484b03:
            clock['field_ticks']+=1
            uc.reg_write(UC_X86_REG_EIP,0x484b34)
        elif pc==0x484b3d: uc.reg_write(UC_X86_REG_EIP,0x484b8b)
        elif pc==0x46a590: c.ret(4)
        elif pc in (0x46a530,0x45c150): c.ret(0)
        elif pc==0x48f340: c.ret(4)
        elif pc==0x47a3e0:
            clock['attempts'].append(dict(elapsed_ms=clock['now']-1000,
                field_tick=clock['field_ticks'],counter=c.get(ai+0x10)))
            # Preserve the selected target as the real attack action does.
            c.put(actor+0x3cb0,c.get(target+0x48));c.ret(8,1)
    addresses=(0x50d750,0x4b78c0,0x4b79a3,0x4bf897,0x484b03,0x484b3d,
               0x46a590,0x46a530,0x45c150,0x48f340,0x47a3e0,
               0x41f620,0x41f647,0x41f673,0x41f69f,0x41f6c6,0x41f6db)
    original_iat=c.get(0x50e68c)
    try:
        for pc in addresses:hooks.append(c.uc.hook_add(UC_HOOK_CODE,edge,begin=pc,end=pc))
        c.put(0x50e68c,0x50d750);c.call(0x4bf160)
        delay=c.call(0x482ce0,actor)
        # One-millisecond simulated polling checks the exact native > boundary.
        for elapsed in range(0,delay*66*3+10):
            clock['now']=1000+elapsed
            if c.call(0x48da00,0x583d40):
                c.call(0x4bf880,OBJ+0xc000,[c.get(0x583d60)])
        assert [a['field_tick'] for a in clock['attempts']]==[delay,delay*2,delay*3],clock
        assert [a['elapsed_ms'] for a in clock['attempts']]==[delay*66+1,delay*132+1,delay*198+1],clock
        assert all(a['counter']==delay for a in clock['attempts'])
        return dict(delay_ticks=delay,nominal_tick_ms=66,attempts=clock['attempts'],
            scope='Original timer, field virtual dispatch, actor AI wrapper and CAIPlayer. UI, animation, field classification/effect manager and attack entry captured; simulated clock only.',
            chain=['4bf160','48da00','4bf880','4b7999','460df0','45c240','484b34','46a6a0','46a620','41f620'])
    finally:
        for hook in hooks:c.uc.hook_del(hook)
        c.put(0x50e68c,original_iat)
        c.put(actor+0x58,0)


def speed_matrix(output,compat):
    """Original getter units, equipment penalties and CAIPlayer counters.
    No seconds are inferred from isolated counter increments.
    """
    import subprocess
    from probe_skill_integration import prepared
    from arcane.skill_rules import POINTS
    rows=[]
    gear=(('empty',[]),('dagger',[(50,16)]),('staff',[(25,16)]),
          ('bow',[(30,16)]),('leather',[(86,4)]),('scale',[(90,4)]),('plate',[(91,4)]))
    for label,items in gear:
        for dex in (10,11,16,25,50,75,99,100):
            ch=NativeProtocolTests().character()
            ch['appearance'][1]=dex
            ch['base_points']=[POINTS[v] for v in ch['appearance'][:4]]
            ch['items']=[dict(wire_id=140002000+i,definition_id=d,quantity=1,
                container=1,slot=slot,color=255) for i,(d,slot) in enumerate(items)]
            request=dict(op='player',character=ch,preview=False)
            p=subprocess.run([str(compat)],input=json.dumps(request)+'\n',capture_output=True,
                text=True,encoding='utf-8',timeout=15,check=True,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            reply=json.loads(p.stdout);assert 'ok' in reply,(label,dex,reply)
            wire=bytes.fromhex(reply['ok']);c,ch=prepared(ch,wire=wire);budget=Budget(c)
            assert c.write_actor()==wire
            c.reading=False
            ai=c.call(0x41f520,OBJ)
            c.put(c.actor+0x58,ai)
            c.uc.mem_write(c.actor+0x3fa0,b'\0')
            c.put(ai+0x10,0)
            increments=[]
            for _ in range(3):
                c.call(0x41f620,ai,[c.actor]);increments.append(c.get(ai+0x10))
            assert increments==[1,2,3]
            for infection in (0,7):
                c.put(c.actor+0x4510,infection)
                effective_dex=c.call(0x483210,c.actor)
                penalty=c.call(0x481d40,c.actor)
                delay=c.call(0x482ce0,c.actor);display=c.call(0x482d70,c.actor)
                expected=14+int(15*(100-effective_dex)/58)+int(penalty/2)+(3 if infection==7 else 0)
                assert delay==max(5,expected),(label,dex,penalty,delay,expected)
                assert display==expected-7
                rows.append(dict(gear=label,dex=dex,effective_dex=effective_dex,
                    infection=infection,speed_penalty=penalty,delay=delay,display=display,
                    counter_increments=increments,fields=items))
            assert not budget.faults
    output.mkdir(parents=True,exist_ok=False)
    result=dict(version='1.4.0',passed=True,source_exe_sha256=hashlib.sha256(EXE.read_bytes()).hexdigest(),
        compat_sha256=hashlib.sha256(compat.read_bytes()).hexdigest(),cases=rows,
        scope='Original getters and CAIPlayer update count; no live clock, full game loop or GUI',
        native_getters=dict(delay='482ce0',display='482d70',penalty='481d40',update='41f620'),
        formula='max(5,14+trunc(15*(100-currentDEX)/58)+trunc(speedPenalty/2)+(infection7?3:0))')
    (output/'attack-speed.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=True,cases=len(rows),sample=rows[:4])))
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', type=int, choices=(0, 1), default=0)
    parser.add_argument('--wire', type=Path)
    parser.add_argument('--definition', type=int, default=50)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--unarmed',action='store_true')
    parser.add_argument('--speed-matrix',action='store_true')
    parser.add_argument('--speed-clock',action='store_true')
    parser.add_argument('--compat',type=Path)
    parser.add_argument('--ammo',type=int,default=0)
    parser.add_argument('--ammo-definition',type=int,choices=(70,71),default=70)
    parser.add_argument('--ammo-container',choices=('bag','quick'),default='bag')
    parser.add_argument('--distance',type=int,default=32)
    parser.add_argument('--bow-matrix',type=Path,help='Directory containing nine checked equipment actors')
    parser.add_argument('--bow-visual',action='store_true')
    parser.add_argument('--change',choices=('none','move-side','removed','dead'),default='none')
    args = parser.parse_args()
    if args.speed_matrix:
        if not args.output or not args.compat:parser.error('--speed-matrix requires --output and --compat')
        raise SystemExit(0 if speed_matrix(args.output,args.compat) else 1)
    if args.bow_visual:
        if not args.output or not args.wire:parser.error('--bow-visual requires --output and --wire')
        raise SystemExit(0 if bow_visual(args.wire,args.definition,args.output,args.distance,args.change) else 1)
    if args.bow_matrix:
        if not args.output:parser.error('--bow-matrix requires --output')
        raise SystemExit(0 if bow_matrix(args.bow_matrix,args.output) else 1)
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
    raise SystemExit(0 if main(args.mode,args.wire,args.output,args.definition,
                              args.ammo,args.ammo_definition,args.ammo_container,args.distance,args.unarmed,args.speed_clock) else 1)
