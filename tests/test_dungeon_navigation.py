"""Version 1.1.0: dungeon/regional/frontier grid contracts and original collisions; no GUI or real saves."""
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import deque

from test_navigation import ROOT, builder, RasterProbe, HOMES
import test_rust_fields as fieldtests

REGISTRY=ROOT/'arcane/data/field-navigation-dungeon-v1.json'
ARRIVALS=[(976,816),(7056,3344),(3088,3248),(7344,4752),(4848,464),(2448,5648),(7312,6160)]


@unittest.skipUnless((ROOT/'runtime/field/OLD.fld').is_file(),'preserved OLD assets unavailable')
class DungeonNavigationTests(unittest.TestCase):
    session=fieldtests.RustFieldTests.session
    run_fields=fieldtests.RustFieldTests.run_fields

    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-fields.exe' if sys.platform=='win32' else 'arcane-fields')
        if not cls.binary.is_file():raise unittest.SkipTest('build Rust field diagnostic')
        cls.data=json.loads(REGISTRY.read_bytes())
        cls.packed=bytes.fromhex(cls.data['fields']['OLD']['walkable_hex'])

    def arguments(self,original=False):return [str(self.binary),'--fields',str(ROOT/'runtime/field')]

    def nav(self,a,b,budget=4096):
        return dict(op='navigation',map='OLD',**{'from':list(a),'to':list(b),'budget':budget})

    def clear(self,x,y):
        if not (0<=x<1020 and 0<=y<1020):return False
        i=y*1020+x
        return bool(self.packed[i//8]&(1<<(i%8)))

    def test_registry_rebuild_preserves_outdoor_data(self):
        self.assertEqual(json.loads(json.dumps(builder.build_dungeon_navigation())),self.data)
        self.assertEqual(json.loads(json.dumps(builder.build_navigation())),
                         json.loads((ROOT/'arcane/data/field-navigation-v1.json').read_bytes()))
        self.assertEqual(len(self.packed),1020*1020//8)

    def test_arrivals_and_local_routes_match_native_static_raster(self):
        requests=[];rng=random.Random(161162181)
        for start in ARRIVALS:
            requests.append(self.nav(start,start))
            near=[(x*8+4,y*8+4)
                  for y in range(start[1]//8-24,start[1]//8+25)
                  for x in range(start[0]//8-24,start[0]//8+25) if self.clear(x,y)]
            requests.extend(self.nav(start,p) for p in rng.sample(near,min(20,len(near))))
        responses=self.run_fields(requests)
        points=set();completed=0;detours=0
        for request,response in zip(requests,responses):
            result=response['ok'];self.assertTrue(result['from_clear'],request)
            path=result['path']
            if path is None:continue
            completed+=1
            self.assertEqual(path[-1] if path else request['from'],request['to'])
            if not result['line_clear'] and detours<7:
                detours+=1;prior=request['from']
                for point in path:
                    steps=max(1,(max(abs(point[i]-prior[i]) for i in (0,1))+3)//4)
                    for j in range(steps+1):points.add(tuple(round(prior[i]+(point[i]-prior[i])*j/steps) for i in (0,1)))
                    prior=point
        self.assertGreaterEqual(completed,30)
        self.assertGreaterEqual(detours,3)
        cells=[i for i in range(1020*1020) if self.packed[i//8]&(1<<(i%8))]
        for i in rng.sample(cells,24):
            for dx,dy in ((0,0),(7,0),(0,7),(7,7),(4,4)):points.add((i%1020*8+dx,i//1020*8+dy))
        raster=RasterProbe(instruction_budget=100_000_000,seconds=180);raster.prepare('OLD')
        terrain,physical=builder.navigation_geometry('OLD',builder.TileMetadata(),builder.SpriteFrames(builder.sprite_names()),avoid_portals=False)
        for rect in physical:raster.call(0x45a350,raster.raster,(*rect,0,60,4))
        for x,y in sorted(points):
            self.assertEqual(raster.rectangle(x,y,8),0,(x,y))
            self.assertFalse(any(x+8>l and x-8<r and y+8>t and y-8<b for l,t,r,b in physical))
        blocked=next(i for i,value in enumerate(terrain) if value)
        self.assertNotEqual(raster.rectangle(blocked%255*32+16,blocked//255*32+16,8),0,
                            'native raster must also detect blocked terrain')

    def test_dungeon_asset_failure_is_retryable_and_outdoor_cache_is_separate(self):
        outdoor=json.loads((ROOT/'arcane/data/field-navigation-v1.json').read_bytes())
        unique=sorted(set(self.data['assets'])-set(outdoor['assets']))
        self.assertTrue(unique)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);fields=root/'field';fields.mkdir()
            for path in (ROOT/'runtime/field').glob('*.fld'):shutil.copyfile(path,fields/path.name)
            for name in set(self.data['assets'])|set(outdoor['assets']):
                target=root/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/'runtime'/name,target)
            missing=root/unique[0];original=missing.read_bytes();missing.unlink()
            with self.session([str(self.binary),'--fields',str(fields)]) as send:
                self.assertIn('error',send(self.nav(ARRIVALS[0],ARRIVALS[0])))
                old=dict(op='navigation',map='K07',**{'from':list(HOMES['K07'][0]),'to':list(HOMES['K07'][1]),'budget':4096})
                self.assertIsNotNone(send(old)['ok']['path'])
                missing.write_bytes(original+b'bad')
                self.assertIn('error',send(self.nav(ARRIVALS[0],ARRIVALS[0])))
                missing.write_bytes(original)
                self.assertEqual(send(self.nav(ARRIVALS[0],ARRIVALS[0]))['ok']['path'],[])
                field=fields/'OLD.fld';raw=field.read_bytes();field.write_bytes(raw+b'changed')
                self.assertIn('error',send(self.nav(ARRIVALS[0],ARRIVALS[0])))
                field.write_bytes(raw)
                self.assertEqual(send(self.nav(ARRIVALS[0],ARRIVALS[0]))['ok']['path'],[])


@unittest.skipUnless((ROOT/'runtime/field/I08.fld').is_file(),'preserved regional assets unavailable')
class RegionalNavigationTests(unittest.TestCase):
    session=fieldtests.RustFieldTests.session
    run_fields=fieldtests.RustFieldTests.run_fields
    # Candidate local hunting anchors, never claims of original spawn placement.
    ANCHORS={'I08':[(3120,2896),(3568,2896),(4624,3792),(5104,4624),(3504,4112),(2800,4592)],
             'I09':[(7088,7024),(5488,7232),(7376,6448),(6864,5776),(6128,5776)]}

    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-fields.exe' if sys.platform=='win32' else 'arcane-fields')
        if not cls.binary.is_file():raise unittest.SkipTest('build Rust field diagnostic')
        cls.data=json.loads((ROOT/'arcane/data/field-navigation-regional-v1.json').read_bytes())

    def arguments(self,original=False):return [str(self.binary),'--fields',str(ROOT/'runtime/field')]

    def test_regional_registry_rebuild_and_existing_profiles_unchanged(self):
        self.assertEqual(json.loads(json.dumps(builder.build_regional_navigation())),self.data)
        for path,build in [('field-navigation-v1.json',builder.build_navigation),
                           ('field-navigation-dungeon-v1.json',builder.build_dungeon_navigation)]:
            self.assertEqual(json.loads((ROOT/'arcane/data'/path).read_bytes()),json.loads(json.dumps(build())))

    def connected_route(self,map_id,start,goal):
        # Global survey of this finite grid, separate from the server's bounded
        # local pursuit search. A long walk is split before querying that API.
        packed=bytes.fromhex(self.data['fields'][map_id]['walkable_hex'])
        first=start[1]//32*255+start[0]//32;last=goal[1]//32*255+goal[0]//32
        previous={first:None};todo=deque([first])
        while todo and last not in previous:
            i=todo.popleft();x,y=i%255,i//255
            for nx,ny in ((x-1,y),(x+1,y),(x,y-1),(x,y+1)):
                if not (0<=nx<255 and 0<=ny<255):continue
                n=ny*255+nx
                if n not in previous and packed[n//8]&(1<<(n%8)):
                    previous[n]=i;todo.append(n)
        self.assertIn(last,previous,(map_id,start,goal,'different connected components'))
        indices=[];i=last
        while i is not None:indices.append(i);i=previous[i]
        return [list(start),*[(i%255*32+16,i//255*32+16) for i in reversed(indices)],list(goal)]

    def test_hunting_and_supply_routes_against_original_terrain_and_static_rectangles(self):
        rng=random.Random(150201)
        for map_id,anchors in self.ANCHORS.items():
            with self.subTest(map=map_id):
                requests=[]
                for goal in anchors:
                    route=self.connected_route(map_id,anchors[0],goal)
                    waypoints=[*route[::12],route[-1]]
                    requests.extend(dict(op='navigation',map=map_id,**{'from':a,'to':b,'budget':4096})
                                    for a,b in zip(waypoints,waypoints[1:]))
                results=self.run_fields(requests)
                points=set(anchors)
                for req,response in zip(requests,results):
                    self.assertNotIn('error',response,response)
                    result=response['ok']
                    self.assertTrue(result['from_clear'],req)
                    self.assertTrue(result['to_clear'],req)
                    self.assertIsNotNone(result['path'],req)
                    prior=req['from']
                    self.assertEqual(list(result['path'][-1] if result['path'] else prior),list(req['to']))
                    for point in result['path']:
                        steps=max(1,(max(abs(point[i]-prior[i]) for i in (0,1))+7)//8)
                        for j in range(steps+1):points.add(tuple(round(prior[i]+(point[i]-prior[i])*j/steps) for i in (0,1)))
                        prior=point
                packed=bytes.fromhex(self.data['fields'][map_id]['walkable_hex'])
                clear=[i for i in range(255*255) if packed[i//8]&(1<<(i%8))]
                for i in rng.sample(clear,32):
                    for dx,dy in ((0,0),(31,0),(0,31),(31,31),(16,16)):
                        points.add((i%255*32+dx,i//255*32+dy))
                raster=RasterProbe(instruction_budget=100_000_000,seconds=180);raster.prepare(map_id)
                terrain,physical=builder.navigation_geometry(map_id,builder.TileMetadata(),builder.SpriteFrames(builder.sprite_names()),avoid_portals=False)
                for rect in physical:raster.call(0x45a350,raster.raster,(*rect,0,60,4))
                for x,y in sorted(points):
                    self.assertEqual(raster.rectangle(x,y,32),0,(map_id,x,y))
                    self.assertFalse(any(x+32>l and x-32<r and y+32>t and y-32<b for l,t,r,b in physical))
                blocked=next((i for i,value in enumerate(terrain) if value),None)
                if blocked is not None:
                    obstacle=(blocked%255*32+16,blocked//255*32+16)
                else:
                    # I08 has clear terrain tiles; its obstacles come from
                    # decoded static objects. Still require a positive control.
                    self.assertTrue(physical)
                    l,t,r,b=max(physical,key=lambda r:(r[2]-r[0])*(r[3]-r[1]))
                    obstacle=((l+r)//2,(t+b)//2)
                self.assertNotEqual(raster.rectangle(*obstacle,32),0)
                print(json.dumps(dict(map=map_id,native_clear_points=len(points),
                    bounded_route_segments=len(requests),physical_rectangles=len(physical),
                    positive_collision_control=obstacle)))

    def asset_failure_contract(self, map_id='I09', frontier=False):
        outdoor=json.loads((ROOT/'arcane/data/field-navigation-v1.json').read_bytes())
        dungeon=json.loads(REGISTRY.read_bytes())
        prior=set(outdoor['assets'])|set(dungeon['assets'])
        if frontier:prior.update(json.loads((ROOT/'arcane/data/field-navigation-regional-v1.json').read_bytes())['assets'])
        unique=sorted(set(self.data['assets'])-prior)
        self.assertTrue(unique)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);fields=root/'field';fields.mkdir()
            for path in (ROOT/'runtime/field').glob('*.fld'):shutil.copyfile(path,fields/path.name)
            for name in set(self.data['assets'])|prior:
                target=root/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/'runtime'/name,target)
            missing=root/unique[0];original=missing.read_bytes();missing.unlink()
            # Regional startup must validate its additional art/geometry before
            # creating or migrating either a new or an existing save.
            from prepare_runtime import SOURCE,build_client
            from arcane.character_store import CharacterStore
            import os,hashlib
            runtime=root/'candidate.exe';runtime.write_bytes(build_client((SOURCE/'Main.exe').read_bytes(),equipment_sale=frontier,frontier=frontier)[0])
            server=Path(os.environ.get('ARCANE_RUST_SERVER_TEST_BINARY',ROOT/'arcane/rust/target/debug'/('arcane-server.exe' if os.name=='nt' else 'arcane-server')))
            existing=root/'old.sqlite3';CharacterStore(existing)
            before=hashlib.sha256(existing.read_bytes()).hexdigest();fresh=root/'new.sqlite3'
            for save in (existing,fresh):
                failed=subprocess.run([str(server),'serve','--save',str(save),'--port','0',
                    '--runtime',str(runtime),'--fields',str(fields)],input='',capture_output=True,text=True,timeout=15)
                self.assertNotEqual(failed.returncode,0);self.assertNotIn('world_ready',failed.stdout)
            self.assertEqual(hashlib.sha256(existing.read_bytes()).hexdigest(),before)
            self.assertFalse(fresh.exists())
            def nav(map_id,point):return dict(op='navigation',map=map_id,**{'from':point,'to':point,'budget':4096})
            with self.session([str(self.binary),'--fields',str(fields)]) as send:
                request=nav(map_id,self.ANCHORS[map_id][0])
                self.assertIn('error',send(request))
                for independent_map,point in [('K07',HOMES['K07'][0]),('OLD',ARRIVALS[0])]:
                    self.assertEqual(send(nav(independent_map,point))['ok']['path'],[])
                missing.write_bytes(original+b'bad');self.assertIn('error',send(request))
                missing.write_bytes(original);self.assertEqual(send(request)['ok']['path'],[])
                field=fields/f'{map_id}.fld';raw=field.read_bytes();field.write_bytes(raw+b'changed')
                self.assertIn('error',send(request))
                field.write_bytes(raw);self.assertEqual(send(request)['ok']['path'],[])


    def test_regional_asset_failure_is_retryable_and_cache_isolated(self):
        self.asset_failure_contract()


@unittest.skipUnless((ROOT/'runtime/field/K08.fld').is_file(),'preserved frontier assets unavailable')
class FrontierNavigationTests(unittest.TestCase):
    session=RegionalNavigationTests.session
    run_fields=RegionalNavigationTests.run_fields
    arguments=RegionalNavigationTests.arguments
    connected_route=RegionalNavigationTests.connected_route
    test_hunting_routes_against_native_collision=RegionalNavigationTests.test_hunting_and_supply_routes_against_original_terrain_and_static_rectangles
    ANCHORS={'K08':[(4144,2992),(4784,2992),(4144,3792),(3344,3312),(4624,2288)],
             'L11':[(4080,3856),(4720,3856),(4080,4656),(3280,4176),(4464,3152)]}

    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-fields.exe' if sys.platform=='win32' else 'arcane-fields')
        if not cls.binary.is_file():raise unittest.SkipTest('build Rust field diagnostic')
        cls.data=json.loads((ROOT/'arcane/data/field-navigation-frontier-v1.json').read_bytes())

    asset_failure_contract=RegionalNavigationTests.asset_failure_contract

    def test_frontier_assets_validate_before_save_mutation_and_retry(self):
        self.asset_failure_contract('K08',frontier=True)

    def test_frontier_registry_matches_preserved_assets(self):
        self.assertEqual(json.loads(json.dumps(builder.build_frontier_navigation())),self.data)

if __name__=='__main__':unittest.main()
