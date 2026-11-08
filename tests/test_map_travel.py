"""Map transaction tests. Use only temporary saves; never start the game UI."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

from arcane.arcane_protocol import ProtocolError
from arcane.character_store import CharacterStore
from arcane.field_catalog import ENTRY_REGISTRY, EDGE_REGISTRY, FIELD_DIR, FieldCatalog, TravelError, read_field
from arcane.local_world import LocalWorld, TRAVEL_TIMEOUT
from test_local_world import APPEARANCE, move_action
from arcane.world_protocol import batch, map_change, spawn

READY=struct.pack('<IH',0x370,0xffff)


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.catalog=FieldCatalog()

    def test_original_connections_dimensions_and_authored_entries(self):
        k07=self.catalog.get('k07')
        self.assertEqual((k07.name,k07.extent),('스피노',(8160,8160)))
        self.assertEqual(k07.entry_point(),(4208,3696,0))
        self.assertEqual(k07.neighbors,(None,'K08',None,'L07'))
        for request in ('K08','k08','south','s','남쪽','남'):
            dest,direction=self.catalog.resolve('K07',request)
            self.assertEqual((dest.id,direction,dest.entry_point()),('K08',1,(4144,2992,0)))
        self.assertEqual(self.catalog.resolve('K08','north')[0].id,'K07')
        self.assertTrue(all(f.contains(*f.entry_point()) for f in (k07,self.catalog.get('K08'))))

    def test_nonadjacent_and_self_paths_are_refused_while_provisional_entry_is_open(self):
        for source,destination in [('K07','K07'),('K07','I09'),('K07','north'),
                                   ('K07','../K08.fld'),('K07','K08.fld'),('K07',''),
                                   ('K07','K09'),('K07','not-a-map')]:
            with self.subTest(destination=destination),self.assertRaises(TravelError):
                self.catalog.resolve(source,destination)
        with self.assertRaises(TravelError): self.catalog.get('../../outside')
        self.assertEqual(self.catalog.resolve('K08','K09')[0].entry_point(),(4016,4112,0))
        self.assertTrue(any('K09' in line and '미복원' not in line for line in self.catalog.exits('K08')))

    def test_edges_use_completed_coordinates_and_skip_ambiguous_corners(self):
        f=self.catalog.get('K07')
        for x,y,result in [(4000,199,0),(4000,7960,1),(199,4000,2),(7960,4000,3),
                           (200,4000,None),(4000,7959,None),(20,20,None)]:
            self.assertEqual(f.edge(x,y),result)

    def test_invalid_header_and_removed_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'K07.fld'
            shutil.copyfile(FIELD_DIR/'K07.fld',path)
            entry=next(row for row in json.loads(ENTRY_REGISTRY.read_text(encoding='utf-8'))['entries']
                       if row['map_id']=='K07')
            digest=hashlib.sha256(f"K07:{entry['field_sha256']}\n".encode('ascii')).hexdigest()
            registry=Path(temp)/'entries.json'
            registry.write_text(json.dumps({'schema_version':1,'field_list_sha256':digest,
                                            'entries':[entry]}),encoding='utf-8')
            catalog=FieldCatalog(temp,registry)
            self.assertEqual(catalog.get('K07').id,'K07')
            path.unlink()
            with self.assertRaises(TravelError): catalog.get('K07')
            path.write_bytes(b'\0'*4+b'\x06BROKEN')
            with self.assertRaises(ProtocolError): read_field(path)
            path.write_bytes(b'\0'*4+b'\x06ARCANE')
            with self.assertRaises(ProtocolError): read_field(path)

    def test_opposite_edges_keep_transverse_location_in_real_resource_candidates(self):
        c=self.catalog
        cases=[('K07','L07',3,(7970,6299),(240,6288,0)),
               ('L07','K07',2,(150,6288),(7920,6288,0)),
               ('K07','K08',1,(4208,8032),(4208,240,0)),
               ('K08','K07',0,(4208,128),(4208,7920,0))]
        for source,target,direction,point,expected in cases:
            with self.subTest(source=source,direction=direction):
                actual=c.crossing_point(source,target,direction,*point)
                self.assertEqual(actual,expected)
                self.assertIsNone(c.get(target).edge(*actual[:2]))
                self.assertNotEqual(actual,c.get(target).entry_point())

    def test_all_88_links_have_opposite_edge_candidates_and_no_central_fallback(self):
        c=self.catalog; data=json.loads(EDGE_REGISTRY.read_text())
        count=0
        for source in c.list_maps('outdoor'):
            for direction,target in enumerate(source.neighbors):
                if target is None: continue
                count+=1
                candidates=data['fields'][target]['sides'][direction^1]
                self.assertTrue(candidates)
                along=candidates[len(candidates)//2][0 if direction<2 else 1]
                origin=((along,128),(along,8032),(128,along),(8032,along))[direction]
                x,y,z=c.crossing_point(source.id,target,direction,*origin)
                depth=(8160-y,y,8160-x,x)[direction]
                self.assertTrue(240<=depth<=1008)
                self.assertLessEqual(abs((x if direction<2 else y)-along),512)
                self.assertEqual(z,0)
                self.assertIsNone(c.get(target).edge(x,y))
        self.assertEqual(count,88)

    def test_missing_or_changed_edge_evidence_refuses_before_loading(self):
        c=FieldCatalog()
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'edges.json';path.write_text('{}')
            with patch('arcane.field_catalog.EDGE_REGISTRY',path),self.assertRaises(TravelError):
                c.crossing_point('K07','K08',1,4208,8032)
        with self.assertRaises(TravelError):c.crossing_point('K07','L07',1,4208,8032)
        c.crossing_point('K07','K08',1,4208,8032)
        c._edge_entries['K08']['sides'][0]=[]
        with self.assertRaises(TravelError):c.crossing_point('K07','K08',1,4208,8032)

    def test_original_terrain_raster_accepts_east_west_and_north_south_arrivals(self):
        import runpy
        root=Path(__file__).resolve().parents[1]
        scope=runpy.run_path(str(root/'inspection/movement-arrival-research/probe_native_raster.py'))
        samples={'K07':[(7920,6288),(4208,7920)],
                 'L07':[(240,6288)],'K08':[(4208,240)]}
        for map_id,points in samples.items():
            raster=scope['RasterProbe']();raster.prepare(map_id)
            for x,y in points:
                with self.subTest(map=map_id,x=x,y=y):
                    self.assertEqual(raster.rectangle(x,y,16),0)


class MapTravelTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=CharacterStore(Path(self.temp.name)/'world.sqlite3')
        self.character=self.store.create(0,'Traveler',APPEARANCE)
        self.sent=[]; self.logs=[]; self.now=100
        self.world=LocalWorld(self.character,self.store,self.sent.append,self.logs.append,lambda:self.now)
        self.world.enter()
        self.world.packet(0x370,READY)
        self.sent.clear()

    def ready(self): self.world.packet(0x370,READY)

    def test_load_precedes_population_and_save_waits_for_entry(self):
        old=copy.deepcopy(self.character)
        old_target=copy.deepcopy(self.world.target)
        self.world.command('!go K08')
        p=self.world.pending
        self.assertEqual(self.sent,[map_change(p['character'],1),
            batch(old['object_id'],[spawn(p['character'])],entering=True)])
        self.assertEqual(self.character,old)
        self.assertEqual(self.world.target,old_target)
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.now=110; self.world.tick()
        self.assertEqual(len(self.sent),2)  # No old monster respawn/heal in new field.
        self.ready()
        saved=self.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y'],saved['z']),('K08',4144,2992,0))
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.world.cooldowns,{})
        self.assertIsNone(self.world.target)
        self.assertTrue(any('map_change_committed map=K08' in text for text in self.logs))
        self.world.command('!go north'); self.ready()
        self.assertEqual((self.character['map'],self.character['x'],self.character['y']),('K07',4208,3696))

    def test_stale_packets_duplicate_commands_and_wrong_group_cannot_commit(self):
        old=copy.deepcopy(self.character)
        self.world.command('!go south')
        for opcode,payload in [(0x231,move_action(x=100,y=200)),
                              (0x239,struct.pack('<Iiii',0x239,100,200,0)),
                              (0x21c,struct.pack('<IBHHHB',0x21c,0,100,200,0,1)),
                              (0x320,b'ignored'),(0x238,b'ignored')]:
            self.assertTrue(self.world.packet(opcode,payload))
        self.world.command('!go east'); self.world.command('!save')
        self.world.attack(); self.world.heal()
        self.world.packet(0x370,struct.pack('<IH',0x370,1))
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.character,old)
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.ready()
        self.assertEqual((self.character['x'],self.character['y']),(4144,2992))
        self.ready()  # Duplicate entry follow-up is harmless when not transitioning.
        self.assertEqual(len([s for s in self.logs if 'map_change_committed' in s]),1)

    def test_timeout_and_disconnect_preserve_last_committed_location(self):
        self.world.command('!go K08')
        self.world.save()  # Handler's disconnect flush must retain K07.
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.now+=TRAVEL_TIMEOUT
        with self.assertRaises(ProtocolError): self.world.tick()
        with self.assertRaises(ProtocolError): self.ready()
        self.world.save()
        self.assertEqual(self.store.get(0)['map'],'K07')

    def test_send_failure_keeps_old_save_and_entity(self):
        old_target=copy.deepcopy(self.world.target)
        calls=[]
        def broken_send(wire):
            calls.append(wire)
            if len(calls)==2: raise ConnectionError('disconnected after load')
        self.world.send=broken_send
        with self.assertRaises(ConnectionError): self.world.command('!go K08')
        self.world.save()
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.assertEqual(self.world.target,old_target)

    def test_failed_commit_does_not_publish_candidate_in_memory(self):
        self.world.command('!go K08')
        with patch.object(self.store,'complete_travel_with_effect',
                          side_effect=sqlite3.OperationalError('test failure')):
            with self.assertRaises(sqlite3.OperationalError): self.ready()
        self.assertEqual(self.world.character['map'],'K07')
        self.world.save()
        self.assertEqual(self.store.get(0)['map'],'K07')

    def test_home_from_another_map_loads_k07_and_preserves_progress(self):
        self.character.update(experience=70,kills=7,hp=33)
        self.world.command('!go east'); self.ready()
        self.assertEqual(self.character['map'],'L07')
        self.world.command('!home')
        self.assertEqual(self.world.pending['character']['map'],'K07')
        self.ready()
        saved=self.store.get(0)
        self.assertEqual(tuple(saved[k] for k in ('map','x','y','experience','kills','hp')),
                         ('K07',4208,3696,70,7,33))

    def test_boundary_travel_requires_reaching_edge_not_path_endpoint(self):
        self.world.packet(0x231,move_action(path=[(4208,8100)]))
        self.assertIsNone(self.world.pending)
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4208,8100,0))
        self.assertEqual(self.world.pending['character']['map'],'K08')
        self.ready()
        self.world.packet(0x21c,struct.pack('<IBHHHB',0x21c,0,4144,50,0,0))
        self.assertEqual(self.world.pending['character']['map'],'K07')
        self.ready()
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4208,3696,0))
        self.assertIsNone(self.world.pending)  # No immediate bounce back.

    def test_edge_arrival_and_roundtrip_save_only_after_ready_and_survive_reconnect(self):
        self.world.packet(0x239,struct.pack('<Iiii',0x239,7970,6299,0))
        self.assertEqual((self.world.pending['character']['x'],self.world.pending['character']['y']),
                         (240,6288))
        self.assertEqual((self.store.get(0)['map'],self.store.get(0)['x']),('K07',7970))
        self.ready()
        self.assertEqual((self.store.get(0)['map'],self.store.get(0)['x'],self.store.get(0)['y']),
                         ('L07',240,6288))
        self.world.packet(0x239,struct.pack('<Iiii',0x239,240,6288,0))
        self.assertIsNone(self.world.pending)
        self.world.packet(0x239,struct.pack('<Iiii',0x239,128,6288,0));self.ready()
        self.assertEqual((self.store.get(0)['map'],self.store.get(0)['x'],self.store.get(0)['y']),
                         ('K07',7920,6288))
        rejoined=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append)
        rejoined.enter();rejoined.packet(0x370,READY)
        self.assertEqual((rejoined.character['x'],rejoined.character['y']),(7920,6288))

    def test_unavailable_edge_stays_put_and_retries_after_moving_along_it(self):
        with patch.object(self.world.catalog,'crossing_point',side_effect=TravelError('no opening')) as find:
            self.world.packet(0x239,struct.pack('<Iiii',0x239,7970,6299,0))
            self.assertIsNone(self.world.pending)
            self.assertEqual(self.store.get(0)['map'],'K07')
            self.world.packet(0x239,struct.pack('<Iiii',0x239,7970,6299,0))
            self.assertEqual(find.call_count,1)
        self.world.packet(0x239,struct.pack('<Iiii',0x239,7970,6331,0))
        self.assertEqual(self.world.pending['character']['map'],'L07')

    def test_invalid_exit_does_not_clear_field_or_overwrite_position(self):
        before=self.store.get(0)
        for command in ('!go','!go K07','!go I09','!go ../K08','!go north','!exits'):
            self.world.command(command)
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.world.pending)
        self.assertTrue(all(struct.unpack_from('<I',s,5)[0]==0x1203 for s in self.sent))
        self.world.command('!go K08'); self.ready()
        self.sent.clear()
        self.world.command('!go N07')
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.store.get(0)['map'],'K08')

    def test_held_movement_and_equal_arrival_at_reachable_exit(self):
        self.world.packet(0x231,move_action(x=7886,y=6293,path=[(8032,6304)]))
        self.assertIsNone(self.world.pending)  # Clicking the border is not arrival.
        self.world.packet(0x231,move_action(x=7970,y=6299,path=[(8032,6304)]))
        self.assertEqual(self.world.pending['field'].id,'L07')
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.ready()
        self.assertEqual(self.store.get(0)['map'],'L07')
        self.world.command('!home');self.ready()
        self.world.commit(dict(self.character,x=4208,y=8032))
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4208,8032,0))
        self.assertEqual(self.world.pending['field'].id,'K08')

    def test_initial_entry_must_finish_before_travel(self):
        self.world.ready=False
        self.world.command('!go K08')
        self.assertIsNone(self.world.pending)
        self.ready(); self.world.command('!go K08')
        self.assertIsNotNone(self.world.pending)

    def test_same_map_teleport_reloads_and_commits_only_after_ready(self):
        self.world.command('travel a16'); self.ready()
        old=self.store.get(0)
        self.sent.clear()
        self.world.command('!텔레포트 6400 1600')
        p=self.world.pending
        self.assertEqual((p['character']['map'],p['character']['x'],p['character']['y']),
                         ('A16',6400,1600))
        self.assertEqual(self.sent,[map_change(p['character']),
            batch(self.world.player_id,self.world.population(p['character'],p['rows'],p['npc_rows']),entering=True)])
        self.assertEqual(self.store.get(0),old)
        for opcode,payload in ((0x231,move_action()),
                              (0x239,struct.pack('<Iiii',0x239,4208,3696,0)),
                              (0x21c,struct.pack('<IBHHHB',0x21c,0,4208,3696,0,0))):
            self.world.packet(opcode,payload)
        self.world.command('!점프 북 200')
        self.assertEqual(len(self.sent),2)
        self.ready()
        saved=self.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y']),('A16',6400,1600))
        for key in ('items','hp','mp','experience','kills','gold','knowledge_xp'):
            self.assertEqual(saved[key],old[key])
        self.world.command('tp back'); self.ready()
        self.assertEqual(tuple(self.character[k] for k in ('map','x','y','z')),
                         tuple(old[k] for k in ('map','x','y','z')))
        self.world.command('!tp back'); self.ready()
        self.assertEqual((self.character['x'],self.character['y']),(6400,1600))
        rejoined=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append)
        rejoined.enter(); rejoined.packet(0x370,READY)
        self.assertEqual((rejoined.character['x'],rejoined.character['y']),(6400,1600))
        self.assertIsNone(rejoined.teleport_origin)

    def test_directional_jump_defaults_bounds_and_height(self):
        self.world.command('tp 4000 4000 8'); self.ready()
        for command,xy in (('!점프 동 500',(4500,4000)),('!jump north 600',(4500,3400)),
                           ('jump w',(4244,3400)),('jump s 300',(4244,3700)),
                           ('jump e',(4500,3700)),('jump n',(4500,3444)),
                           ('jump s',(4500,3700)),('jump w',(4244,3700))):
            self.world.command(command); self.ready()
            self.assertEqual((self.character['x'],self.character['y']),xy)
            self.assertEqual(self.character['z'],8)
        before=self.store.get(0)
        for command in ('!tp','!tp -1 300','!tp 8160 500','!tp 500 8160','!tp 500 500 8193',
                        '!tp 1.5 500','!tp 1 2 3 4','!tp １２ 30','!jump','!jump right 10',
                        '!jump e 0','!jump e -2','!jump n 9000','!jump n 8000','!jump e 1 2',
                        '!tp 4244 3700 8'):
            self.world.command(command)
            self.assertIsNone(self.world.pending,command)
            self.assertEqual(self.store.get(0),before,command)

    def test_teleport_failure_retains_saved_position_and_return_point(self):
        self.world.command('!tp 4500 3900'); self.ready()
        old=self.store.get(0);origin=self.world.teleport_origin
        self.world.command('!tp 6000 2500')
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_teleport BEFORE UPDATE OF x ON characters BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.DatabaseError):self.ready()
        self.assertEqual(self.store.get(0),old)
        self.assertEqual(self.character,old)
        self.assertEqual(self.world.teleport_origin,origin)
        with self.store.connect() as db:db.execute('DROP TRIGGER reject_teleport')
        self.world.save()
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['y']),(4500,3900))

    def test_teleport_disconnect_before_ready_keeps_previous_location(self):
        old=self.store.get(0)
        def broken_send(_wire):raise ConnectionError('test disconnect')
        self.world.send=broken_send
        with self.assertRaises(ConnectionError):self.world.command('!tp 7000 1000')
        self.assertEqual(self.store.get(0),old)
        self.assertIsNone(self.world.teleport_origin)
        self.world.save()
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['y']),(old['x'],old['y']))

    def test_jump_cancels_held_map_preserves_speed_and_does_not_reset_encounters(self):
        from test_map_item import pick_map
        self.world.command('speed 3')
        self.world.attack()
        rows=self.store.load_encounters(self.character['id'],'K07')
        items=copy.deepcopy(self.character['items'])
        self.world.packet(0x23e,pick_map(self.character))
        self.assertIsNotNone(self.world.held_item)
        self.world.command('!점프 동 300')
        self.assertIsNone(self.world.held_item)
        self.ready()
        self.assertEqual(self.character['items'],items)
        self.assertEqual(self.store.load_encounters(self.character['id'],'K07'),rows)
        self.assertEqual(self.world.speed_multiplier,3)
        self.assertEqual(self.world.speed_bonus,6)
        self.world.command('!travel A16'); self.ready()
        self.assertIsNone(self.world.teleport_origin)
        self.world.command('!tp back')
        self.assertIsNone(self.world.pending)

    def test_teleport_waits_for_ready_and_equipment_cursor(self):
        self.world.ready=False
        self.world.command('!tp 6000 2000')
        self.assertIsNone(self.world.pending)
        self.ready()
        self.world.held_item=dict(wire_id=100000123,definition_id=113,container=1,slot=17,quantity=1)
        self.world.command('!jump e 100')
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.world.held_item['wire_id'],100000123)

    def test_chat_teleport_over_loopback_and_reconnect(self):
        from arcane.arcane_protocol import cstring,frame
        from test_cat_soul import SoulTcpTests
        from test_local_login import receive_wire
        from arcane.world_protocol import serialize_player
        path=Path(self.temp.name)/'teleport-tcp.sqlite3'
        store=CharacterStore(path)
        store.create(0,'TcpJump',APPEARANCE)
        server=SoulTcpTests.start(path);sock=None
        try:
            sock,_=SoulTcpTests.enter(server)
            sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('jump e 500')))
            for _ in range(12):
                load=receive_wire(sock)
                if struct.unpack_from('<I',load,5)[0]==0x21f:break
            else:self.fail('chat did not produce a field load')
            population=receive_wire(sock)
            self.assertEqual(struct.unpack_from('<I',population,5)[0],0x1204)
            self.assertEqual(store.get(0)['x'],4208)
            sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,4208,3696,0))+frame(b'#',READY))
            for _ in range(12):
                if '순간이동 완료'.encode('cp949') in receive_wire(sock):break
            else:self.fail('teleport commit notice missing')
            saved=store.get(0)
            self.assertEqual((saved['map'],saved['x'],saved['y']),('K07',4708,3696))
            self.assertIn(serialize_player(saved),population)
        finally:SoulTcpTests.stop(server,sock)
        server=SoulTcpTests.start(path);sock=None
        try:
            sock,entry=SoulTcpTests.enter(server)
            self.assertIn(serialize_player(store.get(0)),entry)
            self.assertEqual(store.get(0)['x'],4708)
        finally:SoulTcpTests.stop(server,sock)


if __name__=='__main__': unittest.main(verbosity=2)
