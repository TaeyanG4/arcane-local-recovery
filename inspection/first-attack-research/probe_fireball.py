"""Bounded isolated Ashu Fireball 1040 selection/target probe.

Version 0.41.0. Separates Ice Arrow warmup cancellation from in-flight changes.
No game GUI, real save, or host network is used.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import struct
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/astra-first-skill"),
                str(ROOT / "inspection/dagger-sword-research"),
                str(ROOT / "inspection/combat-research"),
                str(ROOT / "inspection/movement-arrival-research")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_EIP, UC_X86_REG_ESP, UC_X86_REG_ECX, UC_X86_REG_ESI, UC_X86_REG_EBP, UC_X86_REG_EBX

from native_codec import OBJ, ARC, BUF
from probe_skill_integration import SkillCodec, prepared
from probe_native_raster import RasterProbe
from probe_dagger_attack import install_path_imports, read_into
from probe_native_combat import CombatCodec
from test_native_protocol import NativeProtocolTests
from world_protocol import parse_action, serialize_player, event

OUT = Path(__file__).resolve().parent
ABILITY = 1040
KNOWLEDGE = 3
TARGET_ID = 50_000_001
MAIN = ROOT / "inspection/extracted/Program_Executable_Files/Main.exe"


class Budget:
    def __init__(self, codec):
        self.codec = codec
        self.deadline = time.monotonic() + 30
        self.instructions = 0
        self.faults = []
        self.edges = []
        self.phase = 'input'
        self.actor_tick = None
        codec.uc.hook_add(UC_HOOK_CODE, self.tick)
        codec.uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)

    def tick(self, uc, pc, _size, _unused):
        self.instructions += 1
        if self.instructions > 2_000_000 or time.monotonic() > self.deadline:
            raise RuntimeError(f"fireball budget at {pc:#x}")
        if pc in (0x4a1760, 0x4a1839, 0x4a18ef, 0x4a1912, 0x48d910,
                  0x47da30, 0x47db6a, 0x47e040, 0x47e065, 0x47e0e2,
                  0x47e0f2, 0x47e0f7, 0x47e0f9, 0x47e199,
                  0x47e1a6, 0x47e1c9, 0x47b1d0, 0x47b100,
                  0x47b020, 0x47a3c0,
                  0x445930, 0x451a90, 0x432900, 0x47e290,
                  0x47e618, 0x47e770, 0x4cc3f0, 0x448810, 0x4b4d90,
                  0x48fd50, 0x48ff10, 0x490040, 0x4971b0,
                  0x4bb590, 0x4bb99c, 0x4bbaf2, 0x4bbb45,
                  0x4bbba6, 0x4bbc60, 0x4bbf01, 0x4bbf89,
                  0x4bbfcd, 0x4bc05d, 0x4bcd30, 0x4a1981,
                  0x4c1df0, 0x4c237e, 0x48459f):
            sp = uc.reg_read(UC_X86_REG_ESP)
            self.edges.append({"pc": hex(pc), "phase": self.phase,
                               "actor_tick": self.actor_tick,
                               "ecx": hex(uc.reg_read(UC_X86_REG_ECX)),
                               "eax": hex(uc.reg_read(UC_X86_REG_EAX)),
                               "return_pc": hex(self.codec.get(sp)),
                               "arg0": hex(self.codec.get(sp + 4))})

    def invalid(self, uc, access, address, size, value, _unused):
        self.faults.append({"pc": hex(uc.reg_read(UC_X86_REG_EIP)),
                            "access": access, "address": hex(address), "size": size})
        return False


def state(codec, target):
    player = codec.actor
    ui = OBJ + 0xc000
    return {"selected_5562c4": codec.get(0x5562c4),
            "player_id": codec.get(player + 0x48),
            "target_id": codec.get(target + 0x48),
            "knowledge_level": codec.get(player + 0x4620 + KNOWLEDGE * 4),
            "mp": codec.get(player + 0x4500), "pp": codec.get(player + 0x44fc),
            "hp": int.from_bytes(codec.uc.mem_read(player + 0x66, 2), "little"),
            "target_hp": int.from_bytes(codec.uc.mem_read(target + 0x66, 2), "little"),
            "queue_field_3ca0": codec.get(player + 0x3ca0),
            "field_3ca8": hex(codec.get(player + 0x3ca8)),
            "typed_arg_count": codec.get(player + 0x3ca4),
            "pending_selection_3cac": hex(codec.get(player + 0x3cac)),
            "target_queue_id": codec.get(player + 0x3cb0),
            "ui_1190": hex(codec.get(ui + 0x1190)),
            "ui_12e8": hex(codec.get(ui + 0x12e8)),
            "motion": list(codec.uc.mem_read(player+0x22,4)),
            "frame_pointer": hex(codec.get(player+0x28)),
            "frame_event": codec.uc.mem_read(codec.get(player+0x28)+0x33,1)[0]
                if getattr(codec,'sprite_records',[]) and codec.get(player+0x28) else None,
            "section_pointer": hex(codec.get(player+0x2c))}


def install_click_fixture(codec, character, target, field, target_x, result):
    """Original WM_LBUTTONDOWN/UP with an explicitly injected hover result.

    The message map at 512bf0 associates 201 with 4bb590 and 202 with
    4bcd30. Field+4e8 is produced by 4bd000/464870 in the real client;
    those sprite-pixel picking routines are NOT executed by this fixture.
    Only Win32 cursor/capture and the MFC HWND wrapper are replaced here.
    """
    handler=codec.allocate(0x200)
    mouse=codec.allocate(0x500)
    codec.put(0x583d14,mouse)
    codec.put(0x583dcc,1)
    codec.put(0x5833d0,0) # No overlapping dialogs in this fixture.
    codec.put(0x5833e0,0)
    codec.put(0x58cbc8,0)
    codec.put(0x5847dc,0);codec.put(0x5847d8,0)
    codec.put(0x5847d0,0)
    codec.put(OBJ+0xc000+0x1180,OBJ+0xd800)
    codec.put(OBJ+0xc000+0x11a8,OBJ+0xd800)
    codec.put(OBJ+0xd800,0)
    codec.put(handler+0x1c,0x1234)
    codec.put(0x58ccc4,handler)
    codec.put(field+0x11c,character['x']-400)
    codec.put(field+0x120,character['y'])
    dx=target_x-character['x']
    cursor=[400+dx,200+dx//2]
    if not (0<=cursor[0]<800 and 0<=cursor[1]<416):
        raise ValueError('click point outside the fixed 800x416 field viewport')
    codec.put(field+0x4e8,target)
    result['click_fixture']={'handler':'0x4bb590','release_handler':'0x4bcd30',
        'message_map':'0x512bf0 WM_LBUTTONDOWN=0x201',
        'hover_source':'injected field+0x4e8; native sprite hit-test NOT executed',
        'hover_pointer':hex(target),'cursor':cursor,
        'camera_world_origin':[character['x']-400,character['y']],
        'os_calls':[]}
    def os_boundary(uc,pc,_size,_unused):
        sp=uc.reg_read(UC_X86_REG_ESP)
        result['click_fixture']['os_calls'].append(hex(pc))
        if pc==0x50d700: # GetCursorPos
            uc.mem_write(codec.get(sp+4),struct.pack('<2i',*cursor));codec.ret(4,1)
        elif pc==0x50d710: # ClientToScreen/ScreenToClient; origin (0,0).
            codec.ret(8,1)
        elif pc==0x50d720: # SetCapture
            codec.ret(4,0)
        elif pc==0x50d730: # ReleaseCapture
            codec.ret(0,1)
        elif pc==0x4eedf1: # CWnd::FromHandle; the wrapper result is discarded.
            codec.ret(4,0)
    for iat,stub in ((0x50e618,0x50d700),(0x50e60c,0x50d710),(0x50e61c,0x50d710),
                     (0x50e574,0x50d720),(0x50e570,0x50d730)):
        codec.put(iat,stub)
    for stub in (0x50d700,0x50d710,0x50d720,0x50d730):
        codec.uc.hook_add(UC_HOOK_CODE,os_boundary,begin=stub,end=stub)
    codec.uc.hook_add(UC_HOOK_CODE,os_boundary,begin=0x4eedf1,end=0x4eedf1)
    return handler,cursor


def effect_state(codec, pointer):
    result={'pointer':hex(pointer),'vtable':hex(codec.get(pointer)),
            'xyz':list(struct.unpack('<3i',codec.uc.mem_read(pointer+4,12))),
            'motion':list(codec.uc.mem_read(pointer+0x22,4)),
            'frame_pointer':hex(codec.get(pointer+0x28)),
            'removed':codec.uc.mem_read(pointer+0x30,1)[0],
            'animation_active':codec.uc.mem_read(pointer+0x6a,1)[0],
            'field':hex(codec.get(pointer+0x34)),
            'object_id':codec.get(pointer+0x48),
            'source_id':codec.get(pointer+0x90),
            'target_id':codec.get(pointer+0x94)}
    if codec.get(pointer)==0x510ae8:
        result['source_pointer']=hex(result.pop('source_id'))
        result['target_pointer']=hex(result.pop('target_id'))
    return result


def clock_probe(codec, result):
    """Native 33ms timer and outer field-update gate, simulated time only.

    The normal throttled branch at 4bf338 passes timer+20 to 4bf880.
    Its field call is counted, not executed; full field/render/input work
    and the parent loop's unthrottled modes are outside this experiment.
    """
    original_iat=codec.get(0x50e68c)
    timer_bytes=bytes(codec.uc.mem_read(0x583d40,0x28))
    field_handler=codec.get(0x58ccc4)
    clock={'now':1000,'field_calls':0}
    def boundary(uc,pc,_size,_unused):
        if pc==0x50d750:codec.ret(0,clock['now'])
        elif pc==0x4b78c0:
            clock['field_calls']+=1
            codec.ret(0)
        elif pc==0x4bf897:
            uc.reg_write(UC_X86_REG_EIP,0x4bf928)
    hooks=[]
    for pc in (0x50d750,0x4b78c0,0x4bf897):
        hooks.append(codec.uc.hook_add(UC_HOOK_CODE,boundary,begin=pc,end=pc))
    try:
        codec.put(0x50e68c,0x50d750)
        codec.put(0x58ccc4,OBJ+0xc000)
        codec.call(0x4bf160) # Native initialization, interval33.
        samples=[]
        for elapsed in (0,32,33,34,65,66,67,98,99,100,131,132,133,166,199):
            clock['now']=1000+elapsed
            ready=codec.call(0x48da00,0x583d40)
            flag=codec.get(0x583d60)
            before=clock['field_calls']
            if ready:codec.call(0x4bf880,OBJ+0xc000,[flag])
            samples.append({'elapsed_ms':elapsed,'timer_ready':ready,
                            'skip_field_flag':flag,
                            'field_updates':clock['field_calls']-before})
        assert codec.get(0x583d58)==33
        assert [(s['elapsed_ms'],s['field_updates']) for s in samples if s['timer_ready']]==[
            (34,0),(67,1),(100,0),(133,1),(166,0),(199,1)]
        result['clock_probe']={'interval_ms':33,'samples':samples,
            'scope':'Native timer initialization/check and 4bf880 field gate; simulated timeGetTime; field body and full main loop NOT executed',
            'interpretation':'Normal throttled branch alternates field ticks, nominal interval66ms; actual running-client cadence unmeasured'}
    finally:
        codec.put(0x50e68c,original_iat)
        codec.uc.mem_write(0x583d40,timer_bytes)
        codec.put(0x58ccc4,field_handler)
        for hook in hooks:codec.uc.hook_del(hook)


def response_probe(codec, character, target_id, target_x, target, result, ticks, change,
                   *, effect=148, ability=ABILITY, sfx=None, expected_vtable=0x510658,
                   batch_owner=None, expected_origin='source',change_tick=2):
    """Original event18 writer/dispatcher, effect constructor and bounded ticks."""
    if sfx is None:codec.load_fireball_sfx()
    else:codec.load_sfx(sfx)
    result['sfx_property_records']=codec.sfx_property_records
    result['response_effects']=[]
    result['response_sounds']=[]
    result['response_notice_skips']=0
    result['response_target_change']=change
    result['response_tick_scope']='Isolated per-object virtual3c ticks; native field-loop deletion and wall-clock cadence not executed'
    pointers=[]
    def observe(uc,pc,_size,_unused):
        sp=uc.reg_read(UC_X86_REG_ESP)
        if pc==0x4488d4:
            result['response_factory_return']=hex(uc.reg_read(UC_X86_REG_EAX))
        elif pc==0x45bc90:
            pointer=codec.get(sp+4)
            if pointer not in pointers:pointers.append(pointer)
        elif pc==0x4032a0:
            # Sound-buffer lookup/play only. Captured table CString pointers
            # are not host addresses; numeric effect code remains original.
            result['response_sounds'].append([codec.get(sp+4),codec.get(sp+8)])
            codec.ret(8,0)
        elif pc==0x44898c:
            # Remaining branch formats a local-owner cast notification only.
            result['response_notice_skips']+=1
            uc.reg_write(UC_X86_REG_EIP,0x448a3e)
    for pc in (0x4488d4,0x45bc90,0x4032a0,0x44898c):
        codec.uc.hook_add(UC_HOOK_CODE,observe,begin=pc,end=pc)
    message=codec.allocate(0x34)
    codec.call(0x452d80,message)
    # Event18 stores recipient first, caster second. Reversing these IDs
    # produces a native projectile travelling back toward the player.
    payload=struct.pack('<III6h5I',effect,target_id,character['object_id'],
                        target_x,character['y'],character['z'],
                        character['x'],character['y'],character['z'],0,ability,0,0,0)
    codec.uc.mem_write(message+8,payload)
    codec.reading=False
    codec.put(ARC+0x14,0);codec.put(ARC+0x24,BUF);codec.put(ARC+0x28,BUF+0x10000)
    codec.call(0x452dd0,message,[ARC])
    written=bytes(codec.uc.mem_read(BUF,codec.get(ARC+0x24)-BUF))
    assert written==b'\x18'+payload,(written.hex(),payload.hex())
    result['response_native_writer']=written.hex()
    result['response_wire']=codec.dispatch(batch_owner if batch_owner is not None else character['object_id'],[
        event(character['object_id'],0x18,payload)])
    assert len(pointers)==1
    result['response_expected_vtable']=expected_vtable
    result['response_expected_origin']=expected_origin
    if expected_vtable is not None:assert codec.get(pointers[0])==expected_vtable
    if expected_origin=='source':
        assert struct.unpack('<2i',codec.uc.mem_read(pointers[0]+4,8))==(character['x'],character['y'])
    elif expected_origin=='target':
        assert struct.unpack('<2i',codec.uc.mem_read(pointers[0]+4,8))==(target_x,character['y'])
    result['response_effects'].append({'tick':-1,'objects':[effect_state(codec,p) for p in pointers]})
    for tick in range(ticks):
        codec.reading=False
        if tick>=change_tick and change in ('walk-away','run-away'):
            # Controlled moving target; does not claim original monster AI.
            codec.put(target+4,codec.get(target+4)+(2 if change=='walk-away' else 24))
        if tick==change_tick and change=='move-side':
            codec.put(target+8,codec.get(target+8)+128)
        if tick==change_tick and change!='none':
            if change=='removed':codec.call(0x468810,target)
            elif change=='dead':codec.put(target+0x66,0,2)
            elif change=='other-field':codec.put(target+0x34,0)
            elif change=='remove-effect':
                result['effect_remove_wire']=codec.dispatch(character['object_id'],[
                    event(character['object_id'],0x22,
                          struct.pack('<I',codec.get(pointers[0]+0x48)))])
            result['response_lifetime_change_at']=tick
        for pointer in list(pointers):
            # Native field45c4d1/45c4dc removes objects with animation_active0
            # or virtual0c!=0. Keep fixture allocations for observations.
            if (codec.uc.mem_read(pointer+0x30,1)[0] or
                    not codec.uc.mem_read(pointer+0x6a,1)[0]):continue
            codec.call(codec.get(codec.get(pointer)+0x40),pointer,[0x8000,0,0])
            if codec.uc.mem_read(pointer+0x30,1)[0]:continue
            # Generic object tick drives animation and virtual effect update.
            codec.call(codec.get(codec.get(pointer)+0x3c),pointer,[1])
        result['response_effects'].append({'tick':tick,
            'target_position':list(struct.unpack('<3i',codec.uc.mem_read(target+4,12))),
            'objects':[effect_state(codec,p) for p in pointers]})


def leglock_effect_probe(codec,character,target,result):
    """Original NPC effect add/remove and DST_SPEED, no server duration assumed."""
    owner=character['object_id']; identity=codec.get(target+0x48)
    def snap(actor=target):
        effects=codec.get(actor+0x49d0);mod=codec.get(actor+0x44d8)
        return dict(effect_count=codec.get(effects+0x18) if effects else 0,
            modifier_count=codec.get(actor+0x44dc),
            speed_modifier=struct.unpack('<h',codec.uc.mem_read(mod+62*2,2))[0] if mod else 0,
            adjusted_speed10=codec.call(0x482500,actor,[62,10]),
            native_speed=codec.call(0x483400,actor))
    def full():
        original=codec.actor
        try:
            codec.actor=target
            return codec.write_actor()
        finally:codec.actor=original
    before=snap();wire_before=full()
    attach=event(identity,0x1c,struct.pack('<II',1041,owner))
    remove=event(identity,0x1d,struct.pack('<II',1041,owner))
    evidence=dict(before=before,attach=attach.hex(),remove=remove.hex())
    result['leglock_effect']=evidence
    codec.dispatch(owner,[attach]);active=snap();wire_active=full()
    evidence.update(active=active,full_before=wire_before.hex(),full_active=wire_active.hex())
    assert active['speed_modifier']==-3 and active['adjusted_speed10']==7,active
    fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0])
    read_into(codec,fresh,wire_active)
    codec.call(0x47d720,fresh) # Original attach-time modifier installation.
    evidence['fresh_reload']=snap(fresh)
    assert evidence['fresh_reload']==active,evidence['fresh_reload']
    codec.dispatch(owner,[attach]);evidence['duplicate']=snap()
    assert evidence['duplicate']['effect_count']==2 and evidence['duplicate']['speed_modifier']==-6
    codec.dispatch(owner,[remove]);evidence['removed_one']=snap()
    assert evidence['removed_one']['effect_count']==1 and evidence['removed_one']['speed_modifier']==-3
    codec.dispatch(owner,[remove]);evidence['removed']=snap()
    evidence['removed_full_equal']=full()==wire_before
    assert evidence['removed']['effect_count']==0 and evidence['removed']['speed_modifier']==0
    assert evidence['removed']['adjusted_speed10']==10 and evidence['removed_full_equal'],evidence


def ice_effect_probe(codec,character,target,result):
    """Original DST18 modifier on NPC and player; no server duration assumed."""
    owner=character['object_id'];identity=codec.get(target+0x48)
    def snap(actor):
        effects=codec.get(actor+0x49d0);mod=codec.get(actor+0x44d8)
        return dict(effect_count=codec.get(effects+0x18) if effects else 0,
            delay_modifier=struct.unpack('<h',codec.uc.mem_read(mod+18*2,2))[0] if mod else 0,
            adjusted_delay100=codec.call(0x482500,actor,[18,100]))
    def full(actor):
        original=codec.actor
        try:codec.actor=actor;return codec.write_actor()
        finally:codec.actor=original
    before=snap(target);wire_before=full(target)
    attach=event(identity,0x1c,struct.pack('<II',1241,owner))
    remove=event(identity,0x1d,struct.pack('<II',1241,owner))
    evidence=dict(before=before,attach=attach.hex(),remove=remove.hex())
    result['ice_effect']=evidence
    codec.dispatch(owner,[attach]);active=snap(target);wire_active=full(target)
    evidence.update(active=active,full_before=wire_before.hex(),full_active=wire_active.hex())
    assert active['delay_modifier']==1 and active['adjusted_delay100']==101,active
    fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,wire_active)
    codec.call(0x47d720,fresh);evidence['fresh_reload']=snap(fresh)
    assert evidence['fresh_reload']==active,evidence
    codec.dispatch(owner,[attach]);evidence['duplicate']=snap(target)
    assert evidence['duplicate']['effect_count']==2 and evidence['duplicate']['delay_modifier']==2
    codec.dispatch(owner,[remove]);evidence['removed_one']=snap(target)
    assert evidence['removed_one']==active
    codec.dispatch(owner,[remove]);evidence['removed']=snap(target)
    assert evidence['removed']==before and full(target)==wire_before
    player=codec.actor
    evidence['player_delay_before']=codec.call(0x482ce0,player)
    codec.dispatch(owner,[event(owner,0x1c,struct.pack('<II',1241,owner))])
    evidence['player_delay_active']=codec.call(0x482ce0,player)
    assert evidence['player_delay_active']==evidence['player_delay_before']+1
    codec.dispatch(owner,[event(owner,0x1d,struct.pack('<II',1241,owner))])
    evidence['player_delay_removed']=codec.call(0x482ce0,player)
    assert evidence['player_delay_removed']==evidence['player_delay_before']


def leglock_matrix(output,selected=None):
    """Fresh subprocess fixtures and separate evidence directories per case."""
    if output.resolve()==OUT.resolve() or output.exists():
        raise ValueError('Leglock matrix requires a new output directory')
    output.mkdir(parents=True)
    cases=[('baseline','baseline',[]),('knowledge5','baseline',['--knowledge-level','5']),
        ('mp15','baseline',['--mp','15']),('mp16','baseline',['--mp','16']),
        ('dead','dead_target',[]),('unregistered','unregistered',['--input-path','direct']),
        ('removed','removed_target',[]),('far','far_target',[]),
        ('cancel','cancel_after_k',[]),('repeat','repeat',[]),
        ('empty','baseline',['--click-target','empty']),('self','baseline',['--click-target','self'])]
    cases.extend((f'effect{kind}','baseline',['--creature',str(kind),'--leglock-effect','--leglock-visual'])
                 for kind in (150,161,162,181,201,205,209))
    if selected:
        if not set(selected)<=set(row[0] for row in cases):raise ValueError('unknown matrix case')
        cases=[row for row in cases if row[0] in selected]
    rows=[]
    for label,case,extra in cases:
        destination=output/label
        command=[sys.executable,'-X','utf8',str(Path(__file__).resolve()),case,'--ability','1041',
            '--knowledge-level','6','--motion','--ticks','48','--input-path','left-click',
            '--output',str(destination),*extra]
        run=subprocess.run(command,capture_output=True,text=True,encoding='utf-8',timeout=75)
        report=destination/f'leglock-{case}-result.json'
        data=json.loads(report.read_text(encoding='utf-8')) if report.is_file() else {}
        row=dict(label=label,exit=run.returncode,error=data.get('error'),
            actions=data.get('parsed_actions'),selected=data.get('after_k',{}).get('selected_5562c4'),
            effect={k:v for k,v in data.get('leglock_effect',{}).items() if not k.startswith('full')},
            report=str(report),sha256=hashlib.sha256(report.read_bytes()).hexdigest() if report.is_file() else None)
        if run.returncode and not row['error']:row['error']=run.stderr[-2000:]
        rows.append(row);print(json.dumps(dict(case=label,exit=run.returncode,error=row['error']),ensure_ascii=False),flush=True)
    result=dict(version='0.17.0',cases=rows,passed=all(row['exit']==0 for row in rows))
    if not result['passed']:result['error']='one or more native cases failed'
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def mental_effect_probe(codec,character,target,result,ability):
    """Measure original mental getters; does not invent server AI or duration."""
    owner=character['object_id'];identity=codec.get(target+0x48)
    def snap(actor=target):
        effects=codec.get(actor+0x49d0)
        return dict(effect_count=codec.get(effects+0x18),
            mind=codec.call(0x483120,actor),speed=codec.call(0x483400,actor),
            stats=[codec.call(pc,actor) for pc in (0x4831a0,0x483210,0x483280,0x4832f0)])
    def full():
        original=codec.actor
        try:codec.actor=target;return codec.write_actor()
        finally:codec.actor=original
    def send(what,code):codec.dispatch(owner,[event(identity,what,struct.pack('<II',code,owner))])
    before=snap();wire_before=full()
    evidence=dict(before=before,ability=ability);result['mental_effect']=evidence
    send(0x1c,ability);active=snap();wire_active=full()
    evidence.update(active=active,full_before=wire_before.hex(),full_active=wire_active.hex())
    assert active['mind']==(4 if ability==1042 else 5),active
    expected=before['stats'].copy();expected[2 if ability==1042 else 0]-=10
    assert active['stats']==expected and active['speed']==before['speed'],active
    fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,wire_active)
    codec.call(0x47d720,fresh);evidence['fresh_reload']=snap(fresh)
    assert evidence['fresh_reload']==active
    send(0x1c,ability);evidence['duplicate']=snap()
    assert evidence['duplicate']['effect_count']==2 and evidence['duplicate']['mind']==active['mind']
    send(0x1d,ability);evidence['removed_one']=snap()
    assert evidence['removed_one']['effect_count']==1 and evidence['removed_one']['mind']==0
    send(0x1d,ability);evidence['removed']=snap()
    evidence['removed_full_equal']=full()==wire_before
    assert evidence['removed']==before and evidence['removed_full_equal'],evidence
    send(0x1c,1041);send(0x1c,ability);evidence['mixed']=snap()
    mixed_wire=full();evidence['full_mixed']=mixed_wire.hex()
    assert evidence['mixed']['effect_count']==2 and evidence['mixed']['mind']==active['mind']
    assert evidence['mixed']['speed']==max(0,before['speed']-3)
    send(0x1d,ability);evidence['mixed_mental_removed']=snap()
    assert evidence['mixed_mental_removed']['mind']==0 and evidence['mixed_mental_removed']['speed']==max(0,before['speed']-3)
    send(0x1d,1041);assert snap()==before
    send(0x1c,ability);send(0x1c,1041);send(0x1d,1041)
    evidence['mixed_speed_removed']=snap();assert evidence['mixed_speed_removed']==active
    send(0x1d,ability);assert full()==wire_before


def armor_effect_probe(codec,character,target,result,ability=1046):
    """Measure original armor1046 or blade1049 for self and another actor."""
    owner=character['object_id'];rows=[]
    metric,getter=('natural_armor',0x4830b0) if ability==1046 else ('damage_adjustment',0x483180)
    result['armor_effect' if ability==1046 else 'blade_effect']=rows
    for label,actor in (('self',codec.actor),('npc',target)):
        identity=codec.get(actor+0x48)
        def snap():
            effects=codec.get(actor+0x49d0)
            return dict(effect_count=codec.get(effects+0x18),
                **{metric:codec.call(getter,actor)},
                defense=[codec.call(pc,actor) for pc in (0x481c70,0x481cd0,0x481d40)],
                stats=[codec.call(pc,actor) for pc in (0x4831a0,0x483210,0x483280,0x4832f0)],
                **({'unarmed_damage_range':[codec.call(pc,actor,[0]) for pc in (0x47fe10,0x47ff70)]} if ability==1049 else {}),
                cached={hex(o):codec.get(actor+o) for o in range(0x48b0,0x4900,4)})
        def full():
            previous=codec.actor
            try:codec.actor=actor;return codec.write_actor()
            finally:codec.actor=previous
        def send(kind):
            codec.dispatch(owner,[event(identity,kind,struct.pack('<II',ability,owner))])
        row=dict(target=label,before=snap(),full_before=full().hex());rows.append(row)
        send(0x1c);row.update(active=snap(),full_active=full().hex())
        fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,bytes.fromhex(row['full_active']))
        codec.call(0x47d720,fresh);row['reloaded_'+metric]=codec.call(getter,fresh)
        assert row['reloaded_'+metric]==row['active'][metric]==row['before'][metric]+20
        if ability==1049 and label=='self':
            assert row['active']['unarmed_damage_range']==[v+20 for v in row['before']['unarmed_damage_range']]
        send(0x1c);row['duplicate']=snap()
        assert row['duplicate'][metric]==row['before'][metric]+40
        send(0x1d);row['removed_one']=snap()
        assert row['removed_one'][metric]==row['before'][metric]+20
        send(0x1d);row.update(removed=snap(),full_removed=full().hex())
        assert row['full_before']==row['full_removed'],row
        assert row['before']==row['removed'],row


def detect_effect_probe(codec,character,target,result):
    """Original status getter and renderer predicate; never render host pixels."""
    owner=character['object_id'];actor=codec.actor
    result['detect_effect']=evidence={}
    def snap():
        return dict(active=codec.call(0x483930,actor),
            effect_count=codec.get(codec.get(actor+0x49d0)+0x18),
            natural_armor=codec.call(0x4830b0,actor),full=codec.write_actor().hex())
    def send(kind):codec.dispatch(owner,[event(owner,kind,struct.pack('<II',1044,owner))])
    def render_predicate():
        # Execute the actual475d0d..475d45 condition with the original owner's
        # effect list and target object. Surrounding graphics/UI are not run.
        def stop(uc,pc,size,user):
            codec.ret(0,codec.get(uc.reg_read(UC_X86_REG_ESP)+0x30))
        hook=codec.uc.hook_add(UC_HOOK_CODE,stop,begin=0x475d45,end=0x475d45)
        try:
            codec.uc.reg_write(UC_X86_REG_ESI,target)
            codec.uc.reg_write(UC_X86_REG_EBP,1)
            return codec.call(0x475d0d,actor)
        finally:codec.uc.hook_del(hook)
    codec.call(0x47bc70,target,[actor])
    evidence['before']=snap();evidence['hostile_without_effect']=render_predicate()
    send(0x1c);evidence['active']=snap();evidence['hostile_with_effect']=render_predicate()
    fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,bytes.fromhex(evidence['active']['full']))
    codec.call(0x47d720,fresh);evidence['reloaded_active']=codec.call(0x483930,fresh)
    codec.call(0x47bc50,target);evidence['neutral_with_effect']=render_predicate()
    codec.put(target+0x3cb0,owner+1);evidence['other_target_with_effect']=render_predicate()
    codec.call(0x47bc70,target,[actor]);send(0x1c);evidence['duplicate']=snap()
    send(0x1d);evidence['removed_one']=snap()
    send(0x1d);evidence['removed']=snap();evidence['hostile_after_removal']=render_predicate()
    assert [evidence[k] for k in ('hostile_without_effect','hostile_with_effect','neutral_with_effect','other_target_with_effect','hostile_after_removal')]==[0,1,0,0,0]
    assert evidence['reloaded_active']==evidence['active']['active']==evidence['removed_one']['active']==1
    assert evidence['before']==evidence['removed']
    send(0x1c)
    codec.call(0x47bc50,target)
    x,y=struct.unpack('<2i',codec.uc.mem_read(target+4,8));identity=codec.get(target+0x48)
    attack=struct.pack('<HHB',x,y,0)+b'\x19\x01O\x01\x05Y'+struct.pack('<I',owner)+b'\x19\0\x19'
    codec.dispatch(owner,[event(identity,0x14,attack)])
    evidence['remote_attack']=[dict(target_id=codec.get(target+0x3cb0),visible=render_predicate())]
    for _ in range(3):
        codec.call(0x484b00,target,[0])
        evidence['remote_attack'].append(dict(target_id=codec.get(target+0x3cb0),visible=render_predicate()))
    cancel=struct.pack('<HHB',x,y,0)+b'\x19\x09O\x19\0\x19'
    codec.dispatch(owner,[event(identity,0x14,cancel)])
    evidence['remote_stop']=dict(target_id=codec.get(target+0x3cb0),visible=render_predicate())
    codec.dispatch(owner,[event(identity,7,struct.pack('<3HB',x,y,8,0))])
    evidence['position_stop']=dict(target_id=codec.get(target+0x3cb0),visible=render_predicate())
    evidence['clear_actions']=[]
    for kind in (0,9):
        codec.dispatch(owner,[event(identity,0x14,attack)])
        body=struct.pack('<HHB',x,y,0)+bytes((0x19,kind))+b'O'+(b'\0' if kind!=9 else b'')+b'\x19\0\x19'
        codec.dispatch(owner,[event(identity,0x14,body)])
        evidence['clear_actions'].append(dict(kind=kind,target_id=codec.get(target+0x3cb0),visible=render_predicate()))
    send(0x1d)


def daylight_effect_probe(codec, character, result):
    """Actual sight getter and field-light branch; no graphics output."""
    actor=codec.actor;owner=character['object_id']
    evidence=result['daylight_effect']={}
    def renderer():
        def start(uc,pc,size,user):
            codec.put(uc.reg_read(UC_X86_REG_ESP)+0x14,7)
        def stop(uc,pc,size,user):
            codec.ret(0,codec.get(uc.reg_read(UC_X86_REG_ESP)+0x14))
        h1=codec.uc.hook_add(UC_HOOK_CODE,start,begin=0x4605a0,end=0x4605a0)
        h2=codec.uc.hook_add(UC_HOOK_CODE,stop,begin=0x4605af,end=0x4605af)
        try:
            codec.uc.reg_write(UC_X86_REG_EBX,actor)
            codec.uc.reg_write(UC_X86_REG_ESI,0)
            return codec.call(0x4605a0,actor)
        finally:
            codec.uc.hook_del(h1);codec.uc.hook_del(h2)
    def snap():
        return dict(sight=codec.call(0x483850,actor),renderer_darkness=renderer(),
            speed=codec.call(0x483400,actor),
            strength=codec.call(0x4831a0,actor),
            effect_count=codec.get(codec.get(actor+0x49d0)+0x18),
            light=list(codec.uc.mem_read(actor+0x68,2)),full=codec.write_actor().hex())
    def send(ability,kind):
        codec.dispatch(owner,[event(owner,kind,struct.pack('<II',ability,owner))])
    evidence['before']=snap()
    assert evidence['before']['sight']==0 and evidence['before']['renderer_darkness']==7
    for ability in (1020,1271):
        send(ability,0x1c);active=snap()
        fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0])
        read_into(codec,fresh,bytes.fromhex(active['full']))
        codec.call(0x47d720,fresh)
        replay=codec.call(0x483850,fresh)
        send(ability,0x1c);duplicate=snap()
        send(ability,0x1d);remaining=snap()
        send(ability,0x1d);cleared=snap()
        evidence[str(ability)]=dict(active=active,reloaded=replay,duplicate=duplicate,
            removed_one=remaining,cleared=cleared)
        assert active['sight']==replay==remaining['sight']==1
        assert active['renderer_darkness']==remaining['renderer_darkness']==0
        assert cleared['sight']==0 and cleared['renderer_darkness']==7
        assert cleared['full']==evidence['before']['full']
    send(1020,0x1c);send(1271,0x1c)
    evidence['both']=snap()
    send(1020,0x1d);evidence['bat_only']=snap()
    send(1271,0x1d);evidence['after']=snap()
    assert evidence['both']['sight']==evidence['bat_only']['sight']==1
    assert evidence['after']==evidence['before']



def mobility_effect_probe(codec,character,result):
    actor=codec.actor;owner=character["object_id"]
    evidence=result["mobility_effect"]={}
    def snap(a=actor):
        mod=codec.get(a+0x44d8)
        return dict(speed=codec.call(0x483400,a),
            modifier=struct.unpack("<h",codec.uc.mem_read(mod+124,2))[0] if mod else 0,
            effects=codec.get(codec.get(a+0x49d0)+0x18))
    def send(ability,kind):
        codec.dispatch(owner,[event(owner,kind,struct.pack("<II",ability,owner))])
    def delta(n):
        codec.dispatch(owner,[event(owner,0x1a,b"\x3e"+struct.pack("<h",n)+b"\0\0")])
    evidence["before"]=snap();base=evidence["before"]["speed"];wire=codec.write_actor()
    for ability in (1021,1273):
        row=evidence[str(ability)]={}
        send(ability,0x1c);row["active"]=snap();active_wire=codec.write_actor()
        fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,active_wire)
        codec.call(0x47d720,fresh);row["reloaded"]=snap(fresh)
        assert row["active"]==row["reloaded"]==dict(speed=base+2,modifier=2,effects=1),row
        send(ability,0x1c);row["duplicate"]=snap()
        assert row["duplicate"]==dict(speed=base+4,modifier=4,effects=2)
        send(ability,0x1d);assert snap()==row["active"]
        send(ability,0x1d);assert snap()==evidence["before"] and codec.write_actor()==wire
    send(1021,0x1c);send(1273,0x1c);evidence["both"]=snap()
    assert snap()==dict(speed=base+4,modifier=4,effects=2)
    mixed=codec.write_actor();fresh=codec.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(codec,fresh,mixed)
    codec.call(0x47d720,fresh);evidence["both_reloaded"]=snap(fresh);assert snap(fresh)==snap()
    delta(6);evidence["both_plus_cheat"]=snap();assert snap()["speed"]==base+10
    send(1021,0x1d);evidence["horse_plus_cheat"]=snap();assert snap()["speed"]==base+8
    delta(-6);evidence["horse_without_cheat"]=snap();assert snap()["speed"]==base+2
    send(1273,0x1d);evidence["after"]=snap();assert snap()==evidence["before"] and codec.write_actor()==wire



def mobility_walk_matrix(output):
    if output.exists():raise ValueError("New mobility movement directory required")
    output.mkdir(parents=True);rows=[]
    for name in ("none","trot","horse","both","remove"):
        report=output/(name+".json")
        run=subprocess.run([sys.executable,"-B","-Xutf8",str(ROOT/"inspection/movement-arrival-research/probe_native_path.py"),
            "--connected","--npc-flag=0","--full-reader","--idle-ticks=2",
            "--mobility="+name,"--output="+str(report)],capture_output=True,text=True,encoding="utf-8",timeout=90)
        d=json.loads(report.read_text("utf-8")) if report.is_file() else {}
        row=dict(case=name,exit=run.returncode,error=d.get("error"),arrival_tick=d.get("arrival_tick"),
            final=d.get("final_position"),speed=d.get("native_speed_start"),after_remove=d.get("native_speed_after_remove"))
        if run.returncode and not row["error"]:row["error"]=run.stderr[-1500:]
        rows.append(row);print(json.dumps(row),flush=True)
    valid=all(r["exit"]==0 and not r["error"] and r["final"]==[4276,3764,0] and r["arrival_tick"] for r in rows)
    if valid:
        base,trot,horse,both,removed=rows
        valid=trot["arrival_tick"]==horse["arrival_tick"]<base["arrival_tick"] and both["arrival_tick"]<trot["arrival_tick"] and removed["arrival_tick"]>both["arrival_tick"] and removed["after_remove"]==3
    result=dict(version="0.37.0",cases=rows,passed=bool(valid))
    if not valid:result["error"]="Native mobility movement contract failed"
    (output/"summary.json").write_text(json.dumps(result,indent=2)+"\n","utf-8")
    return result


def mobility_matrix(output):
    if output.exists():raise ValueError("New mobility matrix output required")
    output.mkdir(parents=True);rows=[]
    for name,ability,level,mp in (("trot",1021,6,20),("horse-soul",1273,31,45)):
        for suffix,lv,mana,count in (("",level,mp,1),("-low-level",level-1,mp,0),("-low-mp",level,mp-1,1)):
            label=name+suffix;folder=output/label
            args=[sys.executable,"-B","-Xutf8",str(Path(__file__).resolve()),"baseline",
                  "--ability",str(ability),"--knowledge-level",str(lv),"--mp",str(mana),
                  "--motion","--ticks","48","--output",str(folder)]
            if not suffix:args+=["--mobility-visual"]
            if name=="trot" and not suffix:args+=["--mobility-effect"]
            run=subprocess.run(args,capture_output=True,text=True,encoding="utf-8",timeout=75)
            report=folder/(name+"-baseline-result.json")
            d=json.loads(report.read_text("utf-8")) if report.is_file() else {}
            actions=d.get("parsed_actions",[])
            valid=len(actions)==count and all(a["kind"]==4 and a["args"]==[[7,ability]] and a["path"]==[] and a["motion_mode"]==0 for a in actions)
            row=dict(case=label,exit=run.returncode,valid=valid,error=d.get("error"),actions=actions)
            if run.returncode and not row["error"]:row["error"]=run.stderr[-2000:]
            rows.append(row);print(json.dumps(row,ensure_ascii=False),flush=True)
    result=dict(version="0.37.0",cases=rows,passed=all(r["exit"]==0 and r["valid"] for r in rows))
    if not result["passed"]:result["error"]="Mobility native contract failed"
    (output/"summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n","utf-8")
    return result


def sight_matrix(output):
    if output.exists():raise ValueError('New sight matrix output required')
    output.mkdir(parents=True);rows=[]
    cases=[('daylight',1020,1,12,1,'baseline'),('daylight-low-mp',1020,1,11,1,'baseline'),
           ('daylight-zero-knowledge',1020,1,12,0,'knowledge0'),
           ('bat',1271,11,20,1,'baseline'),('bat-low-level',1271,10,20,0,'baseline'),
           ('bat-low-mp',1271,11,19,1,'baseline')]
    for label,ability,level,mp,count,case in cases:
        folder=output/label
        args=[sys.executable,'-B','-Xutf8',str(Path(__file__).resolve()),case,
              '--ability',str(ability),'--knowledge-level',str(level),'--mp',str(mp),
              '--motion','--ticks','48','--output',str(folder)]
        if label in ('daylight','bat'):args+=['--daylight-visual']
        run=subprocess.run(args,capture_output=True,text=True,encoding='utf-8',timeout=75)
        report=folder/(('daylight' if ability==1020 else 'bat-soul')+'-'+case+'-result.json')
        d=json.loads(report.read_text('utf-8')) if report.is_file() else {}
        actions=d.get('parsed_actions',[])
        valid=len(actions)==count and all(a['kind']==4 and a['args']==[[7,ability]] and a['path']==[] and a['motion_mode']==0 for a in actions)
        row=dict(case=label,exit=run.returncode,valid=valid,error=d.get('error'),actions=actions)
        rows.append(row);print(json.dumps(row,ensure_ascii=False),flush=True)
    result=dict(version='0.37.0',cases=rows,passed=all(r['exit']==0 and r['valid'] for r in rows))
    if not result['passed']:result['error']='Sight input/visual contract failed'
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n','utf-8')
    return result


def detect_matrix(output):
    if output.exists():raise ValueError('New Detect Enemy matrix directory required')
    output.mkdir(parents=True);rows=[]
    cases=[('baseline',21,51,1),('below-level',20,51,0),('below-mp',21,31,1),('exact-mp',21,32,1)]
    for label,level,mp,count in cases:
        folder=output/label
        run=subprocess.run([sys.executable,'-B','-Xutf8',str(Path(__file__).resolve()),'baseline',
            '--ability','1044','--knowledge-level',str(level),'--mp',str(mp),'--motion','--ticks','48',
            '--output',str(folder)],capture_output=True,text=True,encoding='utf-8',timeout=75)
        report=folder/'detect-enemy-baseline-result.json';d=json.loads(report.read_text(encoding='utf-8')) if report.is_file() else {}
        actions=d.get('parsed_actions',[])
        valid=len(actions)==count and all(a['args']==[[7,1044]] and a['kind']==4 and a['path']==[] and a['motion_mode']==0 for a in actions)
        row=dict(case=label,exit=run.returncode,valid=valid,error=d.get('error'),actions=actions,report=str(report));rows.append(row)
        print(json.dumps(row,ensure_ascii=False),flush=True)
    result=dict(version='0.29.0',cases=rows,passed=all(r['exit']==0 and r['valid'] for r in rows))
    if not result['passed']:result['error']='Detect Enemy input contract failed'
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def mental_matrix(output,ability,selected=None):
    if ability not in (1042,1043,1045,1046,1049,1240,1241) or output.exists():raise ValueError('New mental matrix directory required')
    output.mkdir(parents=True)
    prefix,level,mp={1042:('confusion',11,24),1043:('enervation',16,28),1045:('explosion',31,28),1046:('power-armor',41,48),1049:('power-blade',61,60),1240:('pashat-fireball',1,10),1241:('ice-arrow',11,14)}[ability]
    cases=[('baseline','baseline',[],1),('below-level','knowledge0' if ability==1240 else 'baseline',[] if ability==1240 else ['--knowledge-level',str(level-1)],0),
        ('below-mp','baseline',['--mp',str(mp-1)],1),('exact-mp','baseline',['--mp',str(mp)],1),
        ('dead','dead_target',[],1),('unregistered','unregistered',['--input-path','direct'],0),
        ('removed','removed_target',[],0),('far','far_target',[],1),
        ('cancel','cancel_after_k',[],0),('repeat','repeat',[],1),
        ('empty','baseline',['--click-target','empty'],1 if ability in (1046,1049) else 0),('self','baseline',['--click-target','self'],1 if ability in (1046,1049) else 0)]
    cases.extend((f'effect{kind}','baseline',['--creature',str(kind),*(['--response','--ice-effect'] if ability==1241 else ['--response'] if ability==1240 else ['--armor-effect','--armor-visual'] if ability in (1046,1049) else ['--explosion-visual'] if ability==1045 else ['--mental-effect','--mental-visual'])],1)
                 for kind in (150,161,162,181,201,205,209))
    if ability in (1240,1241):
        cases.extend(('flight-'+change,'baseline',['--response','--target-x','4496','--effect-target-change',change,*(['--effect-change-tick','12'] if ability==1241 else [])],1)
                     for change in ('removed','dead','other-field','move-side','walk-away','run-away'))
    if selected:
        if not set(selected)<=set(r[0] for r in cases):raise ValueError('Unknown mental matrix case')
        cases=[r for r in cases if r[0] in selected]
    rows=[]
    for label,case,extra,count in cases:
        destination=output/label
        command=[sys.executable,'-X','utf8',str(Path(__file__).resolve()),case,'--ability',str(ability),
            '--knowledge-level',str(level),'--motion','--ticks','48','--input-path','left-click',
            '--output',str(destination),*(['--int-level','20'] if ability==1049 else []),*extra]
        run=subprocess.run(command,capture_output=True,text=True,encoding='utf-8',timeout=75)
        report=destination/f'{prefix}-{case}-result.json'
        data=json.loads(report.read_text(encoding='utf-8')) if report.is_file() else {}
        actions=data.get('parsed_actions',[])
        valid=len(actions)==count and all(a['kind']==4 and a['args']==[[7,ability],([255,None] if label=='empty' and ability in (1046,1049) else [5,1000007 if label=='self' and ability in (1046,1049) else TARGET_ID])]
            and a['path']==[] and a['motion_mode']==0 for a in actions)
        row=dict(label=label,exit=run.returncode,error=data.get('error'),expected_actions=count,
            actions=actions,input_contract=valid,report=str(report),
            sha256=hashlib.sha256(report.read_bytes()).hexdigest() if report.is_file() else None)
        if run.returncode and not row['error']:row['error']=run.stderr[-2000:]
        rows.append(row);print(json.dumps(dict(case=label,exit=run.returncode,input_contract=valid,error=row['error']),ensure_ascii=False),flush=True)
    result=dict(version='0.27.0',ability=ability,cases=rows,
        passed=all(r['exit']==0 and r['input_contract'] for r in rows))
    if not result['passed']:result['error']='mental native contract failed'
    (output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def main():
    global ABILITY, KNOWLEDGE
    cases = {"baseline": 51, "knowledge0": 51, "mp0": 0, "mp9": 9,
             "mp10": 10, "unregistered": 51, "dead_target": 51,
             "removed_target": 51, "far_target": 51, "repeat": 51,
             "empty_coordinate": 51, "removed_after_send": 51,
             "dead_after_send": 51, "replace_new_id": 51,
             "replace_same_id": 51, "cancel_after_k": 51,
             "cancel_after_send": 51}
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case',nargs='?',default='baseline',choices=cases)
    parser.add_argument('--output',type=Path,default=OUT)
    parser.add_argument('--ability',type=int,choices=(1020,1021,1040,1041,1042,1043,1044,1045,1046,1049,1240,1241,1271,1273),default=1040)
    parser.add_argument('--knowledge-level',type=int,default=None)
    parser.add_argument('--mp',type=int,default=None)
    parser.add_argument('--int-level',type=int,default=17)
    parser.add_argument('--leglock-effect',action='store_true')
    parser.add_argument('--ice-effect',action='store_true')
    parser.add_argument('--leglock-visual',action='store_true')
    parser.add_argument('--leglock-matrix',action='store_true')
    parser.add_argument('--armor-effect',action='store_true')
    parser.add_argument('--armor-visual',action='store_true')
    parser.add_argument('--explosion-visual',action='store_true')
    parser.add_argument('--mobility-walk-matrix',action='store_true')
    parser.add_argument('--mobility-matrix',action='store_true')
    parser.add_argument('--mobility-effect',action='store_true')
    parser.add_argument('--mobility-visual',action='store_true')
    parser.add_argument('--sight-matrix',action='store_true')
    parser.add_argument('--daylight-visual',action='store_true')
    parser.add_argument('--daylight-effect',action='store_true')
    parser.add_argument('--detect-effect',action='store_true')
    parser.add_argument('--detect-visual',action='store_true')
    parser.add_argument('--detect-matrix',action='store_true')
    parser.add_argument('--mental-effect',action='store_true')
    parser.add_argument('--mental-visual',action='store_true')
    parser.add_argument('--mental-matrix',action='store_true')
    parser.add_argument('--matrix-case',action='append')
    parser.add_argument('--creature',type=int,choices=(150,161,162,181,201,205,209),default=205)
    parser.add_argument('--motion',action='store_true')
    parser.add_argument('--ticks',type=int,default=0)
    parser.add_argument('--target-x',type=int)
    parser.add_argument('--response',action='store_true')
    parser.add_argument('--input-path',choices=('direct','left-click'),default='direct')
    parser.add_argument('--click-target',choices=('target','empty','self'),default='target')
    parser.add_argument('--clock',action='store_true')
    parser.add_argument('--reselect-after',type=int,default=None,
                        help='Actor ticks before selecting1040 and clicking again')
    parser.add_argument('--reselect-elapsed-ms',type=int,default=0,
                        help='Simulated time since first K, independent of actor updates')
    parser.add_argument('--effect-target-change',choices=('none','removed','dead','other-field','move-side','walk-away','run-away','remove-effect'),default='none')
    parser.add_argument('--effect-change-tick',type=int,default=2)
    args=parser.parse_args()
    if args.mobility_walk_matrix:return mobility_walk_matrix(args.output)
    if args.mobility_matrix:return mobility_matrix(args.output)
    if args.sight_matrix:return sight_matrix(args.output)
    if args.detect_matrix:return detect_matrix(args.output)
    if args.mental_matrix:return mental_matrix(args.output,args.ability,args.matrix_case)
    if args.leglock_matrix:return leglock_matrix(args.output,args.matrix_case)
    ABILITY=args.ability
    KNOWLEDGE={1020:2,1021:2,1240:13,1241:13,1271:14,1273:14}.get(ABILITY,3)
    if (args.mobility_effect or args.mobility_visual) and ABILITY not in (1021,1273):raise ValueError('Mobility requires1021/1273')
    if args.mobility_visual and not args.motion:raise ValueError('Mobility visual requires motion')
    if args.daylight_effect and ABILITY not in (1020,1271):raise ValueError('Sight probe requires1020 or1271')
    if (args.detect_effect or args.detect_visual) and ABILITY!=1044:raise ValueError('Detect Enemy requires1044')
    if args.daylight_visual and (ABILITY not in (1020,1271) or not args.motion):raise ValueError('Sight visual requires1020/1271 and motion')
    if args.detect_visual and not args.motion:raise ValueError('Detect Enemy visual requires motion')
    if args.explosion_visual and (ABILITY!=1045 or not args.motion):raise ValueError('Explosion visual requires1045 and motion')
    if args.armor_visual and (ABILITY not in (1046,1049) or not args.motion):raise ValueError('Armor/blade visual requires1046/1049 and motion')
    if args.armor_effect and ABILITY not in (1046,1049):raise ValueError('Armor/blade probe requires1046/1049')
    if args.armor_effect and ABILITY==1049 and not args.motion:raise ValueError('Blade damage-range probe requires original motion/item initialization')
    if args.ice_effect and ABILITY!=1241:raise ValueError('Ice effect requires1241')
    if args.leglock_effect and ABILITY!=1041:
        raise ValueError('Leglock effect requires ability1041')
    if args.leglock_visual and (ABILITY!=1041 or not args.motion):
        raise ValueError('Leglock visual requires ability1041 and motion metadata')
    if (args.mental_effect or args.mental_visual) and ABILITY not in (1042,1043):
        raise ValueError('Mental probes require ability1042 or1043')
    if args.mental_visual and not args.motion:raise ValueError('Mental visual requires motion metadata')
    if args.knowledge_level is not None and not 1<=args.knowledge_level<=100:
        raise ValueError('knowledge level must be1..100')
    if not 1<=args.int_level<=99:raise ValueError('INT must be1..99')
    if args.mp is not None and not 0<=args.mp<=args.int_level*3:
        raise ValueError('MP must fit initial INT maximum')
    if ABILITY!=1040 and args.output.resolve()==OUT.resolve():
        raise ValueError('New output directory required for another ability')
    if args.response and ABILITY not in (1040,1240,1241):
        raise ValueError('Projectile response requires1040/1240/1241')
    if not 0<=args.ticks<=240:raise ValueError('ticks must be between 0 and 240')
    if not 0<=args.effect_change_tick<=240:raise ValueError('change tick must be0..240')
    if args.ticks and not args.motion:raise ValueError('ticks require actual motion metadata')
    if args.response and not args.motion:raise ValueError('response requires motion metadata')
    if args.input_path=='left-click' and not args.motion:raise ValueError('click research requires motion metadata')
    if args.click_target!='target' and args.input_path!='left-click':raise ValueError('click target requires left-click input')
    if args.reselect_after is not None and (args.input_path!='left-click' or not 0<=args.reselect_after<=120):
        raise ValueError('reselection requires left-click and 0..120 actor ticks')
    if not 0<=args.reselect_elapsed_ms<=10000:raise ValueError('reselection elapsed time must be 0..10000ms')
    if args.effect_target_change!='none' and not (args.response or args.explosion_visual):raise ValueError('target change requires response')
    if args.motion and args.output.resolve()==OUT.resolve():
        raise ValueError('motion research needs a separate output directory')
    args.output.mkdir(parents=True,exist_ok=True)
    case=args.case
    target_x = args.target_x if args.target_x is not None else (4496 if case == "far_target" else 4240)
    result = {"version": "0.41.0", "case": case, "native_motion":args.motion,
              "target_definition":args.creature,
              "input_path":args.input_path,
              "source_exe_sha256": hashlib.sha256(MAIN.read_bytes()).hexdigest(),
              "ability": ABILITY, "knowledge": KNOWLEDGE, "online_flag": 1,
              "input_mp": cases[case] if args.mp is None else args.mp, "input_target_x": target_x,
              "input_knowledge_level":args.knowledge_level,
              "raster_total_budget": {"instructions": 20_000_000, "wall_seconds": 30},
              "post_setup_budget": {"instructions": 2_000_000, "wall_seconds": 30},
              "isolated_boundaries": [
                  "0x475150 animation asset lookup returns 0; native action builder and sender run",
                  "0x4a1853..0x4a188d knowledge rejection UI notice only, if hit",
                  "0x432900 in-memory capture; no host socket",
                  "NativeCodec/SkillCodec allocator, CRT time, visual refresh and text boundaries",
                  "install_path_imports Win32 RECT, atomic, CRT allocation boundaries"]}
    codec = None
    budget = None
    raster = None
    try:
        character = NativeProtocolTests().character()
        character["appearance"][2]=args.int_level
        character["mp"] = result['input_mp']
        if args.knowledge_level is not None:
            from skill_rules import EXPERIENCE
            character.setdefault('knowledge_xp',[100]*21)
            character['knowledge_xp'][KNOWLEDGE]=EXPERIENCE[args.knowledge_level]
        if args.motion:
            codec=CombatCodec()
            codec.construct()
            codec.read_into(serialize_player(character))
            codec.local_owner(character['object_id'])
            codec.call(0x43de40,0x58cc88,[codec.actor])
            codec.load_creature_sprites(220,sections=(30,70,210))
            codec.reading=False
            codec.call(0x4754b0,codec.actor,[0])
            codec.call(0x46a0f0,codec.actor,[220,30,0])
            result['isolated_boundaries'][0]='Original actor sprite section/frame/timing code; pixel and sound output isolated'
        else:
            codec, character = prepared(character)
        codec.reading = False
        # SkillCodec's compact class registry covers player220, item5 and
        # generic0. Extend its data fixture with the one real target class.
        for definition, kind, class_node in ((args.creature, 6, OBJ + 0x9300),
                                             (3, 3, OBJ + 0x9400)):
            codec.put(OBJ + 0x8000 + definition * 4, class_node)
            codec.put(class_node + 4, class_node + 0x10)
            codec.put(class_node + 0x10, class_node + 0x20)
            codec.put(class_node + 0x28, kind)
        player = codec.actor
        if case == "knowledge0":
            # The full reader promotes XP 0 to minimum level 1. A zero-level
            # actor is therefore a synthetic rejection boundary only.
            codec.put(player + 0x4620 + KNOWLEDGE * 4, 0)
            codec.put(player + 0x4674 + KNOWLEDGE * 4, 0)
            result["synthetic_knowledge0"] = True
        if codec.call(0x482a70, player) != args.int_level*3:
            raise RuntimeError("fixture MP does not match native maximum")
        raster = RasterProbe(codec)
        raster.prepare()
        install_path_imports(codec)
        field = raster.raster - 0x26c
        for offset, value in ((0x198, 8160), (0x19c, 8160), (0x1a8, 64),
                              (0x368, 0x1b00000), (0x200, 0x1b10000),
                              (0x204, 7), (0x208, 7)):
            codec.put(field + offset, value)
        codec.put(0x1b00000 + ((3696 >> 7) * 64 + (4208 >> 7)) * 4, player)
        codec.put(player + 0x34, field)
        codec.put(0x58cce4, field)
        npc = NativeProtocolTests().character()
        npc.update(object_id=TARGET_ID, npc=True, creature=args.creature, name=f"표적{args.creature}",
                   x=target_x, y=3696, z=8, hp=40, battle_mode=0,
                   appearance=[11, 14, 14, 12, 0, 9, 0, 4, 0, 0, 0, 0, 0])
        target = codec.call(0x4b6f90, OBJ + 0x60000, [6, 0])
        read_into(codec, target, serialize_player(npc))
        if args.motion:
            codec.load_creature_sprites(args.creature)
            codec.load_sounds(args.creature)
            codec.reading=False
            codec.call(0x4754b0,target,[0])
            codec.call(0x46a0f0,target,[args.creature,30,0])
        codec.put(target + 0x34, field)
        codec.put(0x1b00000 + ((3696 >> 7) * 64 + (target_x >> 7)) * 4, target)
        codec.call(0x4c2b00, 0x58dd1c, [target])
        result["target_lookup"] = hex(codec.call(0x464f80, field, [TARGET_ID]))
        result["raster_blocked"] = {"player": raster.rectangle(4208, 3696),
                                    "target": raster.rectangle(target_x, 3696)}
        result["target_pointer"] = hex(target)
        result["player_pointer"] = hex(player)
        ui = OBJ + 0xc000
        codec.put(ui + 0x1190, OBJ + 0xd800)
        codec.put(OBJ + 0xd800, 0)
        codec.capture_transport()
        if ABILITY in (1020,1021,1044,1271,1273):
            # WUI_NOW reads this captured optional sound CString before queueing.
            # Reuse k_probe's valid empty CString boundary; no host sound output.
            codec.put(0x1300000+ABILITY*336+12,OBJ+0xef0c)
            result['immediate_sound_boundary']='Captured optional CString replaced with valid empty string; input and requirement code unchanged'
        if ABILITY in (1041,1042,1043,1045,1240,1241) and args.click_target=='self':
            result['self_notice_boundary']=[]
            def self_notice(uc,_pc,_size,_unused):
                # Selection and outbound24b have already run. The isolated
                # chat/status rendering helper has no request or state logic.
                result['self_notice_boundary'].append(hex(codec.get(uc.reg_read(UC_X86_REG_ESP))))
                codec.ret(16,0) # Original489e60 ends at48a26c with ret16.
            codec.uc.hook_add(UC_HOOK_CODE,self_notice,begin=0x489e60,end=0x489e60)
        result["visual_asset_stub_hits"] = []
        def skip_unloaded_animation_asset(uc, _pc, _size, _unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            result["visual_asset_stub_hits"].append(
                {"object": hex(uc.reg_read(UC_X86_REG_ECX)),
                 "return_pc": hex(codec.get(sp)),
                 "args": [hex(codec.get(sp + offset)) for offset in (4, 8, 12)]})
            # The archived image has no initialized animation resource graph.
            # This is the same bounded visual-asset boundary used by H-A-18;
            # action selection, queueing, serializer and sender remain native.
            codec.ret(12, 0)
        if not args.motion:
            codec.uc.hook_add(UC_HOOK_CODE, skip_unloaded_animation_asset,
                              begin=0x475150, end=0x475150)
        result["knowledge_rejection_ui_stub_hits"] = 0
        def skip_knowledge_rejection_notice(uc, _pc, _size, _unused):
            # 4a184a compared the actual actor knowledge level already.
            # 4a1853..4a188d only builds an uninitialized UI notice.
            result["knowledge_rejection_ui_stub_hits"] += 1
            uc.reg_write(UC_X86_REG_EIP, 0x4a188e)
        codec.uc.hook_add(UC_HOOK_CODE, skip_knowledge_rejection_notice,
                          begin=0x4a1853, end=0x4a1853)
        result['cooldown_notice_skips']=0
        def cooldown_notice(uc,_pc,_size,_unused):
            # The original 48d950/4a18e5 timer decision has already run.
            # Skip only the notification construction, not its rejection.
            result['cooldown_notice_skips']+=1
            uc.reg_write(UC_X86_REG_EIP,0x4a1a0f)
        codec.uc.hook_add(UC_HOOK_CODE,cooldown_notice,begin=0x4a1981,end=0x4a1981)
        probe_clock={'now':1000}
        if args.reselect_after is not None:
            codec.put(0x50e68c,0x50d760)
            codec.uc.hook_add(UC_HOOK_CODE,lambda *_:codec.ret(0,probe_clock['now']),
                              begin=0x50d760,end=0x50d760)
        budget = Budget(codec)
        result["before_k"] = state(codec, target)
        result["k_return"] = codec.call(0x4a1760, player, [ABILITY])
        result["after_k"] = state(codec, target)
        result["outbound_after_k"] = [packet.hex() for packet in codec.outbound]
        if case == "cancel_after_k":
            if args.input_path=='left-click':
                handler,cursor=install_click_fixture(codec,character,target,field,target_x,result)
                codec.call(0x4c1df0,handler,[56])
                result['cancel_input']='Native command56 dispatch4c1df0; physical key binding not exercised'
            else:
                codec.call(0x47e620, player)
            result["after_cancel"] = state(codec, target)
            result["continuation_skipped"] = "selection cancellation invoked after K"
        elif codec.get(0x5562c4) != ABILITY:
            result["continuation_skipped"] = f"K did not select ability {ABILITY}"
        else:
            if case == "dead_target":
                codec.put(target + 0x66, 0, 2)
            elif case == "removed_target":
                codec.call(0x468810, target)
                result["lookup_after_removal"] = hex(codec.call(0x464f80, field, [TARGET_ID]))
            elif case in ("replace_new_id", "replace_same_id"):
                codec.call(0x468810, target)
                replacement_id = TARGET_ID + (1 if case == "replace_new_id" else 0)
                replacement_wire = dict(npc, object_id=replacement_id)
                replacement = codec.call(0x4b6f90, OBJ + 0x70000, [6, 0])
                read_into(codec, replacement, serialize_player(replacement_wire))
                codec.put(replacement + 0x34, field)
                codec.put(0x1b00000 + ((3696 >> 7) * 64 + (target_x >> 7)) * 4,
                          replacement)
                codec.call(0x4c2b00, 0x58dd1c, [replacement])
                result["replacement"] = {
                    "pointer": hex(replacement), "id": replacement_id,
                    "old_id_lookup": hex(codec.call(0x464f80, field, [TARGET_ID])),
                    "new_id_lookup": hex(codec.call(0x464f80, field, [replacement_id]))}
            typed_target = OBJ + 0xe100
            typed_coordinate = OBJ + 0xe200
            codec.call(0x4b4180, typed_target)
            typed_id = TARGET_ID + 17 if case == "unregistered" else TARGET_ID
            codec.call(0x4b44b0, typed_target, [typed_id])
            codec.call(0x4b4180, typed_coordinate)
            if case != "empty_coordinate":
                codec.call(0x4b44c0, typed_coordinate, [target_x, 3696, 8])
            result["typed_target_hex"] = codec.uc.mem_read(typed_target, 16).hex()
            result["typed_coordinate_hex"] = codec.uc.mem_read(typed_coordinate, 16).hex()
            if args.input_path=='left-click':
                hover={'target':target,'empty':0,'self':player}[args.click_target]
                handler,cursor=install_click_fixture(codec,character,hover,field,target_x,result)
                result['click_return']=codec.call(0x4bb590,handler,[0,*cursor])
                result['after_click_down']=state(codec,target)
                codec.call(0x4bcd30,handler,[0,*cursor])
                result['after_click_up']=state(codec,target)
            else:
                result["continuation_return"] = codec.call(0x47e040, player,
                                                           [typed_target, typed_coordinate])
            result["after_continuation"] = state(codec, target)
            result["outbound_after_continuation"] = [packet.hex() for packet in codec.outbound]
            if args.reselect_after is not None:
                result['reselect_ticks']=[]
                for tick in range(args.reselect_after):
                    budget.phase='before_reselect';budget.actor_tick=tick
                    codec.call(0x484b00,player,[0])
                    result['reselect_ticks'].append(dict(tick=tick,**state(codec,target)))
                probe_clock['now']=1000+args.reselect_elapsed_ms
                budget.phase='reselect';budget.actor_tick=None
                result['reselect_elapsed_ms']=args.reselect_elapsed_ms
                codec.call(0x4a1760,player,[ABILITY])
                result['after_reselect']=state(codec,target)
                codec.call(0x4bb590,handler,[0,*cursor])
                codec.call(0x4bcd30,handler,[0,*cursor])
                result['after_reselect_click']=state(codec,target)
                result['outbound_after_reselect']=[packet.hex() for packet in codec.outbound]
            if case == "repeat":
                if args.input_path=='left-click':
                    result['repeat_return']=codec.call(0x4bb590,handler,[0,*cursor])
                    codec.call(0x4bcd30,handler,[0,*cursor])
                else:
                    result["repeat_return"] = codec.call(0x47e040, player,
                                                          [typed_target, typed_coordinate])
                result["after_repeat"] = state(codec, target)
            elif case == "cancel_after_send":
                codec.call(0x47e620, player)
                result["after_cancel"] = state(codec, target)
            elif case in ("removed_after_send", "dead_after_send"):
                if case == "removed_after_send":
                    codec.call(0x468810, target)
                else:
                    codec.put(target + 0x66, 0, 2)
                result["after_lifetime_change"] = state(codec, target)
                result["lookup_after_lifetime_change"] = hex(
                    codec.call(0x464f80, field, [TARGET_ID]))
            result['ticks']=[]
            for tick in range(args.ticks):
                budget.phase='actor_update';budget.actor_tick=tick
                codec.reading=False
                codec.call(0x484b00,player,[0])
                result['ticks'].append(dict(tick=tick,**state(codec,target)))
            if args.response:
                budget.phase='response';budget.actor_tick=None
                if ABILITY==1241:
                    response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change,
                        effect=88,ability=1241,sfx=((50,'SI_ICEARROW','icearrow'),
                            (54,'SI_ICEARROW1','icearrow1')),expected_vtable=0x510cbc,change_tick=args.effect_change_tick)
                elif ABILITY==1240:
                    response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change,
                        effect=98,ability=1240,sfx=((83,'SI_FIREBALL2','fireball2'),
                            (44,'SI_FIREBALL','fireball'),(45,'SI_FIREBALL_SUB','fireballSub'),
                            (37,'SI_EXPLOSION3','explosion3')),expected_vtable=0x5106b8)
                else:
                    response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change)
        if args.leglock_effect:leglock_effect_probe(codec,character,target,result)
        if args.ice_effect:ice_effect_probe(codec,character,target,result)
        if args.mental_effect:mental_effect_probe(codec,character,target,result,ABILITY)
        if args.armor_effect:armor_effect_probe(codec,character,target,result,ABILITY)
        if args.detect_effect:detect_effect_probe(codec,character,target,result)
        if args.daylight_effect:daylight_effect_probe(codec,character,result)
        if args.mobility_effect:mobility_effect_probe(codec,character,result)
        if args.mobility_visual:
            response_probe(codec,character,character['object_id'],character['x'],player,result,args.ticks,'none',
                effect=158 if ABILITY==1021 else 202,ability=ABILITY,
                sfx=((62,'SI_TROT','trot'),) if ABILITY==1021 else ((101,'SI_SOUL_WHITEHORSE','SoulWhiteHorse'),),
                expected_vtable=None,expected_origin='target')
        if args.detect_visual:
            response_probe(codec,character,character['object_id'],character['x'],player,result,args.ticks,'none',
                effect=141,ability=1044,sfx=((67,'SI_DETECT_ENEMY','detectEnemy'),),
                expected_vtable=0x510ae8,expected_origin='target')
        if args.explosion_visual:
            response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change,
                effect=146,ability=1045,sfx=tuple((34+i,f'SI_EXPLOSION{i}',f'explosion{i}') for i in range(1,5))+((39,'SI_FIRE','fire'),),
                expected_vtable=0x510598,expected_origin='target')
            initial=result['response_effects'][0]['objects'][0]
            assert initial['frame_pointer']!='0x0' and initial['animation_active']==1
            assert initial['motion'][0] in (35,36,37,38)
        if args.daylight_visual:
            response_probe(codec,character,character['object_id'],character['x'],player,result,args.ticks,'none',
                effect=140 if ABILITY==1020 else 200,ability=ABILITY,
                sfx=((47,'SI_DAYLIGHT','daylight'),) if ABILITY==1020 else ((105,'SI_SOUL_BAT','SoulBat'),),
                expected_vtable=None,expected_origin='target')
        if args.armor_visual:
            response_probe(codec,character,character['object_id'] if args.click_target=='self' else TARGET_ID,
                character['x'] if args.click_target=='self' else target_x,player if args.click_target=='self' else target,result,args.ticks,args.effect_target_change,
                effect=152 if ABILITY==1046 else 153,ability=ABILITY,
                sfx=((40,'SI_POWER_ARMOR','powerarmor'),) if ABILITY==1046 else ((41,'SI_POWER_BLADE','powerblade'),),
                expected_vtable=0x5109b8 if ABILITY==1046 else 0x510a18,expected_origin='target')
        if args.leglock_visual:
            response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change,
                effect=76,ability=1041,sfx=((65,'SI_LEGLOCK','leglock'),),
                expected_vtable=0x510ae8,expected_origin='target')
        if args.mental_visual:
            response_probe(codec,character,TARGET_ID,target_x,target,result,args.ticks,args.effect_target_change,
                effect=138 if ABILITY==1042 else 78,ability=ABILITY,
                sfx=((60,'SI_CONFUSION','confusion'),) if ABILITY==1042 else ((49,'SI_ENERVATION','enervation'),),
                expected_vtable=0x510a88 if ABILITY==1042 else 0x510ae8,expected_origin='target')
            initial=result['response_effects'][0]['objects'][0]
            assert initial['frame_pointer']!='0x0' and initial['animation_active']==1
            assert initial['motion'][0]==(60 if ABILITY==1042 else 49)
        if args.clock:clock_probe(codec,result)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        if codec is not None:
            result["halt_pc"] = hex(codec.uc.reg_read(UC_X86_REG_EIP))
            result["recent"] = list(codec.recent)
            stack=codec.uc.reg_read(UC_X86_REG_ESP)
            result['fault_stack']=[hex(codec.get(stack+4*i)) for i in range(24)]
    if raster is not None:
        result["raster_total_instructions"] = raster.instructions
    if codec is not None and hasattr(codec, "outbound"):
        result["outbound_at_end"] = [packet.hex() for packet in codec.outbound]
        result["parsed_actions"] = [
            {key: action[key] for key in ("x", "y", "motion_mode", "kind", "args", "path")}
            for packet in codec.outbound if packet[:4] == struct.pack("<I", 0x231)
            for action in (parse_action(packet),)]
    if codec is not None and "target_pointer" in result:
        result["state_at_end"] = state(codec, int(result["target_pointer"], 16))
    if codec is not None:
        result["end_pc"] = hex(codec.uc.reg_read(UC_X86_REG_EIP))
        if args.motion:
            result['sprites']=codec.sprite_records
            result['motions']=codec.motion_calls
            result['sounds']=codec.sounds
    result["end_reason"] = "fault_or_exception" if "error" in result else "normal"
    if budget is not None:
        result["instructions"] = budget.instructions
        result["faults"] = budget.faults
        result["edges"] = budget.edges
    prefix={1020:'daylight',1021:'trot',1271:'bat-soul',1273:'horse-soul',1040:'fireball',1240:'pashat-fireball',1241:'ice-arrow',1041:'leglock',1042:'confusion',1043:'enervation',1044:'detect-enemy',1045:'explosion',1046:'power-armor',1049:'power-blade'}[ABILITY]
    (args.output / f"{prefix}-{case}-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                  encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    raise SystemExit(1 if 'error' in main() else 0)
