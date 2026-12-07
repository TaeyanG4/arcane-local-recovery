"""Bounded original event-59 / KNOW_SWORD (18) probe in isolated memory.

Version: 1.7.0. Sword, Axe, Blunt, Spear, Bow and Atshu utility and Pashat magic growth. No GUI, real save, or host network.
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
                str(ROOT / "inspection/astra-first-skill")]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.x86_const import UC_X86_REG_EIP

from probe_skill_integration import SkillCodec, base_points, prepared
from test_native_protocol import NativeProtocolTests
from world_protocol import event

OUT = Path(__file__).resolve().parent
KNOW_SWORD = 18
EXE = ROOT / "inspection/extracted/Program_Executable_Files/Main.exe"
EVIDENCE = ROOT / "arcane/data/knowledge-evidence.json"
TABLE = [row["values"] for row in json.loads(EVIDENCE.read_text(encoding="utf-8"))
         ["experience_table"]]


class Budget:
    def __init__(self, codec):
        self.codec = codec
        self.count = 0
        self.faults = []
        self.deadline = time.monotonic() + 30
        codec.uc.hook_add(UC_HOOK_CODE, self.tick)
        codec.uc.hook_add(UC_HOOK_MEM_INVALID, self.invalid)

    def tick(self, uc, pc, _size, _unused):
        self.count += 1
        if self.count > 2_000_000 or time.monotonic() > self.deadline:
            raise RuntimeError(f"sword skill budget at {pc:#x}")

    def invalid(self, uc, access, address, size, value, _unused):
        self.faults.append({"pc": hex(uc.reg_read(UC_X86_REG_EIP)),
                            "access": access, "address": hex(address), "size": size})
        return False


def snapshot(codec):
    actor = codec.actor
    levels = [codec.get(actor + offset) for offset in (0x45f8, 0x45fc, 0x4600, 0x4604)]
    strength = codec.call(0x4831a0, actor)
    stamina = codec.call(0x4832f0, actor)
    intelligence = codec.call(0x483280, actor)
    return {"sword_xp": codec.get(actor + 0x4674 + KNOW_SWORD * 4),
            "sword_level": codec.get(actor + 0x4620 + KNOW_SWORD * 4),
            "points": base_points(codec), "base_levels": levels,
            "level_sum": sum(levels), "strength_getter": strength,
            "stamina_getter": stamina, "intelligence_getter": intelligence,
            "maximum_mp_native": codec.call(0x482a70, actor),
            "maximum_hp_local": max(30, stamina * 4)}


def case(label, race, base_levels, xp_values, initial_xp=None, points_override=None,
         equipped_dagger=False):
    character = NativeProtocolTests().character()
    character["appearance"][:4] = base_levels
    character["appearance"][10] = race
    if initial_xp is not None:
        character["knowledge_xp"] = [TABLE[1][0]] * 21
        character["knowledge_xp"][KNOW_SWORD] = initial_xp
    source_wire = ((OUT / "dagger-equipped-full.bin").read_bytes()
                   if equipped_dagger else None)
    codec, character = prepared(character, source_wire)
    budget = Budget(codec)
    identity = character["object_id"]
    if points_override is not None:
        codec.uc.mem_write(codec.actor + 0x4524, struct.pack("<4f", *points_override))
    states = [{"event_xp": None, "state": snapshot(codec)}]
    for xp in xp_values:
        codec.dispatch(identity, [event(identity, 0x59, struct.pack("<BI", KNOW_SWORD, xp))])
        states.append({"event_xp": xp, "state": snapshot(codec)})
    wire = codec.write_actor()
    fresh, _ = prepared(character, wire)
    exact = fresh.write_actor() == wire
    return {"label": label, "race": race, "starting_levels": base_levels,
            "initial_xp": initial_xp, "points_override": points_override,
            "equipped_dagger": equipped_dagger,
            "events": states, "full_wire_length": len(wire),
            "full_wire_sha256": hashlib.sha256(wire).hexdigest(),
            "fresh_reader_writer_exact": exact, "fresh_state": snapshot(fresh),
            "instructions": budget.count, "faults": budget.faults}


def main():
    threshold_50 = TABLE[50][0]
    threshold_51 = TABLE[51][0]
    threshold_100 = TABLE[100][0]
    result = {"version": "1.0.0", "source_exe_sha256": hashlib.sha256(EXE.read_bytes()).hexdigest(),
              "knowledge_evidence_sha256": hashlib.sha256(EVIDENCE.read_bytes()).hexdigest(),
              "knowledge": KNOW_SWORD, "ability_row": [6, 0, 0, 4],
              "thresholds": {"level_1": TABLE[1][0], "level_2": TABLE[2][0],
                             "level_50": threshold_50, "level_51": threshold_51,
                             "level_100": threshold_100},
              "cases": []}
    try:
        scenarios = [
            ("dagger_equipped_level2", 0, [15, 16, 17, 18], [169, 170, 170],
             None, None, True),
            ("baseline_level2_duplicate", 3, [15, 16, 17, 18], [169, 170, 170]),
            ("sum349", 3, [90, 90, 90, 79], [170]),
            ("sum350", 3, [90, 90, 90, 80], [170]),
            ("sum351", 3, [90, 90, 90, 81], [170]),
            ("tie_at_349", 3, [99, 99, 99, 52], [170]),
            ("cross_350_with_tie", 3, [90, 90, 90, 79], [170], None,
             [TABLE[91][1] - 1, TABLE[90][1], TABLE[90][1], TABLE[80][1] - 1]),
            ("race3_cap_99_to_100", 3, [15, 16, 17, 18],
             [threshold_100, threshold_100 + 1, threshold_100 + 1], TABLE[99][0]),
            ("race0_cap_49_to_50", 0, [15, 16, 17, 18],
             [threshold_50, threshold_50 + 1, threshold_51 - 1,
              threshold_51, threshold_100 + 1], TABLE[49][0]),
        ]
        for scenario in scenarios:
            result["cases"].append(case(*scenario))
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    (OUT / "dagger-skill-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                                    encoding="utf-8")
    print(json.dumps({"error": result.get("error"), "cases": result["cases"]},
                     ensure_ascii=False, indent=2))


def melee_growth(output, knowledge):
    """Native event59 growth/caps; explicit fixtures are not earned gameplay."""
    from probe_skill_integration import cat_growth_model
    specialist,coefficients,dominant,label = {
        10:(4,[4,0,0,6],3,'martial'),2:(5,[1,3,6,0],2,'atshu-spell'),13:(4,[0,3,5,2],2,'pashat-spell'),4:(6,[7,0,0,3],0,'axe'), 5:(1,[6,1,0,3],0,'blunt'),
        15:(7,[3,0,0,7],3,'spear'),6:(2,[4,3,0,3],0,'bow')}[knowledge]
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for race in range(11):
        cap = 100 if race == specialist else 50
        for stats in ([15,16,17,18], [90,90,90,79], [90,90,90,80], [99,99,99,52]):
            for level in (1,cap-1,cap):
                ch = NativeProtocolTests().character()
                ch['appearance'][:4] = stats
                ch['appearance'][10] = race
                ch['knowledge_xp'] = [TABLE[1][0]] * 21
                ch['knowledge_xp'][knowledge] = TABLE[level][0]
                c,ch = prepared(ch)
                budget = Budget(c)
                p = c.actor; identity = ch['object_id']
                before = base_points(c)
                target_level = min(level+1,cap)
                xp = TABLE[target_level][0]
                c.dispatch(identity,[event(identity,0x59,struct.pack('<BI',knowledge,xp))])
                expected = before if level==cap else cat_growth_model(before,coefficients,dominant)[0]
                after = base_points(c)
                assert after == expected,(race,stats,level,before,after,expected)
                assert c.get(p+0x4620+knowledge*4) == target_level
                c.dispatch(identity,[event(identity,0x59,struct.pack('<BI',knowledge,xp))])
                assert base_points(c) == after
                wire = c.write_actor(); fresh,_ = prepared(ch,wire)
                assert fresh.write_actor()==wire and base_points(fresh)==after
                assert not budget.faults
                rows.append(dict(race=race,cap=cap,stats=stats,level=level,
                                 before=before,after=after,full_exact=True,duplicate_stable=True))
    result=dict(version='1.7.0',knowledge=knowledge,coefficients=coefficients,dominant=dominant,
                specialist_race=specialist,source_exe_sha256=hashlib.sha256(EXE.read_bytes()).hexdigest(),
                cases=rows)
    (output/(label+'-growth.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=True,cases=len(rows),knowledge=knowledge)))


def axe_growth(output):
    return melee_growth(output,4)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--axe',action='store_true')
    parser.add_argument('--blunt',action='store_true')
    parser.add_argument('--spear',action='store_true')
    parser.add_argument('--bow',action='store_true')
    parser.add_argument('--atshu-spell',action='store_true')
    parser.add_argument('--pashat-spell',action='store_true')
    parser.add_argument('--martial',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.axe or args.blunt or args.spear or args.bow or args.atshu_spell or args.pashat_spell or args.martial:
        if sum((args.axe,args.blunt,args.spear,args.bow,args.atshu_spell,args.pashat_spell,args.martial))>1:parser.error('choose one growth family')
        if args.output is None:parser.error('growth matrix requires a new --output directory')
        melee_growth(args.output,10 if args.martial else 13 if args.pashat_spell else 2 if args.atshu_spell else 6 if args.bow else 15 if args.spear else 5 if args.blunt else 4)
    else:
        if args.output is not None:parser.error('--output is currently for --axe')
        main()
