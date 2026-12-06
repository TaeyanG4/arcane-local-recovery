"""Rust field contracts using synthetic files and optional preserved read-only assets."""
from contextlib import contextmanager
from dataclasses import asdict
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import random
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest

from arcane.arcane_protocol import cstring, ProtocolError
from arcane.field_catalog import FieldCatalog, Field, TravelError, read_field, FIELD_DIR, ENTRY_REGISTRY, EDGE_REGISTRY
from arcane.field_portals import read_body, REGISTRY

ROOT=Path(__file__).resolve().parents[1]

def blob(name='합성 지도',width=8160,height=8160,neighbors=('', '', '', ''),start=(500,600,0)):
    return (bytes(4)+cstring('ARCANE')+bytes(8)+struct.pack('<ii',width,height)+bytes(4)+cstring(name)+bytes(28)+
            b''.join(cstring(n) for n in neighbors)+struct.pack('<3i',*start)*8)

def field_view(field):
    result=asdict(field); result['path']=str(result['path'])
    return json.loads(json.dumps(result))

def registry_for(directory):
    rows=[]
    for path in sorted(directory.glob('*.fld')):
        f=read_field(path)
        rows.append(dict(map_id=f.id,category='outdoor',x=f.starts[0][0],y=f.starts[0][1],z=f.starts[0][2],
                         source='header_start',source_ref='synthetic test header',field_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                         entry_version=1,provisional=False,collision_checked=False,reachability_checked=False,
                         evidence=dict(verification_stage='synthetic',header_start_index=0)))
    listing=''.join(f"{row['map_id']}:{row['field_sha256']}\n" for row in rows)
    return dict(schema_version=1,entries=rows,field_list_sha256=hashlib.sha256(listing.encode()).hexdigest())

class RustFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-fields.exe' if os.name=='nt' else 'arcane-fields')
        if not cls.binary.is_file(): raise unittest.SkipTest('Rust fields binary absent; run --suite rust')

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name)/'fields'; self.directory.mkdir()
        (self.directory/'A1.fld').write_bytes(blob(neighbors=('B2.FLD','','','')))
        (self.directory/'B2.fld').write_bytes(blob('반대 지도',neighbors=('','a1.fld','','')))
        self.data=registry_for(self.directory)
        self.registry=Path(self.temp.name)/'registry.json'
        self.registry.write_text(json.dumps(self.data,ensure_ascii=False),encoding='utf-8')
        self.oracle=FieldCatalog(self.directory,self.registry)

    def arguments(self,original=False):
        return [str(self.binary),'--fields',str(FIELD_DIR if original else self.directory)]+([] if original else ['--registry',str(self.registry)])

    def run_fields(self,requests,original=False,success=True):
        result=subprocess.run(self.arguments(original),input=''.join(json.dumps(r)+'\n' for r in requests),text=True,encoding='utf-8',
                              capture_output=True,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if not success:
            self.assertNotEqual(result.returncode,0); return result
        self.assertEqual(result.returncode,0,result.stderr); self.assertEqual(result.stderr,'')
        lines=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(lines[0],{'ready':True}); self.assertEqual(len(lines),len(requests)+1)
        return lines[1:]

    @contextmanager
    def session(self,arguments=None):
        p=subprocess.Popen(arguments or self.arguments(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        lines=queue.Queue()
        def read():
            for line in p.stdout: lines.put(line)
        reader=threading.Thread(target=read,daemon=True); reader.start()
        def request(data):
            p.stdin.write(json.dumps(data)+'\n'); p.stdin.flush()
            return json.loads(lines.get(timeout=5))
        try:
            self.assertEqual(json.loads(lines.get(timeout=5)),{'ready':True})
            yield request
        finally:
            p.stdin.close()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill(); p.wait(); self.fail('field diagnostic failed to close')
            reader.join(timeout=5); p.stdout.close()
            err=p.stderr.read(); p.stderr.close(); self.assertEqual(p.returncode,0,err)

    def test_synthetic_catalog_metadata_bounds_resolve_and_exits_match_python(self):
        requests=[dict(op='list'),dict(op='entries'),dict(op='category',category='outdoor'),dict(op='category',category='special')]
        expected=[{k:field_view(v) for k,v in self.oracle.fields.items()},self.oracle.entries,
                  [field_view(v) for v in self.oracle.list_maps('outdoor')],[]]
        for f in self.oracle.fields.values():
            requests.append(dict(op='exits',map=f.id)); expected.append(self.oracle.exits(f.id))
            for x,y,z in [(-1,500,0),(199,500,0),(200,500,0),(7959,500,0),(7960,500,0),(8160,500,0),(0,0,0),(500,500,8192),(500,500,8193)]:
                requests.extend([dict(op='contains',map=f.id,x=x,y=y,z=z),dict(op='edge',map=f.id,x=x,y=y)])
                expected.extend([f.contains(x,y,z),f.edge(x,y)])
        for request in ('n','NORTH','북','북쪽','b2'):
            f,d=self.oracle.resolve('a1',request)
            requests.append(dict(op='resolve',source='a1',request=request)); expected.append([f.id,d])
        self.assertEqual(self.run_fields(requests),[{'ok':v} for v in expected])
        bad=[dict(op='get',map=m) for m in ('../A1','A1.fld','A1\x00','가','unknown')]
        bad.extend([dict(op='resolve',source='A1',request=r) for r in ('s','A1','unknown')])
        bad.append(dict(op='category',category='all'))
        for result in self.run_fields(bad): self.assertIn('error',result)

    def test_entry_schema_duplicates_evidence_types_and_listing_are_strict(self):
        variants=[]
        def add(change):
            data=copy.deepcopy(self.data); change(data); variants.append(json.dumps(data))
        add(lambda d:d['entries'].append(copy.deepcopy(d['entries'][0])))
        add(lambda d:d['entries'][0].pop('source_ref'))
        add(lambda d:d['entries'][0].update(extra='unexpected'))
        add(lambda d:d['entries'][0].update(source='local_static_reconstruction'))
        add(lambda d:d['entries'][0].update(x=True))
        add(lambda d:d['entries'][0].update(entry_version=0))
        add(lambda d:d['entries'][0].update(provisional=0))
        add(lambda d:d['entries'][0].update(field_sha256='A'*64))
        add(lambda d:d['entries'][0]['evidence'].update(verification_stage=''))
        add(lambda d:d.update(field_list_sha256='0'*64))
        text=json.dumps(self.data)
        variants.extend([text.replace('"schema_version": 1','"schema_version": 1, "schema_version": 1'),
                         text.replace('"header_start_index": 0','"header_start_index": 0, "header_start_index": 0')])
        results=self.run_fields([dict(op='entry_registry',text=v) for v in variants])
        for raw,result in zip(variants,results):
            self.registry.write_text(raw,encoding='utf-8')
            with self.assertRaises(TravelError): FieldCatalog._read_entries(self.registry)
            self.assertIn('error',result)

    def test_changed_missing_or_unproven_fields_are_refused_without_writes(self):
        with self.session() as request:
            path=self.directory/'A1.fld'; raw=path.read_bytes()
            with path.open('ab') as stream: stream.write(b'changed')
            self.assertIn('error',request(dict(op='get',map='A1')))
            with self.assertRaises(TravelError): self.oracle.get('A1')
            self.assertTrue(path.read_bytes().endswith(b'changed'))
            path.write_bytes(raw); self.assertIn('ok',request(dict(op='get',map='A1')))
            path.unlink(); self.assertIn('error',request(dict(op='get',map='A1')))
            path.write_bytes(raw)
        for changes in (dict(x=0),dict(x=700),dict(evidence=dict(verification_stage='synthetic',header_start_index=True))):
            data=copy.deepcopy(self.data); data['entries'][0].update(changes)
            self.registry.write_text(json.dumps(data),encoding='utf-8')
            before={p.name:p.read_bytes() for p in self.directory.iterdir()}
            self.run_fields([],success=False)
            with self.assertRaises(TravelError): FieldCatalog(self.directory,self.registry)
            self.assertEqual({p.name:p.read_bytes() for p in self.directory.iterdir()},before)
        self.registry.write_text(json.dumps(self.data),encoding='utf-8')
        (self.directory/'extra.fld').write_bytes(blob())
        self.run_fields([],success=False)

    def test_header_and_portal_parsers_reject_truncation_flags_and_trailing_data(self):
        header=blob(neighbors=('B2.FLD','','',''))
        requests=[dict(op='header',name='probe.fld',hex=header[:i].hex()) for i in range(len(header))]
        requests.extend([dict(op='header',name='probe.fld',hex=blob(width=400).hex()),
                         dict(op='header',name='probe.fld',hex=blob(neighbors=('../x.fld','','','')).hex())])
        for response in self.run_fields(requests): self.assertIn('error',response)
        valid=self.run_fields([dict(op='header',name='probe.fld',hex=header.hex())])[0]['ok']
        path=Path(self.temp.name)/'probe.fld'; path.write_bytes(header)
        expected=field_view(read_field(path)); expected['path']='probe.fld'; self.assertEqual(valid,expected)
        body=struct.pack('<I4i2I',9,100,200,300,400,0,0)+b'\0\0'+bytes(16)+b'\0'+bytes(4)+b'\0'+struct.pack('<I',1)+cstring('this field')+struct.pack('<3i',500,600,0)+b'\0'
        e,rect,target,point=read_body(body)
        result=self.run_fields([dict(op='portal_body',hex=body.hex())])[0]['ok']
        self.assertEqual(result,dict(event_id=e,rectangle=list(rect),target=target,point=list(point)))
        invalid=[body[:i] for i in range(len(body))]+[body+b'\0',body[:-1]+b'\x01']
        for offset in (20,24,30,34,38,42,47,52):
            changed=bytearray(body); changed[offset]^=1; invalid.append(bytes(changed))
        results=self.run_fields([dict(op='portal_body',hex=raw.hex()) for raw in invalid])
        for raw,result in zip(invalid,results):
            with self.assertRaises((TravelError,ProtocolError,struct.error,UnicodeError)): read_body(raw)
            self.assertIn('error',result)

    def test_crossing_ties_even_candidate_order_and_no_nearby_passage(self):
        rng=random.Random(913)
        requests=[]; expected=[]
        cases=[([401,8160],[601,8160],1,[241,500]),([401,8160],[601,8160],1,[243,500])]
        cases.extend(([rng.randint(1000,65535),rng.randint(1000,65535)],
                      [rng.randint(1000,65535),rng.randint(1000,65535)],rng.randrange(4),None) for _ in range(150))
        for source,destination,direction,xy in cases:
            xy=xy or [rng.randrange(source[0]),rng.randrange(source[1])]
            axis=0 if direction<2 else 1; along=max(240,min(destination[axis]-240,round(xy[axis]*(destination[axis]-1)/(source[axis]-1))))
            ideal=[(along,240),(along,destination[1]-240),(240,along),(destination[0]-240,along)][direction^1]
            points=sorted(set((max(0,min(destination[0]-1,ideal[0]+dx)),max(0,min(destination[1]-1,ideal[1]+dy)))
                              for dx,dy in [(-1,0),(1,0),(0,-1),(0,1),(0,0),(511,0),(513,0)]))
            rng.shuffle(points)
            chosen=min((p for p in points if abs(p[axis]-along)<=512),key=lambda p:((p[0]-ideal[0])**2+(p[1]-ideal[1])**2,abs(p[axis]-along),p))
            requests.append(dict(op='candidates',source_extent=source,destination_extent=destination,direction=direction,xy=xy,candidates=points))
            expected.append(list(chosen)+[0])
        self.assertEqual(self.run_fields(requests),[{'ok':v} for v in expected])
        request=dict(op='candidates',source_extent=[8160,8160],destination_extent=[8160,8160],direction=1,xy=[4000,500],candidates=[[240,240]])
        for response in self.run_fields([request,dict(request,candidates=[]),dict(request,direction=4),dict(request,candidates=[[-2147483648,-2147483648]])]):
            self.assertIn('error',response)

    def preserved(self):
        if not (FIELD_DIR/'K07.fld').is_file(): self.skipTest('preserved fields unavailable; synthetic coverage remains active')
        return FieldCatalog()

    def test_preserved_all_44_headers_entries_and_directions_match_python(self):
        catalog=self.preserved()
        self.assertEqual(len(catalog.fields),44)
        requests=[dict(op='list'),dict(op='entries')]; expected=[{k:field_view(v) for k,v in catalog.fields.items()},catalog.entries]
        for field in catalog.fields.values():
            requests.append(dict(op='exits',map=field.id)); expected.append(catalog.exits(field.id))
            for direction in ('north','south','west','east'):
                try: dest,d=catalog.resolve(field.id,direction); result=[dest.id,d]
                except TravelError: result=None
                requests.append(dict(op='resolve',source=field.id,request=direction)); expected.append(result)
        actual=self.run_fields(requests,original=True)
        for response,want in zip(actual,expected):
            if want is None:self.assertIn('error',response)
            else:self.assertEqual(response,{'ok':want})

    def test_portal_loading_retries_after_disposable_field_copy_is_restored(self):
        catalog=self.preserved()
        directory=Path(self.temp.name)/'field-copies'; directory.mkdir()
        for field in catalog.fields.values(): shutil.copyfile(field.path,directory/field.path.name)
        oracle=FieldCatalog(directory)
        map_id=json.loads(REGISTRY.read_bytes())['portals'][0]['map_id']
        path=oracle.get(map_id).path; raw=path.read_bytes()
        with self.session([str(self.binary),'--fields',str(directory)]) as request:
            path.write_bytes(raw+b'changed')
            with self.assertRaises(TravelError): oracle.portals(map_id)
            self.assertIn('error',request(dict(op='portals',map=map_id)))
            path.write_bytes(raw)
            expected=json.loads(json.dumps([asdict(p) for p in oracle.portals(map_id)]))
            self.assertEqual(request(dict(op='portals',map=map_id)),{'ok':expected})

    def test_preserved_opposite_edge_crossings_match_python(self):
        catalog=self.preserved(); rng=random.Random(144)
        requests=[]; expected=[]
        for field in catalog.fields.values():
            for direction,target in enumerate(field.neighbors):
                if not target or target==field.id:continue
                for point in [(0,0),(199,199),(200,200),(field.width-1,field.height-1)]+[(rng.randrange(field.width),rng.randrange(field.height)) for _ in range(7)]:
                    requests.append(dict(op='crossing',source=field.id,destination=target,direction=direction,x=point[0],y=point[1]))
                    try: expected.append(list(catalog.crossing_point(field.id,target,direction,*point)))
                    except TravelError:expected.append(None)
        actual=self.run_fields(requests,original=True)
        for request,want,response in zip(requests,expected,actual):
            with self.subTest(request=request):
                if want is None:self.assertIn('error',response)
                else:self.assertEqual(response,{'ok':want})

    def test_preserved_all_48_portals_bodies_and_ground_rectangles_match_python(self):
        catalog=self.preserved(); requests=[]; expected=[]
        total=0
        for map_id in catalog.fields:
            portals=catalog.portals(map_id); total+=len(portals)
            requests.append(dict(op='portals',map=map_id)); expected.append(json.loads(json.dumps([asdict(p) for p in portals])))
            for portal in portals:
                left,top,right,bottom=portal.rectangle
                for x,y,z in ((left,top,0),(right-1,bottom-1,0),(right,bottom-1,0),(left-1,top,0),(left,top,1)):
                    requests.append(dict(op='portal_hits',map=map_id,x=x,y=y,z=z))
                    expected.append([p.event_id for p in portals if p.contains(x,y,z)])
        for row in json.loads(REGISTRY.read_bytes())['portals']:
            raw=catalog.get(row['map_id']).path.read_bytes()[row['body_offset']:row['body_offset']+row['body_size']]
            e,rect,target,point=read_body(raw)
            requests.append(dict(op='portal_body',hex=raw.hex())); expected.append(dict(event_id=e,rectangle=list(rect),target=target,point=list(point)))
        self.assertEqual(total,48)
        self.assertEqual(self.run_fields(requests,original=True),[{'ok':v} for v in expected])

if __name__=='__main__':unittest.main()
