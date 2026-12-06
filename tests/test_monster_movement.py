"""Rust remote movement versus original x86 writer and actor ticks, no GUI."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'inspection/combat-research'), str(ROOT/'tools')]
from native_codec import NativeCodec
from probe_native_combat import prepared, prepare_movement_field
import test_native_protocol as native
from arcane.world_protocol import event, parse_action

BINARY = Path(os.environ.get('ARCANE_RUST_COMPAT', ROOT/'arcane/rust/target/debug/arcane-compat.exe'))


@unittest.skipUnless(BINARY.is_file(), 'build Rust compatibility diagnostic first')
class RemoteMovementTests(unittest.TestCase):
    def encode(self, character, path, extent=(8160,8160),op='creature_move'):
        request=dict(op=op,character=character,path=path,extent=extent)
        result=subprocess.run([str(BINARY)],input=json.dumps(request)+'\n',
            text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
        return json.loads(result.stdout)

    def test_native_writer_and_remote_animated_arrival(self):
        for kind,style in ((205,0),(209,0),(161,1),(162,5),(181,1)):
            with self.subTest(kind=kind):
                c,player,animal,owner,target=prepared(kind)
                writer=native.NativeProtocolTests();writer.codec=NativeCodec()
                path=[(animal['x']+32,animal['y']),(animal['x']+64,animal['y'])]
                native_wire=writer.native_action(9,path)
                expected=event(animal['object_id'],0x14,
                    struct.pack('<2H',animal['x'],animal['y'])+native_wire[8:])
                actual=bytes.fromhex(self.encode(animal,path)['ok'])
                self.assertEqual(actual,expected)
                parsed=parse_action(b'\x31\x02\0\0'+actual[5:])
                self.assertEqual(parsed['path'],path)
                c.capture_transport();c.dispatch(player['object_id'],[actual]);c.reading=False
                positions=[];sections=[]
                for _ in range(80):
                    c.call(0x484b00,target,[0])
                    positions.append(struct.unpack('<3i',c.uc.mem_read(target+4,12)))
                    sections.append(int.from_bytes(c.uc.mem_read(target+0x22,2),'little'))
                self.assertGreater(len(set(positions)),10)
                self.assertEqual(positions[-1],(*path[-1],0))
                self.assertIn(90+style,sections)
                self.assertEqual(sections[-1],70+style)
                self.assertEqual(c.get(target+0x3ca0),0)
                self.assertEqual(c.outbound,[])

    def test_stop_clears_translation_and_pose_then_new_path_can_start(self):
        for kind,style in ((205,0),(209,0),(161,1),(162,5),(181,1)):
            with self.subTest(kind=kind):
                c,player,animal,owner,target=prepared(kind)
                prepare_movement_field(c,animal,owner,target)
                c.capture_transport()
                path=[(animal['x']+64,animal['y'])]
                c.dispatch(player['object_id'],[bytes.fromhex(self.encode(animal,path)['ok'])])
                c.reading=False
                for _ in range(5):c.call(0x484b00,target,[0])
                point=struct.unpack('<3i',c.uc.mem_read(target+4,12))
                current=dict(animal,x=point[0],y=point[1],z=point[2])
                stops=[bytes.fromhex(e) for e in self.encode(current,[],op='creature_stop')['ok']]
                self.assertEqual([e[4] for e in stops],[0x14,7])
                c.dispatch(player['object_id'],stops);c.reading=False
                for _ in range(80):
                    c.call(0x484b00,target,[0])
                    self.assertEqual(struct.unpack('<3i',c.uc.mem_read(target+4,12)),point)
                    self.assertEqual(int.from_bytes(c.uc.mem_read(target+0x22,2),'little'),30+style)
                # A later route replaces the idle action entries; no old
                # endpoint is replayed after interruption.
                path=[(point[0],point[1]+32)]
                c.dispatch(player['object_id'],[bytes.fromhex(self.encode(current,path)['ok'])])
                c.reading=False
                for _ in range(50):c.call(0x484b00,target,[0])
                self.assertEqual(struct.unpack('<3i',c.uc.mem_read(target+4,12)),(*path[0],0))
                self.assertEqual(c.get(target+0x3ca0),0)
                self.assertEqual(c.outbound,[])

    def test_path_limits_and_invalid_actors(self):
        animal=dict(native.NativeProtocolTests().character(),npc=True,creature=205,hp=40,z=0)
        writer=native.NativeProtocolTests();writer.codec=NativeCodec()
        for path in ([],[(0,0)],[(8159,8159)]*50):
            native_wire=writer.native_action(9,path)
            self.assertEqual(bytes.fromhex(self.encode(animal,path)['ok']),
                event(animal['object_id'],0x14,struct.pack('<2H',animal['x'],animal['y'])+native_wire[8:]))
        for path in ([(0,0)]*51,[(8160,1)],[(1,8160)],[(65536,0)],[(-1,0)]):
            with self.subTest(path=path[:1],length=len(path)):
                self.assertIn('error',self.encode(animal,path))
        for delta in (dict(npc=False),dict(creature=220),dict(creature=49),dict(hp=0),
                      dict(z=1),dict(x=8160),dict(y=8160)):
            with self.subTest(delta=delta):
                self.assertIn('error',self.encode(dict(animal,**delta),[]))
        self.assertIn('error',self.encode(animal,[],extent=(0,0)))


if __name__=='__main__':unittest.main()
