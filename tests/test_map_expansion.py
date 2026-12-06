"""Batch06 field registry, full travel, and rollback on disposable saves/ports."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import struct
import tempfile
import unittest

from arcane.arcane_protocol import ProtocolError, cstring, frame
from arcane.character_store import CharacterStore
from arcane.field_catalog import ENTRY_REGISTRY, FIELD_DIR, FieldCatalog, TravelError
from arcane.local_probe import create_server
from arcane.local_world import LocalWorld, TRAVEL_TIMEOUT
from native_codec import NativeCodec
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action
from arcane.world_protocol import map_change

READY=struct.pack('<IH',0x370,0xffff)
PROBE=Path(__file__).resolve().parents[1]/'inspection/field-research/entry-probe-batch06.json'


class EntryRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog=FieldCatalog()
        cls.registry=json.loads(ENTRY_REGISTRY.read_text(encoding='utf-8'))

    def test_44_entries_match_header_sources_and_15_static_candidates(self):
        rows=self.registry['entries']
        self.assertEqual((len(rows),sum(r['category']=='outdoor' for r in rows),
                          sum(r['provisional'] for r in rows)),(44,31,15))
        self.assertEqual(len(self.catalog.fields),44)
        candidates={row['map']:row for row in json.loads(PROBE.read_text(encoding='utf-8-sig'))}
        self.assertEqual(set(candidates),{row['map_id'] for row in rows if row['provisional']})
        for row in rows:
            with self.subTest(map=row['map_id']):
                field=self.catalog.get(row['map_id'])
                point=field.entry_point()
                self.assertEqual(point,(row['x'],row['y'],row['z']))
                self.assertIsNone(field.edge(*point[:2]))
                self.assertTrue(96<=point[0]<field.width-96 and 96<=point[1]<field.height-96)
                self.assertEqual(hashlib.sha256(field.path.read_bytes()).hexdigest(),row['field_sha256'])
                self.assertFalse(row['collision_checked'])
                self.assertFalse(row['reachability_checked'])
                if row['provisional']:
                    self.assertEqual(row['source'],'local_static_reconstruction')
                    self.assertEqual(list(point),candidates[row['map_id']]['candidate'])
                    self.assertFalse(candidates[row['map_id']]['tile_blocked'])
                    self.assertEqual(row['evidence']['tile_component_sides'],
                                     candidates[row['map_id']]['tile_component_sides'])
                else:
                    self.assertEqual(row['source'],'header_start')
                    self.assertEqual(point,field.starts[row['evidence']['header_start_index']])
        self.assertEqual(self.catalog.get('K07').entry_point(),(4208,3696,0))
        self.assertEqual(self.registry['field_list_sha256'],
                         'da8c13bd9984a8053f051e2fe655645f523abfeff8d127796f3719cb789f3e1a')

    def test_original_88_directions_and_outdoor_graph_are_preserved(self):
        outdoors={f.id for f in self.catalog.list_maps('outdoor')}
        links=[(field.id,direction,target) for field in self.catalog.list_maps('outdoor')
               for direction,target in enumerate(field.neighbors) if target]
        self.assertEqual(len(links),88)
        reachable={'K07'}
        while True:
            expanded=reachable|{target for source,_,target in links if source in reachable}
            if expanded==reachable: break
            reachable=expanded
        self.assertEqual(reachable,outdoors)
        reciprocal=sum(source in self.catalog.get(target).neighbors for source,_,target in links)
        self.assertEqual(reciprocal,86)
        self.assertEqual(self.catalog.get('I10').neighbors[1],'H11')
        self.assertEqual(self.catalog.get('I11').neighbors[0],'I10')
        for source,direction,target in links:
            with self.subTest(source=source,direction=direction):
                destination,resolved=self.catalog.resolve(source,('north','south','west','east')[direction])
                self.assertEqual((destination.id,resolved),(target,direction))
        for direction in ('north','south','west','east'):
            with self.assertRaises(TravelError): self.catalog.resolve('A14',direction)

    def test_missing_duplicate_or_unproven_registry_rows_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'registry.json'
            baseline=copy.deepcopy(self.registry)
            def rejects(change):
                data=copy.deepcopy(baseline)
                change(data)
                path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
                with self.assertRaises(TravelError): FieldCatalog(FIELD_DIR,path)
            rejects(lambda data:data['entries'].pop())
            rejects(lambda data:data['entries'].append(copy.deepcopy(data['entries'][0])))
            rejects(lambda data:data['entries'][0].pop('source_ref'))
            rejects(lambda data:data['entries'][0].update(x=0))
            rejects(lambda data:data['entries'][0].update(field_sha256='0'*64))
            rejects(lambda data:data['entries'][0].update(source='local_static_reconstruction'))
            for text in ('../K08.fld','K08.fld','../../outside','NOTAMAP'):
                with self.assertRaises(TravelError): self.catalog.get(text)

    def test_field_changed_after_catalog_load_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            field=Path(directory)/'K07.fld'
            shutil.copyfile(FIELD_DIR/'K07.fld',field)
            entry=next(r for r in self.registry['entries'] if r['map_id']=='K07')
            digest=hashlib.sha256(f"K07:{entry['field_sha256']}\n".encode('ascii')).hexdigest()
            registry=Path(directory)/'registry.json'
            registry.write_text(json.dumps({'schema_version':1,'field_list_sha256':digest,
                                            'entries':[entry]}),encoding='utf-8')
            catalog=FieldCatalog(directory,registry)
            with field.open('ab') as stream: stream.write(b'changed')
            with self.assertRaises(TravelError): catalog.get('K07')

    def test_each_selected_entry_matches_original_map_change_writer_and_reader(self):
        codec=NativeCodec()
        for index,field in enumerate(self.catalog.fields.values()):
            with self.subTest(map=field.id):
                x,y,z=field.entry_point()
                direction=index%4
                wire=map_change(dict(map=field.id,x=x,y=y,z=z),direction)[5:]
                values={0xc:(direction,1),0x18:x,0x1c:y,0x20:z}
                self.assertEqual(wire,codec.player(values,{8:field.id},address=0x44d170))
                obj,strings=codec.read_packet(wire,0x44d170)
                self.assertEqual(strings[8],field.id)
                self.assertEqual(obj[0xc],direction)
                self.assertEqual(struct.unpack_from('<iii',obj,0x18),(x,y,z))


class ExpandedTravelTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store=CharacterStore(Path(self.temp.name)/'maps.sqlite3')
        c=self.store.create(0,'Explorer',APPEARANCE)
        c=self.store.claim_grant(c['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=750,experience=40,kills=4,revision=revision+1 WHERE id=?',(c['id'],))
        self.sent=[]; self.logs=[]; self.now=100.0
        self.world=self.new_world()

    def new_world(self):
        world=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                         clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        world.enter(); world.packet(0x370,READY)
        return world

    def progress(self):
        c=self.store.get(0)
        return tuple(c[key] for key in ('gold','experience','kills','hp','items'))

    def durable_state(self):
        c=self.store.get(0)
        return tuple(c[key] for key in ('map','x','y','z','gold','experience','kills','hp','items'))

    def test_each_of_44_local_destinations_commits_reconnects_and_returns_home(self):
        catalog=self.world.catalog
        expected=self.progress()
        for target in sorted(catalog.fields):
            with self.subTest(map=target):
                if target=='K07':
                    self.world.command('!travel K08'); self.world.packet(0x370,READY)
                self.sent.clear()
                self.world.command(f'!travel {target}')
                pending=self.world.pending
                self.assertIsNotNone(pending)
                self.assertEqual(pending['character']['map'],target)
                self.assertEqual(len(self.sent),2)
                self.assertEqual(self.sent[0],map_change(pending['character']))
                self.assertEqual(self.store.get(0)['map'],'K08' if target=='K07' else 'K07')
                self.world.packet(0x370,READY)
                saved=self.store.get(0)
                self.assertEqual((saved['map'],saved['x'],saved['y'],saved['z']),
                                 (target,*catalog.get(target).entry_point()))
                self.assertEqual(self.progress(),expected)
                self.world=self.new_world()
                self.assertEqual(self.world.field.id,target)
                if target=='L12':
                    self.assertEqual((len(self.world.targets),len(self.world.npcs)),(2,1))
                elif target!='K07':
                    self.assertEqual((len(self.world.targets),len(self.world.npcs)),(0,0))
                self.world.command('!home')
                if self.world.pending: self.world.packet(0x370,READY)
                self.assertEqual((self.store.get(0)['map'],self.store.get(0)['x'],self.store.get(0)['y']),
                                 ('K07',4208,3696))
                self.assertEqual(self.progress(),expected)

    def test_maps_pages_and_original_adjacent_go_remain_distinct(self):
        self.sent.clear()
        self.world.command('!maps')
        self.assertIn('야외 지도 1/6'.encode('cp949'),self.sent[0])
        self.world.command('!maps 특수 1')
        self.assertIn('특수 지도 1/3'.encode('cp949'),self.sent[2])
        self.assertIn('초보자 시작맵'.encode('cp949'),self.sent[2])
        before=self.store.get(0)
        self.world.command('!maps 야외 99')
        self.world.command('!travel ../K08.fld')
        self.world.command('!go K09')
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.world.pending)
        self.world.command('!go K08'); self.world.packet(0x370,READY)
        self.world.command('!go K09')
        self.assertEqual(self.world.pending['character']['map'],'K09')

    def test_a14_self_links_do_not_reload_or_change_revision(self):
        self.world.command('!travel A14'); self.world.packet(0x370,READY)
        self.sent.clear()
        before=self.store.get(0)
        self.world.command('!go north')
        self.world.command('!travel A14')
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.world.pending)
        self.assertTrue(all(struct.unpack_from('<I',wire,5)[0]==0x1203 for wire in self.sent))
        self.sent.clear()
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4000,50,0))
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.store.get(0)['map'],'A14')
        self.assertTrue(all(struct.unpack_from('<I',wire,5)[0]==0x1203 for wire in self.sent))

    def test_same_map_home_closes_npc_context_and_cancels_drag(self):
        self.world.command('!talk 조교')
        self.assertIsNotNone(self.world.interaction)
        held=next(i for i in self.world.character['items'] if i['definition_id']==803)
        self.world.held_item=dict(held)
        previous=self.progress()
        self.world.command('!home')
        self.assertIsNone(self.world.interaction)
        self.assertIsNone(self.world.held_item)
        self.assertEqual(self.progress(),previous)
        self.assertIsNone(self.world.pending)

    def test_pending_travel_blocks_actions_and_preserves_economy(self):
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        with self.store.connect() as db:
            db.execute('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(self.world.character['id'],))
        self.world.character.update(self.store.get(0))
        self.world.commit(dict(self.world.character,x=2683,y=4701,z=0))
        self.world.command('!talk 켈리'); self.world.command('!shop 켈리')
        self.assertIsNotNone(self.world.interaction)
        quote=self.world.interaction['quote']
        self.assertIsNotNone(quote)
        before=self.progress()
        npc=next(r for r in self.world.npc_rows if r['npc_key']=='K07/pharmacist')
        self.world.command('!travel K09')
        self.assertIsNone(self.world.interaction)
        self.world.packet(0x231,target_action(2,npc['wire_id']))
        self.world.command('!talk 켈리')
        self.world.command('!quest turnin')
        self.world.command(f'!buy {quote["token"]} 1')
        self.world.command('!sell 닭고기')
        self.world.use_potion(next(i['wire_id'] for i in self.world.character['items'] if i['definition_id']==191))
        self.assertEqual(self.progress(),before)
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['map'],'K09')
        self.assertEqual(self.progress(),before)

    def test_three_map_failure_boundaries_keep_one_committed_location(self):
        for target in ('K08','K09','CD1'):
            for failed_send in (1,2):
                with self.subTest(map=target,send=failed_send):
                    self.world=self.new_world()
                    attempts=[]
                    def broken(wire):
                        attempts.append(wire)
                        if len(attempts)==failed_send: raise OSError('injected send failure')
                    self.world.send=broken
                    before=self.durable_state()
                    with self.assertRaises(OSError): self.world.command(f'!travel {target}')
                    self.world.save()
                    self.assertEqual(self.durable_state(),before)
            with self.subTest(map=target,phase='ack SQL'):
                self.world=self.new_world()
                before=self.durable_state()
                self.world.command(f'!travel {target}')
                with self.store.connect() as db:
                    db.execute("CREATE TRIGGER abort_travel BEFORE UPDATE ON characters BEGIN SELECT RAISE(ABORT,'travel'); END")
                try:
                    with self.assertRaises(sqlite3.IntegrityError): self.world.packet(0x370,READY)
                finally:
                    with self.store.connect() as db: db.execute('DROP TRIGGER abort_travel')
                self.world.save()
                self.assertEqual(self.durable_state(),before)
            with self.subTest(map=target,phase='after commit send'):
                self.world=self.new_world()
                attempts=[]
                def broken(wire):
                    attempts.append(wire)
                    if len(attempts)==3: raise OSError('injected final message failure')
                self.world.send=broken
                self.world.command(f'!travel {target}')
                with self.assertRaises(OSError): self.world.packet(0x370,READY)
                self.assertEqual(self.store.get(0)['map'],target)
                self.world.save()
                self.assertEqual(self.store.get(0)['map'],target)
                self.world=self.new_world()
                self.world.command('!home'); self.world.packet(0x370,READY)
                self.assertEqual(self.store.get(0)['map'],'K07')

    def test_provisional_timeout_and_final_flush_keep_source(self):
        self.world.command('!travel CD1')
        before=self.durable_state()
        self.now+=TRAVEL_TIMEOUT
        with self.assertRaises(ProtocolError): self.world.tick()
        self.world.save()
        self.assertEqual(self.durable_state(),before)


class ExpandedTcpTests(unittest.TestCase):
    def test_provisional_travel_relogin_and_home_over_loopback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'tcp-map.sqlite3'
            store=CharacterStore(path)
            store.create(0,'TcpMap',APPEARANCE)
            messages=[]
            server=create_server(port=0,logger=messages.append,save_path=path)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock); sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                receive_wire(sock); receive_wire(sock)
                sock.sendall(frame(b'#',READY))
                sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!travel K09')))
                self.assertEqual(struct.unpack_from('<I',receive_wire(sock),5)[0],0x21f)
                self.assertEqual(struct.unpack_from('<I',receive_wire(sock),5)[0],0x1204)
                sock.sendall(frame(b'#',READY)); receive_wire(sock)
                self.assertEqual(server.store.get(0)['map'],'K09')
            finally:
                if sock: sock.close()
                server.shutdown(); server.server_close()
            server=create_server(port=0,logger=messages.append,save_path=path)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock); sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                entry=receive_wire(sock); receive_wire(sock)
                self.assertIn(b'K09',entry)
                sock.sendall(frame(b'#',READY))
                sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!home')))
                self.assertEqual(struct.unpack_from('<I',receive_wire(sock),5)[0],0x21f)
                receive_wire(sock)
                sock.sendall(frame(b'#',READY)); receive_wire(sock)
                self.assertEqual(server.store.get(0)['map'],'K07')
            finally:
                if sock: sock.close()
                server.shutdown(); server.server_close()


if __name__=='__main__': unittest.main(verbosity=2)
