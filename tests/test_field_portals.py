"""Original CEvnt evidence and transactional portal travel; no game GUI/saves."""
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

from arcane.character_store import CharacterStore
from arcane.field_catalog import FieldCatalog, TravelError
from arcane.field_portals import REGISTRY, Portal, load_portals, read_body
from arcane.local_world import LocalWorld, TRAVEL_TIMEOUT
from arcane.arcane_protocol import ProtocolError
from native_codec import NativeCodec, OBJ, ARC
from unicorn.x86_const import UC_X86_REG_ECX, UC_X86_REG_ESP
from test_local_world import APPEARANCE, move_action
from test_map_travel import READY


class EventCodec(NativeCodec):
    def code(self, uc, addr, size, unused):
        if addr == 0x4f5319:  # CArchive::Read, isolated bounded memory only.
            sp = uc.reg_read(UC_X86_REG_ESP)
            dest, count = self.get(sp+4), self.get(sp+8)
            archive = uc.reg_read(UC_X86_REG_ECX)
            pos = self.get(archive+0x24)
            if pos+count > self.get(archive+0x28):
                raise ValueError('native archive overread')
            uc.mem_write(dest, bytes(uc.mem_read(pos, count)))
            self.put(archive+0x24, pos+count)
            self.ret(8, count)
        else:
            super().code(uc, addr, size, unused)


class PortalEvidenceTests(unittest.TestCase):
    def test_all_48_records_match_original_reader_with_exact_consumption(self):
        catalog = FieldCatalog()
        records = json.loads(REGISTRY.read_bytes())['portals']
        self.assertEqual(len(records), 48)
        self.assertEqual(len({r['map_id'] for r in records}), 17)
        self.assertEqual(sum(r['map_id'] != r['destination'] for r in records), 11)
        codec = EventCodec()
        for row in records:
            with self.subTest(map=row['map_id'], event=row['event_id']):
                raw = catalog.get(row['map_id']).path.read_bytes()
                body = raw[row['body_offset']:row['body_offset']+row['body_size']]
                memory, strings = codec.read_packet(bytes(4)+body, 0x46c6f0)
                self.assertEqual(struct.unpack_from('<I', memory, 4)[0], row['event_id'])
                self.assertEqual(struct.unpack_from('<4i', memory, 0x50), tuple(row['rectangle']))
                self.assertEqual(struct.unpack_from('<I', memory, 0x18)[0], 1)
                self.assertEqual(struct.unpack_from('<3i', memory, 0x34), tuple(row['point']))
                self.assertEqual(strings[0x28], 'this field' if row['map_id'] == row['destination']
                                 else row['destination'].lower()+'.fld')
                self.assertEqual(read_body(body)[0], row['event_id'])
        self.assertEqual(sum(map(len, load_portals(catalog).values())), 48)

    def test_registry_and_body_tampering_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'portals.json'
            path.write_bytes(b'{}')
            with patch('arcane.field_portals.REGISTRY', path), self.assertRaises(TravelError):
                load_portals(FieldCatalog())
            for change in ('point', 'offset', 'condition', 'destination'):
                data = json.loads(REGISTRY.read_bytes())
                row = data['portals'][0]
                if change == 'point': row['point'][0] = 1
                elif change == 'offset': row['body_offset'] += 1
                elif change == 'destination': row['destination'] = '../outside'
                else: row['body_size'] -= 1
                raw = json.dumps(data).encode()
                path.write_bytes(raw)
                with patch('arcane.field_portals.REGISTRY', path), \
                     patch('arcane.field_portals.REGISTRY_SHA256', hashlib.sha256(raw).hexdigest()), \
                     self.subTest(change=change), self.assertRaises(TravelError):
                    load_portals(FieldCatalog())

    def test_rect_edges_and_ground_policy(self):
        p = Portal('A14', 9, (2074,5483,2191,5595), 'OLD', (976,816,0))
        for x,y,z,hit in ((2074,5483,0,True),(2190,5594,0,True),(2191,5500,0,False),
                          (2100,5595,0,False),(2073,5500,0,False),(2100,5500,1,False)):
            self.assertEqual(p.contains(x,y,z), hit)


class PortalWorldTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = CharacterStore(Path(temp.name)/'portals.sqlite3')
        c = self.store.create(0, 'Portal', APPEARANCE)
        self.sent, self.logs = [], []
        self.now = 0
        self.world = LocalWorld(c, self.store, self.sent.append, self.logs.append,
                                clock=lambda:self.now)
        self.world.enter()
        self.ready()

    def ready(self):
        self.world.packet(0x370, READY)

    def enter_map(self, map_id):
        self.world.command('travel '+map_id)
        self.ready()
        self.sent.clear()

    def arrive(self, x, y, z=0):
        self.world.packet(0x239, struct.pack('<Iiii', 0x239, x,y,z))

    def test_dungeon_entry_internal_link_exit_and_reconnect_preserve_assets(self):
        self.enter_map('A14')
        before = self.store.get(0)
        self.arrive(2132,5539)
        self.assertEqual(self.store.get(0)['map'], 'A14')
        self.assertEqual(self.world.pending['character']['map'], 'OLD')
        self.ready()
        self.assertEqual(tuple(self.world.character[k] for k in ('map','x','y','z')), ('OLD',976,816,0))
        self.arrive(2900,3250)
        self.assertEqual(self.store.get(0)['x'], 2900)
        self.ready()
        self.assertEqual(tuple(self.world.character[k] for k in ('map','x','y','z')), ('OLD',7056,3344,0))
        self.assertIsNone(self.world.teleport_origin)
        self.arrive(800,800)
        self.ready()
        self.assertEqual(tuple(self.world.character[k] for k in ('map','x','y','z')), ('A14',2256,5552,0))
        for key in ('items','gold','hp','mp','kills','experience','knowledge_xp'):
            self.assertEqual(self.store.get(0)[key], before[key])
        again = LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append)
        again.enter(); again.packet(0x370, READY)
        self.assertEqual((again.field.id,again.character['x'],again.character['y']), ('A14',2256,5552))

    def test_every_original_link_loads_authored_destination_after_ready(self):
        for map_id in self.world.catalog.fields:
            for p in self.world.catalog.portals(map_id):
                with self.subTest(map=map_id,event=p.event_id):
                    self.enter_map(map_id)
                    self.world.portal_occupied=frozenset()
                    l,t,r,b=p.rectangle
                    self.arrive((l+r)//2,(t+b)//2)
                    self.assertIsNotNone(self.world.pending)
                    self.assertEqual(self.store.get(0)['map'], map_id)
                    self.ready()
                    self.assertEqual(tuple(self.store.get(0)[k] for k in ('map','x','y','z')),
                                     (p.destination,*p.point))

    def test_future_endpoint_and_duplicate_ready_cannot_trigger_or_loop(self):
        self.enter_map('A14')
        c=self.world.character
        self.world.packet(0x231,move_action(x=c['x'],y=c['y'],path=[(2132,5539)]))
        self.assertIsNone(self.world.pending)
        self.arrive(2132,5539)
        candidate=copy.deepcopy(self.world.pending['character'])
        self.arrive(800,800)  # old-map packet during load
        self.assertEqual(self.world.pending['character'], candidate)
        self.ready(); self.ready()
        self.arrive(976,816)
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.world.field.id, 'OLD')

    def test_login_inside_source_requires_leave_and_reentry(self):
        self.enter_map('A14')
        self.world.commit(dict(self.world.character,x=2132,y=5539))
        again=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append)
        again.enter(); again.packet(0x370,READY)
        again.packet(0x239,struct.pack('<Iiii',0x239,2132,5539,0))
        self.assertIsNone(again.pending)
        again.packet(0x239,struct.pack('<Iiii',0x239,2256,5552,0))
        again.packet(0x239,struct.pack('<Iiii',0x239,2132,5539,0))
        self.assertIsNotNone(again.pending)

    def test_ready_held_equipment_and_height_gate_activation(self):
        self.enter_map('A14')
        self.world.ready=False
        self.arrive(2132,5539)
        self.assertIsNone(self.world.pending)
        self.ready()
        self.arrive(2132,5539,8)
        self.assertIsNone(self.world.pending)
        self.world.held_item={'definition_id':113}
        self.arrive(2132,5539)
        self.assertIsNone(self.world.pending)
        self.world.held_item=None
        self.arrive(2132,5539)  # repeated notification does not reopen
        self.assertIsNone(self.world.pending)
        self.arrive(2256,5552); self.arrive(2132,5539)
        self.assertIsNotNone(self.world.pending)

    def test_timeout_and_send_failure_leave_source_committed(self):
        self.enter_map('A14')
        self.arrive(2132,5539)
        self.now=TRAVEL_TIMEOUT
        with self.assertRaises(ProtocolError): self.ready()
        self.world.save()
        self.assertEqual(tuple(self.store.get(0)[k] for k in ('map','x','y')), ('A14',2132,5539))
        self.now=0
        self.world.pending=None
        self.arrive(2256,5552)
        with patch.object(self.world,'send',side_effect=ConnectionError('fixture')):
            with self.assertRaises(ConnectionError): self.arrive(2132,5539)
        self.world.save()
        self.assertEqual(self.store.get(0)['map'],'A14')

    def test_real_sqlite_failure_does_not_publish_destination(self):
        self.enter_map('A14'); self.arrive(2132,5539)
        before=self.store.get(0)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_portal BEFORE UPDATE OF map ON characters BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.DatabaseError): self.ready()
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.character,before)
        self.assertEqual(self.world.field.id,'A14')

    def test_changed_destination_is_rejected_before_map_output(self):
        self.enter_map('A14')
        original=self.world.catalog.get
        def changed(map_id):
            if map_id=='OLD': raise TravelError('changed destination')
            return original(map_id)
        with patch.object(self.world.catalog,'get',side_effect=changed):
            self.arrive(2132,5539)
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.store.get(0)['map'],'A14')
