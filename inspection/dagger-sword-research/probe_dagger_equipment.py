"""Bounded isolated dagger-50 live item, equipment and selector probe.

Uses preserved Main.exe in Unicorn. No game GUI, real save or host socket.
Version: 1.11.0. Original melee/bow equipment, requirements and sprite motion.
"""
import argparse
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools/pydeps"), str(ROOT / "tools"),
                str(ROOT / "inspection/equipment-research")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP

from native_codec import NativeCodec, OBJ
from probe_equipment import RecomputeCodec, dispatch, fixture, native_player, pick, place, snapshot
from world_protocol import UNASSIGNED_ID, event, serialize_player
from test_native_protocol import NativeProtocolTests
from resource_catalog import read_archive, tokenize, provenance

OUT = Path(__file__).resolve().parent
DAGGER = 50
OID = 2_000_300
ONE_HANDED_SWORDS = (47, 48, 50, 51, 53, 54, 55, 56, 57, 58, 59)
TWO_HANDED_SWORDS = (49, 52, 60)
AXES = (10, 12, 13, 11, 14, 61)
CLUBS = (18, 15, 19, 21, 17, 20, 22, 16)
STAFFS = (23, 24, 25)
BLUNTS = CLUBS + STAFFS
SPEARS = (44, 46, 45, 41, 40, 42, 43)
BOWS = (30, 28, 27, 29, 26, 32, 31, 33, 34)
SEX = 0


def original_requirements(definition):
    data = (ROOT / "runtime/Arcane.res").read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha != "43a00de1d7f072c5df8fa28e4f0f2ebf7e021987bb4b0a94a0c7f94e987399a6":
        raise ValueError("unrecognized original resource")
    archive = read_archive(data)
    symbols = {r[1]['value']: r[2]['value'] for r in tokenize(archive['definearcane.h']['raw'])
               if len(r) == 3 and r[0]['value'] == '#define'}
    rows = [r for r in tokenize(archive['property.inc']['raw'])
            if len(r) == 79 and symbols.get(r[0]['value']) == str(definition)]
    if len(rows) != 1:
        raise ValueError("missing or ambiguous sword property")
    row = rows[0]
    axe = definition in AXES
    blunt = definition in BLUNTS
    spear = definition in SPEARS
    bow = definition in BOWS
    excluded = bow or spear or definition in TWO_HANDED_SWORDS or axe and definition != 10 or definition in (17,20,22,16)+STAFFS
    kind = 'IK_WPN_BOW' if bow else 'IK_WPN_SPEAR' if spear else 'IK_WPN_STAFF' if definition in STAFFS else 'IK_WPN_CLUB' if blunt else 'IK_WPN_AXE' if axe else 'IK_WPN_SWD'
    knowledge = 'KNOW_BOW' if bow else 'KNOW_SPEAR' if spear else 'KNOW_BLUNT' if blunt else 'KNOW_AXE' if axe else 'KNOW_SWORD'
    if definition not in ONE_HANDED_SWORDS+TWO_HANDED_SWORDS+AXES+BLUNTS+SPEARS+BOWS or [
            row[i]['value'] for i in (8, 43, 47, 50, 51)] != [
            kind, knowledge, 'IK_WEAPON', 'EQP_WEAPON',
            'EQP_SHIELD' if excluded else '=']:
        raise ValueError("not a supported ordinary weapon with the expected exclusion")
    knowledge_symbols = {r[1]['value']:r[2]['value'] for r in
                         tokenize(archive['defineknowledge.h']['raw'])
                         if len(r)==3 and r[0]['value']=='#define'}
    return dict(symbol=row[0]['value'], name=row[1]['value'],
                strength=int(row[26]['value']), sword=int(row[44]['value']),
                level=int(row[44]['value']),
                knowledge_id=int(knowledge_symbols[row[43]['value']]),
                knowledge_symbol=row[43]['value'], original_price=int(row[23]['value']),
                ammo=int(symbols[row[49]['value']]) if bow else None,
                excluded_slot=17 if excluded else None,
                provenance=provenance(sha, 'property.inc', archive['property.inc'], row))


class Budget:
    def __init__(self, codec):
        self.codec = codec
        self.instructions = 0
        self.deadline = time.monotonic() + 30
        self.faults = []
        self.edges = []
        codec.uc.hook_add(UC_HOOK_CODE, self.tick)
        codec.uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)

    def tick(self, uc, pc, _size, _unused):
        self.instructions += 1
        if self.instructions > 5_000_000 or time.monotonic() > self.deadline:
            raise RuntimeError(f"dagger equipment budget at {pc:#x}")
        if pc in (0x47c590, 0x47c737, 0x4754b0, 0x481970, 0x46d500):
            sp = uc.reg_read(UC_X86_REG_ESP)
            self.edges.append({"pc": hex(pc), "return_pc": hex(self.codec.get(sp))})

    def invalid(self, uc, access, address, size, value, _unused):
        self.faults.append({"pc": hex(uc.reg_read(UC_X86_REG_EIP)),
                            "access": access, "address": hex(address), "size": size})
        return False


def main():
    required = original_requirements(DAGGER)
    body = NativeCodec().player({0x20: (5, 2), 0x22: (DAGGER, 2), 0x48: OID,
                                 0x9c: (1, 2), 0x9e: (5, 1)}, address=0x46da20)
    ch = NativeProtocolTests().character(sex=SEX)
    if DAGGER in AXES:
        ch['appearance'][10] = 6
    elif DAGGER in BLUNTS:
        ch['appearance'][10] = 1
    elif DAGGER in SPEARS:
        ch['appearance'][10] = 7
    ch['appearance'][0] = max(ch['appearance'][0], required['strength'])
    table = json.loads((ROOT / 'arcane/data/stat-table.json').read_text())
    ch['knowledge_xp'] = [table[1][0]] * 21
    ch['knowledge_xp'][required['knowledge_id']] = table[required['level']][0]
    c, character, player, _, _, _, ui, bag, quick, eq = fixture(serialize_player(ch))
    budget = Budget(c)
    c.reading = False
    # Visual dirty/UI allocation only. Item creation, container, selector and
    # recomputation execute in the original x86.
    for address in (0x468f70, 0x468ad0):
        c.uc.hook_add(UC_HOOK_CODE, lambda *_: c.ret(0), begin=address, end=address)
    c.call(0x481970, OBJ)
    result = {"version": "1.11.0", "sex": SEX, "original_requirements": required, "source_exe_sha256": hashlib.sha256(
                  (ROOT / "inspection/extracted/Program_Executable_Files/Main.exe").read_bytes()).hexdigest(),
              "definition": DAGGER, "zero_memory_item_body_hex": body.hex(),
              "item_body_length": len(body),
              "definition_fields": {hex(o): c.get(0x1300000 + DAGGER * 336 + o)
                                    for o in (0x74, 0x78, 0x80, 0x84, 0x88, 0x8c, 0x94,
                                              0xc4, 0xc8, 0x10c, 0x11c, 0x120, 0x128)},
              "states": {}}

    def state(name, item):
        selected = c.call(0x47c590, OBJ)
        row = snapshot(c, OID, item, ui, bag, quick, eq)
        row.update({"selected_weapon": hex(selected),
                    "selected_is_dagger": selected == item,
                    "weapon_slot_pointer": hex(c.get(eq + 16 * 4)),
                    "attack_cache": c.get(OBJ + 0x48d4),
                    "defense_cache": c.get(OBJ + 0x48d8),
                    "attack_aggregate": c.call(0x481b20, OBJ),
                    "defense_aggregate": c.call(0x481c70, OBJ),
                    "animation_weapon_index": int.from_bytes(c.uc.mem_read(OBJ + 0x3d06, 2), "little")})
        result["states"][name] = row

    def reload(wire, container, slot):
        fresh, _, _, _, item, _, _, _, _, _ = fixture(wire, container, slot)
        fresh.reading = False
        fresh.call(0x481970, OBJ)
        selected = fresh.call(0x47c590, OBJ)
        row = {"exact_full_reader_writer": native_player(fresh) == wire,
               "selected_weapon_definition": int.from_bytes(fresh.uc.mem_read(selected + 0x22, 2), "little"),
               "selected_is_dagger": selected == item,
               "cached_attack": fresh.get(OBJ + 0x48d4),
               "cached_defense": fresh.get(OBJ + 0x48d8),
               "definition_initializer_calls": fresh.item_definition_init_calls}
        try:
            row["attack_value_vs_205"] = fresh.call(0x47fe10, OBJ, [205])
        except Exception as exc:
            row["attack_value_vs_205_error"] = f"{type(exc).__name__}: {exc}"
            row["halt_pc"] = hex(fresh.uc.reg_read(UC_X86_REG_EIP))
        return row

    try:
        grant = event(player, 0x21, struct.pack("<6I", UNASSIGNED_ID, OID, DAGGER, 1, player, 5))
        result["live21_hex"] = grant.hex()
        dispatch(c, player, [grant])
        item = c.get(bag + 4)
        if not item or c.get(item + 0x48) != OID:
            raise RuntimeError("native live21 did not create dagger in bag slot 1")
        state("bag", item)
        bag_wire = native_player(c)
        (OUT / "dagger-bag-full.bin").write_bytes(bag_wire)
        marker = struct.pack("<IH", OID, DAGGER)
        bag_body = bag_wire[bag_wire.index(marker):bag_wire.index(marker) + len(body)]
        result["bag_wire"] = {"length": len(bag_wire),
                              "sha256": hashlib.sha256(bag_wire).hexdigest(),
                              "body_offset": bag_wire.index(marker),
                              "native_live_item_body_hex": bag_body.hex()}
        pick(c, player, OID, item, DAGGER)
        state("bag_held", item)
        place(c, player, OID, 1, 16, 1)
        state("equipped", item)
        equip_wire = native_player(c)
        (OUT / "dagger-equipped-full.bin").write_bytes(equip_wire)
        equip_body = equip_wire[equip_wire.index(marker):equip_wire.index(marker) + len(body)]
        result["equipped_wire"] = {"length": len(equip_wire),
                                   "sha256": hashlib.sha256(equip_wire).hexdigest(),
                                   "body_offset": equip_wire.index(marker),
                                   "native_item_body_matches_bag": equip_body == bag_body}
        result["reloaded"] = {"bag": reload(bag_wire, "bag", 1),
                              "equipped": reload(equip_wire, "equipment", 16)}
        pick(c, player, OID, item, DAGGER)
        state("equipped_held", item)
        dispatch(c, player, [event(player, 0x39, struct.pack("<II", OID, 1)),
                            event(player, 0x20, struct.pack("<IIIII", UNASSIGNED_ID,
                                                            UNASSIGNED_ID, DAGGER, 1, player)),
                            event(player, 0x0e, struct.pack("<IIBBBB", OID,
                                                            UNASSIGNED_ID, 0, 1, 16, 3))])
        state("cancelled", item)
        pick(c, player, OID, item, DAGGER)
        state("unequip_held", item)
        place(c, player, OID, 0, 0, 3)
        state("unequipped", item)
        result["final_bag_wire_matches_initial"] = native_player(c) == bag_wire
        result["registry_pointer"] = hex(c.call(0x4cca00, 0x58cd28, [OID]))
        result["item_pointer"] = hex(item)
        result["requirements"] = {
            "effective_req_str_x10": c.call(0x482540, OBJ, [item, 0x44, 0]),
            "effective_req_sword_x10": c.call(0x482540, OBJ, [item, 0x47, 0]),
            "matrix": []}
        for strength in (required['strength'] - 1, required['strength']):
            for sword in (required['sword'] - 1, required['sword']):
                c.put(OBJ + 0x45f8, strength)
                c.put(OBJ + 0x4620 + required['knowledge_id'] * 4, sword)
                result["requirements"]["matrix"].append({"strength": strength,
                    "sword_level": sword, "native_481680": c.call(0x481680, OBJ, [item])})
        c.put(OBJ + 0x45f8, 15)
        c.put(OBJ + 0x4620 + required['knowledge_id'] * 4, 0)

        both, _, _, _, dagger, _, both_ui, both_bag, _, both_eq = fixture(
            equip_wire, "equipment", 16)
        both_budget = Budget(both)
        both.reading = False
        for address in (0x468f70, 0x468ad0):
            both.uc.hook_add(UC_HOOK_CODE, lambda *_: both.ret(0), begin=address, end=address)
        buckler_oid = OID + 1
        dispatch(both, player, [event(player, 0x21, struct.pack(
            "<6I", UNASSIGNED_ID, buckler_oid, 113, 1, player, 5))])
        buckler = both.get(both_bag + 4)
        pick(both, player, buckler_oid, buckler, 113)
        place(both, player, buckler_oid, 1, 17, 1)
        both_wire = native_player(both)
        (OUT / "dagger-buckler-equipped-full.bin").write_bytes(both_wire)
        result["dagger_with_buckler"] = {
            "forced_authoritative_events": True,
            "source_excluded_slot": required['excluded_slot'],
            "weapon_slot": hex(both.get(both_eq + 16 * 4)),
            "shield_slot": hex(both.get(both_eq + 17 * 4)),
            "selected_weapon_is_dagger": both.call(0x47c590, OBJ) == dagger,
            "defense_cache": both.get(OBJ + 0x48d8),
            "defense_aggregate": both.call(0x481c70, OBJ),
            "buckler_owner": hex(both.get(buckler + 0x98)),
            "buckler_registry": hex(both.call(0x4cca00, 0x58cd28, [buckler_oid])),
            "wire_length": len(both_wire),
            "wire_sha256": hashlib.sha256(both_wire).hexdigest(),
            "reloaded": reload(both_wire, "equipment", 16),
            "instructions": both_budget.instructions,
            "faults": both_budget.faults}
        assert len(body) == 43
        assert result['equipped_wire']['native_item_body_matches_bag']
        assert result['final_bag_wire_matches_initial']
        assert all(r['exact_full_reader_writer'] for r in result['reloaded'].values())
        assert result['reloaded']['equipped']['selected_weapon_definition'] == DAGGER
        assert result['requirements']['effective_req_str_x10'] == required['strength'] * 10
        assert result['requirements']['effective_req_sword_x10'] == required['sword'] * 10
        assert [r['native_481680'] for r in result['requirements']['matrix']] == [0, 0, 0, 1]
        assert both.get(both_eq + 17 * 4) == buckler
        assert result['dagger_with_buckler']['selected_weapon_is_dagger']
        assert result['dagger_with_buckler']['reloaded']['exact_full_reader_writer']
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["halt_pc"] = hex(c.uc.reg_read(UC_X86_REG_EIP))
        result["recent"] = c.recent
    result["instructions"] = budget.instructions
    result["faults"] = budget.faults
    result["edges"] = budget.edges
    (OUT / "dagger-equipment-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                       encoding="utf-8")
    print(json.dumps({k: result.get(k) for k in ("error", "halt_pc", "instructions", "faults",
                                                "item_body_length", "states", "bag_wire", "equipped_wire",
                                                "reloaded", "requirements", "dagger_with_buckler",
                                                "final_bag_wire_matches_initial")}, ensure_ascii=False, indent=2))
    return not result.get('error') and not result['faults']


def attack_motion(definition, directory):
    """Run remote hero attacks with preserved sprite timing; no pixels/audio OS calls."""
    sys.path.insert(0,str(ROOT/'inspection/combat-research'))
    from probe_native_combat import CombatCodec
    c=CombatCodec()
    # Original sprite.inc declares both hero definitions as OT_MOVER. The
    # inherited minimal factory fixture registers only male220 by default.
    c.put(OBJ+0x8000+4*221,c.get(OBJ+0x8000+4*220))
    player=NativeProtocolTests().character();player['z']=0
    owner=c.construct();c.read_into(serialize_player(player));c.local_owner(player['object_id'])
    target=c.construct();c.read_into((directory/'dagger-equipped-full.bin').read_bytes())
    identity=50000001
    c.put(target+0x48,identity);c.put(target+4,4240);c.put(target+8,3696);c.put(target+12,0)
    c.put(target+0xa4,0,1);c.call(0x4c2b00,0x58dd1c,[target]);c.actor=owner
    # A sword attacking a nearby monster. Attacking the local owner instead
    # enters the unrelated PvP warning/UI renderer, which this probe omits.
    victim_id=50000002
    c.put(OBJ+0x8000+4*205,c.get(OBJ+0x8000+4*220))
    victim=c.construct()
    c.read_into(serialize_player(dict(player,npc=True,creature=205,
                                    object_id=victim_id,name='Fowl')))
    c.call(0x4c2b00,0x58dd1c,[victim]);c.actor=owner
    avatar=int.from_bytes(c.uc.mem_read(target+0x20,2),'little')
    assert avatar in (220,221),avatar
    c.load_sounds(avatar)
    archive=read_archive((ROOT/'runtime/Arcane.res').read_bytes())
    symbol=original_requirements(definition)['symbol']
    row=next(r for r in tokenize(archive['property.inc']['raw']) if r and r[0]['value']==symbol)
    prop=0x1300000+definition*336
    for offset,token in zip((0x0c,0x10,0x14,0x18),row[74:78]):
        assert token['kind']=='string'
        raw=token['value'].encode('cp949');block=c.allocate(12+len(raw)+1)
        c.uc.mem_write(block,struct.pack('<III',1,len(raw),len(raw))+raw+b'\0')
        c.put(prop+offset,block+12)
    item=c.get(c.get(target+0x41b0)+16*4)
    c.reading=False;c.call(0x4754b0,target,[item])
    style=int.from_bytes(c.uc.mem_read(target+0x3d06,2),'little')
    c.load_creature_sprites(avatar,{30+style,70+style,130+style})
    c.motion_calls.clear();c.call(0x475150,target,[30+style,0,0])
    writer=NativeProtocolTests();writer.codec=NativeCodec()
    request=writer.native_action(1,args=[(5,victim_id)])
    wire=struct.pack('<HH',4240,3696)+request[8:]
    c.capture_transport()
    try:
        c.dispatch(player['object_id'],[event(identity,0x14,wire)])
    except Exception:
        print('motion dispatch failure',hex(c.uc.reg_read(UC_X86_REG_EIP)),list(c.recent),flush=True)
        raise
    c.reading=False
    frames=[]
    for _ in range(48):
        c.call(0x484b00,target,[0]);frames.append(list(c.uc.mem_read(target+0x22,4)))
    motions=[r[1] for r in c.motion_calls if r[0]==target]
    result=dict(definition=definition,avatar=avatar,style=style,motions=motions,frames=frames,
                sounds=c.sounds,sprites=c.sprite_records,outbound=[w.hex() for w in c.outbound])
    (directory/'sword-attack-motion.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    assert motions==[30+style,130+style,70+style],result
    assert len({r[2] for r in frames if r[0]==130+style})>=5 and frames[-1][0]==70+style,result
    assert c.outbound==[] and c.get(target+0x3ca8)==0,result
    hero_row=next(r for r in tokenize(archive['property.inc']['raw'])
                  if r and r[0]['value']==('CI_MALE' if avatar==220 else 'CI_FEMALE'))
    expected_sounds=([hero_row[60]['value']] if definition in BOWS
                     else [row[74]['value'],hero_row[60]['value']])
    assert [r[0] for r in c.sounds]==expected_sounds,result
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definition", type=int, choices=ONE_HANDED_SWORDS+TWO_HANDED_SWORDS+AXES+BLUNTS+SPEARS+BOWS, default=50)
    parser.add_argument("--all-one-handed", action="store_true", help="Compare all 11 swords in separate result directories")
    parser.add_argument("--all-two-handed", action="store_true", help="Compare the 3 ordinary two-handed swords")
    parser.add_argument("--all-axes", action="store_true", help="Compare six original axes, including the pickaxe")
    parser.add_argument("--all-blunts", action="store_true", help="Compare eight clubs and three staffs")
    parser.add_argument("--all-spears", action="store_true", help="Compare seven original two-handed spears")
    parser.add_argument("--all-bows", action="store_true", help="Compare five bows and four crossbows")
    parser.add_argument("--sex", type=int, choices=(0,1), default=0)
    parser.add_argument("--attack-inputs", action="store_true", help="Also verify original close-target attack requests; no animation asset lookup")
    parser.add_argument("--attack-motions", action="store_true", help="Also replay remote hero attacks using original sprite timing")
    parser.add_argument("--output", type=Path, help="New output directory; default keeps legacy paths")
    args = parser.parse_args()
    DAGGER = args.definition
    SEX = args.sex
    if sum((args.all_one_handed,args.all_two_handed,args.all_axes,args.all_blunts,args.all_spears,args.all_bows))>1:
        parser.error('choose one weapon-family matrix')
    if args.output is not None:
        OUT = args.output.resolve()
        OUT.mkdir(parents=True, exist_ok=False)
    if args.all_one_handed or args.all_two_handed or args.all_axes or args.all_blunts or args.all_spears or args.all_bows:
        if args.output is None:
            parser.error('--all-one-handed requires a new --output directory')
        parent = OUT
        outcomes = []
        definitions = BOWS if args.all_bows else SPEARS if args.all_spears else BLUNTS if args.all_blunts else AXES if args.all_axes else TWO_HANDED_SWORDS if args.all_two_handed else ONE_HANDED_SWORDS
        for definition in definitions:
            DAGGER = definition
            OUT = parent / str(definition)
            OUT.mkdir()
            passed = main()
            row = dict(definition=definition, passed=passed)
            if args.attack_inputs and passed:
                from probe_dagger_attack import main as attack
                row['attack_passed'] = attack(0, OUT / 'dagger-equipped-full.bin', OUT, definition)
                row['passed'] = row['passed'] and row['attack_passed']
            if args.attack_motions and passed:
                row['motion_passed'] = attack_motion(definition,OUT)
                row['passed'] = row['passed'] and row['motion_passed']
            outcomes.append(row)
        (parent / 'summary.json').write_text(json.dumps(outcomes, indent=2) + '\n', encoding='utf-8')
        raise SystemExit(0 if all(r['passed'] for r in outcomes) else 1)
    passed = main()
    if args.attack_inputs and passed:
        from probe_dagger_attack import main as attack
        passed = attack(0, OUT / 'dagger-equipped-full.bin', OUT, DAGGER)
    if args.attack_motions and passed:
        passed = attack_motion(DAGGER,OUT)
    raise SystemExit(0 if passed else 1)
