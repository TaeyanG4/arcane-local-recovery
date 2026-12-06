"""Version 1.1.0: Rust actors and stable corpse frame replay, no GUI.

Native weapon styles are evidence; HP, coordinates and 66ms pacing are fixtures,
not original dungeon placement or balance. Archer flight is tested separately.
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'inspection/combat-research'), str(ROOT/'tools')]
from native_codec import NativeCodec, OBJ, BUF, STACK, ARC
from probe_native_combat import prepared, hit_wire, death_wire
import test_native_protocol as native
from arcane.world_protocol import NPC_SCHEMA, player_fields, batch, health, event
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_ESP, UC_X86_REG_ESI, UC_X86_REG_EBP, UC_X86_REG_EIP

BINARY = Path(os.environ.get('ARCANE_RUST_COMPAT', ROOT/'arcane/rust/target/debug/arcane-compat.exe'))
SPECIES = ((161, '스켈레톤 검사', 1, 56), (162, '스켈레톤 궁수', 5, 28), (181, '아케론', 1, 56))
REGIONAL_SPECIES = ((150, '리자드맨', 8, 43), (201, '뱀', 0, 6))


@unittest.skipUnless(BINARY.is_file(), 'build Rust compatibility diagnostic first')
class DungeonCreatureTests(unittest.TestCase):
    def rust(self, op, character, **options):
        result = subprocess.run([str(BINARY)],
            input=json.dumps(dict(op=op, character=character, **options))+'\n',
            text=True, encoding='utf-8', capture_output=True, timeout=10, check=True)
        answer = json.loads(result.stdout)
        self.assertNotIn('error', answer, answer)
        return bytes.fromhex(answer['ok'])

    def test_reloaded_corpse_selects_same_frame_as_native_terminal_death(self):
        animals=((205,'닭',0,0),(209,'쥐',0,0))
        for kind,name,style,_ in (*SPECIES,*REGIONAL_SPECIES,*animals):
            c,player,animal,_,target=prepared(kind)
            c.real_creature_refresh.add(kind)
            c.dispatch(player['object_id'],[death_wire(animal,player['object_id'])])
            c.reading=False
            for _ in range(128):c.call(0x484b00,target,[0])
            terminal=c.get(target+0x28)
            index=c.uc.mem_read(target+0x24,1)[0]
            self.assertTrue(terminal)
            self.assertGreater(index,0)
            for mode in (3,4):
                with self.subTest(kind=kind,mode=mode):
                    actor=dict(animal,hp=0,name=name,object_id=60_000_000+mode)
                    wire=self.rust('player' if mode==3 else 'live',actor,preview=False)
                    clone=c.construct();c.reading=True
                    c.put(0x583008,mode);c.uc.mem_write(BUF,wire)
                    c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(wire))
                    c.call(0x472710,clone,[ARC])
                    self.assertEqual(c.get(ARC+0x24),BUF+len(wire))
                    c.reading=False
                    # Field insertion is outside this fixture; execute its
                    # original frame refresh explicitly, without pixel output.
                    c.call(0x468f70,clone)
                    self.assertEqual(c.uc.mem_read(clone+0x22,2),struct.pack('<H',170+style))
                    self.assertEqual(c.uc.mem_read(clone+0x24,1)[0],index)
                    self.assertEqual(c.get(clone+0x28),terminal)
                    self.assertEqual(c.uc.mem_read(clone+0x66,2),b'\0\0')
                    for _ in range(128):c.call(0x484b00,clone,[0])
                    self.assertEqual(c.get(clone+0x28),terminal)
                    self.assertEqual(c.uc.mem_read(clone+0x24,1)[0],index)

    def test_full_live_and_corpse_archives_match_original_writer_and_reader(self):
        codec = NativeCodec()
        codec.uc.mem_write(BUF+0x10000, (ROOT/'inspection/creatures.bin').read_bytes())
        codec.put(0x58cd4c, BUF+0x10000)
        sizes = {row['offset']: row['size'] for row in NPC_SCHEMA}
        for kind, name, style, weapon in (*SPECIES, *REGIONAL_SPECIES):
            for hp in (33, 0):
                for mode in (3, 4):
                    with self.subTest(kind=kind, hp=hp, mode=mode):
                        actor = dict(native.NativeProtocolTests().character(), npc=True,
                            creature=kind, name=name, hp=hp, z=0, object_id=50_000_001)
                        values, strings = player_fields(actor, True)
                        # Python v21 only supplies the common scalar fixture.
                        # The expected pose is from original native weapon styles.
                        pose = (170 if hp == 0 else 30)+style
                        values[0x22] = pose
                        expected = codec.player({o:(v,sizes.get(o,4)) for o,v in values.items()},
                                                strings, mode=mode)
                        actual = self.rust('live' if mode==4 else 'player', actor, preview=False)
                        self.assertEqual(actual, expected)
                        obj, read_strings = codec.read_player(actual, mode=mode)
                        self.assertEqual(struct.unpack_from('<HH', obj, 0x20), (kind, pose))
                        self.assertEqual(struct.unpack_from('<H', obj, 0x66)[0], hp)
                        self.assertEqual(struct.unpack_from('<H', obj, 0x3d04)[0], weapon)
                        self.assertEqual(read_strings[0x98], name)
                        spawn = self.rust('spawn', actor, live=mode==4)
                        self.assertEqual(spawn, event(actor['object_id'], 2, b'\x06\0'+actual+b'\0'))

    def test_live_factory_consumes_next_event_and_inserts_each_generation(self):
        for kind, name, style, weapon in (*SPECIES, *REGIONAL_SPECIES):
            with self.subTest(kind=kind):
                codec, player, animal, owner, _ = prepared(kind)
                inserted = []
                def field_insert(uc, address, size, unused):
                    # No rendered field in this fixture. Keep factory and native
                    # archive reader; field insertion (including registration)
                    # is observed here, not executed. Corpse lookup is separate.
                    inserted.append(codec.get(uc.reg_read(UC_X86_REG_ESP)+4))
                    codec.ret(8)
                codec.uc.hook_add(UC_HOOK_CODE, field_insert, begin=0x45bd00, end=0x45bd00)
                for generation in range(3):
                    actor = dict(animal, name=name, object_id=60_000_001+generation)
                    wire = batch(player['object_id'], [self.rust('spawn', actor, live=True),
                        health(player['object_id'], 49-generation)])[9:]
                    codec.reading = True
                    codec.uc.mem_write(BUF, wire)
                    sp = STACK+0xe0000
                    archive = sp+0x3c
                    codec.put(archive+0x14, 1)
                    codec.put(archive+0x24, BUF)
                    codec.put(archive+0x28, BUF+len(wire))
                    codec.uc.reg_write(UC_X86_REG_ESP, sp)
                    codec.uc.reg_write(UC_X86_REG_ESI, 0x58cc88)
                    codec.uc.reg_write(UC_X86_REG_EBP, 0)
                    codec.uc.emu_start(0x4365fa, 0x43661b, count=500000)
                    self.assertEqual(codec.uc.reg_read(UC_X86_REG_EIP), 0x43661b)
                    self.assertEqual(codec.get(archive+0x24), BUF+len(wire))
                    self.assertEqual(codec.get(0x583008), 0)
                    self.assertEqual(codec.get(0x58ccc0), owner)
                    self.assertEqual(codec.uc.mem_read(owner+0x66,2), struct.pack('<H',49-generation))
                    self.assertEqual(len(inserted), generation+1)
                    target = inserted[-1]
                    self.assertEqual(codec.get(target+0x48), actor['object_id'])
                    self.assertEqual(codec.uc.mem_read(target+0x22,2), struct.pack('<H',30+style))
                    self.assertEqual(codec.uc.mem_read(target+0x3d04,2), struct.pack('<H',weapon))

    def test_rust_attack_hit_death_dispatch_uses_species_pose_and_retains_corpse(self):
        for kind, name, style, weapon in (*SPECIES, *REGIONAL_SPECIES):
            with self.subTest(kind=kind):
                codec, player, animal, owner, target = prepared(kind)
                writer = native.NativeProtocolTests()
                writer.codec = NativeCodec()
                native_action = writer.native_action(1,args=[(5,player['object_id'])])
                attack = self.rust('creature_attack', animal, target=player['object_id'])
                self.assertEqual(attack, event(animal['object_id'],0x14,
                    struct.pack('<2H',animal['x'],animal['y'])+native_action[8:]))
                codec.capture_transport()
                codec.dispatch(player['object_id'], [attack])
                codec.reading = False
                for _ in range(48): codec.call(0x484b00,target,[0])
                self.assertEqual([row[1] for row in codec.motion_calls], [30+style,130+style,70+style])
                self.assertEqual(len(codec.sounds), 1)
                self.assertTrue(codec.sounds[0][0].endswith('Atk.wav'))
                self.assertEqual(codec.outbound, [])
                hit = self.rust('combat_hit',animal,attacker=player['object_id'],prior_hp=33,damage=7,react=True)
                self.assertEqual(hit, hit_wire(animal,player['object_id'],33,7))
                codec.dispatch(player['object_id'],[hit])
                self.assertEqual(codec.uc.mem_read(target+0x66,2), struct.pack('<H',26))
                self.assertEqual(codec.uc.mem_read(target+0x22,2), struct.pack('<H',150+style))
                death = self.rust('combat_death',animal,killer=player['object_id'])
                self.assertEqual(death, death_wire(animal,player['object_id']))
                codec.dispatch(player['object_id'],[death])
                codec.reading = False
                for _ in range(48): codec.call(0x484b00,target,[0])
                self.assertEqual(codec.uc.mem_read(target+0x66,2), b'\0\0')
                self.assertEqual(codec.uc.mem_read(target+0x22,2), struct.pack('<H',170+style))
                self.assertEqual(codec.call(0x4cca00,0x58cd28,[animal['object_id']]), target)


if __name__ == '__main__': unittest.main()
