"""Conservative monster routes against preserved assets and original x86 terrain.

No game GUI, saves, network, or original asset writes. The grid/footprint and
avoidance of portal volumes are local policies, not recovered original AI.
"""
import json
import random
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_rust_fields as fieldtests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'inspection/field-research'),
               str(ROOT/'inspection/movement-arrival-research'),
               str(ROOT/'inspection/combat-research')]
import build_entry_registry as builder
from probe_entry_candidates import SpriteFrames, sprite_names
from probe_native_raster import RasterProbe
from probe_native_combat import CombatCodec

REGISTRY = ROOT/'arcane/data/field-navigation-v1.json'
HOMES = {'K07': [(4208,3696), (4304,3696), (4208,3792), (4304,3792)],
         'L12': [(4752,3136), (4496,3136)]}


class NavigationGridTests(unittest.TestCase):
    def test_fine_cells_reserve_corners_and_map_border(self):
        terrain=bytearray(255*255);terrain[20*255+20]=1
        rectangles=[(831,927,913,967)]
        clear=builder.navigation_cells(terrain,rectangles,cell_size=8,footprint_half=8)
        self.assertEqual(len(clear),1020*1020)
        for point in ((0,0),(8159,8159),(8159,800),(800,0),(648,648),(880,944)):
            self.assertFalse(clear[point[1]//8*1020+point[0]//8])
        allowed=0
        for y in range(72,128):
            for x in range(72,128):
                if not clear[y*1020+x]:continue
                allowed+=1
                for dx,dy in ((0,0),(7,0),(0,7),(7,7),(4,4)):
                    px,py=x*8+dx,y*8+dy
                    for l,t,r,b in [(640,640,672,672),*rectangles]:
                        self.assertFalse(px+8>l and px-8<r and py+8>t and py-8<b)
        self.assertGreater(allowed,100)
        for args in ({'cell_size':4},{'footprint_half':0},{'footprint_half':65}):
            with self.assertRaises(ValueError):builder.navigation_cells(terrain,rectangles,**args)
        with self.assertRaises(ValueError):builder.navigation_cells(terrain[:-1],[])

    def test_physical_regions_survive_equal_portal_bounds(self):
        # Removing physical rectangles by value after decoding would lose this
        # real region, because its bounds happen to equal a portal's bounds.
        bounds=(100,200,300,400);other=(500,600,700,800)
        objects=[(0,0,0,'CBlkRegion',0,dict(rectangle=bounds)),
                 (0,0,0,'CEvnt',0,dict(rectangle=bounds,h=1)),
                 (0,0,0,'CEvnt',0,dict(rectangle=other,h=1)),
                 (0,0,0,'CEvnt',0,dict(rectangle=(0,0,8160,8160),h=0))]
        metadata=Mock();metadata.blocked.return_value=False
        with patch.object(builder,'read_tiles',return_value=[2]*(255*255)), \
                patch.object(builder,'probe',return_value=objects):
            _,physical=builder.navigation_geometry('OLD',metadata,Mock(),avoid_portals=False)
            _,avoided=builder.navigation_geometry('OLD',metadata,Mock())
        self.assertEqual(physical,[bounds])
        self.assertEqual(avoided,[bounds,other])


@unittest.skipUnless((ROOT/'runtime/field/K07.fld').is_file(), 'preserved assets unavailable')
class NavigationTests(unittest.TestCase):
    session = fieldtests.RustFieldTests.session
    run_fields = fieldtests.RustFieldTests.run_fields

    @classmethod
    def setUpClass(cls):
        cls.binary = ROOT/'arcane/rust/target/debug'/('arcane-fields.exe' if sys.platform=='win32' else 'arcane-fields')
        if not cls.binary.is_file(): raise unittest.SkipTest('build Rust diagnostic with --suite rust')
        cls.data = json.loads(REGISTRY.read_bytes())

    def arguments(self, original=False):
        return [str(self.binary), '--fields', str(ROOT/'runtime/field')]

    def nav(self, map_id, start, end, budget=4096):
        return dict(op='navigation', map=map_id, **{'from':start, 'to':end, 'budget':budget})

    def clear_cells(self, map_id):
        packed=bytes.fromhex(self.data['fields'][map_id]['walkable_hex'])
        return [i for i in range(255*255) if packed[i//8] & (1 << (i%8))]

    def test_registry_rebuild_and_frozen_entries_edges_portals(self):
        # Refactoring sprite parsing must not silently change previously
        # accepted entry/edge hashes or the portal bodies.
        for name, build in [('field-navigation-v1.json',builder.build_navigation),
                            ('field-entries-v1.json',builder.build),
                            ('field-edge-entries-v1.json',builder.build_edges),
                            ('field-portals-v1.json',builder.build_portals)]:
            with self.subTest(registry=name):
                self.assertEqual(json.loads(json.dumps(build())),json.loads((ROOT/'arcane/data'/name).read_bytes()))

    def test_original_sprite_direction_tables_and_metadata(self):
        frames=SpriteFrames(sprite_names())
        choices={}
        for key,name in sorted(frames.names.items()):
            prefix='bkgr_' if key[0]==0 else 'anim_'
            filename=prefix+name+'.spr'
            if 'sprite/'+filename not in self.data['assets']: continue
            path,raw=frames._file(*key)
            header=4+struct.unpack_from('<I',raw)[0]*0x404
            direction=raw[header+5]
            count=struct.unpack_from('<H',raw,header+6+direction*3)[0]
            # One sample per distinct table shape and the former opaque lamp.
            choices.setdefault((key[0],direction,count>1),(key,path))
            if filename=='anim_StreetLamp2.spr': choices['lamp']=(key,path)
        self.assertIn('lamp',choices)
        for key,path in choices.values():
            with self.subTest(sprite=path.name):
                codec=CombatCodec()
                ctrl=codec.load_sprite(1,0,path.name)
                count=codec.get(ctrl+8)
                actual=frames.read_native(*key)
                self.assertEqual(len(actual),count)
                pointers=codec.get(ctrl+4)
                for i,expected in enumerate(actual):
                    frame=codec.get(pointers+4*i)
                    rect=struct.unpack('<4i',codec.uc.mem_read(frame+0x14,16))
                    metadata=bytes(codec.uc.mem_read(frame+0x30,9))
                    self.assertEqual(expected,(rect,struct.unpack_from('<H',metadata)[0],metadata[4],metadata[5]))
        key,path=choices['lamp']
        self.assertEqual(len(frames.read_native(*key)),4)
        raw=frames.files[path]
        header=4+struct.unpack_from('<I',raw)[0]*0x404
        for offset,value in [(header+5,0),(header+5,255)]:
            changed=bytearray(raw);changed[offset]=value;frames.files[path]=bytes(changed)
            with self.assertRaises(ValueError): frames.read_native(*key)
        frames.files[path]=raw
        with self.assertRaises(ValueError): frames.read_native(*key,variant=4)

    def test_spawn_routes_and_sampled_cells_match_original_terrain(self):
        for map_id,homes in HOMES.items():
            requests=[self.nav(map_id,homes[0],point) for point in homes]
            responses=self.run_fields(requests)
            points=set()
            for destination,response in zip(homes,responses):
                result=response['ok']
                self.assertTrue(result['from_clear'],map_id)
                self.assertTrue(result['to_clear'],(map_id,destination))
                self.assertIsNotNone(result['path'])
                self.assertEqual(result['path'][-1] if result['path'] else list(homes[0]),list(destination))
                previous=homes[0]
                for point in result['path']:
                    # Native RECT checks every <=8px of each path segment.
                    steps=max(1,(max(abs(point[i]-previous[i]) for i in (0,1))+7)//8)
                    for j in range(steps+1):
                        points.add(tuple(round(previous[i]+(point[i]-previous[i])*j/steps) for i in (0,1)))
                    previous=point
            for i in random.Random(823).sample(self.clear_cells(map_id),32):
                for dx,dy in [(0,0),(0,31),(31,0),(31,31),(16,16)]:
                    points.add((i%255*32+dx,i//255*32+dy))
            raster=RasterProbe();raster.prepare(map_id)
            _,rectangles=builder.navigation_geometry(map_id,builder.TileMetadata(),SpriteFrames(sprite_names()))
            for x,y in sorted(points):
                self.assertEqual(raster.rectangle(x,y,32),0,(map_id,x,y))
                # Rectangle geometry includes animated frame unions and
                # portal avoidance. Do not treat unrelated events as walls.
                self.assertFalse(any(x+32>l and x-32<r and y+32>t and y-32<b
                                     for l,t,r,b in rectangles),(map_id,x,y))

    def test_real_detours_and_rejected_inputs(self):
        rng=random.Random(631)
        pairs=[]
        for mid in HOMES:
            cells=set(self.clear_cells(mid)); attempts=0
            while attempts<160:
                i=rng.choice(sorted(cells)); dx=rng.randint(-12,12);dy=rng.randint(-12,12)
                nx=i%255+dx;ny=i//255+dy;j=ny*255+nx
                attempts+=1
                if not (0<=nx<255 and 0<=ny<255 and j in cells):continue
                pairs.append(self.nav(mid,[i%255*32+16,i//255*32+16],[nx*32+16,ny*32+16]))
        responses=self.run_fields(pairs)
        segments=[];detours=0;native_routes={mid:[] for mid in HOMES}
        for request,response in zip(pairs,responses):
            result=response['ok'];path=result['path']
            if path is None:continue
            self.assertEqual(path[-1] if path else request['from'],request['to'])
            detours+=not result['line_clear']
            if not result['line_clear'] and len(native_routes[request['map']])<3:
                native_routes[request['map']].append([request['from']]+path)
            previous=request['from']
            for point in path:
                segments.append(self.nav(request['map'],previous,point))
                previous=point
        self.assertGreaterEqual(detours,3,'sample must exercise real obstacles')
        for response in self.run_fields(segments): self.assertTrue(response['ok']['line_clear'])
        # The original raster, rather than the server's own line predicate,
        # checks bent routes as well as the clear spawn corridors above.
        for mid,routes in native_routes.items():
            self.assertEqual(len(routes),3,mid)
            raster=RasterProbe();raster.prepare(mid)
            for path in routes:
                for a,b in zip(path,path[1:]):
                    steps=max(1,(max(abs(b[i]-a[i]) for i in (0,1))+7)//8)
                    for j in range(steps+1):
                        p=[round(a[i]+(b[i]-a[i])*j/steps) for i in (0,1)]
                        self.assertEqual(raster.rectangle(*p,32),0,(mid,p))
        bad=[self.nav('K07',[8160,0],HOMES['K07'][0]),
             self.nav('K07',HOMES['K07'][0],[65535,65535])]
        for response in self.run_fields(bad): self.assertIsNone(response['ok']['path'])
        for response in self.run_fields([self.nav('K07',[0,0],[1,1],b) for b in (0,4097,-1)]+
                                       [self.nav('K08',[0,0],[1,1]),self.nav('K07',[-1,0],[0,0])]):
            self.assertIn('error',response)

    def test_asset_failure_retries_and_changed_field_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);fields=root/'field';fields.mkdir()
            for path in (ROOT/'runtime/field').glob('*.fld'): shutil.copyfile(path,fields/path.name)
            for name in self.data['assets']:
                dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(ROOT/'runtime'/name,dest)
            sprite=root/'sprite/anim_StreetLamp2.spr';raw=sprite.read_bytes()
            request=self.nav('K07',HOMES['K07'][0],HOMES['K07'][1])
            with self.session([str(self.binary),'--fields',str(fields)]) as send:
                sprite.unlink()
                self.assertIn('error',send(request))
                sprite.write_bytes(raw+b'changed')
                self.assertIn('error',send(request))
                sprite.write_bytes(raw)
                self.assertIsNotNone(send(request)['ok']['path'])
                path=fields/'K07.fld';original=path.read_bytes()
                path.write_bytes(original+b'changed')
                self.assertIn('error',send(request))
                path.write_bytes(original)
                self.assertIsNotNone(send(request)['ok']['path'])
            # An already loaded immutable grid is a session snapshot; assets
            # are validated anew for every new catalog/server instance.
            sprite.write_bytes(raw+b'changed')
            with self.session([str(self.binary),'--fields',str(fields)]) as send:
                self.assertIn('error',send(request))


if __name__=='__main__': unittest.main()
